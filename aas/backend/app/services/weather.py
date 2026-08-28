"""Weather via Open-Meteo (no API key, free, good coverage for Thailand).

Produces the raw hourly/daily forecast plus an irrigation advisory: if rain
probability over the next 12 hours exceeds the configured threshold, the
dashboard suggests skipping scheduled irrigation. This is advisory only — the
agent's local rules still run if the backend or weather is unreachable, so the
farm never depends on an internet forecast to stay safe.

Results are cached for 15 minutes to stay well within Open-Meteo's free limits.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

import httpx

log = logging.getLogger(__name__)

_ENDPOINT = "https://api.open-meteo.com/v1/forecast"
_CACHE_TTL = 900  # 15 minutes


class WeatherService:
    def __init__(self, lat: float, lon: float, rain_threshold_pct: int):
        self._lat = lat
        self._lon = lon
        self._threshold = rain_threshold_pct
        self._cache: dict | None = None
        self._cached_at = 0.0

    async def get(self) -> dict:
        if self._cache and (time.monotonic() - self._cached_at) < _CACHE_TTL:
            return self._cache
        try:
            data = await self._fetch()
            self._cache = data
            self._cached_at = time.monotonic()
            return data
        except Exception as exc:
            log.warning("weather fetch failed: %s", exc)
            if self._cache:
                return self._cache  # serve stale rather than nothing
            return self._unavailable(str(exc))

    async def _fetch(self) -> dict:
        params = {
            "latitude": self._lat, "longitude": self._lon,
            "hourly": "temperature_2m,precipitation_probability,precipitation,relative_humidity_2m",
            "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum,precipitation_probability_max",
            "timezone": "Asia/Bangkok", "forecast_days": 5,
        }
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(_ENDPOINT, params=params)
            resp.raise_for_status()
            raw = resp.json()

        hourly = self._zip_hourly(raw.get("hourly", {}))
        daily = self._zip_daily(raw.get("daily", {}))
        advisory = self._advisory(hourly)
        return {
            "fetched_at": datetime.now(timezone.utc),
            "latitude": self._lat, "longitude": self._lon,
            "hourly": hourly[:24], "daily": daily, "advisory": advisory,
        }

    def _zip_hourly(self, h: dict) -> list[dict]:
        times = h.get("time", [])
        return [{
            "time": t,
            "temp": _at(h.get("temperature_2m"), i),
            "rain_prob": _at(h.get("precipitation_probability"), i),
            "precip": _at(h.get("precipitation"), i),
            "rh": _at(h.get("relative_humidity_2m"), i),
        } for i, t in enumerate(times)]

    def _zip_daily(self, d: dict) -> list[dict]:
        times = d.get("time", [])
        return [{
            "date": t,
            "temp_max": _at(d.get("temperature_2m_max"), i),
            "temp_min": _at(d.get("temperature_2m_min"), i),
            "precip_sum": _at(d.get("precipitation_sum"), i),
            "rain_prob_max": _at(d.get("precipitation_probability_max"), i),
        } for i, t in enumerate(times)]

    def _advisory(self, hourly: list[dict]) -> dict:
        next12 = hourly[:12]
        probs = [h["rain_prob"] for h in next12 if h["rain_prob"] is not None]
        max_prob = max(probs) if probs else 0
        skip = max_prob >= self._threshold
        reason = (f"Rain likely (max {max_prob}% in next 12h ≥ {self._threshold}% "
                  "threshold) — consider skipping irrigation."
                  if skip else
                  f"No significant rain expected (max {max_prob}% in next 12h).")
        return {"skip_irrigation": skip,
                "rain_prob_next_12h_pct": max_prob, "reason": reason}

    def _unavailable(self, err: str) -> dict:
        return {
            "fetched_at": datetime.now(timezone.utc),
            "latitude": self._lat, "longitude": self._lon,
            "hourly": [], "daily": [],
            "advisory": {"skip_irrigation": False, "rain_prob_next_12h_pct": 0,
                         "reason": f"Weather unavailable ({err}); using sensor rules only."},
        }


def _at(seq, i):
    if isinstance(seq, list) and i < len(seq):
        return seq[i]
    return None
