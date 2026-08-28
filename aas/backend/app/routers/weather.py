"""Weather endpoint: forecast + irrigation advisory for the dashboard.

The advisory is informational for the farmer; the agent's local sensor rules
never depend on it, so a dead internet link can't endanger the plants.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ..auth import get_current_user
from ..models import User
from ..schemas import WeatherOut

router = APIRouter(prefix="/api", tags=["weather"])


@router.get("/weather", response_model=WeatherOut)
async def weather(request: Request, _: User = Depends(get_current_user)):
    return await request.app.state.weather.get()
