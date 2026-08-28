"""Validation models for everything crossing a wire into the agent.

v3 split: the Arduino now reports only rail state + air/light (soil moved to
the Pi's own RS485-USB link; INA219 power monitoring removed — not in the
BOM). SoilReading is used to validate what the Pi-side probe module returns.
"""

from __future__ import annotations

import time
from typing import Literal

from pydantic import BaseModel, Field, ValidationError


class SoilReading(BaseModel):
    """One 7-in-1 probe read, taken while the lead screw has the probe seated
    in the soil. Field-by-field bounds stop wiring noise (pH 25, EC spikes)
    from ever reaching automation."""
    moist: float = Field(ge=0, le=100)        # %
    temp: float = Field(ge=-10, le=70)        # degC
    ec: float = Field(ge=0, le=20000)         # uS/cm
    ph: float = Field(ge=2, le=12)
    n: float = Field(ge=0, le=3000)           # mg/kg
    p: float = Field(ge=0, le=3000)
    k: float = Field(ge=0, le=3000)


class AirReading(BaseModel):
    temp: float = Field(ge=-10, le=70)        # degC
    rh: float = Field(ge=0, le=100)           # %


class SensorFrame(BaseModel):
    """Air + light reading from the Arduino, taken while docked at a node."""
    type: Literal["sensor"] = "sensor"
    node_idx: int = Field(ge=0)
    seq: int
    air: AirReading | None = None
    lux: float | None = Field(default=None, ge=0, le=200000)
    err: list[str] = []
    received_at: float = 0.0

    @property
    def age_sec(self) -> float:
        return time.monotonic() - self.received_at


RailState = Literal["boot", "homing", "idle", "moving", "sampling",
                    "docked", "fault"]


class RailStatusFrame(BaseModel):
    """Rail state transition. 'sampling' means the carriage has arrived AND
    the lead screw has plunged the probe — the Pi may read soil now."""
    type: Literal["rail"] = "rail"
    state: RailState
    node_idx: int | None = Field(default=None, ge=0)
    detail: str | None = None
    received_at: float = 0.0

    @property
    def age_sec(self) -> float:
        return time.monotonic() - self.received_at


def parse_frame(raw: dict) -> tuple[SensorFrame | RailStatusFrame | None, list[str]]:
    """Validate a decoded Arduino frame, dispatching on "type". Invalid
    subsections of a sensor frame drop individually; returns
    (frame, dropped_sections)."""
    frame_type = raw.get("type")

    if frame_type == "rail":
        try:
            frame = RailStatusFrame.model_validate(raw)
        except ValidationError:
            return None, ["frame"]
        frame.received_at = time.monotonic()
        return frame, []

    if frame_type != "sensor":
        return None, ["unknown_frame_type"]

    dropped: list[str] = []
    cleaned: dict = {
        "type": "sensor",
        "node_idx": raw.get("node_idx"),
        "seq": raw.get("seq", -1),
        "err": raw.get("err", []),
    }

    if raw.get("air") is not None:
        try:
            cleaned["air"] = AirReading.model_validate(raw["air"])
        except ValidationError:
            dropped.append("air")

    if raw.get("lux") is not None:
        try:
            lux = float(raw["lux"])
            if not (0 <= lux <= 200000):
                raise ValueError
            cleaned["lux"] = lux
        except (TypeError, ValueError):
            dropped.append("lux")

    try:
        frame = SensorFrame.model_validate(cleaned)
    except ValidationError:
        return None, ["frame"]
    frame.received_at = time.monotonic()
    return frame, dropped


def validate_soil(raw: dict) -> SoilReading | None:
    """Validate a Pi-side probe read; None if out of bounds/garbage."""
    try:
        return SoilReading.model_validate(raw)
    except ValidationError:
        return None
