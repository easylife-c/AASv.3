# AAS v2 — Device protocol specification

This is the contract between the three tiers. The Week 2 FastAPI backend builds
against exactly what is written here.

## 0. Physical model (final — matches the real BOM)

> **Rail motion is RETIRED.** See §7. Nothing travels: soil comes from
> standalone probe polling, photos come from a phone, and the carriage's
> air/lux sensors are read in place over the one read-only serial command.
> §1's motion commands and §4's rail commands are kept as a record of the
> dormant firmware, which is still flashed and still works — the agent simply
> never sends them.

One central Raspberry Pi 5. The 7-in-1 soil probe is read BY THE PI over an
RS485-USB adapter, on a timer, wherever it is physically seated in a pot —
`probe_poll` in `agent/config.yaml` names which node's pot that is. There is
no dock cycle and no second soil path.

One Arduino Uno remains connected, but only as an I2C sensor head: it carries
SHT31 (air temp/RH) and BH1750 (light), which the Pi requests with `#SENSE`
(read-only, moves nothing) once per probe poll. Air/lux feed VPD-modulated
irrigation. With the Arduino unplugged, air stays blank and irrigation falls
back to its plain schedule — soil is unaffected.

The Arduino is still flashed with the TWO-AXIS rail firmware (a belt axis to
travel the carriage between docks, a lead-screw axis to plunge the probe), and
that firmware still works. Nothing in the agent drives it.

Fluid delivery (final, decided): one dedicated peristaltic pump per fluid
tank (7 pumps — the pump picks the FLUID) and one routing solenoid valve per
node (2 valves — the valve picks the DESTINATION, sitting on the pressure
side of the pumps). 9 relay channels total. Tanks are always isolated
because a stopped peristaltic pump occludes its own tube. A dose = open node
valve -> run fluid pump -> stop pump -> close valve, valve-before-pump
ordering enforced in software with guaranteed teardown. Each tank has a
float switch: a dose is refused when its float reads empty, regardless of
the software-tracked level. All 7 pump outputs merge into one line before
the node valves, so ALL dosing is serialized farm-wide
(plumbing.shared_line) — two concurrent different-fluid doses would
physically mix.

## 1. Serial link (Arduino Uno <-> Pi, USB, 115200 baud)

### Pi -> Arduino: commands

**In use — the only command the agent sends:**
```
#SENSE:<idx>\n   report one air/lux frame for node idx. READ-ONLY: moves
                 nothing, works with the carriage parked or unpowered.
```
Sent by `agent/aas_agent/sense_link.py`, once per `probe_poll` tick.

**Dormant — still implemented in firmware, never sent by the agent:**
```
#HOME\n          raise probe, then home the belt axis to the zero switch
#GOTO:<idx>\n    raise probe if down, travel to node idx, plunge probe
#RAISE\n         retract the probe (Pi sends this after reading soil)
#STOP\n          halt both axes immediately
```
`agent/aas_agent/rail.py` and `rail_link.py` are the code that used to send
these. Both still exist and still work; nothing imports them at startup.

### Arduino -> Pi: frames  ($<json>*HH\n, XOR checksum)

**Sensor reading** — the reply to `#SENSE` (air + light only; soil does NOT
travel over this link). This is the only frame the agent consumes:
```json
{"type": "sensor", "node_idx": 1, "seq": 42,
 "air": {"temp": 31.2, "rh": 68.5}, "lux": 15400, "err": []}
```
`sense_link.py` files `air` and `lux` against the node matching `node_idx`.
It deliberately does **not** touch that node's soil-reading timestamp or
`source` — air arriving on its own must never make a stale soil number look
fresh to irrigation's skip check.

**Rail status** — still emitted by the firmware on every state transition,
and **dropped unread** by the agent (nothing is left to act on it):
```json
{"type": "rail", "state": "sampling", "node_idx": 1}
```
`state`: `homing | idle | moving | sampling | docked | fault`.

