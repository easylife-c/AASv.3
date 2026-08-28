"""Bidirectional link to the rail Arduino.

Commands out: #HOME, #GOTO:<idx>, #RAISE, #STOP, #SENSE:<idx> (read-only
air/lux poll — no motion, so it works with the rail parked).
Frames in: same $<json>*HH checksum framing; two shapes (rail status,
air/lux sensor reading) — soil is NOT on this link anymore (Pi reads it
directly over RS485-USB while the probe is plunged).

MockRailLink simulates the full two-axis machine: travel, plunge (state
'sampling'), the Pi's #RAISE, and re-dock — so the whole stack demos with
zero hardware.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import threading
import time

from .config import SerialCfg
from .models import parse_frame

log = logging.getLogger(__name__)


def _checksum_ok(line: str) -> tuple[bool, str]:
    if not line.startswith("$") or "*" not in line:
        return False, ""
    payload, _, hexsum = line[1:].rpartition("*")
    if len(hexsum) != 2:
        return False, ""
    try:
        expected = int(hexsum, 16)
    except ValueError:
        return False, ""
    actual = 0
    for ch in payload.encode("utf-8", errors="replace"):
        actual ^= ch
    return actual == expected, payload


class RailLink:
    """Real hardware link. Frames arrive on `self.queue`; commands go out via
    `send()`, callable from any thread."""

    def __init__(self, cfg: SerialCfg, loop: asyncio.AbstractEventLoop):
        self._cfg = cfg
        self._loop = loop
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=200)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._serial = None
        self._write_lock = threading.Lock()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="rail-serial")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def send(self, command: str) -> None:
        with self._write_lock:
            if self._serial is None:
                log.warning("rail command %s dropped: serial not connected", command)
                return
            try:
                self._serial.write((command + "\n").encode("utf-8"))
            except Exception:
                log.exception("failed to write rail command %s", command)

    def _run(self) -> None:
        import serial  # pyserial

        while not self._stop.is_set():
            try:
                with serial.Serial(self._cfg.port, self._cfg.baud, timeout=2) as port:
                    with self._write_lock:
                        self._serial = port
                    log.info("rail serial connected on %s", self._cfg.port)
                    port.reset_input_buffer()
                    while not self._stop.is_set():
                        raw = port.readline()
                        if not raw:
                            continue
                        self._handle_line(raw.decode("utf-8",
                                                     errors="replace").strip())
            except serial.SerialException as exc:
                log.warning("rail serial error (%s) — retrying in 5s", exc)
                time.sleep(5)
            finally:
                with self._write_lock:
                    self._serial = None

    def _handle_line(self, line: str) -> None:
        if not line:
            return
        ok, payload = _checksum_ok(line)
        if not ok:
            log.debug("bad checksum / partial line dropped: %.60s", line)
            return
        try:
            raw = json.loads(payload)
        except json.JSONDecodeError:
            log.debug("unparseable frame dropped")
            return

        frame, dropped = parse_frame(raw)
        if frame is None:
            log.warning("frame failed validation: %s", dropped)
            return
        if dropped:
            log.warning("dropped out-of-range sections: %s", dropped)

        def _put() -> None:
            if self.queue.full():
                try:
                    self.queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            self.queue.put_nowait(frame)

        self._loop.call_soon_threadsafe(_put)


class MockRailLink:
    """Simulates the two-axis machine's firmware state machine."""

    def __init__(self, cfg: SerialCfg, loop: asyncio.AbstractEventLoop,
                node_count: int):
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=200)
        self._node_count = node_count
        self._cmd_queue: asyncio.Queue[str] = asyncio.Queue()
        self._task: asyncio.Task | None = None
        self._seq = 0
        self._at_node: int | None = None

    def start(self) -> None:
        self._task = asyncio.get_event_loop().create_task(self._run())

    def stop(self) -> None:
        if self._task:
            self._task.cancel()

    def send(self, command: str) -> None:
        self._cmd_queue.put_nowait(command)

    def _air_frame(self, idx: int) -> dict:
        self._seq += 1
        return {"type": "sensor", "node_idx": idx, "seq": self._seq,
                "air": {"temp": round(29 + random.uniform(-1, 1), 1),
                        "rh": round(70 + random.uniform(-3, 3), 1)},
                "lux": round(40000 + random.uniform(-2000, 2000)),
                "err": []}

    async def _emit(self, raw: dict) -> None:
        frame, _ = parse_frame(raw)
        if frame:
            if self.queue.full():
                self.queue.get_nowait()
            self.queue.put_nowait(frame)

    async def _run(self) -> None:
        await self._emit({"type": "rail", "state": "idle", "node_idx": None,
                          "detail": "boot complete, send #HOME"})
        while True:
            cmd = await self._cmd_queue.get()

            if cmd == "#HOME":
                await self._emit({"type": "rail", "state": "homing",
                                  "node_idx": None})
                await asyncio.sleep(1.5)   # raise Z, then travel X home
                self._at_node = None
                await self._emit({"type": "rail", "state": "idle",
                                  "node_idx": None, "detail": "homed"})

            elif cmd.startswith("#GOTO:"):
                try:
                    idx = int(cmd.split(":", 1)[1])
                except ValueError:
                    idx = -1
                if not (0 <= idx < self._node_count):
                    await self._emit({"type": "rail", "state": "idle",
                                      "node_idx": None,
                                      "detail": "unknown node index"})
                    continue
                await self._emit({"type": "rail", "state": "moving",
                                  "node_idx": idx})
                await asyncio.sleep(1.5)   # belt travel
                self._at_node = idx
                await asyncio.sleep(0.8)   # lead screw plunge
                await self._emit({"type": "rail", "state": "sampling",
                                  "node_idx": idx})
                await self._emit(self._air_frame(idx))   # air/lux while sampling

            elif cmd.startswith("#SENSE:"):
                try:
                    idx = int(cmd.split(":", 1)[1])
                except ValueError:
                    continue
                if 0 <= idx < self._node_count:
                    await self._emit(self._air_frame(idx))

            elif cmd == "#RAISE":
                await asyncio.sleep(0.8)   # lead screw retract
                await self._emit({"type": "rail", "state": "docked",
                                  "node_idx": self._at_node})

            elif cmd == "#STOP":
                await self._emit({"type": "rail", "state": "idle",
                                  "node_idx": None,
                                  "detail": "stopped by command"})
