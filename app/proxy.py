"""Shared proxy service used by both the public gateway API and the admin
Smart Chat. Forwards a chat/completion request to OpenRouter, handles
auto-routing, streaming, usage capture and error normalization.

The admin Smart Chat calls `proxy_chat_for_admin()` which uses the admin
session (no gateway API key required). The public gateway uses the same
forwarding core but with gateway-key auth (in routers/gateway.py).
"""
from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Optional

import httpx
from sqlalchemy.orm import Session

from app import routing
from app.config import get_settings
from app.database import SessionLocal
from app.deps import get_openrouter_key
from app.models import ApiKey, Model, RequestLog

_SETTINGS = get_settings()


def _is_auto(model: str) -> bool:
    return model.strip().lower() in ("auto", "openrouter/auto", "@auto", "")


def _free_ids(db: Session) -> set[str]:
    return {m.id for m in db.query(Model).filter(Model.is_free == True, Model.enabled == True).all()}  # noqa: E712


def _free_text_ids(db: Session) -> set[str]:
    """Free, enabled models that can actually produce TEXT output."""
    rows = db.query(Model).filter(Model.is_free == True, Model.enabled == True).all()  # noqa: E712
    out = set()
    for m in rows:
        caps = (m.output_modalities or "").split(",") if m.output_modalities else []
        if not caps or "text" in caps:
            out.add(m.id)
    return out


def _resolve_model(db: Session, payload: dict) -> tuple[str, bool, str]:
    """Resolve the effective model. Returns (model_id, routed_auto, label)."""
    routed_auto = False
    label = ""
    model = (payload.get("model") or "").strip()
    if _is_auto(model):
        routed_auto = True
        chosen, label = routing.route_model(payload.get("messages", []), _free_text_ids(db))
        model = chosen
    return model, routed_auto, label


async def forward_chat(
    db: Session,
    payload: dict,
    *,
    api_key: Optional[ApiKey] = None,
    request_id: Optional[str] = None,
    chat: bool = True,
    stream: bool = True,
) -> tuple[Any, dict]:
    """Forward a chat request to OpenRouter.

    Returns (response_object, meta) where response_object is either a
    StreamingResponse (if stream=True) or a JSONResponse. `meta` contains
    request_id, routed_model, routed_auto for logging.
    """
    from fastapi.responses import JSONResponse, StreamingResponse

    start = time.time()
    request_id = request_id or str(uuid.uuid4())
    or_key = get_openrouter_key(db)
    if not or_key:
        return JSONResponse(status_code=503, content={"error": {"message": "OpenRouter key not configured by admin", "code": "no_backend"}}), {
            "request_id": request_id, "model": payload.get("model", ""), "routed_auto": False,
            "status": 503, "error": "OpenRouter not configured",
        }

    model, routed_auto, _ = _resolve_model(db, payload)
    if not model:
        return JSONResponse(status_code=400, content={"error": {"message": "model is required (or use model='auto')", "code": "bad_request"}}), {
            "request_id": request_id, "model": "unknown", "routed_auto": routed_auto, "status": 400, "error": "missing model",
        }

    is_stream = bool(stream)
    if is_stream:
        so = payload.get("stream_options") or {}
        so["include_usage"] = True
        payload["stream_options"] = so

    # Build a candidate list: primary first, then fallbacks (only in auto mode)
    candidates = [model]
    if routed_auto:
        free = list(_free_text_ids(db))  # text-capable free models only
        if model in free:
            free.remove(model)
        candidates += free[:4]  # try a few alternates on rate-limit

    upstream = f"{_SETTINGS.openrouter_base_url}/chat/completions" if chat else f"{_SETTINGS.openrouter_base_url}/completions"
    headers = {
        "Authorization": f"Bearer {or_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": _SETTINGS.openrouter_referer,
        "X-Title": _SETTINGS.openrouter_title,
    }

    last_err = None
    for attempt_model in candidates:
        payload["model"] = attempt_model
        res, meta = await _do_forward(db, api_key, payload, attempt_model, routed_auto,
                                      request_id, upstream, headers, stream, chat, start)
        status = meta.get("status")
        # Retry on upstream rate-limit only if we have more candidates
        if status in (429, 500) and attempt_model != candidates[-1]:
            last_err = meta.get("error")
            continue
        return res, meta
    # All candidates failed
    return JSONResponse(status_code=502, content={"error": {"message": f"All models failed. Last: {last_err}", "code": "upstream"}}), {
        "request_id": request_id, "model": model, "routed_auto": routed_auto, "status": 502, "error": last_err,
    }


