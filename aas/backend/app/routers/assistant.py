"""Assistant endpoint — read-only Q&A grounded in this farm's data.

Deliberately NOT in control.py: nothing here issues a command. The only
side effect of a request is one Gemini call and a log line.
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict, deque

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import get_current_user
from ..config import get_settings
from ..db import get_session
from ..models import User
from ..mqtt_bridge import get_bridge
from ..services.assistant import (DEFAULT_HISTORY_HOURS, ChatMessage,
                                  FarmAssistant, build_farm_context)

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/assistant", tags=["assistant"])

# Every message is a paid Gemini call, and this backend is reachable from the
# internet. Throttle per USER (not per IP): the point is bounding spend on a
# shared account, and a legitimate operator on mobile data changes IP freely.
MAX_MESSAGES = 30
WINDOW_SEC = 60 * 60
_use: dict[int, deque[float]] = defaultdict(deque)


def _throttle(user_id: int) -> None:
    now = time.monotonic()
    dq = _use[user_id]
    while dq and dq[0] < now - WINDOW_SEC:
        dq.popleft()
    if len(dq) >= MAX_MESSAGES:
        retry = int(WINDOW_SEC - (now - dq[0])) + 1
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"Assistant limit reached ({MAX_MESSAGES} messages/hour). "
            "This exists to bound the Gemini bill — try again later.",
            headers={"Retry-After": str(retry)})
    dq.append(now)


_assistant: FarmAssistant | None = None


def get_assistant() -> FarmAssistant:
    global _assistant
    if _assistant is None:
        s = get_settings()
        _assistant = FarmAssistant(s.gemini_api_key, s.gemini_model)
    return _assistant


class ChatIn(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1, max_length=40)
    history_hours: float = Field(default=DEFAULT_HISTORY_HOURS, ge=1, le=720)


class ChatOut(BaseModel):
    reply: str
    context_summary: dict


@router.get("/status")
async def assistant_status(_: User = Depends(get_current_user)):
    """So the UI can explain itself instead of failing on the first message."""
    a = get_assistant()
    return {"available": a.available,
            "model": get_settings().gemini_model,
            "messages_per_hour": MAX_MESSAGES,
            "detail": None if a.available else
                      "GEMINI_API_KEY is not set on the backend."}


@router.post("/chat", response_model=ChatOut)
async def chat(body: ChatIn, request: Request,
               user: User = Depends(get_current_user),
               session: AsyncSession = Depends(get_session)):
    # Any signed-in role may ask. There is nothing to authorise beyond reading,
    # and a viewer who can see the dashboard can already see everything here.
    if body.messages[-1].role != "user":
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            "the last message must be from the user")
    _throttle(user.id)

    try:
        bridge = get_bridge()
    except RuntimeError:
        bridge = None       # MQTT down: still answer, from the database

    weather = None
    try:
        ws = getattr(request.app.state, "weather", None)
        if ws is not None:
            weather = await ws.get()
    except Exception:
        log.warning("weather unavailable for assistant context", exc_info=True)

    ctx = await build_farm_context(session, bridge, get_settings(),
                                   history_hours=body.history_hours,
                                   weather=weather)
    try:
        reply = await get_assistant().reply(body.messages, ctx)
    except RuntimeError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc))
    except Exception as exc:
        log.exception("assistant call failed")
        raise HTTPException(status.HTTP_502_BAD_GATEWAY,
                            f"the model call failed: {exc}")

    log.info("assistant: user=%s chars=%d nodes=%d alarms=%d",
             user.username, len(reply), len(ctx.get("nodes", [])),
             len(ctx.get("active_alarms", [])))

    # Shown in the UI so the operator can see WHAT the answer was based on —
    # an assistant that cannot be audited is one you cannot trust outdoors.
    return ChatOut(reply=reply, context_summary={
        "as_of": ctx.get("now_local"),
        "history_window_hours": ctx.get("history_window_hours"),
        "nodes": [n["node_id"] for n in ctx.get("nodes", [])],
        "soil_from": [n["node_id"] for n in ctx.get("nodes", []) if n.get("soil")],
        "active_alarms": len(ctx.get("active_alarms", [])),
        "analyses_considered": len(ctx.get("recent_analyses", [])),
        "plants": len(ctx.get("plants", [])),
        "weather_included": weather is not None,
    })
