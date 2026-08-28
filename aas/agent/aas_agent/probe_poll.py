"""Standalone probe sampling — read the 7-in-1 probe on a timer and attribute
every reading to one configured node.

This is now THE way soil is read. The rail's motion system is retired, so
there is no dock cycle and no second soil path: the Pi owns the RS485 line
directly (soil_probe.py), and soil chemistry never actually depended on the
carriage — only the *choice of pot* did. That choice is `probe_poll.node_id`,
and moving the probe without changing it is the one way to get this wrong.

What it deliberately does NOT do is record a rail visit. The rail strip keeps
saying "not yet visited", which stays true, and `last_visit` stays honest as a
record of what the carriage did back when it ran.

Readings are tagged `source="probe_poll"` so the node page can say where the
number came from. `air` extends the same idea to the carriage's SHT31/BH1750:
each tick also asks for one read-only air/lux frame (`#SENSE`, no motion) via
sense_link.py, which feeds irrigation's VPD modulation. Harmless when there is
no Arduino — air stays blank and irrigation falls back to the plain schedule.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Awaitable, Callable

from .config import AgentConfig
from .soil_probe import SharedProbe
from .state import SharedState

log = logging.getLogger(__name__)

EmitFn = Callable[[dict], Awaitable[None]]

# Consecutive failed polls before an alarm. At the default 15 s interval that
# is ~45 s of silence — long enough to ride out one flaky read (the probe
# already retries internally), short enough to notice a pulled USB adapter.
# The alarm fires once per outage, not once per tick.
FAIL_ALARM_AFTER = 3


class ProbePollLoop:
    def __init__(self, cfg: AgentConfig, probe: SharedProbe, state: SharedState,
                 emit_event: EmitFn, sense=None):
        self._cfg = cfg
        self._probe = probe
        self._state = state
        self._emit = emit_event
        self._sense = sense              # SenseLink | MockSenseLink | None
        self._node_id = str(cfg.probe_poll.node_id)
        node = cfg.node(self._node_id)
        self._rail_idx = node.rail_idx if node else 0
        self._fails = 0
        self._alarmed = False
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self._task = asyncio.get_event_loop().create_task(self._run())
        log.info("probe polling every %.0fs -> %s (standalone probe, air=%s)",
                 self._cfg.probe_poll.interval_sec, self._node_id,
                 "on" if self._polls_air else "off")

    @property
    def _polls_air(self) -> bool:
        return self._cfg.probe_poll.air and self._sense is not None

    def stop(self) -> None:
        if self._task:
            self._task.cancel()

    async def _run(self) -> None:
        interval = self._cfg.probe_poll.interval_sec
        while True:
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("probe poll tick failed")
            await asyncio.sleep(interval)

    async def _tick(self) -> None:
        # Ask the carriage for air/lux first — it is fire-and-forget, and the
        # reply comes back through sense_link's reader, which files air and lux
        # under this node on its own. No answer (no Arduino, old firmware)
        # simply leaves those tiles blank; nothing here waits on it.
        if self._polls_air:
            self._sense.request_air(self._rail_idx)

        took, soil = await self._probe.try_read()
        if not took:
            log.debug("probe busy — skipping this poll")
            return

        if soil is None:
            self._fails += 1
            if self._fails >= FAIL_ALARM_AFTER and not self._alarmed:
                self._alarmed = True
                await self._emit({
                    "type": "alarm", "code": "soil_poll_failed",
                    "node_id": self._node_id,
                    "detail": f"{self._fails} consecutive probe polls returned "
                              "no valid Modbus reading — check the RS485-USB "
                              "adapter, baud, and slave address.",
                })
            return

        if self._alarmed:
            log.info("probe polling recovered after %d failures", self._fails)
        self._fails = 0
        self._alarmed = False

        reading = self._state.readings[self._node_id]
        reading.soil = soil
        reading.captured_at = time.monotonic()
        reading.source = "probe_poll"
        log.debug("[%s] polled soil: %.1f%% pH %.1f EC %.0f",
                  self._node_id, soil.moist, soil.ph, soil.ec)