### Pi <-> soil probe (separate link: RS485-USB, Modbus RTU)
Holding registers 0x0000..0x0006 = moisture(x0.1%), temp(x0.1C signed),
EC(uS/cm), pH(x0.1), N, P, K (mg/kg). Default addr 1, 4800 baud —
VERIFY per vendor datasheet. Polled every `probe_poll.interval_sec` (default
15 s) — no longer gated on a `sampling` state, because there is no dock cycle.

## 2. MQTT topics

One agent process now runs on the central Pi and owns every node plus the
rail (previously: one process per node). Node telemetry is still namespaced
`nodes/<node_id>/...` so the backend and MQTT.md consumers don't change; the
rail gets its own top-level namespace since it isn't itself a node.

| Topic | Dir | Retained | Payload |
|---|---|---|---|
| `agent/status` | agent → | yes | `"online"` / `"offline"` (single last-will — one Pi process, one failure domain; if it dies, every node and the rail go offline together) |
| `nodes/<id>/telemetry` | agent → | no | per node: last probe soil reading + last air/lux under `rail`, probe staleness in `rail_age_sec`, plus `floats_empty` (fluids whose float reads empty); `moisture_dry` is always null (no fixed sensor in final hardware). **The `rail` key is a wire-compatibility shim** — soil under it now comes from standalone probe polling, not a carriage visit; `rail.source` says which (see §7) |
| `nodes/<id>/tanks` | agent → | yes | all 7 fluids, farm-global levels mirrored per node: `{"water": ..., "N": ..., "P": ..., "K": ..., "Ca": ..., "Mg": ..., "Fe": ...}` |
| `nodes/<id>/events` | agent → | no | dose results, alarms, command acks (below) |
| `nodes/<id>/cmd/<action>` | → agent | no | per-node commands (below) |
| `rail/status` | agent → | yes | `{"state": ..., "node_id": ..., "detail": ..., "last_visit": {node_id: iso_ts, ...}}`. Published **once at startup** with `state: "disabled"` and no further transitions — the topic is retained, so without that the dashboard would sit forever on whatever the carriage last reported. `last_visit` is preserved as a historical record |
| `rail/cmd/<action>` | → agent | no | dormant: no handler is registered, so every action answers `{"type": "cmd_error", "error": "unknown_action"}` on `rail/events` (see §4) |
| `rail/events` | agent → | no | **photo events** (§5) and rail command errors. Rail fault/dock-timeout alarms no longer occur |

> **Backend note:** Week 2's bridge subscribed to `nodes/<id>/status` per node. That
> topic no longer exists — subscribe to `agent/status` instead and mark every
> configured node's liveness together. This is the one backend change this
> refactor requires; everything else on the MQTT side is additive.

## 3. Per-node commands (`nodes/<id>/cmd/<action>`)

Unchanged from before — every command is acknowledged on `nodes/<id>/events`
as `{"type": "cmd_ack", "action": ..., "key": <echoed command key>, "ok": bool,
"result"|"error": ...}`.

