#!/usr/bin/env bash
# Build the dashboard and publish it where Caddy can actually read it.
#
#   sudo ./deploy/publish-frontend.sh
#
# Caddy runs as its own user and cannot enter /home/natthanonphunak (mode 750),
# so the build is copied to /var/www/aas. Re-run this after every frontend
# change — the site serves the copy, not your working tree.
set -euo pipefail
cd "$(dirname "$0")/.."

[ "$(id -u)" -eq 0 ] || { echo "needs root (writes /var/www): sudo $0"; exit 1; }

BUILD_USER=${SUDO_USER:-natthanonphunak}
echo "== building as $BUILD_USER =="
# No VITE_API_URL: the dashboard uses relative URLs, so this build works at
# any public hostname without rebuilding.
sudo -u "$BUILD_USER" bash -c 'cd frontend && npm run build'

# Regression guard. frontend/.env is auto-loaded by Vite on every build and
# silently wins over the source, which is exactly how a published dashboard
# ended up calling http://localhost:8000 from a public https:// page and
# failing with "Failed to fetch". Catch it here rather than in a browser.
echo "== checking the build is same-origin =="
if grep -rqo -F "localhost:8000" frontend/dist/assets/*.js 2>/dev/null; then
    echo
    echo "  REFUSING TO PUBLISH: the bundle has a hardcoded http://localhost:8000."
    echo "  Something set VITE_API_URL at build time. Check frontend/.env —"
    echo "  it must NOT set VITE_API_URL unless the API is on another origin."
    exit 1
fi
echo "  no hardcoded backend origin — good"

echo "== publishing to /var/www/aas =="
mkdir -p /var/www/aas
rm -rf /var/www/aas/*
cp -r frontend/dist/* /var/www/aas/
chown -R caddy:caddy /var/www/aas 2>/dev/null || chown -R www-data:www-data /var/www/aas
chmod -R a+rX /var/www/aas

echo "== reloading caddy =="
cp deploy/Caddyfile /etc/caddy/Caddyfile
systemctl reload caddy || systemctl restart caddy

sleep 1
CODE=$(curl -s -o /dev/null -m 5 -w "%{http_code}" http://127.0.0.1:8080/)
SIZE=$(curl -s -m 5 http://127.0.0.1:8080/ | wc -c)
echo
echo "  http://127.0.0.1:8080/  -> HTTP $CODE, $SIZE bytes"
[ "$SIZE" -gt 100 ] && echo "  dashboard is being served." \
                    || echo "  STILL EMPTY — check: journalctl -u caddy -n 20"
