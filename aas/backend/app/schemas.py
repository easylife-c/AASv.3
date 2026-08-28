"""API schemas (Pydantic v2). Request bodies validate hard bounds here so bad
input dies at the HTTP edge — and the agent re-validates everything anyway."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Nutrient = Literal["N", "P", "K", "Mg", "Mn", "Fe", "Zn", "S", "Ca"]
PumpName = Literal["water", "N", "P", "K", "Ca", "Mg", "Fe"]  # "pump" kept as the wire-format key; it now names the FLUID (valve), the agent routes it to the node's pump
Stage = Literal["seedling", "vegetative", "flowering", "fruiting"]


# ---- auth -------------------------------------------------------------------
class RegisterIn(BaseModel):
    username: str = Field(min_length=3, max_length=50, pattern=r"^[a-zA-Z0-9_.-]+$")
    password: str = Field(min_length=8, max_length=128)
    role: Literal["viewer", "operator", "admin"] = "viewer"


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    username: str
    role: str


# ---- nodes / plants ---------------------------------------------------------
class NodeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    online: bool
    last_seen: datetime | None


class PlantIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    species: str = Field(default="durian", max_length=100)
    height_cm: float = Field(ge=5, le=2000)
    width_cm: float = Field(ge=5, le=2000)
    growth_stage: Stage = "vegetative"
    notes: str = Field(default="", max_length=2000)


class PlantOut(PlantIn):
    model_config = ConfigDict(from_attributes=True)
    id: int
    node_id: str
    updated_at: datetime


class TelemetryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    ts: datetime
    moisture_dry: bool | None
    rail_age_sec: float | None
    vpd_kpa: float | None = None
    soil_moist: float | None
    soil_temp: float | None
    soil_ec: float | None
    soil_ph: float | None
    soil_n: float | None
    soil_p: float | None
    soil_k: float | None
    air_temp: float | None
    air_rh: float | None
    lux: float | None
    power_v: float | None
    power_i_ma: float | None


# ---- control ----------------------------------------------------------------
class DoseIn(BaseModel):
    pump: PumpName
    ml: float = Field(gt=0, le=500)
    reason: str = Field(default="manual", max_length=100)


class FertilizeIn(BaseModel):
    plant_id: int
    deficiencies: list[Nutrient] = Field(min_length=1, max_length=9)


class TankSetIn(BaseModel):
    nutrient: Nutrient
    level_ml: float = Field(ge=0, le=100000)


class CommandOut(BaseModel):
    key: str
    status: Literal["sent", "acked", "timeout"]
    ack: dict | None = None


class DosePreviewOut(BaseModel):
    plant_id: int
    doses: list[dict]  # [{"nutrient": "N", "amount_ml": 42.5}]


# ---- analyses ---------------------------------------------------------------
class AnalysisOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    node_id: str
    plant_id: int | None
    ts: datetime
    image_path: str  # filename only; fetch at GET /uploads/<image_path>
    species: str
    deficiencies: list
    probabilities: dict
    diseases: list
    confidence: int
    observations: str
    status: str
    command_key: str | None


class ApproveIn(BaseModel):
    plant_id: int


# ---- weather ----------------------------------------------------------------
class WeatherAdvisory(BaseModel):
    skip_irrigation: bool
    rain_prob_next_12h_pct: int
    reason: str


class WeatherOut(BaseModel):
    fetched_at: datetime
    latitude: float
    longitude: float
    hourly: list[dict]
    daily: list[dict]
    advisory: WeatherAdvisory
