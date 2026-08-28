#!/usr/bin/env bash
# Identify what firmware is actually on the Arduino.
#
# The agent holds /dev/ttyACM0, so this stops it, listens, and restarts it.
# Total agent downtime ~12s. The stop is a clean SIGTERM (valves closed, pumps
# stopped) and the restart is automatic even if this script is interrupted —
# see the trap. Nothing is written to the board; no motion command is sent.
#
#   sudo ./deploy/probe-arduino.sh

set -uo pipefail
PORT=${1:-/dev/ttyACM0}

[ "$(id -u)" -eq 0 ] || { echo "needs root (it stops a systemd unit): sudo $0"; exit 1; }

restart() { echo; echo "-- restarting aas-agent --"; systemctl start aas-agent; \
            sleep 2; systemctl is-active aas-agent; }
trap restart EXIT INT TERM

echo "-- stopping aas-agent to free $PORT --"
systemctl stop aas-agent
sleep 1

stty -F "$PORT" 115200 raw -echo -hupcl 2>/dev/null || true

OUT=$(mktemp)
# Opening the port toggles DTR, which resets a Mega 2560 — so the board reboots
# and prints its startup output. Then we ask it for one air/lux frame.
( timeout 10 cat "$PORT" > "$OUT" ) &
LISTEN=$!
sleep 4                                    # let the reset + banner land
echo "-- sending #SENSE:0 (read-only, no motion) --"
printf '#SENSE:0\n' > "$PORT"
sleep 5
wait $LISTEN 2>/dev/null

echo
echo "===== raw output from the board ====="
if [ -s "$OUT" ]; then cat -v "$OUT" | head -40; else echo "(nothing — board silent)"; fi
echo "====================================="
echo
echo "-- verdict --"
if grep -q '"type"[[:space:]]*:[[:space:]]*"sensor"' "$OUT"; then
    echo "  CURRENT firmware: #SENSE answered with a sensor frame."
    echo "  If air is still null in telemetry, the SHT31/BH1750 wiring is the"
    echo "  problem, not the firmware."
elif grep -q '"type"[[:space:]]*:[[:space:]]*"rail"' "$OUT"; then
    echo "  OLD firmware (rail_controller_mega .bak era): it speaks the frame"
    echo "  protocol but ignored #SENSE. Reflash rail_controller_mega.ino."
elif grep -qE '^\$.*\*[0-9A-Fa-f]{2}' "$OUT"; then
    echo "  Speaks the frame protocol but sent no recognisable type — inspect above."
elif [ -s "$OUT" ]; then
    echo "  NOT the rail firmware — plain text, no \$...*HH framing."
    echo "  Likely test_air_sensors.ino or test_motors.ino. Reflash"
    echo "  firmware/rail_controller/rail_controller_mega/rail_controller_mega.ino"
else
    echo "  Board sent nothing at all: wrong port, no power, or a sketch that"
    echo "  only speaks when spoken to in a way we did not use."
fi
rm -f "$OUT"
