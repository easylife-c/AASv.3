# AAS v2 — Dashboard (Week 3)

React + Vite + Recharts. One WebSocket feeds the whole app; every control
round-trips to real hardware acks. Design language: a daylight instrument
panel — porcelain-sage surfaces, telemetry in IBM Plex Mono, and four
semantic colors drawn from the farm itself (leaf = healthy, water =
irrigation, clay = caution/tanks, signal = fault/stop).

The signature element is the **rail strip**, pinned under the top bar on
every view: a live schematic of the physical machine with the home dock,
one dock per node with its last-visit age, and the carriage animating to
wherever `rail/status` last reported it. Operators click a dock twice to
send the carriage there; a fault paints the strip red with recovery
instructions. Judges watch the real carriage and the schematic move together.

## Run it

```bash
cd frontend
cp .env.example .env        # VITE_API_URL, default http://localhost:8000
npm install
npm run dev                 # http://localhost:5173
```

Order of operations for the full stack:
1. `docker compose up -d` in `backend/` (Postgres + Mosquitto)
2. `uvicorn app.main:app --port 8000` in `backend/`
3. `python -m aas_agent.main` in `agent/` (mock mode is fine)
4. `npm run dev` here

First visit: use "Create the admin account" on the sign-in screen (works
exactly once, while the user table is empty).

## The five-minute demo script

1. Sign in → the rail strip shows the carriage at home, both nodes "not yet
   visited", event feed quiet.
2. Press **Start patrol** → watch the carriage move dock to dock; node cards
   fill with soil chemistry as each visit reports in; "rail data Xm old"
   badges start counting.
3. Open **Plants**, add a durian profile, pick deficiencies → **preview shows
   the exact mL** → confirm → the event feed and the response both show the
   agent's real delivered volumes.
4. Open **Analysis**, upload a leaf photo → Gemini's findings arrive as a
   pending card → approve against a plant profile → doses run. Point out to
   judges: the model never chose the dose size.
5. Kill the agent process → the top-bar badge flips to "agent offline", the
   rail strip explains that on-Pi irrigation continues autonomously →
   restart it → everything comes back, buffered telemetry backfills.

## Production build for the Pi

```bash
npm run build               # emits dist/
```

Serve `dist/` from anywhere (nginx, `python -m http.server`, or add a
StaticFiles mount to the FastAPI app) and set `VITE_API_URL` to the Pi's
address before building.
