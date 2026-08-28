#!/usr/bin/env bash
# Measure a pump's real flow rate and write it into agent/config.yaml.
#
#   sudo ./deploy/calibrate-pump.sh water        # default 60s run
#   sudo ./deploy/calibrate-pump.sh N 120        # longer, for a very weak pump
#
# WHY THIS MATTERS MORE THAN IT LOOKS
#   The agent never measures liquid. It computes run_time = mL / flow and
#   trusts the result completely: it reports that volume as delivered, bills it
#   against the daily cap, and subtracts it from the software tank level. If
#   `flow` is wrong, all three are wrong in the same direction, silently.
#   Nothing downstream can detect it — there is no flow sensor.
#
# HOW
#   Puts the outlet tube in a measuring cup, runs ONE pump for a fixed time
#   with the node valve open, and asks you what you collected. Stops the agent
#   first so the GPIO is free, and always restarts it (see the trap).
#
# SAFETY
#   Runs one pump, once, for a bounded time, with a hard ceiling. It does not
#   touch the dosing gates and it writes nothing except the one flow number.

set -uo pipefail
cd "$(dirname "$0")/.."

FLUID=${1:-}
SECONDS_RUN=${2:-60}
CFG="agent/config.yaml"

[ -n "$FLUID" ] || { echo "usage: sudo $0 <fluid> [seconds]"; echo "fluids: water N P K Mg Mn Fe Zn S Ca"; exit 1; }
[ "$(id -u)" -eq 0 ] || { echo "needs root (stops a service, claims GPIO): sudo $0 $FLUID"; exit 1; }
[ "$SECONDS_RUN" -ge 5 ] 2>/dev/null && [ "$SECONDS_RUN" -le 300 ] || { echo "seconds must be 5-300"; exit 1; }

grep -qE "^\s+${FLUID}:\s*\{" "$CFG" || { echo "no fluid '$FLUID' in $CFG"; exit 1; }

AGENT_WAS=$(systemctl is-active aas-agent 2>/dev/null || echo unknown)
restore() {
    if [ "$AGENT_WAS" = active ]; then
        echo; echo "-- restarting aas-agent --"; systemctl start aas-agent
    fi
}
trap restore EXIT INT TERM

cat <<WARN

  CALIBRATING: $FLUID   run time: ${SECONDS_RUN}s

  Before you continue:
    1. Put the $FLUID outlet tube into a measuring cup or scale.
    2. Make sure the $FLUID tank has enough liquid to run ${SECONDS_RUN}s.
    3. Be ready to stop it physically (unplug) if something goes wrong.

  This runs a REAL pump into whatever the tube is pointing at.

WARN
read -rp "  Type RUN to continue: " a
[ "$a" = RUN ] || { echo "aborted"; exit 0; }

echo "-- stopping aas-agent to free the GPIO --"
systemctl stop aas-agent 2>/dev/null || true
sleep 2

BUILD_USER=${SUDO_USER:-natthanonphunak}
MEASURE=$(sudo -u "$BUILD_USER" agent/.venv/bin/python - "$FLUID" "$SECONDS_RUN" <<'PY'
import sys, time, warnings
sys.path.insert(0, "agent")
warnings.simplefilter("ignore")
from aas_agent.config import load_config
from aas_agent.hal import build_fluid_pumps, build_node_valves, hal_cleanup

fluid, secs = sys.argv[1], float(sys.argv[2])
cfg = load_config("agent/config.yaml")
pumps = build_fluid_pumps(cfg.fluids, mock=cfg.mock_hardware)
valves = build_node_valves(cfg.nodes, mock=cfg.mock_hardware)
# A dose opens the node valve first; calibrate through the same path the real
# dose uses, or you measure a flow rate the system will never actually see.
node = cfg.nodes[0].node_id
gate, mover = valves[node], pumps[fluid]
print(f"  opening valve {node}, then running {fluid} for {secs:.0f}s", file=sys.stderr)
try:
    gate.on(); time.sleep(cfg.manifold.valve_settle_sec)
    t0 = time.monotonic()
    try:
        mover.on(); time.sleep(secs)
    finally:
        mover.off()
    print(f"{time.monotonic() - t0:.3f}")
finally:
    gate.off()
    for p in list(pumps.values()) + list(valves.values()):
        try: p.close()
        except Exception: pass
    hal_cleanup()
PY
)
RC=$?
[ "$RC" -eq 0 ] || { echo "  pump run failed"; exit 1; }
ACTUAL=$(printf '%s' "$MEASURE" | tail -1)
echo "  pump ran for ${ACTUAL}s"
echo
read -rp "  How many mL did you collect? " ML
python3 -c "float('$ML')" 2>/dev/null || { echo "  not a number — nothing written"; exit 1; }

FLOW=$(python3 -c "print(round(float('$ML')/float('$ACTUAL'), 3))")
echo "  measured flow: $FLOW mL/s"
python3 -c "
f=float('$FLOW')
if not (0.05 < f < 50): raise SystemExit('  OUT OF RANGE for the config schema (0.05-50) — check the measurement')
print(f'  at this rate: 100 mL takes {100/f:.0f}s, 30 mL takes {30/f:.0f}s')
" || exit 1

read -rp "  Write this into $CFG for $FLUID? [y/N] " w
[ "$w" = y ] || { echo "  not written"; exit 0; }

python3 - "$CFG" "$FLUID" "$FLOW" <<'PY'
import pathlib, re, sys
p, fluid, flow = pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[3]
s = p.read_text()
pat = re.compile(rf"^(\s+{re.escape(fluid)}:\s*\{{[^}}]*pump_flow_ml_per_sec:\s*)[0-9.]+", re.M)
new, n = pat.subn(lambda m: m.group(1) + flow, s, count=1)
if n != 1:
    sys.exit(f"  could not update {fluid} — edit it by hand")
new = re.sub(rf"^(\s+{re.escape(fluid)}:.*?)#\s*PROVISIONAL[^\n]*",
             r"\1# CALIBRATED", new, count=1, flags=re.M)
p.write_text(new)
print(f"  {fluid}: pump_flow_ml_per_sec = {flow}  (written)")
PY
echo
echo "  Repeat for each fluid you use. The agent picks it up on restart."
