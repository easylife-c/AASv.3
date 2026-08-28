"""Auto-irrigation — schedule-with-skip, one loop per node.

There is no fixed per-node moisture sensor in the final hardware; the only
soil data is the rail probe's periodic visit. So irrigation runs on a
baseline schedule (every interval_hours) and SKIPS a round when the last
probe reading for that node is both fresh enough and already wet. Missing or
stale probe data degrades to pure schedule — watering on time is safer for
durian than not watering because a sensor went quiet. The manifold's daily
cap remains the flood backstop.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone

from .config import AgentConfig, NodeConfig
from .manifold import Manifold
from .state import SharedState
from .vpd import compute_vpd, interval_multiplier

log = logging.getLogger(__name__)


class IrrigationLoop:
    def __init__(self, cfg: AgentConfig, node: NodeConfig, state: SharedState,
                manifold: Manifold, store, emit_event):
        self._cfg = cfg
        self._node = node
        self._state = state
        self._manifold = manifold
        self._store = store
        self._emit = emit_event
        self._paused = False
        self._last_vpd = None
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self._task = asyncio.get_event_loop().create_task(self._run())

    def stop(self) -> None:
        if self._task:
            self._task.cancel()

    def pause(self) -> None:
        """Hook for the backend: e.g. rain expected -> pause the schedule."""
        self._paused = True

    def resume(self) -> None:
        self._paused = False

    @property
    def last_vpd(self):
        return self._last_vpd

    async def _run(self) -> None:
        irr = self._cfg.irrigation
        while True:
            await asyncio.sleep(irr.check_interval_sec)
            try:
                await self._tick()
            except Exception:
                log.exception("[%s] irrigation tick failed", self._node.node_id)

    async def _tick(self) -> None:
        irr = self._cfg.irrigation
        nid = self._node.node_id

        if self._paused:
            return

        reading = self._state.readings.get(nid)

        # VPD modulation: adjust the effective interval by transpiration demand.
        # Falls back to the plain baseline whenever air data is missing/stale,
        # so a dead SHT31 can never stop irrigation — only un-optimize it.
        effective_interval = irr.interval_hours
        vpd_reason = "vpd off"
        if self._cfg.vpd.enabled and reading is not None and reading.air is not None \
                and reading.age_sec < irr.reading_max_age_hours * 3600:
            vpd_kpa = compute_vpd(reading.air.temp, reading.air.rh)
            mult, vpd_reason = interval_multiplier(vpd_kpa, reading.lux, self._cfg.vpd)
            effective_interval = max(self._cfg.vpd.min_interval_hours,
                                     irr.interval_hours * mult)
            self._last_vpd = vpd_kpa

        # Baseline schedule: has the (VPD-adjusted) interval elapsed since the
        # last successful water dose? Flush/manual/schedule all count as wetting.
        last = self._store.last_dose_ts(nid, "water")
        if last is not None:
            elapsed_h = (datetime.now(timezone.utc) - last).total_seconds() / 3600
            if elapsed_h < effective_interval:
                return

        # Skip check: fresh-and-wet probe reading?
        if (reading and reading.soil is not None
                and reading.age_sec < irr.reading_max_age_hours * 3600
                and reading.soil.moist > irr.skip_if_moist_above_pct):
            log.info("[%s] schedule due but soil %.1f%% > %.0f%% "
                    "(reading %.0f min old) — skipping this round",
                    nid, reading.soil.moist, irr.skip_if_moist_above_pct,
                    reading.age_sec / 60)
            await self._emit({"type": "irrigation_skipped", "node_id": nid,
                              "moist": reading.soil.moist,
                              "reading_age_sec": round(reading.age_sec)})
            return

        log.info("[%s] scheduled irrigation — %.0f mL (interval %.1fh, %s)",
                nid, irr.dose_ml, effective_interval, vpd_reason)
        await self._manifold.dose(nid, "water", irr.dose_ml,
                                  reason="scheduled_irrigation")
