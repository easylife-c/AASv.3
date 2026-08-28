"""Read-only air/lux link to the carriage Arduino.

The rail's MOTION system is retired (advisor call: photos come from a phone
now, so nothing has to travel to a node). What is still physically bolted to
the carriage is an SHT31 (air temp/RH) and a BH1750 (light), and irrigation's
VPD modulation wants both — so this module is the whole of what survives.

It opens the same serial port and sends exactly ONE firmware command,
`#SENSE:<idx>`, which is documented read-only: the Arduino answers with a
sensor frame and moves nothing. It never sends `#HOME`, `#GOTO`, `#RAISE`, or
`#STOP`, and it drops rail status frames unread — with the motion stack out of
startup there is nobody left to act on them.

`rail.py` and `rail_link.py` still exist and still work; nothing imports them
any more. That is why the framing and checksum below are duplicated here
rather than imported from `rail_link` — starting the agent must not pull the
motion stack (and `MockRailLink`'s simulated carriage) back into the process.

Degrades to nothing: no Arduino, an unflashed board, or a yanked USB cable
leaves air/lux blank, which irrigation already treats as "VPD off, run the
plain schedule". Soil is unaffected either way — the Pi owns that RS485 line
directly (soil_probe.py).
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import threading
import time

from .config import SerialCfg
from .models import SensorFrame, parse_frame
from .state import SharedState

log = logging.getLogger(__name__)


def _checksum_ok(line: str) -> tuple[bool, str]:
    """`$<json>*HH` with an XOR checksum over the payload. Duplicated from
    rail_link.py on purpose — see the module docstring."""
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


class SenseLink:
    """Real hardware. A reader thread owns the port; `request_air()` is
    callable from the event loop and returns immediately (fire-and-forget —
    the reply lands whenever it lands)."""

    def __init__(self, cfg: SerialCfg, loop: asyncio.AbstractEventLoop,
                 state: SharedState, idx_to_node: dict[int, str]):
        self._cfg = cfg
        self._loop = loop
        self._state = state
        self._idx_to_node = idx_to_node
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._serial = None
        self._write_lock = threading.Lock()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="sense-serial")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def request_air(self, rail_idx: int) -> None:
        """Ask the carriage for one air/lux frame. Read-only; moves nothing."""
        with self._write_lock:
            if self._serial is None:
                log.debug("#SENSE:%d dropped: serial not connected", rail_idx)
                return
            try:
                self._serial.write(f"#SENSE:{rail_idx}\n".encode("utf-8"))
            except Exception:
                log.exception("failed to write #SENSE:%d", rail_idx)

    def _run(self) -> None:
        import serial  # pyserial

        while not self._stop.is_set():
            try:
                with serial.Serial(self._cfg.port, self._cfg.baud,
                                   timeout=2) as port:
                    with self._write_lock:
                        self._serial = port
                    log.info("air/lux serial connected on %s (read-only)",
                             self._cfg.port)
                    port.reset_input_buffer()
                    while not self._stop.is_set():
                        raw = port.readline()
                        if not raw:
                            continue
                        self._handle_line(
                            raw.decode("utf-8", errors="replace").strip())
            except serial.SerialException as exc:
                log.warning("air/lux serial error (%s) — retrying in 5s", exc)
                time.sleep(5)
            finally:
                with self._write_lock:
                    self._serial = None

    def _handle_line(self, line: str) -> None:
        if not line:
            return
        ok, payload = _checksum_ok(line)
        if not ok:
            return
        try:
            raw = json.loads(payload)
        except json.JSONDecodeError:
            return
        # Rail status frames still arrive if the board is running the motion
        # firmware. Nothing here acts on them: parse_frame is only asked for
        # sensor frames, and anything else is dropped without a word.
        if raw.get("type") != "sensor":
            return
        frame, dropped = parse_frame(raw)
        if frame is None:
            log.debug("sensor frame failed validation")
            return
        if dropped:
            log.warning("dropped out-of-range sections: %s", dropped)
        self._loop.call_soon_threadsafe(file_air_frame, self._state,
                                        self._idx_to_node, frame)


class MockSenseLink:
    """Synthetic air/lux for `mock_hardware: true` — answers every request
    immediately, so the VPD path exercises on a laptop with no Arduino."""

    def __init__(self, cfg: SerialCfg, loop: asyncio.AbstractEventLoop,
                 state: SharedState, idx_to_node: dict[int, str]):
        self._state = state
        self._idx_to_node = idx_to_node
        self._seq = 0

    def start(self) -> None:
        log.info("mock air/lux link — synthetic SHT31/BH1750")

    def stop(self) -> None:
        pass

    def request_air(self, rail_idx: int) -> None:
        self._seq += 1
        raw = {"type": "sensor", "node_idx": rail_idx, "seq": self._seq,
               "air": {"temp": round(29 + random.uniform(-1, 1), 1),
                       "rh": round(70 + random.uniform(-3, 3), 1)},
               "lux": round(40000 + random.uniform(-2000, 2000)),
               "err": []}
        frame, _ = parse_frame(raw)
        if frame is not None:
            file_air_frame(self._state, self._idx_to_node, frame)


def file_air_frame(state: SharedState, idx_to_node: dict[int, str],
                   frame: SensorFrame) -> None:
    """Park air + lux in the node's reading slot.

    Deliberately does NOT touch `captured_at` or `source`: those describe the
    SOIL reading's freshness and provenance, which probe_poll owns. Air riding
    in on its own must not make a stale soil number look fresh to irrigation's
    skip check.
    """
    node_id = idx_to_node.get(frame.node_idx)
    if node_id is None or node_id not in state.readings:
        return
    reading = state.readings[node_id]
    reading.air = frame.air
    reading.lux = frame.lux
