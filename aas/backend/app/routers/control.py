"""Control endpoints. Every one requires operator+ and routes through the MQTT
bridge to the agent, which is the sole enforcer of safety. These endpoints
never touch GPIO — they request, the agent decides."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import get_current_user, require_role
from ..config import get_settings
from ..db import get_session
from ..models import Event, Plant, User
from ..mqtt_bridge import get_bridge
from ..schemas import (CommandOut, DoseIn, DosePreviewOut, FertilizeIn,
                       TankSetIn)
from ..services.dosing import (SEASONS_ARE_PLACEHOLDERS, PlantMeasure,
                               compute_doses, next_season_start, season_for)

router = APIRouter(prefix="/api", tags=["control"])


def _send(node_id: str, action: str, payload: dict, wait_sec: float | None):
    async def _inner():
        try:
            return await get_bridge().send_command(node_id, action, payload,
                                                    wait_sec=wait_sec)
        except RuntimeError as exc:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc))
    return _inner()


@router.post("/nodes/{node_id}/dose", response_model=CommandOut)
async def dose(node_id: str, body: DoseIn,
               _: User = Depends(require_role("operator"))):
    result = await _send(node_id, "dose", body.model_dump(), wait_sec=120)
    return CommandOut(**result)


@router.post("/plants/{plant_id}/fertilize/preview", response_model=DosePreviewOut)
async def fertilize_preview(plant_id: int, body: FertilizeIn,
                            _: User = Depends(get_current_user),
                            session: AsyncSession = Depends(get_session)):
    plant = await session.get(Plant, plant_id)
    if plant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Plant not found")
    measure = PlantMeasure(species=plant.species, height_cm=plant.height_cm,
                           width_cm=plant.width_cm, growth_stage=plant.growth_stage)
    doses = compute_doses(measure, body.deficiencies,
                          max_dose_ml=get_settings().max_dose_ml)
    return DosePreviewOut(plant_id=plant_id,
                          doses=[d.model_dump() for d in doses])


@router.post("/plants/{plant_id}/fertilize", response_model=CommandOut)
async def fertilize(plant_id: int, body: FertilizeIn,
                    _: User = Depends(require_role("operator")),
                    session: AsyncSession = Depends(get_session)):
    plant = await session.get(Plant, plant_id)
    if plant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Plant not found")
    # Dimensions come from the DB profile, never from the caller or an LLM.
    payload = {
        "height_cm": plant.height_cm, "width_cm": plant.width_cm,
        "growth_stage": plant.growth_stage,
        "deficiencies": body.deficiencies,
    }
    result = await _send(plant.node_id, "fertilize", payload, wait_sec=180)
    return CommandOut(**result)


@router.post("/nodes/{node_id}/tank", response_model=CommandOut)
async def set_tank(node_id: str, body: TankSetIn,
                   _: User = Depends(require_role("operator"))):
    result = await _send(node_id, "tank_set", body.model_dump(), wait_sec=15)
    return CommandOut(**result)


@router.post("/nodes/{node_id}/stop", response_model=CommandOut)
async def emergency_stop(node_id: str,
                         _: User = Depends(require_role("operator"))):
    result = await _send(node_id, "stop", {}, wait_sec=15)
    return CommandOut(**result)


@router.post("/nodes/{node_id}/resume", response_model=CommandOut)
async def resume(node_id: str, _: User = Depends(require_role("operator"))):
    result = await _send(node_id, "resume", {}, wait_sec=15)
    return CommandOut(**result)


@router.post("/nodes/{node_id}/capture", response_model=CommandOut)
async def capture(node_id: str, _: User = Depends(require_role("operator"))):
    """Take a photo of this node right now and analyse it.

    The agent normally shoots on a rail visit; this is the on-demand path —
    the only one that works with the rail parked, and the one the dashboard's
    "Capture now" button uses. Waits for the whole capture -> upload -> Gemini
    round trip (the ack carries the new analysis id), so the timeout has to
    cover camera warmup plus inference, not just the shutter.
    """
    result = await _send(node_id, "capture", {}, wait_sec=180)
    return CommandOut(**result)


@router.get("/season")
async def current_season(_: User = Depends(get_current_user)):
    """The calendar fertigation layer, as it stands today.

    Read-only, and the ONLY new endpoint the Recommendations view needed —
    pending analyses and alarms are both served by endpoints that already
    exist. It exists because the season table lives in the dosing engine and
    nothing exposed it, and the alternative (a third copy of the table in
    JavaScript) is exactly the drift the sync checker was written to stop.

    Dates are farm-local, matching how the dosing engine and the agent's daily
    caps define a day.
    """
    today = date.today()
    season = season_for(today)
    upcoming = next_season_start(today)
    return {
        "today": today.isoformat(),
        "active": season.name if season else None,
        "multipliers": dict(season.multipliers) if season else {},
        "placeholder_numbers": SEASONS_ARE_PLACEHOLDERS,
        "next": ({"name": upcoming[0].name,
                  "starts": upcoming[1].isoformat(),
                  "days_away": (upcoming[1] - today).days,
                  "multipliers": dict(upcoming[0].multipliers)}
                 if upcoming else None),
    }


@router.get("/nodes/{node_id}/events")
async def event_history(node_id: str,
                        hours: float = Query(24, ge=0.1, le=720),
                        limit: int = Query(200, ge=1, le=1000),
                        _: User = Depends(get_current_user),
                        session: AsyncSession = Depends(get_session)):
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    rows = (await session.execute(
        select(Event).where(Event.node_id == node_id, Event.ts >= since)
        .order_by(Event.ts.desc()).limit(limit)
    )).scalars().all()
    return [{"id": e.id, "ts": e.ts, "type": e.type, "payload": e.payload}
            for e in rows]
