"""Discord notifier — demoted from control plane to a one-way alert channel.

In v1 Discord WAS the interface. Now it is a webhook that pushes alarms, node
offline events, and refused doses to a channel. No commands come back through
it; the web app is the control plane. Fire-and-forget: a Discord outage never
affects farm operation.
"""

from __future__ import annotations

import logging

import httpx

log = logging.getLogger(__name__)


class DiscordNotifier:
    def __init__(self, webhook_url: str | None):
        self._url = webhook_url

    async def notify(self, content: str) -> None:
        if not self._url:
            return
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                await client.post(self._url, json={"content": content[:1900]})
        except Exception as exc:
            log.warning("Discord notify failed: %s", exc)