| Action | Payload | Notes |
|---|---|---|
| `dose` | `{"fluid": "N", "ml": 40, "key": "<uuid>", "reason": "manual"}` | one fluid to this node ("pump" accepted as a legacy alias for "fluid") |
| `fertilize` | `{"height_cm": 120, "width_cm": 80, "growth_stage": "vegetative", "deficiencies": ["N","K","Fe"], "key": "<uuid>"}` | agent computes doses (NPK canopy-scaled, Ca/Mg/Fe fixed) and runs them sequentially with an automatic water flush between different nutrients |
| `stop` | `{}` | emergency stop: this node's relays off, further doses refused |
| `resume` | `{}` | clears this node's emergency stop and irrigation no-effect alarm |
| `tank_set` | `{"fluid": "N", "level_ml": 1000}` | after a physical refill ("nutrient" accepted as alias). Tanks are FARM-GLOBAL (shared plumbing); the retained tanks payload is mirrored to every node topic |
| `tank_get` | `{}` | returns shared levels for all 7 fluids |
| `irrigation_pause` | `{}` | pause this node's watering schedule (e.g. rain expected) |
| `capture` | `{}` | photograph this node **now** and analyse it, using a camera wired to the Pi. This is the *fallback* path — the routine one is a phone posting straight to `POST /api/nodes/<id>/analyze` (§7), which does not involve the agent. It is also the **only** agent-side capture trigger left: with the rail retired there is no visit cycle to fire one automatically. Ignores `camera.min_interval_sec`/`min_lux` — a human asked. The ack waits for capture + upload + Gemini (allow ~180 s) and its `result` is `{"path": ..., "uploaded": true, "analysis_id": ..., "species": ..., "deficiencies": [...], "status": "pending"}`; errors if `camera.enabled` is false |

**Idempotency:** `key` is any unique string (UUID). Re-sending a command with
the same key returns the original result and never re-runs the pumps.

**Safety:** the agent may deliver *less* than requested (clamps) or refuse
entirely (cooldown, daily cap, empty tank, emergency stop). The dose result
always reports `requested_ml` vs `delivered_ml` and `refused_by`.

## 4. Rail commands (`rail/cmd/<action>`) — DORMANT

**No rail command is handled any more.** `main.py` does not register any, so
every one of the actions below answers on `rail/events` with:

```json
{"type": "cmd_error", "action": "goto", "error": "unknown_action"}
```

This is deliberate: a stale dashboard button or an old script gets a clear,
immediate error rather than silence, and nothing can be moved by accident.
The dashboard's rail strip still renders (it reads the retained `rail/status`,
which now says `disabled`) and its buttons are the ones that will error.

Kept as a record of what the firmware still implements:

| Action | Payload | Notes |
|---|---|---|
| `goto` | `{"node_id": "node-2"}` | travel to and sample that node once |
| `patrol_start` | `{"dwell_sec": 30, "interval_sec": 1800}` | auto-cycle every node, spending `dwell_sec` docked at each, repeating every `interval_sec` |
| `patrol_stop` | `{}` | finish the current move, then hold |
| `home` | `{}` | raise probe, then re-home the belt axis (fault recovery) |
| `raise` | `{}` | manually retract the probe (recovery) |

To bring these back, re-add the `RailController` wiring to `main.py` — see §7.

## 5. Event types on `nodes/<id>/events`

- `{"type": "dose_result", "ok": ..., "pump": ..., "requested_ml": ..., "delivered_ml": ..., "reason": ..., "refused_by": ...}`
- `{"type": "alarm", "code": "tank_empty", ...}` — a tank float reads empty; that fluid is refused until refill + `tank_set`
- `{"type": "alarm", "code": "soil_poll_failed", ...}` — 3 consecutive probe polls returned no valid Modbus reading; check the RS485-USB adapter, baud, and slave address. Fires once per outage, not once per tick
- `{"type": "alarm", "code": "soil_read_failed", ...}` — *legacy*: raised only by the dormant rail sampling path (probe plunged but the Modbus read failed). Never emitted while the rail stays disconnected
- `{"type": "irrigation_skipped", "node_id": ..., "moist": ...}` — schedule due but the last probe reading was fresh and wet
- `{"type": "emergency_stop"}`
- `{"type": "cmd_ack", ...}`
- `{"type": "soil_reading", "node_id": ..., "reading": {...}}` — probe read while seated
- `{"type": "irrigation_skipped", "node_id": ..., "soil_moist": ..., "reading_age_sec": ...}`
- dose refusals now include `tank_empty_float` (hardware float interlock) alongside the software checks

Photo events ride the **`rail/events`** topic. That is now purely historical —
capture is always on-demand — but the topic is unchanged so the dashboard's
event feed keeps working. An on-demand `capture` emits these *in addition to*
its `cmd_ack` on `nodes/<id>/events`:

