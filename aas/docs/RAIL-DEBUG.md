# Rail bring-up — state as of 2026-08-07 02:15

Real-hardware session. Sensors and actuators are proven; the rail cannot home yet.

## Working

- **Soil probe** (`/dev/ttyUSB0`, RS485-USB): answers at **4800 baud**, unit 1,
  holding regs 0..6 → `[0, 237, 0, 54, 0, 0, 0]` = 23.7 °C, pH 5.4, moisture/EC 0
  (probe in air). Config baud is already correct; 9600 gets no reply.
- **All 12 relay channels**: pumps BCM 4,17,27,22,5,6,13,19,26,21 + valves BCM 9,10
  all claim and drive cleanly. **The SPI collision warned about in `config.yaml`
  is not real** — BCM 9/10 claim fine despite `dtparam=spi=on`. No need to edit
  `/boot/firmware/config.txt`.
- **Agent in real mode**: `mock=False`, lgpio open, rail serial connected, MQTT up.
- **Mega toolchain**: sketch compiles and uploads via the installed `arduino` IDE.

## Fixed

**`lgpio` was missing from the agent venv** — real mode crashed on the first GPIO
claim. `pip install lgpio` fails (no C headers). Resolved by symlinking the working
system build into the venv:

```
agent/.venv/lib/python3.14/site-packages/lgpio.py
agent/.venv/lib/python3.14/site-packages/_lgpio.cpython-314-aarch64-linux-gnu.so
   -> /usr/lib/python3/dist-packages/...
```

Same Python 3.14 / aarch64, so the ABI matches. Symlinks, so OS updates follow.

## Two firmware bugs, patched but NOT yet flashed

Backup: `rail_controller_mega.ino.bak-2026-08-07`. Patched sketch compiles
(22104 bytes). Four changes:

1. **Z direction inverted** — `zAxis.setPinsInverted(true, false, true)` in `setup()`.
   Confirmed by eye: the rail drove *down* on the homing raise.
2. **Fault latched homing permanently** — after a Z fault, `zAxis.currentPosition()`
   stayed past `Z_MAX_HOME_STEPS`, so the guard tripped on the first loop pass and
   every later `#HOME` faulted in 0.33 s without moving. Now zeroed when homing
   starts (Z in `startRaise`, X at both homing entries). `ST_RAISING` deliberately
   untouched — it starts from a plunged position the guard needs to see.

## The open question: neither limit switch reaches the Mega

`#HOME` failed with `Z top switch not found` even while the Z top switch was
**held closed by hand** — `zIsUp()` still read false.

A read-only diagnostic sketch (`switch_probe`, drivers held disabled) reported
**D9 and D10 both HIGH continuously**. No press was captured before the session
ended, so this is not yet conclusive — but no closure was ever seen on either pin.

Pinout, Mega 2560 R3, USB socket on the left, leftmost top header:

```
SCL  SDA  AREF  GND  ~13  ~12  ~11  ~10  ~9  ~8
                                     ^^^  ^^
                              Z_TOP_SWITCH  X_HOME_SWITCH
```

D9 and D10 are **adjacent**, so a swapped pair is easy to do and would produce
exactly this fault.

Both pins are `INPUT_PULLUP`, **active LOW** — each switch's other leg must go to
**GND**, not 5 V. A switch wired to 5 V reads HIGH pressed or not. That is the
leading theory, because *both* pins look identically dead, and a shared wiring
convention would hit both the same way.

## Tomorrow, in order

**1. Check the switch wiring first — no power needed.**
Continuity test each switch: closed → continuity between its signal leg and GND.
Confirm top switch → `~10`, right-hand switch → `~9`, commons → **GND**.

**2. Re-run the switch diagnostic** (already on the board — nothing can move):

```bash
cd /home/natthanonphunak/Downloads/aas-v2-all-fluids_1/aas/agent
./.venv/bin/python -c "
import serial,time
s=serial.Serial('/dev/ttyACM0',115200,timeout=0.5); time.sleep(2)
end=time.time()+30
while time.time()<end:
    l=s.readline().decode('utf-8','replace').strip()
    if l: print(l)
s.close()"
```

Press each switch. Want: `D10(Z)=LOW CLOSED` on the top switch, `D9(X)=LOW CLOSED`
on the right-hand one. Do not proceed until both go LOW.

**3. Flash the fixed rail firmware:**

```bash
cd /home/natthanonphunak/Downloads/aas-v2-all-fluids_1/aas/firmware/rail_controller/rail_controller_mega
arduino --upload --board arduino:avr:mega:cpu=atmega2560 --port /dev/ttyACM0 rail_controller_mega.ino
```

**4. Home with a hand on the power.** Z should now raise. If Z still drives down,
put `setPinsInverted` back to `false` — the DIR line is wired opposite to assumption.

**5. X is still completely untested.** Its guard is `X_MAX_STEPS 20000` = **67 s**
of travel the wrong way before it faults, versus Z's 20 s. If X direction is also
inverted it will run the full rail. Watch it, and cut power rather than wait.
There is **no MQTT rail-stop** — `rail/cmd/stop` returns `unknown_action`. The
agent exposes only `home`, `goto`, `patrol_start`, `patrol_stop`. `#STOP` works
only over direct serial, with the agent stopped.

**6. Only after homing works**, calibrate `NODE_POS_STEPS` (still `{4000, 12000}`,
marked CALIBRATE) and `Z_PLUNGE_STEPS`.

## Before any real dosing

- **All 10 tanks have `float_pin: null`.** The tank-empty interlock is off; the
  agent warns 10× at startup. Only software levels and daily caps prevent a dry run.
- **`pump_flow_ml_per_sec: 1.5` is `# TUNE` on every fluid.** Delivered volumes are
  a guess, so "requested vs delivered mL" is not yet meaningful for the demo.
- Irrigation keys off `last_dose_ts` in `agent/data/agent.db`; the mock run watered
  both nodes at 01:33, interval 6 h.
- `camera.enabled: true` but **no USB webcam is attached** — `/dev/video0` does not
  exist (only Pi ISP/codec nodes). Captures fail into alarm events without stalling
  the rail. Set `false` to quiet the demo.

## Restarting the stack

Postgres + Mosquitto (up), backend `:8000` (up), frontend `:5173` (up) were left
running. The **agent is intentionally stopped** — with no float switches and
uncalibrated pumps it should not run unattended.

```bash
cd agent && ./.venv/bin/python -m aas_agent.main
```

Dashboard http://localhost:5173. Existing logins: `easylife-np` (admin),
`rail-agent` (operator). The "create admin" bootstrap only works while the user
table is empty — `docker exec backend-postgres-1 psql -U aas -d aas -c "delete from users;"`
to re-enable it.

Unrelated but worth doing: `backend/.env` has a live `GEMINI_API_KEY` and a working
Discord webhook in cleartext. The file's own comment says that key was already
leaked once and needs rotating; the backend pings the webhook on every startup.
