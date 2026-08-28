# Unattended operation — surviving crashes, power cuts, and reboots

Four tiers have to come back on their own. They do not all come back the same
way, and one of them was not covered at all before this:

| Tier | How it runs | Survives via |
|---|---|---|
| Agent (pumps, valves, probe) | venv + systemd | `aas-agent.service`, `Restart=always` |
| Backend API + MQTT bridge | venv + systemd | `aas-backend.service`, `Restart=always` |
| PostgreSQL | Docker | `restart: unless-stopped` |
| Mosquitto broker | Docker | `restart: unless-stopped` |

> **The backend is not in docker-compose.yml.** Compose only brings up the
> database and the broker; the API runs from `backend/.venv` via uvicorn. So
> "compose has a restart policy" was never enough to make the backend survive
> a reboot — that is what `aas-backend.service` is for.

## Install

```bash
sudo cp deploy/aas-agent.service deploy/aas-backend.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now aas-agent aas-backend

sudo mkdir -p /etc/systemd/journald.conf.d
sudo cp deploy/journald-aas.conf /etc/systemd/journald.conf.d/10-aas.conf
sudo systemctl restart systemd-journald

sudo cp deploy/logrotate-aas /etc/logrotate.d/aas

# Containers: editing docker-compose.yml does NOT change containers that
# already exist. They must be recreated to pick up the restart policy.
cd backend && docker compose up -d
```

**Verify the policy actually took** — this is the step people skip:

```bash
docker inspect -f '{{.Name}} {{.HostConfig.RestartPolicy.Name}}' \
  backend-postgres-1 backend-mosquitto-1
# want: unless-stopped, NOT 'no'
```

If they still say `no`, they were not recreated. Either `docker compose up -d
--force-recreate`, or patch them in place with
`docker update --restart=unless-stopped backend-postgres-1 backend-mosquitto-1`.

Then, once:

```bash
./deploy/check-recovery.sh      # expect ALL TIERS RECOVERED
```

## Test 1 — simulated crash (the agent)

`SIGKILL` is the honest test. It cannot be caught, so no cleanup runs — the
process simply ceases, exactly like an OOM kill or a hard fault.

```bash
systemctl show -p NRestarts --value aas-agent      # note the number
sudo systemctl kill -s KILL aas-agent              # hard kill

sleep 8
systemctl is-active aas-agent                      # want: active
systemctl show -p NRestarts --value aas-agent      # want: previous + 1
journalctl -u aas-agent -n 20 --no-pager           # want a fresh 'agent up' line
```

Watch it happen live in a second terminal with
`journalctl -u aas-agent -f`.

What you should see: the unit dies, systemd waits `RestartSec=5`, starts it
again, and the log shows `agent up — nodes=[...] probe_poll=node-1 air=on`.

Verified in mock mode while writing this: after a `kill -9` mid-run, the
restarted agent opened its SQLite store with `PRAGMA integrity_check` = `ok`,
tank levels intact, and 37 buffered telemetry rows still queued for backfill.
The WAL journal is what makes that safe.

**Also test the graceful path**, because it is a different code path:

```bash
sudo systemctl restart aas-agent
journalctl -u aas-agent -n 40 --no-pager | grep -E "shutting down|EMERGENCY STOP"
```

`SIGTERM` is trapped in `main.py` and runs the real teardown — emergency stop
per node, every valve closed, every pump stopped, GPIO released. Measured at
0.15 s, well inside `TimeoutStopSec=90`.

> Why the timeout is generous: if it expires, systemd escalates to SIGKILL and
> that teardown is skipped, potentially leaving a relay energised. The 90 s is
> headroom for an in-flight photo upload, not an expectation.

## Test 2 — simulated crash (the containers)

```bash
docker kill backend-mosquitto-1
sleep 10
docker ps --filter name=mosquitto     # want: Up (a few seconds)
```

While the broker is down, check the agent did **not** die with it — that is
deliberate, and it is why `aas-agent.service` has no `Requires=docker.service`:

```bash
systemctl is-active aas-agent                       # still: active
journalctl -u aas-agent -n 30 --no-pager | grep -i "buffer\|reconnect"
```

