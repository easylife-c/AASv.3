"""Backend settings. Everything secret or deployment-specific comes from the
environment (.env in development) — nothing sensitive lives in code."""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://aas:aas@localhost:5432/aas"

    jwt_secret: str = "change-me-before-any-deployment"
    jwt_expire_hours: int = 12

    mqtt_host: str = "localhost"
    mqtt_port: int = 1883
    mqtt_username: str | None = None
    mqtt_password: str | None = None

    gemini_api_key: str | None = None
    gemini_model: str = "gemini-2.5-flash"

    discord_webhook_url: str | None = None

    farm_lat: float = 13.7563
    farm_lon: float = 100.5018
    rain_skip_threshold_pct: int = 60

    upload_dir: str = "./uploads"
    max_upload_mb: int = 10
    # Comma-separated EXACT origins (scheme + host + port). Never "*": this API
    # is served with allow_credentials=True, and browsers reject that pairing
    # anyway — but the guard below fails loudly rather than leaving you with a
    # dashboard that mysteriously cannot call its own backend.
    cors_origins: str = "http://localhost:5173,http://localhost:3000"

    # Set ENVIRONMENT=production in .env before exposing this to the internet.
    # It does not change behaviour; it turns on the startup checks in
    # check_production_readiness(), which refuse to boot on a placeholder
    # secret or a localhost-only CORS list.
    environment: str = "development"

    # Safety mirror of the agent's per-dose clamp, used for previews only.
    # The agent remains the enforcer.
    max_dose_ml: float = 500.0

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def is_production(self) -> bool:
        return self.environment.strip().lower() in ("production", "prod")


DEFAULT_JWT_SECRET = "change-me-before-any-deployment"


def check_production_readiness(s: "Settings") -> list[str]:
    """Settings that are fine on a laptop and dangerous on the internet.

    Returns a list of problems. Called at startup: fatal when
    ENVIRONMENT=production, a warning otherwise, so development is unaffected.
    """
    problems: list[str] = []

    if s.jwt_secret == DEFAULT_JWT_SECRET:
        problems.append(
            "JWT_SECRET is still the shipped placeholder. Anyone with a copy of "
            "this repo can mint an admin token for your farm. Generate one with:"
            "  python3 -c 'import secrets; print(secrets.token_urlsafe(48))'")
    elif len(s.jwt_secret) < 32:
        problems.append(
            f"JWT_SECRET is only {len(s.jwt_secret)} characters; use at least 32 "
            "(token_urlsafe(48) gives 64).")

    origins = s.cors_origin_list
    if "*" in origins:
        problems.append(
            "CORS_ORIGINS contains '*'. With allow_credentials=True that is both "
            "unsafe and rejected by browsers. List your exact dashboard origin, "
            "e.g. https://farm.example.com")
    if not origins:
        problems.append("CORS_ORIGINS is empty — the dashboard will be blocked.")
    local = [o for o in origins if "localhost" in o or "127.0.0.1" in o]
    if local and len(local) == len(origins):
        problems.append(
            f"CORS_ORIGINS is localhost-only ({', '.join(origins)}). Set it to the "
            "domain the dashboard is actually served from.")
    for o in origins:
        if o != "*" and not o.startswith("https://") and "localhost" not in o \
                and "127.0.0.1" not in o:
            problems.append(
                f"CORS origin {o!r} is not https. Tokens sent over http are "
                "readable by anyone on the path.")

    if not (s.mqtt_username and s.mqtt_password):
        problems.append(
            "MQTT_USERNAME/MQTT_PASSWORD are unset — the broker is either "
            "anonymous or the backend cannot reach it. Run "
            "./deploy/gen-mqtt-credentials.sh")

    return problems


@lru_cache
def get_settings() -> Settings:
    return Settings()
