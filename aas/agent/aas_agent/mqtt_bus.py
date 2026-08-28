"""MQTT connection — one client for the whole farm (all nodes + the rail).

v2 change: previously one MqttBus per node process; now one process, one
client, multiple topic namespaces. MQTT allows only one last-will topic per
client, so node-level "online/offline" collapses into a single agent/status
— true to the hardware, since one Pi process failing takes every node and
the rail down together. See docs/PROTOCOL.md for the full topic table.

Design rules unchanged from Week 1:
  - Telemetry is buffered locally (via Store) if the broker is down; nothing
    here can block automation.
  - Per-node commands get a cmd_ack on that node's events topic, echoing the
    idempotency key. Rail commands only get an ack on error — success is
    conveyed by rail/status transitions instead, since motion is a process,
    not a one-shot result.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Awaitable, Callable

from .config import MqttCfg
from .store import Store

log = logging.getLogger(__name__)

NodeHandler = Callable[[str, dict], Awaitable[dict | None]]
RailHandler = Callable[[dict], Awaitable[dict | None]]


class MqttBus:
    def __init__(self, cfg: MqttCfg, store: Store):
        self._cfg = cfg
        self._store = store
        self._node_handlers: dict[str, NodeHandler] = {}
        self._rail_handlers: dict[str, RailHandler] = {}
        self._client = None
        self._connected = asyncio.Event()
        self._task: asyncio.Task | None = None

    def register_node(self, action: str, handler: NodeHandler) -> None:
        self._node_handlers[action] = handler

    def register_rail(self, action: str, handler: RailHandler) -> None:
        self._rail_handlers[action] = handler

    def start(self) -> None:
        self._task = asyncio.get_event_loop().create_task(self._run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()

    async def _run(self) -> None:
        import aiomqtt

        will = aiomqtt.Will("agent/status", payload="offline", qos=1, retain=True)
        backoff = 1.0
        while True:
            try:
                async with aiomqtt.Client(
                    hostname=self._cfg.host, port=self._cfg.port,
                    username=self._cfg.username, password=self._cfg.password,
                    will=will, keepalive=30,
                ) as client:
                    self._client = client
                    self._connected.set()
                    backoff = 1.0
                    log.info("MQTT connected to %s:%s", self._cfg.host, self._cfg.port)

                    await client.publish("agent/status", "online", qos=1, retain=True)
                    await client.subscribe("nodes/+/cmd/+", qos=1)
                    await client.subscribe("rail/cmd/+", qos=1)
                    asyncio.get_event_loop().create_task(self._drain_buffer())

                    async for message in client.messages:
                        await self._dispatch(str(message.topic), bytes(message.payload))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._connected.clear()
                self._client = None
                log.warning("MQTT down (%s) — reconnect in %.0fs; telemetry "
                          "buffering locally, automation unaffected", exc, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60.0)

    # ---- publishing ---------------------------------------------------------
    async def _publish(self, topic: str, payload: dict, retain: bool,
                       buffer_if_down: bool) -> None:
        if self._client is not None and self._connected.is_set():
            try:
                await self._client.publish(topic, json.dumps(payload), qos=1, retain=retain)
                return
            except Exception:
                log.warning("publish failed, buffering %s", topic)
        if buffer_if_down:
            self._store.buffer_put(topic, payload)

    async def publish_node(self, node_id: str, suffix: str, payload: dict,
                           retain: bool = False, buffer_if_down: bool = True) -> None:
        await self._publish(f"nodes/{node_id}/{suffix}", payload, retain, buffer_if_down)

    async def publish_rail(self, suffix: str, payload: dict,
                           retain: bool = False, buffer_if_down: bool = True) -> None:
        await self._publish(f"rail/{suffix}", payload, retain, buffer_if_down)

    async def _drain_buffer(self) -> None:
        while self._connected.is_set():
            rows = self._store.buffer_take(limit=100)
            if not rows:
                return
            done: list[int] = []
            for row_id, topic, payload in rows:
                try:
                    payload["backfilled"] = True
                    await self._client.publish(topic, json.dumps(payload), qos=1)
                    done.append(row_id)
                except Exception:
                    break
            self._store.buffer_delete(done)
            if len(done) < len(rows):
                return
            await asyncio.sleep(0.2)

    # ---- command dispatch ------------------------------------------------------
    async def _dispatch(self, topic: str, payload_bytes: bytes) -> None:
        parts = topic.split("/")
        try:
            payload = json.loads(payload_bytes.decode("utf-8")) if payload_bytes else {}
            bad_json = False
        except json.JSONDecodeError:
            payload = {}
            bad_json = True

        if len(parts) == 4 and parts[0] == "nodes" and parts[2] == "cmd":
            await self._dispatch_node(parts[1], parts[3], payload, bad_json)
        elif len(parts) == 3 and parts[0] == "rail" and parts[1] == "cmd":
            await self._dispatch_rail(parts[2], payload, bad_json)

    async def _dispatch_node(self, node_id: str, action: str, payload: dict,
                             bad_json: bool) -> None:
        key = payload.get("key") if isinstance(payload, dict) else None
        if bad_json:
            await self.publish_node(node_id, "events", {
                "type": "cmd_ack", "action": action, "key": key,
                "ok": False, "error": "bad_json"})
            return
        handler = self._node_handlers.get(action)
        if handler is None:
            await self.publish_node(node_id, "events", {
                "type": "cmd_ack", "action": action, "key": key,
                "ok": False, "error": "unknown_action"})
            return

        async def _run() -> None:
            try:
                result = await handler(node_id, payload)
                await self.publish_node(node_id, "events", {
                    "type": "cmd_ack", "action": action, "key": key,
                    "ok": True, "result": result})
            except Exception as exc:
                log.exception("node handler %s/%s failed", node_id, action)
                await self.publish_node(node_id, "events", {
                    "type": "cmd_ack", "action": action, "key": key,
                    "ok": False, "error": str(exc)})

        asyncio.get_event_loop().create_task(_run())

    async def _dispatch_rail(self, action: str, payload: dict, bad_json: bool) -> None:
        if bad_json:
            await self.publish_rail("events", {"type": "cmd_error", "action": action,
                                               "error": "bad_json"})
            return
        handler = self._rail_handlers.get(action)
        if handler is None:
            await self.publish_rail("events", {"type": "cmd_error", "action": action,
                                               "error": "unknown_action"})
            return

        async def _run() -> None:
            try:
                await handler(payload)  # success -> conveyed via rail/status
            except Exception as exc:
                log.exception("rail handler %s failed", action)
                await self.publish_rail("events", {"type": "cmd_error",
                                                   "action": action, "error": str(exc)})

        asyncio.get_event_loop().create_task(_run())
