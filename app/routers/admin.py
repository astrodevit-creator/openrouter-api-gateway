"""Admin API: onboarding, auth, OpenRouter config, API-key management,
model synchronization, usage/analytics, and settings.

All endpoints here require admin authentication (except onboarding/login/setup-status).
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from app import deps, openrouter, security
from app.database import get_db
from app.deps import (
    audit,
    get_openrouter_key,
    get_or_create_config_row,
    require_admin,
    resolve_api_key,
    setting_get,
    setting_set,
)
from app.models import Admin, ApiKey, Model, OpenRouterConfig, RequestLog
from app.proxy import proxy_chat_for_admin
from app.routing import route_model
from app.schemas import (
    AdminLogin,
    ApiKeyCreate,
    ApiKeyCreated,
    ApiKeyOut,
    HealthOut,
    ModelOut,
    OnboardingSubmit,
    OpenRouterConfigUpdate,
    OpenRouterTestResult,
    SetupStatus,
    UsageSummary,
)

router = APIRouter(prefix="/api/admin", tags=["admin"])

SESSION_COOKIE = deps.SESSION_COOKIE


# ---------------------------------------------------------------------------
# Onboarding / auth
# ---------------------------------------------------------------------------
@router.get("/setup-status", response_model=SetupStatus)
def setup_status(db: Session = Depends(get_db)):
    admin_exists = db.query(Admin).count() > 0
    cfg = get_or_create_config_row(db)
    configured = cfg is not None and bool(cfg.encrypted_key)
    return SetupStatus(
        configured=configured,
        admin_exists=admin_exists,
        key_valid=cfg.key_valid if cfg else None,
        key_status=cfg.key_status if cfg else None,
    )


@router.post("/onboard", response_model=SetupStatus)
def onboard(payload: OnboardingSubmit, request: Request, db: Session = Depends(get_db)):
    if db.query(Admin).count() > 0:
        raise HTTPException(status_code=400, detail="Admin already exists. Use login.")
    # Validate the key BEFORE persisting anything.
    ok, status_msg = openrouter.validate_key(payload.openrouter_key)
    if not ok:
        raise HTTPException(status_code=400, detail=f"OpenRouter key invalid: {status_msg}")

    # Create admin
    admin = Admin(email=payload.email, password_hash=security.hash_password(payload.password))
    db.add(admin)
    db.flush()

    # Store encrypted OpenRouter key
    row = OpenRouterConfig(
        encrypted_key=security.encrypt_secret(payload.openrouter_key),
        key_valid=True,
        key_status="ok",
    )
    db.add(row)
    db.commit()

    # Auto-discover models
    _sync_models(db, payload.openrouter_key)

    # Issue session
    token = security.sign_session(admin.id)
    resp = JSONResponse(content=SetupStatus(configured=True, admin_exists=True, key_valid=True, key_status="ok").model_dump())
    resp.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax", max_age=60 * 60 * 12)
    audit(db, "onboard", f"admin {payload.email} created; key valid", actor=payload.email)
    return resp


@router.post("/login")
def login(payload: AdminLogin, db: Session = Depends(get_db)):
    admin = db.query(Admin).filter(Admin.email == payload.email).first()
    if not admin or not security.verify_password(payload.password, admin.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    admin.last_login_at = datetime.now(timezone.utc)
    db.commit()
    token = security.sign_session(admin.id)
    resp = JSONResponse(content={"ok": True})
    resp.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax", max_age=60 * 60 * 12)
    audit(db, "login", f"admin {admin.email} logged in", actor=admin.email)
    return resp


@router.post("/logout")
def logout(response: JSONResponse, admin: Admin = Depends(require_admin)):
    response = JSONResponse(content={"ok": True})
    response.delete_cookie(SESSION_COOKIE)
    return response


# ---------------------------------------------------------------------------
# OpenRouter config
# ---------------------------------------------------------------------------
@router.post("/openrouter/test", response_model=OpenRouterTestResult)
def test_openrouter(payload: OpenRouterConfigUpdate, admin: Admin = Depends(require_admin), db: Session = Depends(get_db)):
    if not payload.openrouter_key:
        raise HTTPException(status_code=400, detail="openrouter_key required")
    ok, msg = openrouter.validate_key(payload.openrouter_key)
    return OpenRouterTestResult(ok=ok, status=("ok" if ok else "invalid"), detail=msg)


@router.post("/openrouter/save")
def save_openrouter(payload: OpenRouterConfigUpdate, admin: Admin = Depends(require_admin), db: Session = Depends(get_db)):
    if not payload.openrouter_key:
        raise HTTPException(status_code=400, detail="openrouter_key required")
    ok, msg = openrouter.validate_key(payload.openrouter_key)
    if not ok:
        raise HTTPException(status_code=400, detail=f"OpenRouter key invalid: {msg}")
    row = get_or_create_config_row(db)
    if not row:
        row = OpenRouterConfig()
        db.add(row)
    row.encrypted_key = security.encrypt_secret(payload.openrouter_key)
    row.key_valid = True
    row.key_status = "ok"
    row.configured_at = datetime.now(timezone.utc)
    db.commit()
    audit(db, "openrouter.save", "key updated and validated", actor=admin.email)
    return {"ok": True}


@router.post("/openrouter/sync")
def sync_models(admin: Admin = Depends(require_admin), db: Session = Depends(get_db)):
    key = get_openrouter_key(db)
    if not key:
        raise HTTPException(status_code=400, detail="OpenRouter key not configured")
    report = _sync_models(db, key)
    if not report["ok"]:
        raise HTTPException(status_code=502, detail=report["error"])
    audit(db, "openrouter.sync", f"synced {report['count']} models", actor=admin.email)
    return {"ok": True, "count": report["count"]}


def _sync_models(db: Session, key: str) -> dict:
    report = openrouter.discover_and_upsert(db, key)
    if report["ok"]:
        row = get_or_create_config_row(db)
        if row:
            row.last_sync_at = datetime.now(timezone.utc)
            row.last_sync_error = None
            row.key_valid = True
            row.key_status = "ok"
            credits = openrouter.fetch_credits(key)
            if credits:
                row.credit_total = credits.get("total_credits")
                row.credit_used = credits.get("total_usage") or credits.get("used_credits")
                row.credit_granted = credits.get("total_granted_credits")
            db.commit()
    else:
        row = get_or_create_config_row(db)
        if row:
            row.last_sync_error = report["error"]
            db.commit()
    return report


@router.get("/openrouter/status")
def openrouter_status(admin: Admin = Depends(require_admin), db: Session = Depends(get_db)):
    row = get_or_create_config_row(db)
    credits = None
    if row:
        credits = {
            "total_credits": row.credit_total,
            "used_credits": row.credit_used,
            "granted_credits": row.credit_granted,
            "last_sync_at": row.last_sync_at.isoformat() if row.last_sync_at else None,
            "last_sync_error": row.last_sync_error,
        }
    return {
        "configured": row is not None and bool(row.encrypted_key),
        "key_valid": row.key_valid if row else False,
        "key_status": row.key_status if row else None,
        "credits": credits,
        # Clearly mark what OpenRouter does NOT expose
        "notes": {
            "rate_limits": "OpenRouter does not expose per-key rate limits via the free API.",
            "cost_calculation": "Credits are reported by OpenRouter; per-model cost is derived from pricing fields when available.",
        },
    }


# ---------------------------------------------------------------------------
# API keys
# ---------------------------------------------------------------------------
@router.get("/keys", response_model=list[ApiKeyOut])
def list_keys(admin: Admin = Depends(require_admin), db: Session = Depends(get_db)):
    keys = db.query(ApiKey).order_by(ApiKey.created_at.desc()).all()
    return [_serialize_key(k) for k in keys]


@router.post("/keys", response_model=ApiKeyCreated)
def create_key(payload: ApiKeyCreate, admin: Admin = Depends(require_admin), db: Session = Depends(get_db)):
    plaintext, key_hash, prefix = security.generate_api_key()
    key = ApiKey(
        name=payload.name,
        key_hash=key_hash,
        key_prefix=prefix,
        monthly_request_limit=payload.monthly_request_limit,
        notes=payload.notes,
    )
    db.add(key)
    db.commit()
    db.refresh(key)
    audit(db, "key.create", f"created key '{payload.name}' ({prefix}...)", actor=admin.email)
    return ApiKeyCreated(id=key.id, name=key.name, key_prefix=key.key_prefix, plaintext_key=plaintext)


@router.post("/keys/{key_id}/revoke")
def revoke_key(key_id: str, admin: Admin = Depends(require_admin), db: Session = Depends(get_db)):
    key = db.get(ApiKey, key_id)
    if not key:
        raise HTTPException(status_code=404, detail="Key not found")
    key.revoked = True
    key.disabled = True
    db.commit()
    audit(db, "key.revoke", f"revoked key {key.name}", actor=admin.email)
    return {"ok": True}


@router.post("/keys/{key_id}/rotate")
def rotate_key(key_id: str, admin: Admin = Depends(require_admin), db: Session = Depends(get_db)):
    key = db.get(ApiKey, key_id)
    if not key:
        raise HTTPException(status_code=404, detail="Key not found")
    plaintext, key_hash, prefix = security.generate_api_key()
    key.key_hash = key_hash
    key.key_prefix = prefix
    key.revoked = False
    key.disabled = False
    key.last_used_at = None
    db.commit()
    audit(db, "key.rotate", f"rotated key {key.name}", actor=admin.email)
    return {"ok": True, "plaintext_key": plaintext, "key_prefix": prefix}


@router.post("/keys/{key_id}/disable")
def disable_key(key_id: str, admin: Admin = Depends(require_admin), db: Session = Depends(get_db)):
    key = db.get(ApiKey, key_id)
    if not key:
        raise HTTPException(status_code=404, detail="Key not found")
    key.disabled = not key.disabled
    db.commit()
    return {"ok": True, "disabled": key.disabled}


def _serialize_key(k: ApiKey) -> ApiKeyOut:
    return ApiKeyOut(
        id=k.id, name=k.name, key_prefix=k.key_prefix, created_at=k.created_at,
        last_used_at=k.last_used_at, revoked=k.revoked, disabled=k.disabled,
        monthly_request_limit=k.monthly_request_limit, notes=k.notes,
        total_requests=k.total_requests, total_tokens=k.total_tokens, total_errors=k.total_errors,
    )


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------
@router.get("/models", response_model=list[ModelOut])
def list_models(
    admin: Admin = Depends(require_admin),
    db: Session = Depends(get_db),
    capability: Optional[str] = None,
    free_only: bool = False,
    search: Optional[str] = None,
    sort: str = "context_length",
):
    q = db.query(Model)
    if free_only:
        q = q.filter(Model.is_free == True)  # noqa: E712
    if capability:
        # output modality filter
        q = q.filter(Model.output_modalities.contains(f'"{capability}"'))
    if search:
        like = f"%{search}%"
        q = q.filter((Model.id.ilike(like)) | (Model.name.ilike(like)) | (Model.provider.ilike(like)))
    if sort == "context_length":
        q = q.order_by(Model.context_length.desc())
    elif sort == "name":
        q = q.order_by(Model.name.asc())
    elif sort == "created":
        q = q.order_by(Model.last_seen_at.desc())
    rows = q.all()
    return [_serialize_model(m) for m in rows]


def _serialize_model(m: Model) -> ModelOut:
    import json as _json

    return ModelOut(
        id=m.id, name=m.name, provider=m.provider, description=m.description,
        context_length=m.context_length, prompt_price=m.prompt_price,
        completion_price=m.completion_price, is_free=m.is_free,
        input_modalities=_json.loads(m.input_modalities or "[]"),
        output_modalities=_json.loads(m.output_modalities or "[]"),
        supports_vision=m.supports_vision, supports_tools=m.supports_tools,
        supports_streaming=m.supports_streaming, enabled=m.enabled,
        last_seen_at=m.last_seen_at,
    )


@router.post("/models/{model_id}/toggle")
def toggle_model(model_id: str, admin: Admin = Depends(require_admin), db: Session = Depends(get_db)):
    m = db.get(Model, model_id)
    if not m:
        raise HTTPException(status_code=404, detail="Model not found")
    m.enabled = not m.enabled
    db.commit()
    return {"ok": True, "enabled": m.enabled}


# ---------------------------------------------------------------------------
# Usage / analytics
# ---------------------------------------------------------------------------
@router.get("/usage", response_model=UsageSummary)
def usage(admin: Admin = Depends(require_admin), db: Session = Depends(get_db)):
    total = db.query(func.count(RequestLog.id)).scalar() or 0
    tok = db.query(
        func.coalesce(func.sum(RequestLog.prompt_tokens), 0),
        func.coalesce(func.sum(RequestLog.completion_tokens), 0),
        func.coalesce(func.sum(RequestLog.total_tokens), 0),
        func.coalesce(func.sum(RequestLog.total_tokens), 0),  # placeholder, errors counted separately
    ).first()
    errors = db.query(func.count(RequestLog.id)).filter(RequestLog.is_error == True).scalar() or 0  # noqa: E712
    # by model
    by_model = (
        db.query(RequestLog.model, func.count(RequestLog.id), func.coalesce(func.sum(RequestLog.total_tokens), 0))
        .group_by(RequestLog.model)
        .order_by(func.coalesce(func.sum(RequestLog.total_tokens), 0).desc())
        .limit(15)
        .all()
    )
    by_key = (
        db.query(RequestLog.api_key_prefix, func.count(RequestLog.id), func.coalesce(func.sum(RequestLog.total_tokens), 0))
        .group_by(RequestLog.api_key_prefix)
        .order_by(func.coalesce(func.sum(RequestLog.total_tokens), 0).desc())
        .limit(15)
        .all()
    )
    recent = db.query(RequestLog).order_by(RequestLog.created_at.desc()).limit(50).all()
    row = get_or_create_config_row(db)
    credits = None
    if row:
        credits = {
            "total_credits": row.credit_total,
            "used_credits": row.credit_used,
            "granted_credits": row.credit_granted,
        }
    return UsageSummary(
        total_requests=total,
        total_tokens=int(tok[2] or 0),
        total_prompt_tokens=int(tok[0] or 0),
        total_completion_tokens=int(tok[1] or 0),
        total_errors=int(errors or 0),
        by_model=[{"model": m, "requests": r, "tokens": t} for m, r, t in by_model],
        by_key=[{"key": k or "unknown", "requests": r, "tokens": t} for k, r, t in by_key],
        recent=[_serialize_log(l) for l in recent],
        openrouter_credits=credits,
    )


def _serialize_log(l: RequestLog):
    return {
        "request_id": l.request_id,
        "api_key_prefix": l.api_key_prefix,
        "model": l.model,
        "routed_auto": l.routed_auto,
        "status_code": l.status_code,
        "is_error": l.is_error,
        "prompt_tokens": l.prompt_tokens,
        "completion_tokens": l.completion_tokens,
        "total_tokens": l.total_tokens,
        "latency_ms": l.latency_ms,
        "error_message": l.error_message,
        "created_at": l.created_at,
    }


@router.get("/logs")
def logs(admin: Admin = Depends(require_admin), db: Session = Depends(get_db), limit: int = 100):
    rows = db.query(RequestLog).order_by(RequestLog.created_at.desc()).limit(limit).all()
    return [_serialize_log(l) for l in rows]


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
@router.get("/settings")
def get_settings(admin: Admin = Depends(require_admin), db: Session = Depends(get_db)):
    from app.config import get_settings

    s = get_settings()
    return {
        "rate_limit_per_minute": int(setting_get(db, "rate per minute", str(s.rate_limit_per_minute))),
        "enable_auto_routing": setting_get(db, "auto_routing", str(s.enable_auto_routing)) == "True",
        "enable_rate_limit": setting_get(db, "rate_limit", str(s.enable_rate_limit)) == "True",
        "default_auto_model": setting_get(db, "default_auto_model", s.default_auto_model),
    }


@router.post("/settings")
def update_settings(payload: dict, admin: Admin = Depends(require_admin), db: Session = Depends(get_db)):
    for k, v in payload.items():
        setting_set(db, k, str(v))
    audit(db, "settings.update", f"updated {list(payload.keys())}", actor=admin.email)
    return {"ok": True}


@router.get("/health", response_model=HealthOut)
def health(admin: Admin = Depends(require_admin), db: Session = Depends(get_db)):
    cfg = get_or_create_config_row(db)
    model_count = db.query(func.count(Model.id)).scalar() or 0
    active_keys = db.query(func.count(ApiKey.id)).filter(ApiKey.revoked == False, ApiKey.disabled == False).scalar() or 0  # noqa: E712
    return HealthOut(
        status="ok",
        openrouter_configured=cfg is not None and bool(cfg.encrypted_key),
        openrouter_connected=bool(cfg and cfg.key_valid),
        database="connected",
        model_count=model_count,
        active_keys=active_keys,
    )


# ---------------------------------------------------------------------------
# Smart Chat (admin) — talk to models directly from the dashboard
# ---------------------------------------------------------------------------
@router.post("/chat")
async def smart_chat(payload: dict, admin: Admin = Depends(require_admin), db: Session = Depends(get_db)):
    """OpenAI-compatible chat for the admin UI. Uses model='auto' if omitted.
    Streams SSE when stream=true; falls back to JSON otherwise."""
    if not payload.get("messages"):
        return JSONResponse(status_code=400, content={"error": {"message": "messages required", "code": "bad_request"}})
    payload = dict(payload)
    payload.setdefault("model", "auto")
    payload.setdefault("stream", True)
    stream = bool(payload.get("stream"))
    resp, meta = await proxy_chat_for_admin(payload, stream=stream)
    return resp
