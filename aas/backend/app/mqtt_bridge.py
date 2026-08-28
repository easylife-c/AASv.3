"""MQTT <-> web bridge. The backend's window onto the farm.

Responsibilities:
  - subscribe nodes/# and persist telemetry + events to PostgreSQL
  - keep an in-memory 'latest' cache (telemetry, tanks, status) per node
  - fan every update out to dashboard WebSockets
  - publish commands with a generated idempotency key, and resolve a Future
    when the matching cmd_ack (key echo) comes back — so HTTP endpoints can
    optionally wait for real hardware confirmation
  - forward alarms and refused doses to Discord

The bridge is read/write glue only. If it dies, the agent keeps the plants
alive; the dashboard just goes quiet.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone

from sqlalchemy import select

from .config import Settings
from .db import SessionLocal
from .models import Event, Node, Telemetry
from .services.discord import DiscordNotifier
from .ws import manager

log = logging.getLogger(__name__)


class MqttBridge:
    def __init__(self, settings: Settings, notifier: DiscordNotifier):
        self._s = settings
        self._notifier = notifier
        self._client = None
        self._task: asyncio.Task | None = None
        self.connected = False
        self.latest: dict[str, dict] = {}       # node_id -> last telemetry
        self.tanks: dict[str, dict] = {}        # node_id -> {"N": ml, ...}
        self.status: dict[str, str] = {}        # node_id -> online/offline (mirrors agent/status)
        self.rail_status: dict | None = None    # last rail/status payload
        self._acks: dict[str, asyncio.Future] = {}

    # ---- lifecycle -----------------------------------------------------------
    def start(self) -> None:
        self._task = asyncio.get_event_loop().create_task(self._run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()

    async def _run(self) -> None:
        import aiomqtt

        backoff = 1.0
        while True:
            try:
                async with aiomqtt.Client(
                    hostname=self._s.mqtt_host, port=self._s.mqtt_port,
                    username=self._s.mqtt_username, password=self._s.mqtt_password,
                    keepalive=30,
                ) as client:
                    self._client = client
                    self.connected = True
                    backoff = 1.0
                    log.info("bridge connected to MQTT %s:%s",
                             self._s.mqtt_host, self._s.mqtt_port)
                    await client.subscribe("nodes/#", qos=1)
                    await client.subscribe("agent/status", qos=1)
                    await client.subscribe("rail/#", qos=1)
                    async for message in client.messages:
                        try:
                            await self._handle(str(message.topic),
                                               bytes(message.payload))
                        except Exception:
                            log.exception("failed handling %s", message.topic)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.connected = False
                self._client = None
                log.warning("bridge MQTT down (%s) — retry in %.0fs", exc, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)

    # ---- inbound -------------------------------------------------------------
    async def _handle(self, topic: str, payload: bytes) -> None:
        parts = topic.split("/")
        if not parts:
            return

        text = payload.decode("utf-8", errors="replace")
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            data = text  # agent/status is a plain string, not JSON

        if parts[0] == "agent" and len(parts) == 2 and parts[1] == "status":
            # v2 agent is one process for the whole farm — one status topic
            # covers every configured node and the rail together.
            await self._handle_agent_status(data == "online")
            return

        if parts[0] == "rail" and len(parts) == 2:
            await self._handle_rail(parts[1], data)
            return

        if parts[0] != "nodes" or len(parts) < 3:
            return
        node_id, leaf = parts[1], parts[2]
        if leaf == "cmd":          # our own outbound commands echoing back
            return

        if leaf == "telemetry" and isinstance(data, dict):
            self.latest[node_id] = data
            await self._store_telemetry(node_id, data)
            await manager.broadcast({"type": "telemetry", "node": node_id,
                                     "data": data})

        elif leaf == "tanks" and isinstance(data, dict):
            self.tanks[node_id] = data
            await manager.broadcast({"type": "tanks", "node": node_id,
                                     "data": data})

        elif leaf == "events" and isinstance(data, dict):
            await self._store_event(node_id, data)
            await manager.broadcast({"type": "event", "node": node_id,
                                     "data": data})
            await self._react_to_event(node_id, data)

    async def _handle_agent_status(self, online: bool) -> None:
        """One Pi process backs every node; if it drops, every node it owns
        goes offline together — reflect that rather than guessing per node."""
        async with SessionLocal() as session:
            nodes = (await session.execute(select(Node))).scalars().all()
            for node in nodes:
                node.online = online
                if online:
                    node.last_seen = datetime.now(timezone.utc)
            await session.commit()
        for node_id in list(self.status):
            self.status[node_id] = "online" if online else "offline"
        await manager.broadcast({"type": "agent_status", "online": online})
        if not online:
            await self._notifier.notify("⚠️ Agent went OFFLINE — every node and the rail are unreachable")

    async def _handle_rail(self, leaf: str, data) -> None:
        if leaf == "status" and isinstance(data, dict):
            self.rail_status = data
            await manager.broadcast({"type": "rail_status", "data": data})
        elif leaf == "events" and isinstance(data, dict):
            await self._store_event("rail", data)
            await manager.broadcast({"type": "rail_event", "data": data})
            if data.get("type") == "alarm":
                await self._notifier.notify(
                    f"🚨 RAIL ALARM: {data.get('code')} — {data.get('detail')}")
            elif data.get("type") == "cmd_error":
                await self._notifier.notify(
                    f"❌ Rail command `{data.get('action')}` failed: {data.get('error')}")

    async def _react_to_event(self, node_id: str, ev: dict) -> None:
        # resolve pending ack futures by echoed key
        if ev.get("type") == "cmd_ack":
            key = ev.get("key")
            fut = self._acks.pop(key, None) if key else None
            if fut and not fut.done():
                fut.set_result(ev)

        # human-attention events -> Discord
        if ev.get("type") == "alarm":
            await self._notifier.notify(
                f"🚨 ALARM on `{node_id}`: {ev.get('code')} — {ev.get('detail')}")
        elif ev.get("type") == "dose_result" and not ev.get("ok"):
            await self._notifier.notify(
                f"❌ Dose refused on `{node_id}`: pump {ev.get('pump')} "
                f"({ev.get('refused_by')})")
        elif ev.get("type") == "emergency_stop":
            await self._notifier.notify(f"🛑 EMERGENCY STOP on `{node_id}`")

    # ---- outbound commands ----------------------------------------------------
    async def send_command(self, node_id: str, action: str, payload: dict,
                           wait_sec: float | None = None) -> dict:
        """Publish a command with a fresh idempotency key. If wait_sec is set,
        block until the agent's ack (or timeout). Raises RuntimeError when the
        broker is unreachable — callers turn that into HTTP 503."""
        if self._client is None or not self.connected:
            raise RuntimeError("MQTT broker unreachable")

        key = uuid.uuid4().hex
        payload = {**payload, "key": key}
        fut: asyncio.Future = asyncio.get_event_loop().create_future()
        self._acks[key] = fut
        await self._client.publish(f"nodes/{node_id}/cmd/{action}",
                                   json.dumps(payload), qos=1)
        if wait_sec is None:
            return {"key": key, "status": "sent", "ack": None}
        try:
            ack = await asyncio.wait_for(fut, timeout=wait_sec)
            return {"key": key, "status": "acked", "ack": ack}
        except asyncio.TimeoutError:
            self._acks.pop(key, None)
            return {"key": key, "status": "timeout", "ack": None}

    async def send_rail_command(self, action: str, payload: dict | None = None) -> dict:
        """Publish a rail command. No ack future: the rail acknowledges by
        state transitions on rail/status (motion is a process, not a one-shot
        result), which the dashboard already receives over WebSocket."""
        if self._client is None or not self.connected:
            raise RuntimeError("MQTT broker unreachable")
        await self._client.publish(f"rail/cmd/{action}",
                                   json.dumps(payload or {}), qos=1)
        return {"sent": True, "action": action}

    # ---- persistence ---------------------------------------------------------
    async def _store_telemetry(self, node_id: str, d: dict) -> None:
        # v2 payload: {"ts":..., "moisture_dry": bool, "rail_age_sec": float|null,
        # "rail": {"soil":{...},"air":{...},"lux":...,"power":{...}} | null}
        # rail is null until the carriage has visited this node at least once.
        rail = d.get("rail") or {}
        soil = rail.get("soil") or {}
        air = rail.get("air") or {}
        power = rail.get("power") or {}
        ts = datetime.fromtimestamp(d.get("ts", 0) or 0, tz=timezone.utc) \
            if d.get("ts") else datetime.now(timezone.utc)
        row = Telemetry(
            node_id=node_id, ts=ts, backfilled=bool(d.get("backfilled")),
            moisture_dry=d.get("moisture_dry"), rail_age_sec=d.get("rail_age_sec"),
            vpd_kpa=d.get("vpd_kpa"),
            soil_moist=soil.get("moist"), soil_temp=soil.get("temp"),
            soil_ec=soil.get("ec"), soil_ph=soil.get("ph"),
            soil_n=soil.get("n"), soil_p=soil.get("p"), soil_k=soil.get("k"),
            air_temp=air.get("temp"), air_rh=air.get("rh"),
            lux=rail.get("lux"), power_v=power.get("v"),
            power_i_ma=power.get("i_ma"),
        )
        async with SessionLocal() as session:
            session.add(row)
            # touch node liveness on telemetry too
            node = await session.get(Node, node_id)
            if node is None:
                session.add(Node(id=node_id, name=node_id, online=True,
                                 last_seen=ts))
            else:
                node.last_seen = ts
            await session.commit()

    async def _store_event(self, node_id: str, ev: dict) -> None:
        async with SessionLocal() as session:
            session.add(Event(node_id=node_id, type=str(ev.get("type", "unknown")),
                              payload=ev))
            await session.commit()


bridge: MqttBridge | None = None  # set in main.lifespan


def get_bridge() -> MqttBridge:
    if bridge is None:
        raise RuntimeError("bridge not initialized")
    return bridge
