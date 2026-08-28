# Deploying AAS

This system opens solenoid valves and runs pumps. A person who reaches its API
can flood a tree or empty a nutrient tank into one pot. Read §0 before
choosing where to put it.

## 0. Decide the exposure model first

**Recommended: do not put this on the open internet.** Nothing about the
workflow needs it. The dashboard is used by you and maybe an advisor; a phone
uploading a photo needs to reach the API, but "reachable by my phone" and
"reachable by the internet" are very different requirements.

| Option | Reachable by | Effort | Notes |
|---|---|---|---|
| **Tailscale / WireGuard** (recommended) | your devices only | low | No public port, no TLS cert to manage, no login page facing the world. The phone-photo workflow works on the tailnet. |
| **Cloudflare Tunnel + Access** | anyone you allow-list | medium | No inbound port either; Cloudflare authenticates before traffic reaches the Pi. Good if an advisor needs occasional access. |
| **Public domain + reverse proxy** | the entire internet | high | Everything in §4 becomes mandatory, and login is exposed to constant background scanning. Only choose this if you genuinely need it. |

The rest of this guide covers all three; §4 marks what is specific to the
public path.

## 1. Pre-flight

```bash
cd /home/natthanonphunak/Downloads/aas-v2-all-fluids_1/aas
git status --short          # confirm .gitignore is doing its job
git check-ignore backend/.env agent/config.yaml backend/mosquitto/passwd
```

All three must print. There are no commits yet, so nothing has leaked — but a
single `git add -A` without `.gitignore` would publish the Gemini key, the
Discord webhook, the JWT secret, and the agent's service-account password.

## 2. Secrets

### JWT signing key

Currently the shipped placeholder `change-me-before-any-deployment`. Anyone
holding a copy of this repo can forge an admin token until you change it.

```bash
python3 -c 'import secrets; print("JWT_SECRET=" + secrets.token_urlsafe(48))'
```

Put that in `backend/.env`, replacing the existing line. **Rotating it signs
everyone out** — existing tokens stop validating. Do it before you have users,
not after.

### MQTT credentials

```bash
./deploy/gen-mqtt-credentials.sh
```

Generates two independent accounts (`aas-agent`, `aas-backend`) from the OS
CSPRNG, hashes them into `backend/mosquitto/passwd`, and writes the plaintext
into `backend/.env` and `agent/config.yaml`. Nothing is printed and nothing
touches your shell history — see the comments in the script for why it avoids
`mosquitto_passwd -b`.

Then:

```bash
cd backend && docker compose up -d --force-recreate mosquitto
sudo systemctl restart aas-agent aas-backend
./deploy/verify-mqtt-auth.sh          # must print MQTT AUTH VERIFIED
```

### Where secrets live, and how to rotate

| Secret | Lives in | Rotate by |
|---|---|---|
| `JWT_SECRET` | `backend/.env` (600) | new value + restart backend; signs everyone out |
| MQTT passwords | `backend/.env`, `agent/config.yaml`, hashed in `mosquitto/passwd` | re-run `gen-mqtt-credentials.sh` |
| `rail-agent` account | `agent/config.yaml` `camera.password` | `POST /api/auth/admin-register`, then edit + restart agent |
| `GEMINI_API_KEY` | `backend/.env` | Google AI Studio console |

All are chmod 600 and gitignored. Back them up somewhere that is **not** the
repo — a password manager, not a second copy in the project directory.

> The `.env` already notes a previous key was hardcoded in `plant_api.py` and
> "must be treated as leaked". If that rotation never happened, do it now.

## 3. Production settings

In `backend/.env`:

```ini
ENVIRONMENT=production
CORS_ORIGINS=https://farm.example.com        # your ACTUAL dashboard origin
```

`ENVIRONMENT=production` makes the startup checks fatal instead of advisory.
The backend then **refuses to boot** on a placeholder JWT secret, a `*` or
localhost-only CORS list, a non-https origin, or missing MQTT credentials.
Verified: it exits with `refusing to start with N security problem(s)`.

On CORS specifically — it was never `*`. It is
`http://localhost:5173,http://localhost:3000`, i.e. development values. The
risk was a dashboard that cannot call its backend, not an open API. Set it to
the exact scheme+host+port the dashboard is served from.

## 4. TLS and the reverse proxy — public path only

