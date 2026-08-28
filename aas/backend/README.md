# AAS v2 — Backend (Week 2)

FastAPI + PostgreSQL + MQTT bridge. Sits between the React dashboard (Week 3)
and the Pi agents. **The backend requests; the agent enforces** — nothing in
this tier can bypass the safety interlocks on the Pi.

## Run it

```bash
cd backend
docker compose up -d               # PostgreSQL 16 + Mosquitto (or install natively)
cp .env.example .env               # fill in GEMINI_API_KEY, FARM_LAT/LON, JWT_SECRET
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

Then start the agent from Week 1 (`cd ../agent && python -m aas_agent.main`) —
mock mode is fine. Open http://localhost:8000/docs for interactive API docs.

## First-run bootstrap

The **first** `POST /api/auth/register` creates an admin with no auth required;
after that, only admins can create accounts (`/api/auth/admin-register`).
Roles: `viewer` (read) < `operator` (can dose/approve) < `admin` (user admin).

```bash
curl -X POST localhost:8000/api/auth/register \
  -H 'Content-Type: application/json' \
  -d '{"username":"natthanon","password":"<pick-a-strong-one>"}'

TOKEN=$(curl -s -X POST localhost:8000/api/auth/login \
  -d 'username=natthanon&password=<pick-a-strong-one>' | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')
```

## Five-minute end-to-end test (no hardware)

```bash
AUTH="Authorization: Bearer $TOKEN"

curl -H "$AUTH" localhost:8000/api/nodes                       # node-1 appears once the agent connects
curl -H "$AUTH" "localhost:8000/api/nodes/node-1/live"         # latest telemetry + tanks + status
curl -H "$AUTH" "localhost:8000/api/nodes/node-1/telemetry?hours=1"

# register a plant (its dimensions are THE source for dose math)
curl -X POST -H "$AUTH" -H 'Content-Type: application/json' \
  localhost:8000/api/nodes/node-1/plants \
  -d '{"name":"D-01","species":"durian","height_cm":150,"width_cm":120,"growth_stage":"vegetative"}'

# preview then execute — watch the agent log run the mock pumps
curl -X POST -H "$AUTH" -H 'Content-Type: application/json' \
  localhost:8000/api/plants/1/fertilize/preview -d '{"plant_id":1,"deficiencies":["N","K"]}'
curl -X POST -H "$AUTH" -H 'Content-Type: application/json' \
  localhost:8000/api/plants/1/fertilize -d '{"plant_id":1,"deficiencies":["N","K"]}'
# the response includes the agent's REAL ack: requested_ml vs delivered_ml per pump

curl -H "$AUTH" localhost:8000/api/weather                     # forecast + skip-irrigation advisory
curl -X POST -H "$AUTH" localhost:8000/api/nodes/node-1/stop   # emergency stop
curl -X POST -H "$AUTH" localhost:8000/api/nodes/node-1/resume
```

Photo analysis (needs `GEMINI_API_KEY` in `.env`):

```bash
curl -X POST -H "$AUTH" localhost:8000/api/nodes/node-1/analyze \
  -F file=@leaf.jpg -F plant_id=1
# review pending cards: GET /api/nodes/node-1/analyses
# a HUMAN then approves or rejects:
curl -X POST -H "$AUTH" -H 'Content-Type: application/json' \
  localhost:8000/api/analyses/1/approve -d '{"plant_id":1}'
```

Gemini reports species/deficiencies/diseases only — it is structurally unable
to influence dose size, because dimensions come from the plant profile and the
agent re-validates and clamps everything anyway.

## Live updates

`ws://localhost:8000/ws` — read-only WebSocket. On connect you receive an
`init` snapshot, then a stream of `telemetry` / `tanks` / `status` / `event`
messages exactly as the MQTT bridge sees them. Control is REST-only (JWT).

## Architecture notes for the judges

- Kill this backend mid-demo: the agent keeps irrigating and buffers telemetry
  to SQLite, then backfills (`backfilled: true` rows) when you restart it.
- Kill the internet: `/api/weather` serves its cache, then degrades to an
  explicit "using sensor rules only" advisory. Nothing else notices.
- Every command carries an idempotency key end to end — an HTTP retry can
  never double-dose a plant.
