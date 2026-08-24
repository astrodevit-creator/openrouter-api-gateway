"""Pydantic schemas for API requests/responses."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, EmailStr, Field


# ---- Auth / onboarding ----
class AdminLogin(BaseModel):
    email: EmailStr
    password: str


class OnboardingSubmit(BaseModel):
    email: EmailStr
    password: str
    openrouter_key: str = Field(..., min_length=10)


class SetupStatus(BaseModel):
    configured: bool
    admin_exists: bool
    key_valid: bool | None = None
    key_status: str | None = None


# ---- OpenRouter config ----
class OpenRouterConfigUpdate(BaseModel):
    openrouter_key: str | None = Field(default=None, min_length=10)


class OpenRouterTestResult(BaseModel):
    ok: bool
    status: str
    detail: str | None = None


# ---- API keys ----
class ApiKeyCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    monthly_request_limit: int | None = Field(default=None, ge=0)
    notes: str = ""


class ApiKeyOut(BaseModel):
    id: str
    name: str
    key_prefix: str
    created_at: datetime
    last_used_at: datetime | None
    revoked: bool
    disabled: bool
    monthly_request_limit: int | None
    notes: str
    total_requests: int
    total_tokens: int
    total_errors: int


class ApiKeyCreated(BaseModel):
    id: str
    name: str
    key_prefix: str
    # Shown ONLY at creation time, never persisted or returned again.
    plaintext_key: str


# ---- Models ----
class ModelOut(BaseModel):
    id: str
    name: str
    provider: str
    description: str
    context_length: int
    prompt_price: str
    completion_price: str
    is_free: bool
    input_modalities: list[str] = []
    output_modalities: list[str] = []
    supports_vision: bool
    supports_tools: bool
    supports_streaming: bool
    enabled: bool
    last_seen_at: datetime | None = None


# ---- Usage / logs ----
class RequestLogOut(BaseModel):
    request_id: str
    api_key_prefix: str | None
    model: str
    routed_auto: bool
    status_code: int
    is_error: bool
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    latency_ms: int
    error_message: str | None
    created_at: datetime


class UsageSummary(BaseModel):
    total_requests: int
    total_tokens: int
    total_prompt_tokens: int
    total_completion_tokens: int
    total_errors: int
    by_model: list[dict[str, Any]]
    by_key: list[dict[str, Any]]
    recent: list[RequestLogOut]
    openrouter_credits: dict[str, Any] | None = None


class HealthOut(BaseModel):
    status: str
    openrouter_configured: bool
    openrouter_connected: bool
    database: str
    model_count: int
    active_keys: int
