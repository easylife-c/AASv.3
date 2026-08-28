"""Database models.

Design notes:
- Plant carries the human-entered measurements (height/width/stage). This is
  deliberately the ONLY source of dimensions for dose math — Gemini never
  supplies size, fixing the v1 hazard where an LLM guess drove a pump.
- Telemetry is flattened one-row-per-frame with a (node_id, ts) index; at
  2 nodes x 1 frame/5s this stays fast in plain PostgreSQL for years.
- Analysis rows are advisory until a human approves them.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (JSON, BigInteger, Boolean, DateTime, Float, ForeignKey,
                        Index, Integer, String, Text, func)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(20), default="viewer")  # viewer|operator|admin
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                 server_default=func.now())


class Node(Base):
    __tablename__ = "nodes"
    id: Mapped[str] = mapped_column(String(50), primary_key=True)  # e.g. "node-1"
    name: Mapped[str] = mapped_column(String(100), default="")
    online: Mapped[bool] = mapped_column(Boolean, default=False)
    last_seen: Mapped[datetime | None] = mapped_column(DateTime(timezone=True),
                                                       nullable=True)
    plants: Mapped[list["Plant"]] = relationship(back_populates="node")


class Plant(Base):
    __tablename__ = "plants"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    node_id: Mapped[str] = mapped_column(ForeignKey("nodes.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    species: Mapped[str] = mapped_column(String(100), default="durian")
    height_cm: Mapped[float] = mapped_column(Float)
    width_cm: Mapped[float] = mapped_column(Float)
    growth_stage: Mapped[str] = mapped_column(String(20), default="vegetative")
    notes: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                 server_default=func.now(),
                                                 onupdate=func.now())
    node: Mapped[Node] = relationship(back_populates="plants")


class Telemetry(Base):
    __tablename__ = "telemetry"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    node_id: Mapped[str] = mapped_column(String(50))
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Fixed, always-on per-node sensor (direct Pi GPIO) — fresh every publish.
    moisture_dry: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # Everything below comes from the rail's last visit, which may be minutes
    # old; rail_age_sec tells the dashboard how stale it is.
    rail_age_sec: Mapped[float | None] = mapped_column(Float, nullable=True)
    vpd_kpa: Mapped[float | None] = mapped_column(Float, nullable=True)
    soil_moist: Mapped[float | None] = mapped_column(Float, nullable=True)
    soil_temp: Mapped[float | None] = mapped_column(Float, nullable=True)
    soil_ec: Mapped[float | None] = mapped_column(Float, nullable=True)
    soil_ph: Mapped[float | None] = mapped_column(Float, nullable=True)
    soil_n: Mapped[float | None] = mapped_column(Float, nullable=True)
    soil_p: Mapped[float | None] = mapped_column(Float, nullable=True)
    soil_k: Mapped[float | None] = mapped_column(Float, nullable=True)
    air_temp: Mapped[float | None] = mapped_column(Float, nullable=True)
    air_rh: Mapped[float | None] = mapped_column(Float, nullable=True)
    lux: Mapped[float | None] = mapped_column(Float, nullable=True)
    power_v: Mapped[float | None] = mapped_column(Float, nullable=True)
    power_i_ma: Mapped[float | None] = mapped_column(Float, nullable=True)
    backfilled: Mapped[bool] = mapped_column(Boolean, default=False)

    __table_args__ = (Index("ix_telemetry_node_ts", "node_id", "ts"),)


class Event(Base):
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    node_id: Mapped[str] = mapped_column(String(50), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                         server_default=func.now())
    type: Mapped[str] = mapped_column(String(40), index=True)
    payload: Mapped[dict] = mapped_column(JSON)


class Analysis(Base):
    __tablename__ = "analyses"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    node_id: Mapped[str] = mapped_column(String(50), index=True)
    plant_id: Mapped[int | None] = mapped_column(ForeignKey("plants.id"),
                                                 nullable=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                         server_default=func.now())
    image_path: Mapped[str] = mapped_column(String(300))
    species: Mapped[str] = mapped_column(String(100), default="unknown")
    deficiencies: Mapped[list] = mapped_column(JSON, default=list)   # ["N","K"]
    probabilities: Mapped[dict] = mapped_column(JSON, default=dict)  # {"N": 54}
    diseases: Mapped[list] = mapped_column(JSON, default=list)
    confidence: Mapped[int] = mapped_column(Integer, default=0)
    observations: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="pending",
                                        index=True)  # pending|approved|rejected
    command_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"),
                                                   nullable=True)
