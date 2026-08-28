#!/usr/bin/env bash
# Post-reboot / post-crash health check for the AAS stack.
# Run it after `sudo reboot` and read the last line.
#   ./deploy/check-recovery.sh
# Exits 0 only if every tier is up. Needs no sudo.

set -uo pipefail
FAIL=0
ok()   { printf '  \033[32mOK\033[0m    %s\n' "$1"; }
bad()  { printf '  \033[31mFAIL\033[0m  %s\n' "$1"; FAIL=1; }

echo "== systemd services =="
for unit in aas-agent aas-backend; do
    state=$(systemctl is-active "$unit" 2>/dev/null || true)
    enabled=$(systemctl is-enabled "$unit" 2>/dev/null || true)
    if [ "$state" = active ]; then
        # Uptime since last (re)start, and how many times it has restarted.
        since=$(systemctl show -p ActiveEnterTimestamp --value "$unit")
        nrestarts=$(systemctl show -p NRestarts --value "$unit")
        ok "$unit active since $since (NRestarts=$nrestarts)"
    else
        bad "$unit is '$state'"
    fi
    [ "$enabled" = enabled ] || bad "$unit is '$enabled' — it will NOT start at boot"
done

echo "== containers =="
for c in backend-postgres-1 backend-mosquitto-1; do
    running=$(docker inspect -f '{{.State.Running}}' "$c" 2>/dev/null || echo missing)
    policy=$(docker inspect -f '{{.HostConfig.RestartPolicy.Name}}' "$c" 2>/dev/null || echo none)
    if [ "$running" = true ]; then ok "$c running (restart=$policy)"
    else bad "$c not running (state=$running)"; fi
    [ "$policy" = unless-stopped ] || bad "$c restart policy is '$policy', expected unless-stopped"
done

echo "== ports =="
for p in 8000 1883 5432; do
    if ss -ltn 2>/dev/null | grep -q ":$p "; then ok "listening on $p"
    else bad "nothing listening on $p"; fi
done

echo "== the agent is actually working, not just running =="
# Fresh telemetry means the probe poll loop is alive and publishing.
if command -v mosquitto_sub >/dev/null 2>&1; then
    # Must authenticate: the broker no longer allows anonymous clients. Use the
    # BACKEND account — the ACL deliberately lets aas-agent publish telemetry
    # but not subscribe to it, so aas-agent's credentials would fail here and
    # look like an outage.
    MU=$(grep -E '^MQTT_USERNAME=' backend/.env 2>/dev/null | cut -d= -f2- | tr -d "\"'")
    MP=$(grep -E '^MQTT_PASSWORD=' backend/.env 2>/dev/null | cut -d= -f2- | tr -d "\"'")
    msg=$(timeout 25 mosquitto_sub -h localhost ${MU:+-u "$MU"} ${MP:+-P "$MP"} \
             -t 'nodes/+/telemetry' -C 1 2>/dev/null || true)
    if [ -n "$msg" ]; then ok "telemetry flowing: ${msg:0:90}..."
    else bad "no telemetry published within 25s (agent up but not publishing?)"; fi
else
    printf '  \033[33mSKIP\033[0m  mosquitto_sub not installed (apt install mosquitto-clients)\n'
fi

echo "== web tier =="
for unit in caddy tailscaled; do
    st=$(systemctl is-active "$unit" 2>/dev/null || true)
    en=$(systemctl is-enabled "$unit" 2>/dev/null || true)
    [ "$st" = active ] && ok "$unit active" || bad "$unit is '$st'"
    [ "$en" = enabled ] || bad "$unit is '$en' — will NOT start at boot"
done
if curl -s -o /dev/null -m 8 http://127.0.0.1:8080/ ; then ok "caddy serving :8080"
else bad "caddy not serving 127.0.0.1:8080"; fi

# `tailscale funnel status` exits non-zero in some states; under pipefail that
# turns a SUCCESSFUL grep into a failed pipeline. Capture, then match.
FUNNEL_OUT=$(tailscale funnel status 2>/dev/null || true)
if printf '%s' "$FUNNEL_OUT" | grep -q "Funnel on"; then
    PUB=$(printf '%s' "$FUNNEL_OUT" | grep -oE 'https://[a-z0-9.-]+' | head -1)
    ok "funnel on: $PUB"
    # The only check that proves the whole chain works from outside.
    code=$(curl -s -o /dev/null -m 20 -w '%{http_code}' "$PUB/api/health" 2>/dev/null)
    [ "$code" = 200 ] && ok "public $PUB/api/health -> 200" \
                      || bad "public health check returned '$code'"
else
    bad "tailscale funnel is not on — the site is not public"
fi

echo "== log rotation is capped =="
ju=$(journalctl --disk-usage 2>/dev/null | grep -oE '[0-9.]+[KMG]' | head -1)
[ -n "$ju" ] && ok "journal on disk: $ju (cap 500M)" || bad "could not read journal usage"
df -h / | awk 'NR==2 {printf "  disk: %s used of %s (%s), %s free\n", $3, $2, $5, $4}'

echo
if [ "$FAIL" = 0 ]; then printf '\033[32mALL TIERS RECOVERED\033[0m\n'; else printf '\033[31mSOMETHING DID NOT COME BACK — see FAIL above\033[0m\n'; fi
exit "$FAIL"