The agent keeps irrigating and buffers telemetry to SQLite, then backfills
rows tagged `backfilled: true` on reconnect.

## Test 3 — reboot (the one that matters)

The only true test of power-loss recovery. `enable` is what makes this work,
not `start` — a service can be running now and still be absent after a reboot.

```bash
systemctl is-enabled aas-agent aas-backend    # BOTH must say 'enabled' first
sudo reboot
```

After it comes back up:

```bash
./deploy/check-recovery.sh
```

That checks all four tiers, both restart policies, all three ports, and — the
part that matters — that telemetry is actually *flowing*, not merely that
processes exist. A running agent that has stopped publishing looks identical
to a healthy one in `systemctl status`.

For a closer approximation of a real power cut, pull the plug rather than
running `reboot`: an unclean shutdown also exercises SQLite WAL recovery and
the Postgres crash recovery that a tidy reboot never touches.

```bash
journalctl -b -u aas-agent --no-pager | head -30   # this boot's startup log
journalctl -b -1 -u aas-agent --no-pager | tail -30  # the previous boot's death
```

`journalctl -b -1` is how you read what happened *before* the power went — it
needs `Storage=persistent`, which `journald-aas.conf` sets.

## Log rotation

Three log sinks, three different mechanisms. logrotate only owns one of them:

| Source | Mechanism | Cap |
|---|---|---|
| `aas-agent`, `aas-backend` | journald (`journald-aas.conf`) | 500 MB total, 3 months |
| postgres, mosquitto containers | Docker json-file driver (compose) | 30 MB each |
| hand-run `> agent.log` files | logrotate (`logrotate-aas`) | 8 weeks, 20 MB |

Because both services log to the journal, **journald is their rotation** —
logrotate never sees them. The logrotate config exists for the debugging case
where you run the agent by hand and redirect output to a file; `missingok`
makes it a no-op otherwise.

Checks:

```bash
journalctl --disk-usage                             # want: under 500M
journalctl --verify                                 # journal integrity
docker inspect -f '{{.HostConfig.LogConfig.Config}}' backend-postgres-1
sudo logrotate -d /etc/logrotate.d/aas              # dry run, no changes
```

> At the time of writing the journal was **583.8 MB**, already above the
> 500 MB cap. Applying `journald-aas.conf` and restarting journald reclaims
> the excess immediately — expect `journalctl --disk-usage` to drop.

## Two disk risks that are not logs

Root is 29 GB and **73% full (7.6 GB free)**, so this is worth knowing about
before it becomes an outage. Neither is addressed by the configs above:

1. **Postgres telemetry has no retention.** The bridge inserts a row per node
   per telemetry publish — ~11,500 rows/day at 2 nodes — and nothing ever
   deletes them. This is the fastest long-term grower.
2. **Photo archive has no pruning.** `camera.keep_originals: true` writes
   full-res originals under `agent/data/photos/` forever. Currently only 528 KB
   across 2 files, and much slower now that capture is on-demand rather than
   once per rail visit — but still unbounded.

The agent's own SQLite is fine: the telemetry buffer is capped at 10,000 rows
and idempotency keys are pruned after 2 days.

I did **not** add a retention job for either — deleting your measurement
history is your call, not mine. When you want one, a monthly systemd timer
running `DELETE FROM telemetry WHERE ts < now() - interval '6 months'` plus a
`find agent/data/photos -mtime +180 -delete` is the whole of it. Say the word
and I will write it.

## Things worth hardening later

- The project lives under `/home/natthanonphunak/Downloads/`. It works, and
  both units use that path, but `Downloads` is a directory people clean out.
  Moving to `/srv/aas` (and updating `WorkingDirectory`/`ExecStart`) would be
  a real reliability win.
- `agent/.venv` gets `lgpio` from two hand-made symlinks, not from
  `requirements.txt`. If that venv is ever rebuilt, the service will start
  fine and then fail on the first GPIO claim. See the project memory note.
- `mosquitto.conf` still has `allow_anonymous true`, and `aas-backend.service`
  binds `0.0.0.0` so a phone can post photos. Fine on a trusted LAN; do not
  port-forward either.