- `{"type": "photo_captured", "node_id": ..., "path": ...}` — still archived on the Pi at `path`
- `{"type": "photo_analyzed", "node_id": ..., "analysis_id": ..., "detail": ...}` — uploaded and now a **pending** card awaiting human approval
- `{"type": "photo_skipped", "node_id": ..., "detail": ...}` — below `camera.min_lux`; too dark to be worth analysing
- `{"type": "alarm", "code": "photo_capture_failed", ...}` — camera did not produce a frame
- `{"type": "alarm", "code": "photo_upload_failed", ...}` — frame is archived on the Pi but the backend or Gemini rejected it

Images never travel over MQTT — multi-megabyte retained messages wedge the
broker. The agent posts them to `POST /api/nodes/<id>/analyze` over HTTP as a
service account (operator role); see `agent/aas_agent/uploader.py`.

## 6. Rail fault handling — N/A

A `fault` rail state halted the motor and was not self-clearing: `rail/status`
kept reporting `fault` until a human sent `home`. With motion retired the
agent never commands a move, so this state cannot arise. The firmware's own
limit-switch and travel guards are untouched and would still halt the motors
if something else drove them.

## 7. What replaced the rail

Advisor guidance: photo capture moved to a phone, so nothing needs a moving
camera. The motion system was disconnected rather than deleted.

### Soil — standalone probe polling (permanent)

`probe_poll` in `agent/config.yaml` is now the only soil path, not a fallback
for a dock cycle. The Pi reads the 7-in-1 over its own RS485-USB adapter every
`interval_sec` and attributes every reading to `probe_poll.node_id`.

Because nothing moves, **that one config line is the single point of truth for
which pot the numbers describe.** Move the probe without changing it and the
whole stack — telemetry, charts, irrigation's skip check — confidently
describes the wrong tree. There is no homing sequence left to catch the error.

Readings are tagged `source: "probe_poll"` and land in the same field a dock
cycle used to fill, so the backend and dashboard need no change. The agent
does **not** record a rail visit, so `last_visit` and the rail strip keep
saying "not yet visited" — which stays true.

Multi-node soil needs a probe per node (each with its own RS485 address) or a
person moving one probe and updating `node_id`. The carriage was what made one
probe cover several pots; that capability is gone, not hidden.

### Photos — a phone

A person photographs the tree and posts it to `POST /api/nodes/<id>/analyze`
from the dashboard. Same Gemini pipeline, same **pending** card awaiting human
approval, no agent involvement. `nodes/<id>/cmd/capture` remains for a camera
wired to the Pi; `camera.enabled: false` is a normal setting now.

### Air/lux — read-only `#SENSE`

`agent/aas_agent/sense_link.py` owns the Arduino serial port and sends only
`#SENSE:<idx>`, which moves nothing. It exists so VPD-modulated irrigation
keeps real air data. It drops rail status frames unread, and it duplicates the
~20 lines of framing/checksum from `rail_link.py` on purpose — starting the
agent must not import the motion stack.

### What is dormant, not deleted

| File | State |
|---|---|
| `agent/aas_agent/rail.py` | intact, imported by nothing |
| `agent/aas_agent/rail_link.py` | intact, imported by nothing |
| `firmware/rail_controller.ino` | unchanged, still flashed, still answers `#SENSE` |
| `rail:` block in `config.yaml` | `node_count` is live (bounds `rail_idx`, which `#SENSE` takes); patrol/dock/sample timings are dormant |
| `rail/cmd/*`, `rail/status` | see §2 and §4 |
| backend `routers/rail.py`, frontend `RailStrip.jsx` | untouched; the strip reads the retained `disabled` status |

To re-enable motion: re-add `RailController` + `RailLink` construction and
`register_rail_commands` to `main.py`, and pass the link to `ProbePollLoop`
instead of `SenseLink`. Nothing else was removed.
