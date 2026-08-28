"""Vapour Pressure Deficit — turns the SHT31's air temp + humidity into a
transpiration-demand signal that modulates (never overrides) irrigation.

VPD is the gap between the moisture the air could hold and what it does hold:
high VPD = dry air pulling water from leaves fast; low VPD = humid, little
loss. Soil moisture says what the plant HAS; VPD says what it's LOSING — so
combining them waters smarter than either alone.

This module is pure math + a band lookup. The irrigation loop owns the safety
floor; nothing here can bypass daily caps, cooldowns, or the wet-soil skip.
"""

from __future__ import annotations

import math

from .config import VpdCfg


def compute_vpd(temp_c: float, rh_pct: float) -> float:
    """Leaf-level VPD in kPa from air temperature (C) and relative humidity (%).

    Uses the Tetens saturation-vapour-pressure formula. We use air temperature
    as a proxy for leaf temperature (a common simplification; leaf temp runs a
    degree or two below air under transpiration, which we fold into the tuned
    bands rather than modelling explicitly)."""
    rh = max(0.0, min(100.0, rh_pct))
    svp = 0.6108 * math.exp((17.27 * temp_c) / (temp_c + 237.3))
    return round(svp * (1.0 - rh / 100.0), 3)


def interval_multiplier(vpd_kpa: float, lux: float | None, cfg: VpdCfg) -> tuple[float, str]:
    """Return (multiplier, human reason). >1 waters LESS often, <1 more often.

    Night gate first: with almost no light, transpiration is near zero, so we
    stretch the interval regardless of VPD."""
    if lux is not None and lux < cfg.night_lux_threshold:
        return cfg.night_multiplier, "night (low light) — transpiration minimal"

    if vpd_kpa < cfg.low_band_kpa:
        return cfg.low_multiplier, f"VPD {vpd_kpa} low (humid) — less demand"
    if vpd_kpa < cfg.mid_band_kpa:
        return 1.0, f"VPD {vpd_kpa} ideal — baseline"
    if vpd_kpa < cfg.high_band_kpa:
        return cfg.mid_multiplier, f"VPD {vpd_kpa} moderate — more demand"
    return cfg.high_multiplier, f"VPD {vpd_kpa} high (hot/dry) — high demand"
