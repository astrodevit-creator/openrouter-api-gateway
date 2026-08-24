"""Gateway API: OpenAI-compatible proxy to OpenRouter.

Endpoints:
  POST /v1/chat/completions   (streaming + non-streaming)
  POST /v1/completions        (legacy, passthrough)
  GET  /v1/models             (OpenAI-style model list from discovered models)
  GET  /health                (public health check)

Auth: a gateway API key via `Authorization: Bearer sk-gw-...`. The admin
OpenRouter key is never exposed. Requests are validated, routed (model="auto"
uses smart routing among free models), streamed, and logged with usage.
"""
from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from app import deps, routing
from app.proxy import _free_text_ids
from app.config import get_settings
from app.database import get_db
from app.deps import get_openrouter_key, resolve_api_key
from app.models import ApiKey, Model, RequestLog

router = APIRouter()
_SETTINGS = get_settings()


def _is_auto(model: str) -> bool:
    return model.strip().lower() in ("auto", "openrouter/auto", "@auto", "")


def _free_ids(db: Session) -> set[str]:
    return {m.id for m in db.query(Model).filter(Model.is_free == True, Model.enabled == True).all()}  # noqa: E712


def _rate_limit_ok(db: Session, key: ApiKey | None) -> bool:
    if not key:
        return True
    if key.disabled or key.revoked:
        return False
    limit = key.monthly_request_limit
    if limit and key.total_requests >= limit:
        return False
    return True


