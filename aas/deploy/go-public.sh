#!/usr/bin/env bash
# Prepare this install for public deployment. Run it once, before setting up
# the tunnel:
#
#   ./deploy/go-public.sh farm.yourdomain.com
#
# Does the four things that are easy to get wrong, in the order that matters.
# It does NOT expose anything — that is the tunnel's job, and it comes after.
# Safe to re-run.

set -euo pipefail
cd "$(dirname "$0")/.."

DOMAIN=${1:-}
if [ -z "$DOMAIN" ]; then
    echo "usage: $0 <your-domain>       e.g. $0 farm.example.com"
    echo "(the hostname you will point the Cloudflare tunnel at)"
    exit 1
fi
case "$DOMAIN" in
  http*|*/*) echo "give the bare hostname only, no https:// and no path"; exit 1;;
esac

ENV_FILE="backend/.env"
say() { printf '\n\033[1m== %s\033[0m\n' "$1"; }

say "1/4  JWT signing key"
if grep -q '^JWT_SECRET=change-me-before-any-deployment' "$ENV_FILE"; then
    NEW=$(python3 -c 'import secrets;print(secrets.token_urlsafe(48))')
    python3 - "$ENV_FILE" "$NEW" <<'PY'
import pathlib,re,sys
p,v = pathlib.Path(sys.argv[1]), sys.argv[2]
p.write_text(re.sub(r'^JWT_SECRET=.*$', f'JWT_SECRET={v}', p.read_text(), flags=re.M))
PY
    echo "   generated a new 64-character secret (not printed)"
    echo "   NOTE: this signs out any existing session. Log in again afterwards."
else
    echo "   already changed from the placeholder — left alone"
fi

say "2/4  MQTT broker credentials"
if [ -f backend/mosquitto/passwd ]; then
    echo "   backend/mosquitto/passwd exists — skipping."
    echo "   Re-run ./deploy/gen-mqtt-credentials.sh if you want fresh ones."
else
    ./deploy/gen-mqtt-credentials.sh
fi

say "3/4  Production settings"
python3 - "$ENV_FILE" "$DOMAIN" <<'PY'
import pathlib,re,sys
p,dom = pathlib.Path(sys.argv[1]), sys.argv[2]
s = p.read_text()
for key,val in (("ENVIRONMENT","production"), ("CORS_ORIGINS",f"https://{dom}")):
    pat = re.compile(rf"^#?\s*{key}=.*$", re.M)
    s = pat.sub(f"{key}={val}", s) if pat.search(s) else s + f"\n{key}={val}\n"
p.write_text(s)
PY
chmod 600 "$ENV_FILE"
echo "   ENVIRONMENT=production"
echo "   CORS_ORIGINS=https://$DOMAIN"
echo "   The backend will now REFUSE to start if anything above is still unsafe."

say "4/4  Frontend build"
# No VITE_API_URL: the dashboard uses relative URLs and talks to whatever
# origin it is served from. Caddy proxies /api, /ws and /uploads to the
# backend, so this build works at ANY public URL without rebuilding.
( cd frontend && npm run build >/dev/null 2>&1 )
echo "   built frontend/dist (same-origin — no hostname baked in)"

say "Bind the API to loopback"
# With a tunnel in front, uvicorn must not listen on the LAN any more.
if grep -q -- '--host 0.0.0.0' deploy/aas-backend.service; then
    sed -i 's/--host 0\.0\.0\.0/--host 127.0.0.1/' deploy/aas-backend.service
    echo "   deploy/aas-backend.service now binds 127.0.0.1"
    echo "   apply with:  sudo cp deploy/aas-backend.service /etc/systemd/system/ \\"
    echo "                && sudo systemctl daemon-reload && sudo systemctl restart aas-backend"
else
    echo "   already 127.0.0.1"
fi

cat <<DONE

------------------------------------------------------------------
Ready. Nothing is public yet — that is the next step, on purpose.

  1. sudo cp deploy/aas-backend.service /etc/systemd/system/
     sudo systemctl daemon-reload
     sudo systemctl restart aas-agent aas-backend

  2. Check the backend actually came up (it now refuses on bad config):
     systemctl is-active aas-backend
     journalctl -u aas-backend -n 30 --no-pager | grep -i security

  3. Set up the tunnel — see deploy/DEPLOY.md, "Cloudflare Tunnel".

  4. ./deploy/verify-mqtt-auth.sh
------------------------------------------------------------------
DONE
