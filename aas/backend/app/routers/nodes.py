"""Nodes, plants, and telemetry history."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import get_current_user, require_role
from ..db import get_session
from ..models import Node, Plant, Telemetry, User
from ..mqtt_bridge import get_bridge
from ..schemas import NodeOut, PlantIn, PlantOut, TelemetryOut

router = APIRouter(prefix="/api", tags=["nodes"])


@router.get("/nodes", response_model=list[NodeOut])
async def list_nodes(_: User = Depends(get_current_user),
                     session: AsyncSession = Depends(get_session)):
    return (await session.execute(select(Node))).scalars().all()


@router.get("/nodes/{node_id}/live")
async def node_live(node_id: str, _: User = Depends(get_current_user)):
    """Latest cached telemetry, tanks, and status straight from the bridge —
    no DB round-trip, for the dashboard's initial paint."""
    b = get_bridge()
    return {
        "node_id": node_id,
        "status": b.status.get(node_id, "unknown"),
        "telemetry": b.latest.get(node_id),
        "tanks": b.tanks.get(node_id, {}),
        "mqtt_connected": b.connected,
    }


@router.get("/nodes/{node_id}/telemetry", response_model=list[TelemetryOut])
async def telemetry_history(
    node_id: str,
    hours: float = Query(6, ge=0.1, le=720),
    max_points: int = Query(500, ge=10, le=5000),
    _: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    rows = (await session.execute(
        select(Telemetry)
        .where(Telemetry.node_id == node_id, Telemetry.ts >= since)
        .order_by(Telemetry.ts)
    )).scalars().all()

    # even downsample to keep charts light without a window function
    if len(rows) > max_points:
        step = len(rows) / max_points
        rows = [rows[int(i * step)] for i in range(max_points)]
    return rows


# ---- plants -----------------------------------------------------------------
@router.get("/nodes/{node_id}/plants", response_model=list[PlantOut])
async def list_plants(node_id: str, _: User = Depends(get_current_user),
                      session: AsyncSession = Depends(get_session)):
    return (await session.execute(
        select(Plant).where(Plant.node_id == node_id)
    )).scalars().all()


@router.post("/nodes/{node_id}/plants", response_model=PlantOut)
async def create_plant(node_id: str, body: PlantIn,
                       _: User = Depends(require_role("operator")),
                       session: AsyncSession = Depends(get_session)):
    if await session.get(Node, node_id) is None:
        session.add(Node(id=node_id, name=node_id))
    plant = Plant(node_id=node_id, **body.model_dump())
    session.add(plant)
    await session.commit()
    await session.refresh(plant)
    return plant


@router.put("/plants/{plant_id}", response_model=PlantOut)
async def update_plant(plant_id: int, body: PlantIn,
                       _: User = Depends(require_role("operator")),
                       session: AsyncSession = Depends(get_session)):
    plant = await session.get(Plant, plant_id)
    if plant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Plant not found")
    for k, v in body.model_dump().items():
        setattr(plant, k, v)
    await session.commit()
    await session.refresh(plant)
    return plant


@router.delete("/plants/{plant_id}", status_code=204)
async def delete_plant(plant_id: int,
                       _: User = Depends(require_role("operator")),
                       session: AsyncSession = Depends(get_session)):
    plant = await session.get(Plant, plant_id)
    if plant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Plant not found")
    await session.delete(plant)
    await session.commit()
