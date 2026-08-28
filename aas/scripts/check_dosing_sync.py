#!/usr/bin/env python3
"""Verify agent/aas_agent/dosing.py and backend/app/services/dosing.py match.

The backend file has claimed for a while that "the consistency check in the
build verifies the constants match". No such check existed, and the two files
had silently drifted: the backend's _normalize() had lost Mn, Zn, and S, so a
fertilize PREVIEW would quietly omit nutrients the agent then actually dosed.
This is that check.

    python3 scripts/check_dosing_sync.py        # exit 0 = in sync

Two levels:
  1. TEXT   — everything below the module docstring must be byte-identical.
  2. BEHAVIOUR — the constants and the public functions must agree, which
     catches a drift that a clever refactor might hide from a text diff.
"""

from __future__ import annotations

import ast
import pathlib
import sys
from datetime import date

ROOT = pathlib.Path(__file__).resolve().parent.parent
AGENT = ROOT / "agent" / "aas_agent" / "dosing.py"
BACKEND = ROOT / "backend" / "app" / "services" / "dosing.py"

failures: list[str] = []


def body_after_docstring(path: pathlib.Path) -> str:
    """Source with the module docstring stripped. The docstrings are allowed to
    differ — each says which file it is a mirror of."""
    src = path.read_text()
    tree = ast.parse(src)
    doc = ast.get_docstring(tree, clean=False)
    if doc is None:
        return src
    # Drop through the end of the docstring node, then leading blank lines.
    end = tree.body[0].end_lineno
    return "\n".join(src.splitlines()[end:]).lstrip("\n")


# ---- 1. text ----------------------------------------------------------------
a_body, b_body = body_after_docstring(AGENT), body_after_docstring(BACKEND)
if a_body != b_body:
    import difflib
    diff = list(difflib.unified_diff(
        a_body.splitlines(), b_body.splitlines(),
        fromfile="agent/aas_agent/dosing.py", tofile="backend/app/services/dosing.py",
        lineterm="", n=1))
    failures.append("bodies differ below the docstring:\n  " + "\n  ".join(diff[:40]))

# ---- 2. behaviour -----------------------------------------------------------
sys.path.insert(0, str(ROOT / "agent"))
sys.path.insert(0, str(ROOT / "backend"))
from aas_agent import dosing as agent_dosing            # noqa: E402
from app.services import dosing as backend_dosing       # noqa: E402

for const in ("BASE_RATE_ML_PER_M2", "MICRO_FIXED_DOSE_ML", "STAGE_MULTIPLIER",
              "MACRO_NUTRIENTS", "MICRO_NUTRIENTS", "ALL_NUTRIENTS",
              "CM_PER_M", "SEASONS", "BANGKOK"):
    a, b = getattr(agent_dosing, const, None), getattr(backend_dosing, const, None)
    if a != b:
        failures.append(f"{const} differs:\n    agent={a!r}\n    backend={b!r}")

# _normalize over every alias either side knows, plus junk
names = ["N", "P", "K", "Ca", "Mg", "Fe", "Mn", "Zn", "S",
         "nitrogen", "phosphorus", "phosphorous", "potassium", "calcium",
         "magnesium", "iron", "manganese", "zinc", "sulfur", "sulphur",
         "  k  ", "", "gold", "NPK"]
for n in names:
    a, b = agent_dosing._normalize(n), backend_dosing._normalize(n)
    if a != b:
        failures.append(f"_normalize({n!r}): agent={a!r} backend={b!r}")

# compute_doses across stages, sizes, and every month of the year
plant_kwargs = [
    dict(height_cm=150, width_cm=120, growth_stage="vegetative"),
    dict(height_cm=40, width_cm=30, growth_stage="seedling"),
    dict(height_cm=600, width_cm=500, growth_stage="fruiting"),
    dict(height_cm=250, width_cm=200, growth_stage="flowering"),
]
defs = ["N", "P", "K", "S", "Ca", "Mg", "Fe", "Mn", "Zn"]
for kwargs in plant_kwargs:
    ap = agent_dosing.PlantMeasure(**kwargs)
    bp = backend_dosing.PlantMeasure(**kwargs)
    for month in range(1, 13):
        d = date(2026, month, 15)
        a = [x.model_dump() for x in agent_dosing.compute_doses(ap, defs, on_date=d)]
        b = [x.model_dump() for x in backend_dosing.compute_doses(bp, defs, on_date=d)]
        if a != b:
            failures.append(
                f"compute_doses differs for {kwargs['growth_stage']} in month {month}:"
                f"\n    agent={a}\n    backend={b}")

# ---- report -----------------------------------------------------------------
if failures:
    print("DOSING ENGINES OUT OF SYNC\n")
    for f in failures:
        print("  * " + f + "\n")
    sys.exit(1)
print("dosing engines are in sync (text + behaviour, all 12 months)")
