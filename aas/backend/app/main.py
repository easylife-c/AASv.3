"""AAS v2 backend entrypoint.

Run:  cd backend && uvicorn app.main:app --reload --port 8000
Docs: http://localhost:8000/docs   (interactive OpenAPI — great for judges)

Lifespan wiring:
  - create tables (create_all — right-sized for a competition project)
  - start the MQTT bridge (telemetry/events -> DB + WebSocket fan-out)
  - build the weather service (cached Open-Meteo client)
On shutdown the bridge task is cancelled; the agent on the Pi is unaffected.
"""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from . import mqtt_bridge as mb
from .config import check_production_readiness, get_settings
from .db import init_db
from .mqtt_bridge import MqttBridge
from .routers import (analysis, assistant, auth, control, nodes, rail,
                      weather)
from .services.discord import DiscordNotifier
from .services.weather import WeatherService
from .ws import manager

log = logging.getLogger("aas.backend")


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")

    # Settings that are harmless on a laptop and dangerous on the internet.
    # Fatal under ENVIRONMENT=production so a misconfigured deploy fails at
    # boot — loudly, in the log, before anything is exposed — rather than
    # coming up and quietly accepting forged admin tokens.
    problems = check_production_readiness(s)
    if problems:
        for pr in problems:
            log.error("SECURITY: %s", pr)
        if s.is_production:
            raise RuntimeError(
                f"refusing to start with {len(problems)} security problem(s) "
                "while ENVIRONMENT=production — see the SECURITY lines above")
        log.warning("continuing because ENVIRONMENT=%s (not production). "
                    "Set ENVIRONMENT=production before exposing this.", s.environment)

    await init_db()
    os.makedirs(s.upload_dir, exist_ok=True)

    notifier = DiscordNotifier(s.discord_webhook_url)
    mb.bridge = MqttBridge(s, notifier)
    mb.bridge.start()
    app.state.weather = WeatherService(s.farm_lat, s.farm_lon,
                                       s.rain_skip_threshold_pct)
    log.info("backend up — API docs at /docs")
    yield
    await mb.bridge.stop()


app = FastAPI(title="AAS v2", version="2.0.0", lifespan=lifespan)

settings = get_settings()
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Analysis photos: DB stores the filename, clients fetch /uploads/<filename>.
os.makedirs(settings.upload_dir, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=settings.upload_dir), name="uploads")

app.include_router(auth.router)
app.include_router(nodes.router)
app.include_router(control.router)
app.include_router(analysis.router)
app.include_router(weather.router)
app.include_router(rail.router)
app.include_router(assistant.router)


@app.get("/api/health")
async def health():
    b = mb.bridge
    return {
        "ok": True,
        "mqtt_connected": bool(b and b.connected),
        "nodes_online": [n for n, st in (b.status.items() if b else [])
                         if st == "online"],
    }


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    """Live feed for the dashboard. Read-only: the socket carries telemetry,
    tank, status, and event pushes; all control goes through authenticated
    REST. On connect the client gets a snapshot so the first paint is instant.
    """
    await manager.connect(ws)
    try:
        b = mb.bridge
        if b is not None:
            await ws.send_json({
                "type": "init",
                "rail": b.rail_status,
                "mqtt_connected": b.connected,
                "nodes": {
                    nid: {
                        "status": b.status.get(nid, "unknown"),
                        "telemetry": b.latest.get(nid),
                        "tanks": b.tanks.get(nid, {}),
                    }
                    for nid in set(b.status) | set(b.latest) | set(b.tanks)
                },
            })
        while True:
            await ws.receive_text()  # keepalive/pings; content ignored
    except WebSocketDisconnect:
        pass
    finally:
        await manager.disconnect(ws)
