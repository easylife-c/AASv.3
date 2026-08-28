# AAS v2 — Device layer

Smart agriculture system, final hardware model: **7 fluid tanks** (water, N,
P, K, Ca, Mg, Fe) each behind a source valve + float switch; **one pump per
node** (valve picks the fluid, pump picks the node); a **two-axis rail**
(belt travels between nodes, lead screw plunges the soil probe); the 7-in-1
probe read by the **Pi over RS485-USB**. One Raspberry Pi agent owns
everything; the web tier (Week 2/3) only requests.

```
aas/
├── firmware/rail_controller/rail_controller.ino   Arduino Uno: rail motion + docked-only sensing
├── agent/                               Pi agent (Python, asyncio, one process for the whole farm)
│   ├── config.yaml                      nodes, pumps, rail settings, safety limits
│   └── aas_agent/                       source
└── docs/PROTOCOL.md                     serial + MQTT contract for the backend
```

## Quickstart — mock mode (any computer, zero hardware)

```bash
sudo apt install mosquitto mosquitto-clients     # or brew install mosquitto
cd agent
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m aas_agent.main                          # mock_hardware: true in config.yaml
```

Watch it live and drive the rail:

```bash
mosquitto_sub -t 'nodes/#' -v -t 'rail/#' -v -t 'agent/#' -v   # everything

# home the rail, then send it to node-2 and watch a synthetic reading arrive
mosquitto_pub -t rail/cmd/home -m '{}'
mosquitto_pub -t rail/cmd/goto -m '{"node_id":"node-2"}'

# start an auto-patrol (visits every node on a schedule)
mosquitto_pub -t rail/cmd/patrol_start -m '{"dwell_sec":10,"interval_sec":120}'
mosquitto_pub -t rail/cmd/patrol_stop -m '{}'

# manual 40 mL nitrogen dose on node-1 (idempotency key required)
mosquitto_pub -t nodes/node-1/cmd/dose \
  -m '{"fluid":"N","ml":40,"key":"test-001","reason":"manual"}'

# photograph node-1 now and analyse it — no rail visit needed (demo path)
mosquitto_pub -t nodes/node-1/cmd/capture -m '{"key":"cap-001"}'

# emergency stop / resume — scoped to one node
mosquitto_pub -t nodes/node-1/cmd/stop -m '{}'
mosquitto_pub -t nodes/node-1/cmd/resume -m '{}'
```

Watch a full visit cycle in mock mode: goto -> moving -> sampling (the
synthetic probe reads soil) -> docked. Irrigation runs on its schedule and
logs a skip when the last probe reading is fresh and wet. Send the same dose
key twice and note the pump does **not** run again — the idempotency guard.

## Running without the rail (dead limit switches, bench demo)

The Pi reads the 7-in-1 probe over RS485 itself, so soil chemistry never
depended on the carriage — only the *choice of pot* did. When the rail can't
run, push the probe into one pot by hand and poll it on a timer:

```yaml
# agent/config.yaml
probe_poll:
  enabled: true
  node_id: node-1      # the pot the probe is ACTUALLY in — move it, change this
  interval_sec: 15
```

Readings land in the same slot a dock cycle fills, so the node cards, the
history charts, and irrigation's fresh-and-wet skip check all work with the
rail parked. Two honest gaps remain, both visible in the UI: the reading is
tagged `source: probe_poll` and labelled **"probe (no rail visit)"** rather
than claiming a visit that never happened, and **air / light / VPD stay
blank** — those come from the SHT31 and BH1750 on the carriage, which only
report while docked. No rail visit is recorded, so the rail strip keeps
saying the node was never visited.

Docked sampling still wins whenever the rail does run: both paths share one
probe behind one lock, and the poll loop skips its turn rather than queueing
behind a dock cycle. Turn `probe_poll` off once homing works.

## Deploying on the Pi 5

1. Flash the Arduino with `firmware/rail_controller/rail_controller.ino`
   (libraries: AccelStepper, Adafruit SHT31, BH1750, ArduinoJson v6).
2. **Calibrate NODE_POS_STEPS** in the sketch: send `#HOME`, then jog X to
   each dock and record the step counts. Also calibrate `Z_PROBE_DEPTH` so
   the probe seats fully without bottoming out.
3. Verify raw frames: `screen /dev/ttyACM0 115200` — `#HOME`, `#GOTO:0`,
   `#PROBE_DOWN`, `#PROBE_UP` should each produce `$..*HH` status lines.
4. Plug the RS485-USB converter in and confirm the probe answers:
   `agent/config.yaml -> soil_probe.port` (usually `/dev/ttyUSB0`).
5. In `agent/config.yaml`: set `mock_hardware: false`, map every fluid's
   `valve_pin`/`float_pin` and each node's pump pin to your relay wiring
   (9 channels), and **calibrate `flow_ml_per_sec` per pump**.
6. `pip install -r requirements.txt` (gpiozero ships with Raspberry Pi OS).
7. Run as a service so it survives reboots:

```ini
# /etc/systemd/system/aas-agent.service
[Unit]
Description=AAS hardware agent
After=network.target mosquitto.service

[Service]
WorkingDirectory=/home/pi/aas/agent
ExecStart=/home/pi/aas/agent/.venv/bin/python -m aas_agent.main
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

`Restart=always` plus the agent's shutdown handler (every node's pumps forced
off) means a crash never leaves a relay energized.

## Hardware bring-up checklist

- [ ] 7-in-1 probe answers the **Pi** over the RS485-USB adapter:
      `pymodbus.console serial --port /dev/ttyUSB0 --baudrate 4800`, read
      holding registers 0..6 at unit 1 (vendor variations: 9600 baud,
      swapped moisture/temperature — fix in soil_probe.py if so)
- [ ] SHT31 (0x44) and BH1750 (0x23) appear on the Arduino's I2C
- [ ] Calibrate the firmware constants on YOUR rail: NODE_POS_STEPS (jog to
      each dock after homing, record), Z_PLUNGE_STEPS (top switch to probe
      seated), X_MAX_STEPS (generous ceiling)
- [ ] Test each axis alone: `#HOME` raises Z then homes X; `#GOTO:0` and
      `#GOTO:1` travel + plunge; `#RAISE` retracts. If a direction is
      backwards, flip that axis's DIR sense in the sketch
- [ ] 100 uF capacitor across each DRV8825 VMOT/GND, heatsinks fitted,
      current limit set per your NEMA17's rated current
- [ ] Every pump and both node valves click on their relay channels; every
      float switch reads correctly full vs empty (flip the comparison in
      hal.py if inverted)
- [ ] Calibrate EACH of the 7 pumps: run into a measuring cup for 60 s, set
      that fluid's pump_flow_ml_per_sec (identical models still vary)
- [ ] Physical E-stop cuts the 12 V actuator rail in hardware — test it
      mid-dose; software teardown then closes valves on resume
- [ ] Pull the Arduino USB mid-run: agent logs serial retry; dosing and
      schedules keep working (they don't depend on the rail)
- [ ] Stop Mosquitto mid-run: telemetry buffers to SQLite, backfills on restart

## Adding a third node

Bump `NODE_COUNT` and add its calibrated position to `NODE_POS_STEPS` in the
`.ino`, then add one entry under `nodes:` in `config.yaml` with a unique
`rail_idx` and its pump pin (+1 relay channel). No code changes.
