#!/usr/bin/env bash
# Runs once per boot, after everything else, and reports whether the farm
# actually came up. Sends the result to Discord if DISCORD_WEBHOOK_URL is set
# in backend/.env, and always writes it to the journal.
#
# WHY THIS EXISTS
#   Everything is already `systemctl enable`d and the containers are
#   restart:unless-stopped, so the stack does come up on its own. What was
#   missing is CONFIRMATION. The broker once failed on every boot with
#   "Unable to open pwfile" and nothing said so — the dashboard just showed
#   stale numbers. Silent partial startup is the failure mode worth catching.
#
# It waits for things to settle before judging: the agent retries MQTT on a
# 60s backoff, so checking at t+5s would report a failure that fixes itself.

set -uo pipefail
cd "$(dirname "$0")/.."

SETTLE=${1:-90}
sleep "$SETTLE"

OUT=$(./deploy/check-recovery.sh 2>&1)
RC=$?
CLEAN=$(printf '%s' "$OUT" | sed 's/\x1b\[[0-9;]*m//g')

# Journal first, so the record exists even if Discord is unreachable.
if [ "$RC" -eq 0 ]; then
    logger -t aas-boot -p user.info "farm came up cleanly after boot"
else
    logger -t aas-boot -p user.err "PROBLEM after boot:"
    printf '%s\n' "$CLEAN" | grep -i fail | while read -r l; do
        logger -t aas-boot -p user.err "  $l"
    done
fi
printf '%s\n' "$CLEAN"

WEBHOOK=$(grep -E '^DISCORD_WEBHOOK_URL=' backend/.env 2>/dev/null | cut -d= -f2- | tr -d '"' | tr -d "'")
[ -n "${WEBHOOK:-}" ] || { echo "(no DISCORD_WEBHOOK_URL — journal only)"; exit "$RC"; }

HOST=$(hostname)
UP=$(uptime -s)
if [ "$RC" -eq 0 ]; then
    PUB=$(tailscale funnel status 2>/dev/null | grep -oE 'https://[a-z0-9.-]+' | head -1)
    MSG="✅ **$HOST is up** (booted $UP)\nEvery tier recovered. ${PUB:+Site: $PUB}"
else
    FAILS=$(printf '%s\n' "$CLEAN" | grep -i fail | head -6 | sed 's/^ *//')
    MSG="🚨 **$HOST booted with problems** (booted $UP)\n\`\`\`\n$FAILS\n\`\`\`"
fi

# jq is not guaranteed on a fresh Pi; build the JSON in python.
python3 - "$WEBHOOK" "$MSG" <<'PY'
import json, sys, urllib.request
url, msg = sys.argv[1], sys.argv[2].replace("\\n", "\n")
# Discord rejects urllib's default "Python-urllib/3.x" User-Agent with a bare
# 403. Any real UA works; curl succeeds for the same reason.
req = urllib.request.Request(
    url, data=json.dumps({"content": msg[:1900]}).encode(),
    headers={"Content-Type": "application/json",
             "User-Agent": "aas-boot-report/1.0 (+https://github.com/)"})
try:
    urllib.request.urlopen(req, timeout=15)
    print("boot report sent to Discord")
except Exception as e:
    print(f"could not send Discord report: {e}")
PY
exit "$RC"