async def _do_forward(db, api_key, payload, model, routed_auto, request_id, upstream, headers, stream, chat, start):
    """Actually perform one upstream call and record usage."""
    from fastapi.responses import JSONResponse, StreamingResponse

    if api_key is not None:
        api_key.total_requests += 1
        api_key.last_used_at = datetime.now(timezone.utc)
        db.commit()

    meta = {"request_id": request_id, "model": model, "routed_auto": routed_auto, "status": 200, "error": None}

    if stream:
        # Stream the upstream response. We open the httpx stream inside the
        # generator's own `async with` blocks (proper lifecycle) so the
        # connection stays open while we iterate. If the upstream returns a
        # non-2xx status, we read the JSON error and surface it as a retryable
        # status to the caller (which can fall back to another model).
        async def event_stream() -> AsyncIterator[bytes]:
            collected_usage = None
            err_msg = None
            status = 200
            try:
                async with httpx.AsyncClient(timeout=_SETTINGS.openrouter_timeout, follow_redirects=True) as client:
                    async with client.stream("POST", upstream, headers=headers, json=payload) as resp:
                        if resp.status_code >= 400:
                            body = b""
                            try:
                                body = await resp.aread()
                            except Exception:
                                pass
                            try:
                                err_msg = json.loads(body).get("error", {}).get("message")
                            except Exception:
                                err_msg = f"HTTP {resp.status_code}"
                            meta["status"] = resp.status_code
                            meta["error"] = err_msg
                            yield (f"data: {json.dumps({'error': {'message': err_msg, 'code': 'upstream'}})}\n\n").encode()
                            return
                        async for chunk in resp.aiter_bytes():
                            yield chunk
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
                meta["status"] = 502
                meta["error"] = str(e)
                yield (f"data: {json.dumps({'error': {'message': f'Upstream error: {e}', 'code': 'upstream'}})}\n\n").encode()
                return
            finally:
                _record(db, api_key, request_id, model, routed_auto, collected_usage, int((time.time() - start) * 1000), bool(meta["error"]), meta["error"])

        return StreamingResponse(event_stream(), media_type="text/event-stream",
                                 headers={"X-Request-Id": request_id, "Cache-Control": "no-cache", "X-Routed-Model": model}), meta

    try:
        async with httpx.AsyncClient(timeout=_SETTINGS.openrouter_timeout, follow_redirects=True) as client:
            resp = await client.post(upstream, headers=headers, json=payload)
        body = resp.content
        usage = None
        try:
            usage = json.loads(body).get("usage")
        except Exception:
            pass
        is_err = resp.status_code >= 400
        err_msg = None
        if is_err:
            try:
                err_msg = json.loads(body).get("error", {}).get("message")
            except Exception:
                err_msg = f"HTTP {resp.status_code}"
        _record(db, api_key, request_id, model, routed_auto, usage, int((time.time() - start) * 1000), is_err, err_msg)
        meta["status"] = resp.status_code
        meta["error"] = err_msg if is_err else None
        return JSONResponse(status_code=resp.status_code, content=(json.loads(body) if body else {}),
                            headers={"X-Request-Id": request_id, "X-Routed-Model": model}), meta
    except Exception as e:
        _record(db, api_key, request_id, model, routed_auto, None, int((time.time() - start) * 1000), True, str(e))
        meta["status"] = 502
        meta["error"] = str(e)
        return JSONResponse(status_code=502, content={"error": {"message": f"Upstream error: {e}", "code": "upstream"}},
                            headers={"X-Request-Id": request_id}), meta

    if api_key is not None:
        api_key.total_requests += 1
        api_key.last_used_at = datetime.now(timezone.utc)
        db.commit()

    meta = {"request_id": request_id, "model": model, "routed_auto": routed_auto, "status": 200, "error": None}

    async def event_stream() -> AsyncIterator[bytes]:
        collected_usage = None
        try:
            async with httpx.AsyncClient(timeout=_SETTINGS.openrouter_timeout, follow_redirects=True) as client:
                async with client.stream("POST", upstream, headers=headers, json=payload) as resp:
                    async for chunk in resp.aiter_bytes():
                        yield chunk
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
            yield (f"data: {json.dumps({'error': {'message': f'Upstream error: {e}', 'code': 'upstream'}})}\n\n").encode()
        finally:
            _record(db, api_key, request_id, model, routed_auto, collected_usage, int((time.time() - start) * 1000), False, None)

    if is_stream:
        return StreamingResponse(event_stream(), media_type="text/event-stream",
                                 headers={"X-Request-Id": request_id, "Cache-Control": "no-cache", "X-Routed-Model": model}), meta

    try:
        async with httpx.AsyncClient(timeout=_SETTINGS.openrouter_timeout, follow_redirects=True) as client:
            resp = await client.post(upstream, headers=headers, json=payload)
        body = resp.content
        usage = None
        try:
            usage = json.loads(body).get("usage")
        except Exception:
            pass
        is_err = resp.status_code >= 400
        err_msg = None
        if is_err:
            try:
                err_msg = json.loads(body).get("error", {}).get("message")
            except Exception:
                err_msg = f"HTTP {resp.status_code}"
        _record(db, api_key, request_id, model, routed_auto, usage, int((time.time() - start) * 1000), is_err, err_msg)
        meta["status"] = resp.status_code
        meta["error"] = err_msg if is_err else None
        return JSONResponse(status_code=resp.status_code, content=(json.loads(body) if body else {}),
                            headers={"X-Request-Id": request_id, "X-Routed-Model": model}), meta
    except Exception as e:
        _record(db, api_key, request_id, model, routed_auto, None, int((time.time() - start) * 1000), True, str(e))
        meta["status"] = 502
        meta["error"] = str(e)
        return JSONResponse(status_code=502, content={"error": {"message": f"Upstream error: {e}", "code": "upstream"}},
                            headers={"X-Request-Id": request_id}), meta


def _record(db: Session, api_key: Optional[ApiKey], request_id, model, routed_auto, usage, latency, is_err, err_msg):
    pt = ct = tt = 0
    if isinstance(usage, dict):
        pt = int(usage.get("prompt_tokens") or 0)
        ct = int(usage.get("completion_tokens") or 0)
        tt = int(usage.get("total_tokens") or (pt + ct))
    if api_key is not None:
        api_key.total_tokens += tt
        if is_err:
            api_key.total_errors += 1
    db.add(RequestLog(
        request_id=request_id,
        api_key_id=api_key.id if api_key else None,
        api_key_prefix=api_key.key_prefix if api_key else "admin",
        model=model, routed_auto=routed_auto, status_code=502 if is_err else 200, is_error=is_err,
        prompt_tokens=pt, completion_tokens=ct, total_tokens=tt, latency_ms=latency, error_message=err_msg,
    ))
    db.commit()


async def proxy_chat_for_admin(payload: dict, *, stream: bool = True):
    """Admin Smart Chat: forward using admin session, own DB session."""
    db = SessionLocal()
    try:
        return await forward_chat(db, payload, api_key=None, stream=stream)
    finally:
        db.close()