@router.get("/health")
def health(db: Session = Depends(get_db)):
    cfg = deps.get_or_create_config_row(db)
    configured = cfg is not None and bool(cfg.encrypted_key)
    model_count = db.query(func.count(Model.id)).scalar() or 0
    active_keys = db.query(func.count(ApiKey.id)).filter(ApiKey.revoked == False, ApiKey.disabled == False).scalar() or 0  # noqa: E712
    return {
        "status": "ok",
        "openrouter_configured": configured,
        "openrouter_connected": bool(cfg and cfg.key_valid),
        "database": "connected",
        "model_count": model_count,
        "active_keys": active_keys,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/health-check")
def health_check(db: Session = Depends(get_db)):
    return health(db)


@router.get("/v1/models")
def list_models(request: Request, db: Session = Depends(get_db)):
    api_key = resolve_api_key(db, request.headers.get("authorization"))
    if not api_key or api_key.revoked or api_key.disabled:
        return JSONResponse(status_code=401, content={"error": {"message": "Invalid or missing gateway API key", "code": "auth"}})
    rows = db.query(Model).filter(Model.enabled == True).all()  # noqa: E712
    data = [
        {
            "id": m.id,
            "object": "model",
            "created": 0,
            "owned_by": m.provider or "openrouter",
            "context_length": m.context_length,
            "is_free": m.is_free,
        }
        for m in rows
    ]
    return {"object": "list", "data": data}


@router.post("/v1/chat/completions")
async def chat_completions(request: Request, db: Session = Depends(get_db)):
    return await _proxy(request, db, chat=True)


@router.post("/v1/completions")
async def completions(request: Request, db: Session = Depends(get_db)):
    return await _proxy(request, db, chat=False)


async def _proxy(request: Request, db: Session, chat: bool):
    start = time.time()
    request_id = str(uuid.uuid4())
    auth = request.headers.get("authorization")
    api_key = resolve_api_key(db, auth)
    if not api_key or api_key.revoked or api_key.disabled:
        _log(db, request_id, None, "unknown", False, 401, True, 0, 0, 0, int((time.time() - start) * 1000), "auth failed", None)
        return JSONResponse(status_code=401, content={"error": {"message": "Invalid or missing gateway API key", "code": "auth"}})

    if not _rate_limit_ok(db, api_key):
        _log(db, request_id, api_key, "unknown", False, 429, True, 0, 0, 0, int((time.time() - start) * 1000), "rate limited", api_key.id)
        return JSONResponse(status_code=429, content={"error": {"message": "Rate limit or key limit exceeded", "code": "rate_limit"}})

    or_key = get_openrouter_key(db)
    if not or_key:
        _log(db, request_id, api_key, "unknown", False, 503, True, 0, 0, 0, int((time.time() - start) * 1000), "OpenRouter not configured", api_key.id)
        return JSONResponse(status_code=503, content={"error": {"message": "Gateway OpenRouter key not configured by admin", "code": "no_backend"}})

    # Read body (enforce size limit)
    body_bytes = await request.body()
    if len(body_bytes) > _SETTINGS.max_request_body_bytes:
        _log(db, request_id, api_key, "unknown", False, 413, True, 0, 0, 0, int((time.time() - start) * 1000), "payload too large", api_key.id)
        return JSONResponse(status_code=413, content={"error": {"message": "Request body too large", "code": "too_large"}})
    try:
        payload = json.loads(body_bytes.decode("utf-8", "replace")) if body_bytes else {}
    except Exception:
        _log(db, request_id, api_key, "unknown", False, 400, True, 0, 0, 0, int((time.time() - start) * 1000), "invalid JSON", api_key.id)
        return JSONResponse(status_code=400, content={"error": {"message": "Invalid JSON body", "code": "bad_request"}})

    # --- Resolve model (auto-routing) ---
    routed_auto = False
    routed_label = ""
    model = (payload.get("model") or "").strip()
    if _is_auto(model):
        routed_auto = True
        chosen, routed_label = routing.route_model(payload.get("messages", []), _free_text_ids(db))
        model = chosen
    if not model:
        _log(db, request_id, api_key, "unknown", False, 400, True, 0, 0, 0, int((time.time() - start) * 1000), "missing model", api_key.id)
        return JSONResponse(status_code=400, content={"error": {"message": "model is required (or use model='auto')", "code": "bad_request"}})

    # Ensure usage is reported even on streaming
    is_stream = bool(payload.get("stream"))
    if is_stream:
        so = payload.get("stream_options") or {}
        so["include_usage"] = True
        payload["stream_options"] = so

    payload["model"] = model
    upstream_url = f"{_SETTINGS.openrouter_base_url}/chat/completions" if chat else f"{_SETTINGS.openrouter_base_url}/completions"

    headers = {
        "Authorization": f"Bearer {or_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": _SETTINGS.openrouter_referer,
        "X-Title": _SETTINGS.openrouter_title,
    }

    # Update key counters (best-effort)
    api_key.total_requests += 1
    api_key.last_used_at = datetime.now(timezone.utc)
    db.commit()

    async def event_stream():
        collected_usage = None
        try:
            async with httpx.AsyncClient(timeout=_SETTINGS.openrouter_timeout, follow_redirects=True) as client:
                async with client.stream("POST", upstream_url, headers=headers, json=payload) as resp:
                    async for chunk in resp.aiter_bytes():
                        yield chunk
                        # try to capture usage from SSE lines
                        for line in chunk.split(b"\n"):
                            line = line.strip()
                            if not line.startswith(b"data:"):
                                continue
                            data = line[5:].strip()
                            if not data or data == b"[DONE]":
                                continue
                            try:
                                j = json.loads(data)
                                if isinstance(j, dict) and j.get("usage"):
                                    collected_usage = j["usage"]
                            except Exception:
                                pass
        except Exception as e:
            err = str(e)
            yield (f"data: {json.dumps({'error': {'message': f'Upstream error: {err}', 'code': 'upstream'}})}\n\n").encode()
        finally:
            latency = int((time.time() - start) * 1000)
            _record_usage(db, api_key, request_id, model, routed_auto, collected_usage, latency, False, None)

    if is_stream:
        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={"X-Request-Id": request_id, "Cache-Control": "no-cache", "X-Routed-Model": model},
        )

    # Non-streaming
    try:
        async with httpx.AsyncClient(timeout=_SETTINGS.openrouter_timeout, follow_redirects=True) as client:
            resp = await client.post(upstream_url, headers=headers, json=payload)
        latency = int((time.time() - start) * 1000)
        body = resp.content
        usage = None
        try:
            j = json.loads(body)
            usage = j.get("usage")
        except Exception:
            pass
        is_err = resp.status_code >= 400
        err_msg = None
        if is_err:
            try:
                err_msg = json.loads(body).get("error", {}).get("message")
            except Exception:
                err_msg = f"HTTP {resp.status_code}"
        _record_usage(db, api_key, request_id, model, routed_auto, usage, latency, is_err, err_msg)
        return JSONResponse(status_code=resp.status_code, content=json.loads(body) if body else {}, headers={"X-Request-Id": request_id, "X-Routed-Model": model})
    except Exception as e:
        latency = int((time.time() - start) * 1000)
        _record_usage(db, api_key, request_id, model, routed_auto, None, latency, True, str(e))
        return JSONResponse(status_code=502, content={"error": {"message": f"Upstream error: {e}", "code": "upstream"}}, headers={"X-Request-Id": request_id})


def _record_usage(db, api_key, request_id, model, routed_auto, usage, latency, is_err, err_msg):
    pt = ct = tt = 0
    if isinstance(usage, dict):
        pt = int(usage.get("prompt_tokens") or 0)
        ct = int(usage.get("completion_tokens") or 0)
        tt = int(usage.get("total_tokens") or (pt + ct))
    api_key.total_tokens += tt
    if is_err:
        api_key.total_errors += 1
    db.add(RequestLog(
        request_id=request_id, api_key_id=api_key.id, api_key_prefix=api_key.key_prefix,
        model=model, routed_auto=routed_auto, status_code=502 if is_err else 200,
        is_error=is_err, prompt_tokens=pt, completion_tokens=ct, total_tokens=tt,
        latency_ms=latency, error_message=err_msg,
    ))
    db.commit()


def _log(db, request_id, api_key, model, routed_auto, status, is_err, pt, ct, tt, latency, err_msg, api_key_id):
    db.add(RequestLog(
        request_id=request_id, api_key_id=api_key_id, api_key_prefix=api_key.key_prefix if api_key else None,
        model=model, routed_auto=routed_auto, status_code=status, is_error=is_err,
        prompt_tokens=pt, completion_tokens=ct, total_tokens=tt, latency_ms=latency, error_message=err_msg,
    ))
    db.commit()
