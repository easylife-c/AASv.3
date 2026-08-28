"""Shared in-memory state, read by telemetry publishing and irrigation."""

from __future__ import annotations

import time

from .models import AirReading, RailStatusFrame, SoilReading


class NodeReading:
    """Latest rail-visit data for one node, with its own capture time."""

    def __init__(self) -> None:
        self.soil: SoilReading | None = None
        self.air: AirReading | None = None
        self.lux: float | None = None
        self.captured_at: float = 0.0   # monotonic
        self.source: str | None = None  # "rail" | "probe_poll" — where the
                                        # soil reading came from, so the UI can
                                        # say so rather than implying a visit

    @property
    def age_sec(self) -> float:
        return time.monotonic() - self.captured_at


class SharedState:
    def __init__(self, node_ids: list[str]):
        self.readings: dict[str, NodeReading] = {nid: NodeReading()
                                                 for nid in node_ids}
        self.rail_status: RailStatusFrame | None = None

    def update_rail_status(self, frame: RailStatusFrame) -> None:
        self.rail_status = frame