Skip if you chose Tailscale or a Cloudflare Tunnel; both terminate TLS for you.

`aas-backend.service` binds `0.0.0.0:8000` in cleartext. **Never expose that
port directly** — JWTs would cross the network readable by anyone on the path.
Put a proxy in front. Caddy gets certificates automatically:

```caddyfile
farm.example.com {
    encode gzip
    root * /home/natthanonphunak/Downloads/aas-v2-all-fluids_1/aas/frontend/dist
    handle /api/* {
        reverse_proxy 127.0.0.1:8000
    }
    handle /ws {
        reverse_proxy 127.0.0.1:8000
    }
    handle /uploads/* {
        reverse_proxy 127.0.0.1:8000
    }
    handle {
        try_files {path} /index.html
        file_server
    }
}
```

Then bind uvicorn to loopback only — edit `ExecStart` in
`deploy/aas-backend.service` to `--host 127.0.0.1`, and
`sudo systemctl daemon-reload && sudo systemctl restart aas-backend`.

**The proxy must set `X-Forwarded-For`** (Caddy does by default). The login
rate limiter reads it to identify callers; without it every request looks like
`127.0.0.1` and per-IP throttling stops distinguishing anyone.

Firewall:

```bash
sudo ufw allow 22,80,443/tcp
sudo ufw enable
```

Ports 1883 (MQTT), 5432 (Postgres) and 8000 (uvicorn) must not be open.
`docker-compose.yml` now binds the first two to `127.0.0.1` explicitly —
important because **Docker writes its own iptables rules and a plain `ufw
deny 5432` does not stop a published container port.**

## 4a. No domain? Two free ways to be public

Both give a real, publicly reachable HTTPS URL with a valid certificate, from
behind home NAT, for free. Neither needs a domain or router access.

### Option A — Tailscale Funnel (recommended: the URL is stable)

You get `https://<machine>.<tailnet>.ts.net`. It stays the same across
reboots, which matters because the URL is baked into the frontend build and
into `CORS_ORIGINS`.

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
```

`up` prints a link — open it and sign in (Google/GitHub/email, free plan).
Then find your machine's public name:

```bash
tailscale status --json | grep -i dnsname
```

It looks like `pi-name.tailnet-name.ts.net.` — drop the trailing dot. That
hostname is what you feed to `go-public.sh` in §1.

Before Funnel will work, enable two things once in the Tailscale admin console
(https://login.tailscale.com/admin):
  * **DNS → MagicDNS**, and **HTTPS Certificates**
  * **Access controls** → allow the `funnel` node attribute for your tailnet

Then expose Caddy:

```bash
sudo tailscale funnel --bg 8080
sudo tailscale funnel status        # shows the public URL it is serving
```

> `funnel` is the public one. `tailscale serve` is the same thing restricted to
> your own devices — worth knowing, because swapping one word is how you make
> the site private again if you change your mind.

Funnel is a systemd service, so it comes back after a reboot on its own.

### Option B — Cloudflare Quick Tunnel (instant, but the URL changes)

No account, no domain, one command:

```bash
cloudflared tunnel --url http://127.0.0.1:8080
```

It prints a random `https://<words>.trycloudflare.com` URL that is live
immediately. Good for showing someone your site in the next five minutes.

The catch: **a new random URL every restart.** Since `VITE_API_URL` and
`CORS_ORIGINS` are set at build time, you would have to re-run `go-public.sh`
and rebuild each time. Fine for a demo, painful as a home.

### Which to use

Start with **A**. Use **B** for a quick look right now if you are impatient —
they do not conflict, and you can run B while you set up A.

Neither gives you Cloudflare's WAF or Access, which the domain path in §4b
does. If you later buy a domain, §4b is the upgrade, and nothing else in this
guide changes.

## 4b. Cloudflare Tunnel — the public path from behind home NAT

This Pi is on a home network (`192.168.88.170` behind `113.53.67.133`), so
there is no port to open that the internet can reach. A tunnel makes an
*outbound* connection to Cloudflare, and Cloudflare serves your domain — the
site is fully public, with real HTTPS, and your home IP is never exposed.

### What you need first

A domain name. Buy one anywhere (~$10/yr), then add it to Cloudflare (free
plan) and switch its nameservers to the two Cloudflare gives you. Propagation
takes minutes to a few hours. Everything below waits on that.

### Install

