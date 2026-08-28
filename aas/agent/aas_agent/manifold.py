"""Manifold controller — the safety kernel, rewritten for the real plumbing.

Physical model (final, decided by the team): one dedicated peristaltic
pump per fluid tank (7 pumps — the pump picks the FLUID), and one routing
solenoid valve per node (2 valves — the valve picks the DESTINATION), on
the pressure side of the pumps where cheap solenoids open reliably. Tanks
are always isolated because a stopped peristaltic pump occludes its own
tube.

A dose is: open node valve -> settle -> run fluid pump -> stop pump ->
close valve. All 7 pump outputs merge into one line before the node valves,
so different fluids MEET in that shared segment: all dosing farm-wide is
SERIALIZED by a global line lock while plumbing.shared_line is true —
running two different fluids concurrently would physically mix them. (Set
shared_line false only with fully separate per-node paths.)

Two hard rules encoded here:

1. VALVE-BEFORE-PUMP. No pump runs unless a node valve is open, and the
   valve closes only after the pump stops. Running a peristaltic pump
   against a closed valve deadheads it (pressure spikes, tubing pops off
   barbs); a stale open valve routes fertilizer to the wrong node. The
   `finally` blocks guarantee teardown even if the dose raises.

2. FIXED LOCK ORDER: fluid lock, then node lock, then the global line
   lock — always in that order, which makes deadlock impossible (classic
   lock-ordering discipline). With shared_line true the line lock serializes
   every dose farm-wide; the fluid/node locks remain so the ordering stays
   correct if you ever plumb parallel paths and relax shared_line.

Interlocks per dose (gates 1-6 checked before any hardware moves):
   volume clamp | runtime clamp | cooldown (node+fluid) | daily cap
   (node+fluid) | tank-empty FLOAT (hardware ground truth) | software tank
   level (atomic draw) — then the locked sequence, idempotency, audit log.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Awaitable, Callable

from .config import AgentConfig
from .hal import FloatSwitch, Switchable
from .store import Store

log = logging.getLogger(__name__)

TANKED_FLUIDS = {"water", "N", "P", "K", "Ca", "Mg", "Fe"}  # all draw from tanks


class _NullContext:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class DoseResult(dict):
    """JSON-ready: {'ok','node_id','fluid','requested_ml','delivered_ml',
    'reason','refused_by'|None,'detail'}."""


class Manifold:
    def __init__(self, cfg: AgentConfig, fluid_pumps: dict[str, Switchable],
                node_valves: dict[str, Switchable],
                floats: dict[str, FloatSwitch], store: Store,
                on_event: Callable[[dict], Awaitable[None]] | None = None):
        self._cfg = cfg
        self._fluid_pumps = fluid_pumps
        self._node_valves = node_valves
        self._floats = floats
        self._store = store
        self._on_event = on_event
        self._fluid_locks = {f: asyncio.Lock() for f in fluid_pumps}
        self._node_locks = {n: asyncio.Lock() for n in node_valves}
        self._line_lock = asyncio.Lock()   # serializes the shared segment
        self._node_stopped = {n: False for n in node_valves}

    def set_event_sink(self, sink: Callable[[dict], Awaitable[None]]) -> None:
        self._on_event = sink

    async def _emit(self, event: dict) -> None:
        if self._on_event:
            try:
                await self._on_event(event)
            except Exception:
                log.exception("event sink failed")

    def _refuse(self, node_id: str, fluid: str, ml: float, reason: str,
               why: str) -> DoseResult:
        self._store.log_dose(node_id, fluid, ml, reason, ok=False, detail=why)
        log.warning("dose REFUSED node=%s fluid=%s ml=%.1f why=%s",
                   node_id, fluid, ml, why)
        return DoseResult(ok=False, node_id=node_id, fluid=fluid,
                          requested_ml=ml, delivered_ml=0.0, reason=reason,
                          refused_by=why, detail=why)

    # ---- single dose ----------------------------------------------------------
    async def dose(self, node_id: str, fluid: str, ml: float, reason: str,
                   idempotency_key: str | None = None) -> DoseResult:
        if idempotency_key:
            prev = self._store.idem_get(idempotency_key)
            if prev is not None:
                log.info("idempotent replay key=%s", idempotency_key)
                return DoseResult(**prev)

        result = await self._dose_inner(node_id, fluid, ml, reason)

        if idempotency_key:
            self._store.idem_put(idempotency_key, dict(result))
        await self._emit({"type": "dose_result", **result})
        return result

    async def _dose_inner(self, node_id: str, fluid: str, ml: float,
                          reason: str) -> DoseResult:
        cfg, safety, man = self._cfg, self._cfg.safety, self._cfg.manifold

        node = cfg.node(node_id)
        if node is None or node_id not in self._node_valves:
            return self._refuse(node_id, fluid, ml, reason, "unknown_node")
        if fluid not in self._fluid_pumps:
            return self._refuse(node_id, fluid, ml, reason, "unknown_fluid")
        if self._node_stopped[node_id]:
            return self._refuse(node_id, fluid, ml, reason, "node_emergency_stopped")
        if not (0 < ml <= 100000):
            return self._refuse(node_id, fluid, ml, reason, "invalid_volume")

        # gate 1: single-dose volume clamp
        requested = ml
        ml = min(ml, safety.max_dose_ml)

        # gate 2: runtime clamp — recompute deliverable volume from time ceiling
        flow = cfg.fluids[fluid].pump_flow_ml_per_sec   # each pump calibrated
        duration = ml / flow
        if duration > safety.max_pump_seconds:
            duration = safety.max_pump_seconds
            ml = duration * flow

        # gate 3: cooldown (per node+fluid)
        last = self._store.last_dose_ts(node_id, fluid)
        if last is not None and reason != "line_flush":
            elapsed = time.time() - last.timestamp()
            if elapsed < safety.min_seconds_between_doses:
                wait = int(safety.min_seconds_between_doses - elapsed)
                return self._refuse(node_id, fluid, requested, reason,
                                    f"cooldown_{wait}s_left")

        # gate 4: daily cap (per node+fluid)
        used = self._store.daily_usage(node_id, fluid)
        cap = safety.daily_cap_ml.get(fluid, 0.0)
        if used + ml > cap:
            return self._refuse(node_id, fluid, requested, reason,
                                f"daily_cap {used:.0f}+{ml:.0f}>{cap:.0f}ml")

        # gate 5: tank-empty float — hardware ground truth beats software math
        if self._floats[fluid].is_empty():
            await self._emit({"type": "alarm", "code": "tank_empty",
                              "node_id": node_id,
                              "detail": f"{fluid} tank float reads EMPTY — refill "
                                        "and tank_set the new level."})
            return self._refuse(node_id, fluid, requested, reason,
                                "tank_empty_float")

        # LOCK ORDER: fluid -> node -> line. See module docstring.
        gate = self._node_valves[node_id]    # node valve gates the destination
        mover = self._fluid_pumps[fluid]     # fluid pump moves the liquid

        async with self._fluid_locks[fluid]:
            async with self._node_locks[node_id]:
                async with (self._line_lock if cfg.plumbing.shared_line
                            else _NullContext()):
                    if self._node_stopped[node_id]:   # re-check inside locks
                        return self._refuse(node_id, fluid, requested, reason,
                                            "node_emergency_stopped")

                    # gate 6: atomic software tank draw
                    if not self._store.draw_from_tank(fluid, ml):
                        return self._refuse(node_id, fluid, requested, reason,
                                            "tank_insufficient_software")

                    started = time.monotonic()
                    try:
                        log.info("dose START node=%s fluid=%s ml=%.1f dur=%.1fs "
                                "reason=%s", node_id, fluid, ml, duration, reason)
                        gate.on()
                        await asyncio.sleep(man.valve_settle_sec)
                        try:
                            mover.on()
                            await asyncio.sleep(duration)
                        finally:
                            mover.off()          # the mover ALWAYS stops first...
                    finally:
                        gate.off()               # ...then the path closes

                    actual = time.monotonic() - started
                    self._store.add_daily_usage(node_id, fluid, ml)
                    self._store.log_dose(node_id, fluid, ml, reason, ok=True,
                                         detail=f"run={actual:.1f}s")

        return DoseResult(ok=True, node_id=node_id, fluid=fluid,
                          requested_ml=requested, delivered_ml=round(ml, 1),
                          reason=reason, refused_by=None,
                          detail=f"run={actual:.1f}s")

    # ---- fertigation plan with automatic flush ---------------------------------
    async def run_plan(self, node_id: str, doses: list[tuple[str, float]],
                       key_prefix: str | None = None) -> list[DoseResult]:
        """Run [(fluid, ml), ...] sequentially on one node, pushing a small
        water flush through the node's shared line between DIFFERENT
        nutrients so residue of one never contaminates the next."""
        results: list[DoseResult] = []
        prev_fluid: str | None = None
        for i, (fluid, ml) in enumerate(doses):
            if (prev_fluid is not None and prev_fluid != fluid
                    and prev_fluid != "water" and fluid != "water"):
                flush = await self.dose(node_id, "water",
                                        self._cfg.manifold.flush_ml,
                                        reason="line_flush")
                results.append(flush)
            key = f"{key_prefix}:{i}:{fluid}" if key_prefix else None
            results.append(await self.dose(node_id, fluid, ml,
                                           reason="fertigation_plan",
                                           idempotency_key=key))
            prev_fluid = fluid
        return results

    # ---- emergency handling -------------------------------------------------------
    async def emergency_stop(self, node_id: str) -> None:
        """Refuse this node's future doses and force ALL fluid pumps off and
        ALL node valves closed — safe because dosing is serialized on the
        shared line, so nothing else is legitimately mid-dose."""
        self._node_stopped[node_id] = True
        for pump in self._fluid_pumps.values():
            try:
                pump.off()
            except Exception:
                log.exception("failed to stop a fluid pump")
        for valve in self._node_valves.values():
            try:
                valve.off()
            except Exception:
                pass
        await self._emit({"type": "emergency_stop", "node_id": node_id})
        log.warning("EMERGENCY STOP node=%s", node_id)

    def resume(self, node_id: str) -> None:
        self._node_stopped[node_id] = False

    def float_states(self) -> dict[str, bool]:
        return {f: fl.is_empty() for f, fl in self._floats.items()}

    def close(self) -> None:
        for dev in (list(self._fluid_pumps.values())
                    + list(self._node_valves.values())):
            try:
                dev.off()
                dev.close()
            except Exception:
                pass
