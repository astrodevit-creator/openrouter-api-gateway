"""SQLAlchemy ORM models.

Persists: admin account, OpenRouter config, gateway API keys, discovered
models, usage stats (per request), system settings, and audit events.
"""
from __future__ import annotations

import datetime as dt
import enum
import uuid

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


class Admin(Base):
    __tablename__ = "admins"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    # bcrypt hash of the password (never stored in plaintext)
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    last_login_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class OpenRouterConfig(Base):
    """Singleton-ish row holding the admin's OpenRouter key (encrypted at rest)
    and last sync metadata. Only one active row is used (id='singleton')."""

    __tablename__ = "openrouter_config"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    # The raw key is encrypted with fernet using the app secret. Never exposed.
    encrypted_key: Mapped[str] = mapped_column(Text)
    key_valid: Mapped[bool] = mapped_column(Boolean, default=False)
    key_status: Mapped[str] = mapped_column(String(255), default="unknown")  # ok | invalid:<reason>
    configured_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    last_sync_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_sync_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    credit_total: Mapped[float | None] = mapped_column(Float, nullable=True)
    credit_used: Mapped[float | None] = mapped_column(Float, nullable=True)
    credit_granted: Mapped[float | None] = mapped_column(Float, nullable=True)


class Model(Base):
    """A discovered OpenRouter model."""

    __tablename__ = "models"

    id: Mapped[str] = mapped_column(String(255), primary_key=True)  # model id, e.g. "z-ai/glm-5.2:free"
    name: Mapped[str] = mapped_column(String(255), default="")
    provider: Mapped[str] = mapped_column(String(255), default="", index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    context_length: Mapped[int] = mapped_column(Integer, default=0)
    prompt_price: Mapped[str] = mapped_column(String(64), default="0")  # per token, string to preserve precision
    completion_price: Mapped[str] = mapped_column(String(64), default="0")
    is_free: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    input_modalities: Mapped[str] = mapped_column(Text, default="")  # JSON list
    output_modalities: Mapped[str] = mapped_column(Text, default="")  # JSON list
    supports_vision: Mapped[bool] = mapped_column(Boolean, default=False)
    supports_tools: Mapped[bool] = mapped_column(Boolean, default=False)
    supports_streaming: Mapped[bool] = mapped_column(Boolean, default=True)
    architecture: Mapped[str] = mapped_column(Text, default="")  # raw JSON
    last_seen_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class ApiKey(Base):
    """Gateway API key issued by the admin to apps/services."""

    __tablename__ = "api_keys"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    name: Mapped[str] = mapped_column(String(255), default="")
    # Only the hash of the key is stored; the plaintext is shown once at creation.
    key_hash: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    key_prefix: Mapped[str] = mapped_column(String(16), default="")  # first chars for display
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    last_used_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    disabled: Mapped[bool] = mapped_column(Boolean, default=False)
    # Optional per-key limits
    monthly_request_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    # Counters (kept in-DB so they survive restarts)
    total_requests: Mapped[int] = mapped_column(Integer, default=0)
    total_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    total_errors: Mapped[int] = mapped_column(Integer, default=0)


class RequestLog(Base):
    __tablename__ = "request_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_id: Mapped[str] = mapped_column(String(36), default=lambda: str(uuid.uuid4()), index=True)
    api_key_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    api_key_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    model: Mapped[str] = mapped_column(String(255), default="", index=True)
    routed_auto: Mapped[bool] = mapped_column(Boolean, default=False)
    status_code: Mapped[int] = mapped_column(Integer, default=0)
    is_error: Mapped[bool] = mapped_column(Boolean, default=False)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, index=True)


class Setting(Base):
    """Key/value system settings (rate limits, logging flags, etc.)."""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class AuditEvent(Base):
    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    actor: Mapped[str] = mapped_column(String(255), default="system")  # admin email or "system"
    action: Mapped[str] = mapped_column(String(128), index=True)
    detail: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, index=True)
