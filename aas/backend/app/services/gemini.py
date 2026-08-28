"""Gemini plant analyzer — hardened and advisory-only.

Changes from v1 (plant_api.py), all deliberate:
  - The API key comes from the environment, never hardcoded.
  - Gemini NEVER returns plant dimensions. In v1 an LLM's guessed height/width
    fed straight into dose size. Here the model reports species, deficiencies,
    diseases, confidence, and free-text observations only. Dose math uses the
    human-entered Plant profile from the database. This is the single most
    important safety change in the whole rewrite.
  - Output is validated against a strict schema with bounded fields; anything
    malformed is rejected rather than parsed loosely.
  - If the key is missing or the call fails, analysis degrades to an explicit
    'unavailable' result instead of crashing the request.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re

from pydantic import BaseModel, Field, ValidationError

log = logging.getLogger(__name__)

_PROMPT = (
    "You are a plant pathologist. Analyze the plant in the image. "
    "Report ONLY nutrient deficiencies among these nine: Nitrogen (N), "
    "Phosphorus (P), Potassium (K), Magnesium (Mg), Manganese (Mn), "
    "Iron (Fe), Zinc (Zn), Sulfur (S), Calcium (Ca). "
    "Distinguish them carefully by leaf age and pattern: "
    "N = uniform yellowing of OLDER leaves; "
    "S = uniform yellowing of YOUNGER leaves (this is how S differs from N); "
    "Mg = interveinal chlorosis on OLDER leaves (veins stay green); "
    "Fe = interveinal chlorosis on YOUNG leaves, fine green veins; "
    "Mn = interveinal chlorosis on YOUNG leaves but blotchy/broader than Fe; "
    "Zn = small narrow new leaves, shortened internodes (rosetting), interveinal mottling; "
    "K = scorching/necrosis along OLDER leaf margins; "
    "Ca = distorted or dying NEW growth and tip burn; "
    "P = dark green or purplish OLDER leaves, stunted growth. "
    "Also report any visible diseases and your confidence. "
    "Do NOT estimate plant size or dimensions. "
    "Respond with STRICT JSON, no markdown, exactly this shape:\n"
    '{"species": "durian", "deficiencies": ["N", "Fe"], '
    '"probabilities": {"N": 54, "Fe": 40}, '
    '"diseases": ["Phytophthora leaf blight"], '
    '"confidence": 70, "observations": "yellowing older leaves, interveinal chlorosis"}\n'
    "probabilities are integer percents 0-100. confidence is 0-100. "
    "If nothing is detected, use empty lists. Keep observations under 240 chars."
)


class AnalysisResult(BaseModel):
    species: str = Field(default="unknown", max_length=100)
    deficiencies: list[str] = Field(default_factory=list, max_length=9)
    probabilities: dict[str, int] = Field(default_factory=dict)
    diseases: list[str] = Field(default_factory=list, max_length=10)
    confidence: int = Field(default=0, ge=0, le=100)
    observations: str = Field(default="", max_length=500)
    available: bool = True
    error: str | None = None

    def normalized_deficiencies(self) -> list[str]:
        # Must match the agent's dosing._normalize aliases exactly, and only
        # ever emit fluids the hardware actually has a pump for.
        aliases = {"NITROGEN": "N", "N": "N",
                   "PHOSPHORUS": "P", "PHOSPHOROUS": "P", "P": "P",
                   "POTASSIUM": "K", "K": "K",
                   "CALCIUM": "Ca", "CA": "Ca",
                   "MAGNESIUM": "Mg", "MG": "Mg",
                   "IRON": "Fe", "FE": "Fe",
                   "MANGANESE": "Mn", "MN": "Mn",
                   "ZINC": "Zn", "ZN": "Zn",
                   "SULFUR": "S", "SULPHUR": "S", "S": "S"}
        out, seen = [], set()
        for d in self.deficiencies:
            n = aliases.get(str(d).strip().upper())
            if n and n not in seen:
                seen.add(n)
                out.append(n)
        return out


class GeminiAnalyzer:
    def __init__(self, api_key: str | None, model_name: str):
        self._model = None
        if api_key:
            try:
                import google.generativeai as genai
                genai.configure(api_key=api_key)
                self._model = genai.GenerativeModel(model_name)
            except Exception:
                log.exception("Gemini init failed; analyzer disabled")
        else:
            log.warning("GEMINI_API_KEY not set — analyzer runs in unavailable mode")

    async def analyze(self, image_bytes: bytes, mime_type: str) -> AnalysisResult:
        if self._model is None:
            return AnalysisResult(available=False,
                                  error="Gemini not configured (set GEMINI_API_KEY)")
        try:
            # google-generativeai is sync; run off the event loop
            return await asyncio.to_thread(self._analyze_sync, image_bytes, mime_type)
        except Exception as exc:
            log.exception("Gemini analyze failed")
            return AnalysisResult(available=False, error=str(exc))

    def _analyze_sync(self, image_bytes: bytes, mime_type: str) -> AnalysisResult:
        resp = self._model.generate_content(
            [_PROMPT, {"mime_type": mime_type, "data": image_bytes}]
        )
        text = (resp.text or "").strip()
        text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.MULTILINE).strip()
        try:
            raw = json.loads(text)
        except json.JSONDecodeError:
            return AnalysisResult(available=False,
                                  error="model returned non-JSON output")
        # coerce probability values to ints defensively (model may send "54%")
        probs = {}
        for k, v in (raw.get("probabilities") or {}).items():
            try:
                probs[str(k)] = int(str(v).replace("%", "").strip())
            except (TypeError, ValueError):
                continue
        raw["probabilities"] = probs
        try:
            return AnalysisResult.model_validate(raw)
        except ValidationError as exc:
            log.warning("Gemini output failed schema: %s", exc)
            return AnalysisResult(available=False, error="output failed validation")