```bash
curl -L -o /tmp/cloudflared.deb \
  https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-arm64.deb
sudo dpkg -i /tmp/cloudflared.deb
cloudflared --version
```

### Create the tunnel

```bash
cloudflared tunnel login          # opens a browser; pick your domain
cloudflared tunnel create aas
cloudflared tunnel route dns aas farm.yourdomain.com
```

`login` writes a certificate to `~/.cloudflared/`; `create` writes a
credentials JSON file and prints a tunnel UUID. Both are secrets — they are
already covered by the `.gitignore` patterns, but do not copy them into the
repo.

### Configure it

`~/.cloudflared/config.yml`:

```yaml
tunnel: aas
credentials-file: /home/natthanonphunak/.cloudflared/<TUNNEL-UUID>.json

ingress:
  # Caddy on 8080 already routes /api, /ws and /uploads to the backend and
  # serves the dashboard for everything else, so the tunnel needs one rule.
  - hostname: farm.yourdomain.com
    service: http://127.0.0.1:8080
  - service: http_status:404
```

The dashboard is static files, so something has to serve them. Simplest:

```bash
sudo apt install -y caddy
```

`/etc/caddy/Caddyfile` — plain HTTP on loopback, because Cloudflare already
terminates TLS in front of it:

```caddyfile
:8080 {
    root * /home/natthanonphunak/Downloads/aas-v2-all-fluids_1/aas/frontend/dist
    try_files {path} /index.html
    file_server
}
```

```bash
sudo systemctl restart caddy
```

### Run it as a service, so it survives reboots

```bash
sudo cloudflared service install
sudo systemctl enable --now cloudflared
systemctl is-active cloudflared
```

Then visit `https://farm.yourdomain.com`. That is your site, live, on the
public internet, with a valid certificate.

### Two things to do right after it works

**Turn on Cloudflare's protection for the login page.** In the dashboard:
Security → WAF → add a rate-limiting rule on `/api/auth/login`. This stops
attacks at Cloudflare's edge, before they ever reach your Pi — the in-app
limiter is your second layer, not your first.

**Consider Cloudflare Access on the control routes.** Zero Trust → Access →
Applications, protecting `farm.yourdomain.com/api/nodes/*/dose` and
`/api/plants/*/fertilize`, allowing only your email. The dashboard stays
public; the buttons that move fluid require you to be signed in to Cloudflare
as well. This is the single highest-value thing you can add, because it puts
an identity check in front of the endpoints that actuate hardware.

## 5. Frontend

`VITE_API_URL` is baked in at build time, so it must be set when you build:

```bash
cd frontend
VITE_API_URL=https://farm.example.com npm run build   # or your tailnet URL
```

Serve `frontend/dist` from the proxy (the Caddyfile above does). If the API
and dashboard share an origin, CORS stops mattering for the browser — but keep
`CORS_ORIGINS` correct anyway, since the phone-photo flow may not.

## 6. Verify

```bash
./deploy/check-recovery.sh      # all tiers up after a reboot
./deploy/verify-mqtt-auth.sh    # broker rejects anonymous clients
```

Then by hand:

```bash
# login throttling: the 11th bad password must return 429
for i in $(seq 1 11); do
  curl -s -o /dev/null -w "%{http_code} " -X POST https://farm.example.com/api/auth/login \
    -d "username=nobody&password=wrong$i"
done; echo

# these must all FAIL from another machine
nmap -Pn -p 1883,5432,8000 <pi-ip>
```

## 7. What this hardening does not cover

Named plainly so you know the shape of what is left:

- **No TLS on MQTT.** Credentials cross loopback in cleartext, which is fine
  while both clients are on this Pi. A remote node later needs 8883 + certs.
- **No audit log of who dosed what.** Dose events are recorded, but not the
  authenticated user behind them.
- **Rate limiting is per-process and in memory.** Counters reset on restart,
  and `--workers N` would multiply every limit by N. Single worker only, or
  move it to Redis.
- **No 2FA, no password policy, no account lockout.** `RegisterIn` sets a
  minimum length and nothing else.
- **No automated backups.** Postgres holds all telemetry and analysis history
  on one SD card, and `pgdata` is a Docker volume on that same card.
- **Tank float interlocks are still absent** on all 10 tanks — a safety gap,
  not a security one, but it is the thing most likely to actually damage a
  tree while unattended.
