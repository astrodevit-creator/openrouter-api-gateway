"""Application configuration loaded from environment variables.

Only variables that are genuinely necessary are required. The OpenRouter
admin key is NOT required at startup — it is entered via the onboarding
flow and stored securely in the database.
"""
from __future__ import annotations

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- Core ---
    app_name: str = "OpenRouter Free Gateway"
    host: str = "0.0.0.0"
    port: int = 8000
    # Secret used to sign admin sessions (CSRF/session cookies).
    # If not set, a random one is generated per-process (sessions reset on restart).
    secret_key: str = ""
    base_url: str = "http://localhost:8000"

    # --- Database ---
    database_url: str = "sqlite:///./gateway.db"

    # --- OpenRouter ---
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_referer: str = "https://openrouter-free-gateway.local"
    openrouter_title: str = "OpenRouter Free Gateway"
    # Upstream request timeout (seconds)
    openrouter_timeout: float = 120.0

    # --- Gateway behavior ---
    enable_rate_limit: bool = True
    # Requests per minute per gateway API key (0 = unlimited)
    rate_limit_per_minute: int = 60
    enable_auto_routing: bool = True
    # Default model when client sends model="auto"
    default_auto_model: str = "openrouter/free"
    max_request_body_bytes: int = 16 * 1024 * 1024  # 16 MB

    # --- Admin auth ---
    # Initial admin password. If unset and no admin exists, onboarding creates one.
    admin_email: str = "admin@local.dev"
    admin_password: str = ""
    session_expire_hours: int = 12

    # --- Logging ---
    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()


def get_secret_key(settings: Settings) -> str:
    """Return a stable secret key for session signing."""
    if settings.secret_key:
        return settings.secret_key
    # Fall back to a file-based persisted key so sessions survive restarts
    # without requiring an env var. Generated once.
    import os
    from pathlib import Path

    key_path = Path(".secret_key")
    if key_path.exists():
        return key_path.read_text(encoding="utf-8").strip()
    import secrets

    val = secrets.token_hex(32)
    try:
        key_path.write_text(val, encoding="utf-8")
    except Exception:
        pass
    return val
