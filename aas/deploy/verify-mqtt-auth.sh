#!/usr/bin/env bash
# Prove the broker actually rejects anonymous clients — the whole point of the
# change. Run after gen-mqtt-credentials.sh and a broker restart.
#   ./deploy/verify-mqtt-auth.sh
set -uo pipefail
cd "$(dirname "$0")/.."
HOST=${1:-localhost}
FAIL=0
ok()  { printf '  \033[32mOK\033[0m    %s\n' "$1"; }
bad() { printf '  \033[31mFAIL\033[0m  %s\n' "$1"; FAIL=1; }

command -v mosquitto_pub >/dev/null || { echo "need mosquitto-clients: sudo apt install mosquitto-clients"; exit 1; }

echo "== anonymous access must be REFUSED =="
if mosquitto_pub -h "$HOST" -t 'nodes/node-1/cmd/dose' -m '{"fluid":"water","ml":1}' -q 1 2>/dev/null; then
    bad "anonymous publish to nodes/node-1/cmd/dose SUCCEEDED — pumps are reachable unauthenticated"
else
    ok "anonymous publish refused"
fi
if timeout 5 mosquitto_sub -h "$HOST" -t 'nodes/+/telemetry' -C 1 >/dev/null 2>&1; then
    bad "anonymous subscribe SUCCEEDED — telemetry readable unauthenticated"
else
    ok "anonymous subscribe refused"
fi

echo "== the real credentials must WORK =="
AGENT_PW=$(python3 -c "
import re,sys
s=open('agent/config.yaml').read()
m=re.search(r'^mqtt:\n(?:[ \t]+.*\n)+', s, re.M)
print(re.search(r'password:\s*(\S+)', m.group(0)).group(1) if m else '')" 2>/dev/null)
if [ -z "$AGENT_PW" ] || [ "$AGENT_PW" = "null" ]; then
    bad "no MQTT password in agent/config.yaml — run deploy/gen-mqtt-credentials.sh"
else
    if timeout 5 mosquitto_sub -h "$HOST" -u aas-agent -P "$AGENT_PW" \
         -t 'nodes/+/telemetry' -C 1 >/dev/null 2>&1; then
        ok "aas-agent credentials accepted and telemetry flowing"
    else
        bad "aas-agent credentials REJECTED (or no telemetry within 5s)"
    fi
fi

echo "== ACL: the agent must not be able to issue commands to itself =="
if mosquitto_pub -h "$HOST" -u aas-agent -P "$AGENT_PW" \
     -t 'nodes/node-1/cmd/dose' -m '{}' -q 1 2>/dev/null; then
    bad "aas-agent could PUBLISH a dose command — ACL not applied"
else
    ok "aas-agent refused write to nodes/+/cmd/+ (ACL working)"
fi

echo "== the port must not be world-reachable =="
if ss -ltn 2>/dev/null | grep -qE '0\.0\.0\.0:1883|\*:1883'; then
    bad "1883 is bound to 0.0.0.0 — reachable from the network. Bind 127.0.0.1 in docker-compose.yml"
else
    ok "1883 is not bound to 0.0.0.0"
fi

echo
[ "$FAIL" = 0 ] && printf '\033[32mMQTT AUTH VERIFIED\033[0m\n' || printf '\033[31mMQTT HARDENING INCOMPLETE\033[0m\n'
exit "$FAIL"
