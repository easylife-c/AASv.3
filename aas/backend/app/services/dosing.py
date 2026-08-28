"""The ONE dosing engine — macro, micro, and calendar-seasonal adjustment.

Three layers, applied in this order:

MACRO (N, P, K, S): dose scales with canopy area (bigger tree, more feed).
    area_m2 = pi * (width_m/2) * (height_m/2)   # canopy treated as an ellipse
    dose_ml = area_m2 * base_rate * stage_multiplier

MICRO (Ca, Mg, Fe, Mn, Zn): FIXED small dose per application, NOT scaled by
    size. Micronutrients are needed in trace amounts; scaling a trace element
    by canopy area gives large trees proportionally huge doses — exactly how a
    correction becomes a toxicity (Fe especially, in the acidic soils durian
    prefers). Standard practice is a small fixed dose, observe, repeat.

SEASON (calendar): a per-nutrient multiplier for the time of year — more P/K
    and less N while the tree is flowering, for instance. This layers on top
    of the two models above in exactly the way VPD layers on top of the
    irrigation schedule: it scales the REQUEST, and the safety clamp is still
    applied afterwards. It can never raise a dose past max_dose_ml, and it has
    no reach at all into the agent's downstream gates (daily cap, cooldown,
    tank level, float interlock, emergency stop).

ALL RATES BELOW ARE STARTING PLACEHOLDERS — TUNE WITH ADVISOR against your
fertilizer concentrations and tree ages before the competition. The SEASONS
table in particular carries the numbers from a feature request, not agronomy.

MIRROR of agent/aas_agent/dosing.py — keep in sync; the agent is
authoritative. The two files must stay byte-identical below the docstring.
Verify with:
    python3 scripts/check_dosing_sync.py
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone
from typing import Mapping, NamedTuple

from pydantic import BaseModel, Field

# mL of solution per m2 of canopy, per application (vegetative stage)
BASE_RATE_ML_PER_M2 = {"N": 12.0, "P": 8.0, "K": 10.0, "S": 6.0}   # macro/secondary, canopy-scaled — TUNE WITH ADVISOR

# Fixed mL per application, regardless of plant size
MICRO_FIXED_DOSE_ML = {"Ca": 20.0, "Mg": 15.0, "Fe": 5.0, "Mn": 4.0, "Zn": 4.0}  # trace, fixed — TUNE WITH ADVISOR

# Growth-stage multipliers (macro only; micros stay fixed)
STAGE_MULTIPLIER = {
    "seedling": 0.5,
    "vegetative": 1.0,
    "flowering": 0.8,
    "fruiting": 1.2,
}   # TUNE WITH ADVISOR

CM_PER_M = 100.0

MACRO_NUTRIENTS = set(BASE_RATE_ML_PER_M2)
MICRO_NUTRIENTS = set(MICRO_FIXED_DOSE_ML)
ALL_NUTRIENTS = MACRO_NUTRIENTS | MICRO_NUTRIENTS

# Calendar boundaries are farm-local, matching store._local_day(): a season
# must turn over at local midnight, not at 07:00 when UTC catches up.
BANGKOK = timezone(timedelta(hours=7))


# ---- calendar-based seasonal adjustment -------------------------------------
# Layered on top of the canopy/fixed dose exactly as VPD layers on top of the
# irrigation schedule: it scales the REQUEST, and every safety gate downstream
# still applies unchanged (see the ordering note in compute_doses).

class Season(NamedTuple):
    """One calendar window and what it does to each nutrient.

    first_month/last_month are inclusive 1-12 and MAY wrap the year end:
    (11, 1) means November, December, January.
    """
    name: str
    first_month: int
    last_month: int
    multipliers: Mapping[str, float]


# =============================== PLACEHOLDERS ================================
# !! THESE ARE NOT REAL AGRONOMY. They are the numbers from the feature
# !! request, kept only so the mechanism is testable. REPLACE WITH THE
# !! ADVISOR'S FIGURES before this touches a real tree.
#
# The shape to confirm with the advisor, per season:
#   - the month window (durian flowering in Thailand is commonly cited around
#     Nov-Jan, but it shifts with region, cultivar, and the year's rainfall)
#   - a multiplier per nutrient; nutrients absent from the dict are unchanged
#
# Rationale for the placeholder direction (advisor to confirm or overturn):
# flowering is when a tree is asked to set fruit rather than push leaf, so the
# usual move is more P and K and less N — excess N at flowering is a classic
# way to get vegetative flush instead of flowers.
SEASONS: tuple[Season, ...] = (
    Season(
        name="flowering",
        first_month=11,          # November   -- PLACEHOLDER, TUNE WITH ADVISOR
        last_month=1,            # ...through January (wraps the year end)
        multipliers={
            "P": 1.4,            # PLACEHOLDER, TUNE WITH ADVISOR
            "K": 1.4,            # PLACEHOLDER, TUNE WITH ADVISOR
            "N": 0.6,            # PLACEHOLDER, TUNE WITH ADVISOR
        },
    ),
)

# Flipped to False by whoever replaces the numbers above with the advisor's.
# Surfaced in the dashboard's Recommendations view so nobody approves a
# fertigation plan believing these figures were signed off when they were not.
SEASONS_ARE_PLACEHOLDERS = True
# =============================================================================


def _validate_seasons(seasons: tuple[Season, ...]) -> None:
    """Fail at import, never mid-dose. A typo here silently multiplies what a
    pump delivers into a tree, so every one of these is worth crashing over."""
    months_claimed: dict[int, str] = {}
    for s in seasons:
        for m in (s.first_month, s.last_month):
            if not 1 <= m <= 12:
                raise ValueError(f"season {s.name!r}: month {m} out of range 1-12")
        for nutrient, mult in s.multipliers.items():
            if nutrient not in ALL_NUTRIENTS:
                raise ValueError(
                    f"season {s.name!r}: unknown nutrient {nutrient!r} "
                    f"(known: {sorted(ALL_NUTRIENTS)})")
            if not 0 < mult <= 5:
                raise ValueError(
                    f"season {s.name!r}: multiplier for {nutrient} is {mult}; "
                    "expected 0 < x <= 5. A zero or negative multiplier is a "
                    "typo, not a way to disable a nutrient — drop the key.")
        for month in _months_in(s):
            if month in months_claimed:
                raise ValueError(
                    f"seasons {months_claimed[month]!r} and {s.name!r} both "
                    f"cover month {month}; overlapping windows make the applied "
                    "multiplier depend on table order. Split them explicitly.")
            months_claimed[month] = s.name


def _months_in(season: Season) -> list[int]:
    if season.first_month <= season.last_month:
        return list(range(season.first_month, season.last_month + 1))
    # wraps the year end, e.g. Nov(11) -> Jan(1)
    return list(range(season.first_month, 13)) + list(range(1, season.last_month + 1))


_validate_seasons(SEASONS)


def season_for(on_date: date | None = None) -> Season | None:
    """Which season a date falls in, or None outside every window."""
    month = (on_date or _farm_today()).month
    for season in SEASONS:
        if month in _months_in(season):
            return season
    return None


def seasonal_multiplier(nutrient: str, on_date: date | None = None
                        ) -> tuple[float, str | None]:
    """(multiplier, season_name). 1.0 and None when no season applies, or when
    the season says nothing about this nutrient."""
    season = season_for(on_date)
    if season is None:
        return 1.0, None
    mult = season.multipliers.get(nutrient)
    if mult is None:
        return 1.0, None
    return mult, season.name


def next_season_start(on_date: date | None = None
                      ) -> tuple[Season, date] | None:
    """The next season to begin strictly after on_date, and the day it starts.

    Lets the dashboard say "flowering starts in 75 days" instead of only
    reporting the present, so nobody is surprised on 1 November by N dropping
    40% on every fertigation. None when no season is configured.
    """
    today = on_date or _farm_today()
    best: tuple[Season, date] | None = None
    for season in SEASONS:
        for year in (today.year, today.year + 1):
            start = date(year, season.first_month, 1)
            if start > today and (best is None or start < best[1]):
                best = (season, start)
    return best


def _farm_today() -> date:
    return datetime.now(BANGKOK).date()


class PlantMeasure(BaseModel):
    """Validated plant measurements. Rejects nonsense (including anything an
    LLM might hallucinate) before it can reach dose math."""
    species: str = "unknown"
    height_cm: float = Field(ge=5, le=2000)
    width_cm: float = Field(ge=5, le=2000)
    growth_stage: str = "vegetative"


class Dose(BaseModel):
    nutrient: str
    amount_ml: float
    # Why this number, for the human approving the plan. Both are additive and
    # default to "no season applied", so existing consumers are unaffected.
    season: str | None = None
    season_multiplier: float = 1.0


def compute_doses(plant: PlantMeasure, deficiencies: list[str],
                  max_dose_ml: float = 500.0,
                  on_date: date | None = None) -> list[Dose]:
    """Dose plan for one plant.

    Order of operations — the seasonal layer sits between the existing dose
    model and the safety clamp, never after it:

        base      = canopy-scaled (macro)  or  fixed (micro)
        x stage_multiplier                 (macro only, unchanged)
        x seasonal_multiplier              (calendar, this layer)
        -> round, then clamp to max_dose_ml

    The clamp stays last, so a seasonal multiplier can never raise a dose above
    max_dose_ml. Nor is this the only thing standing in the way: the multiplier
    only changes what is REQUESTED. The agent's manifold still independently
    enforces the per-node/per-fluid daily cap, the dose cooldown, the tank
    level, the float interlock, and the emergency stop, and it reports
    requested_ml vs delivered_ml when it clamps. This layer cannot widen any
    of them.

    on_date lets a caller pin the calendar (tests, and reproducible previews);
    it defaults to today in farm-local time.
    """
    stage = plant.growth_stage.lower()
    multiplier = STAGE_MULTIPLIER.get(stage, 1.0)

    height_m = plant.height_cm / CM_PER_M
    width_m = plant.width_cm / CM_PER_M
    area_m2 = math.pi * (width_m / 2.0) * (height_m / 2.0)

    doses: list[Dose] = []
    seen: set[str] = set()
    for raw in deficiencies:
        nutrient = _normalize(raw)
        if nutrient is None or nutrient in seen:
            continue
        seen.add(nutrient)

        if nutrient in MACRO_NUTRIENTS:                # macro: canopy-scaled
            amount = area_m2 * BASE_RATE_ML_PER_M2[nutrient] * multiplier
        else:                                          # micro: fixed dose
            amount = MICRO_FIXED_DOSE_ML[nutrient]

        # Calendar layer. Applied to macro and micro alike — which nutrients
        # move is decided by the season table, not by the dose model.
        season_mult, season_name = seasonal_multiplier(nutrient, on_date)
        amount *= season_mult

        amount = min(round(amount, 1), max_dose_ml)    # safety clamp stays last
        if amount > 0:
            doses.append(Dose(nutrient=nutrient, amount_ml=amount,
                              season=season_name,
                              season_multiplier=season_mult))
    return doses


def _normalize(name: str) -> str | None:
    aliases = {
        "N": "N", "NITROGEN": "N",
        "P": "P", "PHOSPHORUS": "P", "PHOSPHOROUS": "P",
        "K": "K", "POTASSIUM": "K",
        "CA": "Ca", "CALCIUM": "Ca",
        "MG": "Mg", "MAGNESIUM": "Mg",
        "FE": "Fe", "IRON": "Fe",
        "MN": "Mn", "MANGANESE": "Mn",
        "ZN": "Zn", "ZINC": "Zn",
        "S": "S", "SULFUR": "S", "SULPHUR": "S",
    }
    return aliases.get(name.strip().upper())
