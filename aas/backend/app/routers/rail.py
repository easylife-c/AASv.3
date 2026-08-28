"""Rail endpoints — the dashboard's handle on the carriage.

Motion commands return {"sent": true} immediately; progress arrives as
rail_status messages over the WebSocket (idle -> moving -> docked), which is
how the rail strip on the dashboard animates. GET /rail/status serves the
bridge's cached last status for the initial paint.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from ..auth import get_current_user, require_role
from ..models import User
from ..mqtt_bridge import get_bridge

router = APIRouter(prefix="/api/rail", tags=["rail"])


class GotoIn(BaseModel):
    node_id: str = Field(min_length=1, max_length=50)


class PatrolStartIn(BaseModel):
    dwell_sec: float | None = Field(default=None, gt=0, le=3600)
    interval_sec: float | None = Field(default=None, gt=0, le=86400)


async def _send(action: str, payload: dict | None = None) -> dict:
    try:
        return await get_bridge().send_rail_command(action, payload)
    except RuntimeError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc))


@router.get("/status")
async def rail_status(_: User = Depends(get_current_user)):
    b = get_bridge()
    return {"status": b.rail_status, "mqtt_connected": b.connected}


@router.post("/goto")
async def goto(body: GotoIn, _: User = Depends(require_role("operator"))):
    return await _send("goto", {"node_id": body.node_id})


@router.post("/patrol/start")
async def patrol_start(body: PatrolStartIn,
                       _: User = Depends(require_role("operator"))):
    return await _send("patrol_start", body.model_dump(exclude_none=True))


@router.post("/patrol/stop")
async def patrol_stop(_: User = Depends(require_role("operator"))):
    return await _send("patrol_stop")


@router.post("/home")
async def home(_: User = Depends(require_role("operator"))):
    return await _send("home")
