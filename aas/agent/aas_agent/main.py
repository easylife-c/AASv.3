"""AAS v2 agent entrypoint — final hardware: 10 fluid pumps, 2 node valves,
and a soil probe the Pi reads directly over RS485-USB.

The two-axis rail is RETIRED (advisor call): photos now come from a phone,
so nothing needs a moving camera, and soil is read by `standalone probe`
sampling — `probe_poll`, on a timer, wherever the probe is physically seated.
`rail.py`, `rail_link.py`, and the Arduino motion firmware are all still in
the tree and still work, but nothing here imports them; see PROTOCOL.md §7.
The one piece of the carriage still in use is its SHT31/BH1750, read through
`sense_link.py` with the read-only `#SENSE` command — no motion.

Run:   cd agent && python -m aas_agent.main            (uses ./config.yaml)
With mock_hardware: true this runs anywhere: synthetic probe and air/lux,
printed valves/pumps.
"""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
import time

from .config import AgentConfig, load_config
from .dosing import PlantMeasure, compute_doses
from .hal import build_floats, build_fluid_pumps, build_node_valves, hal_cleanup
from .irrigation import IrrigationLoop
from .manifold import Manifold
from .mqtt_bus import MqttBus
from .probe_poll import ProbePollLoop
from .sense_link import MockSenseLink, SenseLink
from .soil_probe import MockSoilProbe, SharedProbe, SoilProbe
from .state import SharedState
from .store import Store

log = logging.getLogger("aas")


def register_node_commands(bus: MqttBus, manifold: Manifold, store: Store,
                           irrigation_map: dict[str, IrrigationLoop],
                           cfg: AgentConfig) -> None:
    async def cmd_dose(node_id: str, p: dict) -> dict:
        # "fluid" is the real field; "pump" accepted as a backward-compatible
        # alias so the existing backend/dashboard payloads keep working.
        fluid = str(p.get("fluid") or p.get("pump"))
        return dict(await manifold.dose(
            node_id, fluid, float(p["ml"]),
            reason=str(p.get("reason", "remote_command")),
            idempotency_key=p.get("key"),
        ))

    async def cmd_fertilize(node_id: str, p: dict) -> dict:
        plant = PlantMeasure.model_validate(p)          # bounds-checked
        doses = compute_doses(plant, list(p.get("deficiencies", [])),
                              max_dose_ml=cfg.safety.max_dose_ml)
        results = await manifold.run_plan(
            node_id, [(d.nutrient, d.amount_ml) for d in doses],
            key_prefix=p.get("key"))
        return {"planned": [d.model_dump() for d in doses],
                "results": [dict(r) for r in results]}

    async def cmd_stop(node_id: str, p: dict) -> dict:
        await manifold.emergency_stop(node_id)
        return {"stopped": True}

    async def cmd_resume(node_id: str, p: dict) -> dict:
        manifold.resume(node_id)
        loop = irrigation_map.get(node_id)
        if loop:
            loop.resume()
        return {"resumed": True}

    async def cmd_tank_set(node_id: str, p: dict) -> dict:
        # Tanks are shared across nodes; "nutrient" alias kept for the backend.
        fluid = str(p.get("fluid") or p.get("nutrient"))
        store.set_tank(fluid, float(p["level_ml"]))
        levels = store.tank_levels()
        await publish_tanks(bus, cfg, levels)
        return levels

    async def cmd_tank_get(node_id: str, p: dict) -> dict:
        return store.tank_levels()

    async def cmd_irrigation_pause(node_id: str, p: dict) -> dict:
        loop = irrigation_map.get(node_id)
        if loop:
            loop.pause()
        return {"paused": True}

    bus.register_node("dose", cmd_dose)
    bus.register_node("fertilize", cmd_fertilize)
    bus.register_node("stop", cmd_stop)
    bus.register_node("resume", cmd_resume)
    bus.register_node("tank_set", cmd_tank_set)
    bus.register_node("tank_get", cmd_tank_get)
    bus.register_node("irrigation_pause", cmd_irrigation_pause)


