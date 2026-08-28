"""Rail controller — orchestrates the full visit cycle at each node:

  goto -> (firmware: travel, plunge probe, report 'sampling')
       -> Pi reads soil over RS485-USB  +  captures air/lux from the frame
       -> Pi sends #RAISE -> (firmware retracts, reports 'docked') -> next.

The firmware owns HOW to move; this module owns WHEN, plus two watchdogs:
a dock timeout (goto never reached sampling/fault -> carriage stuck) and a
sample timeout (probe plunged but soil read failing -> raise anyway and alarm,
so one bad probe contact can't park the carriage forever).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable

from .config import AgentConfig
from .models import RailStatusFrame, SensorFrame
from .state import SharedState
from .store import Store

log = logging.getLogger(__name__)

EmitFn = Callable[[dict], Awaitable[None]]


class RailController:
    def __init__(self, cfg: AgentConfig, link, probe, state: SharedState,
                store: Store, emit_status: EmitFn, emit_event: EmitFn,
                photos=None):
        self._cfg = cfg
        self._link = link
        self._probe = probe
        self._state = state
        self._store = store
        self._emit_status = emit_status
        self._emit_event = emit_event
        self._photos = photos            # PhotoPipeline | None (camera disabled)
        self._idx_to_node = {n.rail_idx: n.node_id for n in cfg.nodes}
        self._pending_goto: str | None = None
        self._pending_since: float = 0.0
        self._patrol_task: asyncio.Task | None = None
        self._reader_task: asyncio.Task | None = None
        self._watchdog_task: asyncio.Task | None = None
        self._sampling_task: asyncio.Task | None = None

    def start(self) -> None:
        self._link.start()
        loop = asyncio.get_event_loop()
        self._reader_task = loop.create_task(self._read_loop())
        self._watchdog_task = loop.create_task(self._watchdog())

    async def stop(self) -> None:
        self.patrol_stop()
        for t in (self._reader_task, self._watchdog_task, self._sampling_task):
            if t:
                t.cancel()
        self._link.stop()

    # ---- commands ------------------------------------------------------------
    async def home(self) -> dict:
        self.patrol_stop()
        self._pending_goto = None
        self._link.send("#HOME")
        return {"ok": True}

    async def goto(self, node_id: str) -> dict:
        idx = next((n.rail_idx for n in self._cfg.nodes
                    if n.node_id == node_id), None)
        if idx is None:
            return {"ok": False, "error": f"unknown node_id {node_id}"}
        self._pending_goto = node_id
        self._pending_since = asyncio.get_event_loop().time()
        self._link.send(f"#GOTO:{idx}")
        return {"ok": True, "node_id": node_id}

    async def raise_probe(self) -> dict:
        """Manual recovery: retract the lead screw regardless of state."""
        self._link.send("#RAISE")
        return {"ok": True}

    async def emergency_stop(self) -> dict:
        self.patrol_stop()
        self._pending_goto = None
        self._link.send("#STOP")
        return {"ok": True}

    def patrol_start(self, dwell_sec: float | None = None,
                     interval_sec: float | None = None) -> None:
        if self._patrol_task and not self._patrol_task.done():
            return
        dwell = dwell_sec or self._cfg.rail.patrol_dwell_sec
        interval = interval_sec or self._cfg.rail.patrol_interval_sec
        self._patrol_task = asyncio.get_event_loop().create_task(
            self._patrol_loop(dwell, interval))

    def patrol_stop(self) -> None:
        if self._patrol_task:
            self._patrol_task.cancel()
            self._patrol_task = None

    # ---- background loops ------------------------------------------------------
    async def _patrol_loop(self, dwell_sec: float, interval_sec: float) -> None:
        while True:
            for node in self._cfg.nodes:
                await self.goto(node.node_id)
                await asyncio.sleep(dwell_sec)
            await asyncio.sleep(interval_sec)

    async def _watchdog(self) -> None:
        while True:
            await asyncio.sleep(5)
            if self._pending_goto is None:
                continue
            elapsed = asyncio.get_event_loop().time() - self._pending_since
            if elapsed > self._cfg.rail.dock_timeout_sec:
                stuck = self._pending_goto
                self._pending_goto = None
                await self._emit_event({
                    "type": "alarm", "code": "rail_dock_timeout",
                    "detail": f"no sampling/fault status for {stuck} after "
                             f"{elapsed:.0f}s — check belt, driver, and firmware.",
                })

    async def _read_loop(self) -> None:
        while True:
            frame = await self._link.queue.get()
            if isinstance(frame, RailStatusFrame):
                await self._handle_status(frame)
            elif isinstance(frame, SensorFrame):
                self._handle_air_frame(frame)

    # ---- frame handling -----------------------------------------------------------
    async def _handle_status(self, frame: RailStatusFrame) -> None:
        self._state.update_rail_status(frame)
        node_id = (self._idx_to_node.get(frame.node_idx)
                  if frame.node_idx is not None else None)

        if frame.state in ("sampling", "fault", "docked"):
            self._pending_goto = None   # arrival (or definitive failure)

        if frame.state == "fault":
            await self._emit_event({"type": "alarm", "code": "rail_fault",
                                    "detail": frame.detail or "unspecified"})

        if frame.state == "sampling" and node_id is not None:
            # probe is in the soil — run the read cycle without blocking
            # the frame reader
            if self._sampling_task is None or self._sampling_task.done():
                self._sampling_task = asyncio.get_event_loop().create_task(
                    self._sample_node(node_id))

        await self._emit_status({"state": frame.state, "node_id": node_id,
                                 "detail": frame.detail})

    def _handle_air_frame(self, frame: SensorFrame) -> None:
        node_id = self._idx_to_node.get(frame.node_idx)
        if node_id is None:
            return
        reading = self._state.readings[node_id]
        reading.air = frame.air
        reading.lux = frame.lux

    async def _sample_node(self, node_id: str) -> None:
        """Soil read with a hard timeout, then ALWAYS raise the probe —
        a failed read must not leave the probe parked in the soil."""
        import time as _time
        try:
            soil = await asyncio.wait_for(
                self._probe.read(),
                timeout=self._cfg.rail.sample_timeout_sec)
        except asyncio.TimeoutError:
            soil = None
        finally:
            self._link.send("#RAISE")

        reading = self._state.readings[node_id]
        if soil is not None:
            reading.soil = soil
            reading.captured_at = _time.monotonic()
            reading.source = "rail"
            self._store.record_rail_visit(node_id)
            # Photo is taken here, after #RAISE but before the patrol moves on,
            # so the carriage is still parked at this node. The pipeline owns
            # its own timeout and turns every failure into an alarm event —
            # a dead camera must not stall the visit cycle.
            if self._photos is not None:
                await self._photos.on_visit(node_id, reading.lux)
        else:
            await self._emit_event({
                "type": "alarm", "code": "soil_read_failed",
                "detail": f"probe plunged at {node_id} but no valid Modbus "
                         "reading — check RS485 wiring, baud, slave address.",
            })
