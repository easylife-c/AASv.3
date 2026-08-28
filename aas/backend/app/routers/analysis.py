"""Plant image analysis: the full human-in-the-loop flow.

  1. operator uploads a photo (multipart)
  2. Gemini returns species / deficiencies / diseases — NO dimensions
  3. result is stored as 'pending' and shown on the dashboard as a card
  4. a human reviews and either approves (attaching it to a real Plant, whose
     stored dimensions drive the dose) or rejects it

At no point does the model's output actuate a pump on its own.
"""

from __future__ import annotations

import mimetypes
import os
import uuid
from datetime import datetime, timezone

from fastapi import (APIRouter, Depends, File, Form, HTTPException, UploadFile,
                     status)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import get_current_user, require_role
from ..config import get_settings
from ..db import get_session
from ..models import Analysis, Plant, User
from ..mqtt_bridge import get_bridge
from ..schemas import AnalysisOut, ApproveIn, CommandOut
from ..services.gemini import GeminiAnalyzer

router = APIRouter(prefix="/api", tags=["analysis"])

_ALLOWED = {"image/jpeg", "image/png", "image/webp"}


from functools import lru_cache


@lru_cache
def get_analyzer() -> GeminiAnalyzer:
    s = get_settings()
    return GeminiAnalyzer(s.gemini_api_key, s.gemini_model)


@router.post("/nodes/{node_id}/analyze", response_model=AnalysisOut)
async def analyze(node_id: str,
                  file: UploadFile = File(...),
                  plant_id: int | None = Form(None),
                  user: User = Depends(require_role("operator")),
                  session: AsyncSession = Depends(get_session)):
    s = get_settings()
    content = await file.read()
    if len(content) > s.max_upload_mb * 1024 * 1024:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                            f"Image exceeds {s.max_upload_mb} MB")
    mime = file.content_type or mimetypes.guess_type(file.filename or "")[0] \
        or "image/jpeg"
    if mime not in _ALLOWED:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                            "Only JPEG, PNG, or WebP images are accepted")

    os.makedirs(s.upload_dir, exist_ok=True)
    ext = mimetypes.guess_extension(mime) or ".jpg"
    fname = f"{node_id}_{uuid.uuid4().hex}{ext}"
    fpath = os.path.join(s.upload_dir, fname)
    with open(fpath, "wb") as f:
        f.write(content)
    # DB stores the bare filename; the app serves it at /uploads/<filename>.

    result = await get_analyzer().analyze(content, mime)
    if not result.available:
        # Persist a record anyway so the failure is visible/auditable.
        row = Analysis(node_id=node_id, plant_id=plant_id, image_path=fname,
                       species="unknown", observations=result.error or "unavailable",
                       status="pending", created_by=user.id)
        session.add(row)
        await session.commit()
        raise HTTPException(status.HTTP_502_BAD_GATEWAY,
                            f"Analysis unavailable: {result.error}")

    row = Analysis(
        node_id=node_id, plant_id=plant_id, image_path=fname,
        species=result.species,
        deficiencies=result.normalized_deficiencies(),
        probabilities=result.probabilities, diseases=result.diseases,
        confidence=result.confidence, observations=result.observations,
        status="pending", created_by=user.id,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


@router.get("/nodes/{node_id}/analyses", response_model=list[AnalysisOut])
async def list_analyses(node_id: str, _: User = Depends(get_current_user),
                        session: AsyncSession = Depends(get_session)):
    return (await session.execute(
        select(Analysis).where(Analysis.node_id == node_id)
        .order_by(Analysis.ts.desc()).limit(50)
    )).scalars().all()


@router.post("/analyses/{analysis_id}/approve", response_model=CommandOut)
async def approve(analysis_id: int, body: ApproveIn,
                  _: User = Depends(require_role("operator")),
                  session: AsyncSession = Depends(get_session)):
    analysis = await session.get(Analysis, analysis_id)
    if analysis is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Analysis not found")
    if analysis.status != "pending":
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"Analysis already {analysis.status}")
    if not analysis.deficiencies:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            "No deficiencies to act on")
    plant = await session.get(Plant, body.plant_id)
    if plant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Plant not found")

    payload = {
        "height_cm": plant.height_cm, "width_cm": plant.width_cm,
        "growth_stage": plant.growth_stage,
        "deficiencies": analysis.deficiencies,
    }
    try:
        result = await get_bridge().send_command(plant.node_id, "fertilize",
                                                  payload, wait_sec=180)
    except RuntimeError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc))

    analysis.status = "approved"
    analysis.plant_id = plant.id
    analysis.command_key = result["key"]
    await session.commit()
    return CommandOut(**result)


@router.post("/analyses/{analysis_id}/reject", response_model=AnalysisOut)
async def reject(analysis_id: int,
                 _: User = Depends(require_role("operator")),
                 session: AsyncSession = Depends(get_session)):
    analysis = await session.get(Analysis, analysis_id)
    if analysis is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Analysis not found")
    analysis.status = "rejected"
    await session.commit()
    await session.refresh(analysis)
    return analysis