def register_camera_commands(bus: MqttBus, photos, cfg: AgentConfig) -> None:
    """`nodes/<id>/cmd/capture` — shoot this node now, on a human's say-so.

    With the rail retired this is the ONLY capture path left: there is no
    visit cycle to hang an automatic photo off any more. It names a node and
    returns a one-shot result the caller can wait on, and the ack carries the
    analysis id so the dashboard can jump to the new pending card.

    Note this is a fallback for a camera wired to the Pi. The primary route
    the advisor asked for is a phone: a person photographs the tree and posts
    it to `POST /api/nodes/<id>/analyze` from the dashboard, which reaches the
    same Gemini pipeline and the same pending card without the agent at all.

    Registered even when the camera is off so an operator gets a straight
    answer instead of `unknown_action`.
    """
    async def cmd_capture(node_id: str, p: dict) -> dict:
        if photos is None:
            raise RuntimeError(
                "camera.enabled is false in agent/config.yaml — nothing to "
                "capture with. Set it true (and pick a backend) to use this, "
                "or upload a phone photo from the dashboard instead.")
        if not any(n.node_id == node_id for n in cfg.nodes):
            raise RuntimeError(f"unknown node {node_id!r}")
        return await photos.capture_now(node_id)

    bus.register_node("capture", cmd_capture)


async def publish_tanks(bus: MqttBus, cfg: AgentConfig,
                        levels: dict[str, float]) -> None:
    """Tanks are physically shared, but the backend/dashboard contract is a
    per-node tanks topic — publish identical levels to each node topic.
    (Documented compatibility shim; see PROTOCOL.md.)"""
    for node in cfg.nodes:
        await bus.publish_node(node.node_id, "tanks", levels, retain=True)


async def telemetry_publisher(cfg: AgentConfig, state: SharedState,
                              manifold: Manifold, bus: MqttBus) -> None:
    """Every 15s per node: last soil/air/lux (with age) in the payload shape
    the Week-2 backend already parses. The `rail` key keeps its name purely as
    a wire-compatibility shim — soil under it now comes from standalone probe
    polling, not a carriage visit; `source` says which."""
    while True:
        for node in cfg.nodes:
            r = state.readings[node.node_id]
            rail_data = None
            if r.soil is not None or r.air is not None or r.lux is not None:
                rail_data = {
                    "soil": r.soil.model_dump() if r.soil else None,
                    "air": r.air.model_dump() if r.air else None,
                    "lux": r.lux,
                    # "probe_poll" = taken on a timer wherever the probe
                    # physically is. This is now the only value the agent
                    # emits; "rail" (docked sampling) is retired and remains
                    # only as a legacy value in stored history.
                    "source": r.source,
                }
            vpd_kpa = None
            if r.air is not None:
                from .vpd import compute_vpd
                vpd_kpa = compute_vpd(r.air.temp, r.air.rh)
            payload = {
                "ts": time.time(),
                "moisture_dry": None,   # no fixed sensor in final hardware
                "rail": rail_data,
                "rail_age_sec": round(r.age_sec, 1) if rail_data else None,
                "vpd_kpa": vpd_kpa,
            }
            await bus.publish_node(node.node_id, "telemetry", payload)
        await asyncio.sleep(15)


async def float_monitor(cfg: AgentConfig, manifold: Manifold,
                        bus: MqttBus) -> None:
    """Alarm once per empty->transition per fluid (not every poll)."""
    was_empty: dict[str, bool] = {}
    while True:
        states = manifold.float_states()
        for fluid, empty in states.items():
            if empty and not was_empty.get(fluid, False):
                for node in cfg.nodes:
                    await bus.publish_node(node.node_id, "events", {
                        "type": "alarm", "code": "tank_empty",
                        "detail": f"{fluid} tank float reads EMPTY — doses of "
                                  f"{fluid} will be refused until refilled.",
                    })
            was_empty[fluid] = empty
        await asyncio.sleep(30)


