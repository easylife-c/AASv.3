#!/usr/bin/env bash
# Toggle the per-node+fluid dose COOLDOWN off for a demo, and back on after.
#
#   ./deploy/demo-mode.sh on     # cooldown -> 0s, dose repeatedly
#   ./deploy/demo-mode.sh off    # restore whatever it was before
#   ./deploy/demo-mode.sh status
#
# WHAT THIS TOUCHES
#   Only safety.min_seconds_between_doses. Every other gate stays exactly as
#   it was: the per-dose volume clamp, the pump-runtime ceiling, the per-day
#   cap, and the software tank level. The daily cap is what actually stops a
#   demo from flooding a pot, and this script does not go near it.
#
# WHY A SCRIPT AND NOT JUST AN EDIT
#   So "off" restores the ORIGINAL number rather than a guess, and so there is
#   a stored marker proving the farm is in a temporary state. The agent also
#   logs a warning on every start while the cooldown is 0 — see config.py.

set -euo pipefail
cd "$(dirname "$0")/.."

CFG="agent/config.yaml"
SAVE=".demo-mode.saved"
ACTION=${1:-status}

current() { grep -oP '^\s*min_seconds_between_doses:\s*\K[0-9.]+' "$CFG" | head -1; }

set_value() {
  python3 - "$CFG" "$1" <<'PY'
import pathlib, re, sys
p, v = pathlib.Path(sys.argv[1]), sys.argv[2]
s = p.read_text()
new, n = re.subn(r'^(\s*min_seconds_between_doses:\s*)[0-9.]+',
                 lambda m: m.group(1) + v, s, count=1, flags=re.M)
if n != 1:
    sys.exit("could not find min_seconds_between_doses in config.yaml")
p.write_text(new)
PY
}

case "$ACTION" in
  on)
    cur=$(current)
    if [ "$cur" = "0" ]; then echo "already in demo mode (cooldown 0s)"; exit 0; fi
    echo "$cur" > "$SAVE"
    set_value 0
    echo "DEMO MODE ON — dose cooldown disabled (was ${cur}s)."
    echo
    echo "  Still enforced: max_dose_ml, max_pump_seconds, DAILY CAPS, tank level."
    echo "  The daily cap is now the only thing between a stuck loop and a"
    echo "  flooded pot, and no tank floats are fitted. Do not leave this on"
    echo "  unattended."
    echo
    echo "  Restore with: ./deploy/demo-mode.sh off"
    ;;
  off)
    if [ -f "$SAVE" ]; then prev=$(cat "$SAVE"); rm -f "$SAVE"
    else prev=3600; echo "(no saved value; restoring the 3600s default)"; fi
    set_value "$prev"
    echo "DEMO MODE OFF — cooldown restored to ${prev}s."
    ;;
  status)
    cur=$(current)
    if [ "$cur" = "0" ]; then
      echo "DEMO MODE IS ON — cooldown 0s$([ -f "$SAVE" ] && echo " (saved: $(cat $SAVE)s)")"
    else
      echo "normal — cooldown ${cur}s"
    fi
    exit 0
    ;;
  *) echo "usage: $0 on|off|status"; exit 1;;
esac

echo
echo "Apply it (the agent reads config.yaml only at startup):"
echo "  sudo systemctl restart aas-agent"