async def run(cfg: AgentConfig) -> None:
    loop = asyncio.get_event_loop()
    store = Store(cfg.data_dir,
                  {f: c.tank_ml for f, c in cfg.fluids.items()})
    node_ids = [n.node_id for n in cfg.nodes]

    bus = MqttBus(cfg.mqtt, store)

    fluid_pumps = build_fluid_pumps(cfg.fluids, mock=cfg.mock_hardware)
    node_valves = build_node_valves(cfg.nodes, mock=cfg.mock_hardware)
    floats = build_floats(cfg.fluids, mock=cfg.mock_hardware)
    manifold = Manifold(cfg, fluid_pumps, node_valves, floats, store)
    manifold.set_event_sink(
        lambda ev: bus.publish_node(ev.get("node_id", node_ids[0]),
                                    "events", ev))

    state = SharedState(node_ids)
    probe = MockSoilProbe(cfg.soil_probe) if cfg.mock_hardware \
        else SoilProbe(cfg.soil_probe)
    # SharedProbe's lock guarded two readers (docked sampling + the timer).
    # Only the timer is left, but the wrapper stays: it owns try_read(), and
    # an on-demand read is the obvious next caller.
    probe = SharedProbe(probe)

    async def emit_rail_event(ev: dict) -> None:
        await bus.publish_rail("events", ev)

    # Photo capture: on demand only, via `nodes/<id>/cmd/capture`. There is no
    # visit cycle to trigger it automatically any more — the routine path is a
    # person's phone posting straight to the backend.
    photos = None
    backend_client = None
    if cfg.camera.enabled:
        from .camera import make_camera
        from .uploader import BackendClient, PhotoPipeline
        if cfg.camera.upload:
            backend_client = BackendClient(cfg.camera)
        photos = PhotoPipeline(cfg.camera, make_camera(cfg.camera),
                               cfg.data_dir, emit_rail_event, backend_client)
        log.info("camera enabled — backend=%s upload=%s (on-demand capture "
                 "only; the rail no longer triggers photos)",
                 cfg.camera.backend, cfg.camera.upload)

    # Standalone probe sampling — the permanent, only source of soil data.
    # The Pi owns the RS485 line, so soil never depended on the carriage;
    # only the choice of pot does, and that is probe_poll.node_id.
    sense = None
    probe_poll = None
    if cfg.probe_poll.enabled:
        nid = str(cfg.probe_poll.node_id)
        if cfg.probe_poll.air:
            # Read-only air/lux from the carriage's SHT31/BH1750. #SENSE moves
            # nothing; this is not the motion stack coming back.
            make_sense = MockSenseLink if cfg.mock_hardware else SenseLink
            sense = make_sense(cfg.serial, loop, state,
                               {n.rail_idx: n.node_id for n in cfg.nodes})
        probe_poll = ProbePollLoop(
            cfg, probe, state,
            emit_event=lambda ev: bus.publish_node(ev.get("node_id", nid),
                                                   "events", ev),
            sense=sense)

    irrigation_map: dict[str, IrrigationLoop] = {}
    for node in cfg.nodes:
        def _make_sink(nid: str):
            async def _sink(ev: dict) -> None:
                await bus.publish_node(ev.get("node_id", nid), "events", ev)
            return _sink
        irrigation_map[node.node_id] = IrrigationLoop(
            cfg, node, state, manifold, store,
            emit_event=_make_sink(node.node_id))

    register_node_commands(bus, manifold, store, irrigation_map, cfg)
    register_camera_commands(bus, photos, cfg)
    # No register_rail_commands: with the motion stack out of startup there is
    # nothing to drive. `rail/cmd/*` still answers — mqtt_bus replies
    # `unknown_action` on `rail/events` — so a stale dashboard button gets a
    # clear error instead of silence.

    stop_event = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    bus.start()
    if sense is not None:
        sense.start()
    if probe_poll is not None:
        probe_poll.start()
    for irr in irrigation_map.values():
        irr.start()
    telem_task = loop.create_task(telemetry_publisher(cfg, state, manifold, bus))
    float_task = loop.create_task(float_monitor(cfg, manifold, bus))

    await publish_tanks(bus, cfg, store.tank_levels())
    # `rail/status` is retained, so without this the dashboard's rail strip
    # would sit forever on whatever state the carriage last reported. Say
    # "disabled" once, and keep last_visit so historical visits stay readable.
    await bus.publish_rail("status", {
        "state": "disabled", "node_id": None,
        "detail": "rail motion retired — soil is read by standalone probe "
                  "polling, photos come from a phone",
        "last_visit": store.last_visit_map(),
    }, retain=True)
    log.info("agent up — nodes=%s fluids=%s mock=%s probe_poll=%s air=%s "
             "(rail motion disabled)",
             node_ids, list(cfg.fluids), cfg.mock_hardware,
             cfg.probe_poll.node_id if cfg.probe_poll.enabled else "off",
             "on" if sense is not None else "off")

    await stop_event.wait()

    log.info("shutting down — closing every valve, stopping every pump")
    for nid in node_ids:
        await manifold.emergency_stop(nid)
    telem_task.cancel()
    float_task.cancel()
    if probe_poll is not None:
        probe_poll.stop()
    for irr in irrigation_map.values():
        irr.stop()
    if photos is not None:
        await photos.stop()
    if backend_client is not None:
        await backend_client.close()
    if sense is not None:
        sense.stop()
    await bus.stop()
    probe.close()
    manifold.close()
    store.close()
    hal_cleanup()   # release the lgpio chip handle


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    cfg_path = sys.argv[1] if len(sys.argv) > 1 else "config.yaml"
    cfg = load_config(cfg_path)
    asyncio.run(run(cfg))


if __name__ == "__main__":
    main()
