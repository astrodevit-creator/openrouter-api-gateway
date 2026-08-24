"""OpenRouter integration service.

Isolated so upstream API changes are easy to adapt. Responsibilities:
  * validate a key (real auth-gated call, not the public /models endpoint)
  * fetch credits/quota
  * discover models and map them to our Model schema
  * derive capabilities (free, vision, tools, streaming, modalities)

The service NEVER invents data OpenRouter does not expose. Fields that are
not available are left as defaults and clearly labeled in the UI.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any

import httpx

from app.config import get_settings
from app.models import Model

_SETTINGS = get_settings()


def _headers(api_key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": _SETTINGS.openrouter_referer,
        "X-Title": _SETTINGS.openrouter_title,
    }


def validate_key(api_key: str) -> tuple[bool, str]:
    """Return (ok, status_message). Uses /chat/completions (auth-gated)."""
    if not api_key:
        return False, "no key provided"
    body = {
        "model": "openrouter/free",
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 1,
    }
    try:
        with httpx.Client(timeout=20.0, follow_redirects=True) as client:
            r = client.post(
                f"{_SETTINGS.openrouter_base_url}/chat/completions",
                headers=_headers(api_key),
                json=body,
            )
        if r.status_code == 200:
            return True, "ok"
        try:
            msg = r.json().get("error", {}).get("message", f"HTTP {r.status_code}")
        except Exception:
            msg = f"HTTP {r.status_code}"
        return False, msg
    except Exception as e:  # network / timeout
        return False, f"network error: {e}"


def fetch_credits(api_key: str) -> dict[str, Any] | None:
    """Return OpenRouter /credits data, or None on failure.

    NOTE: OpenRouter's /credits can return an empty shell even for invalid
    keys, so it is NOT a reliable validity signal — use validate_key() for that.
    """
    try:
        with httpx.Client(timeout=20.0, follow_redirects=True) as client:
            r = client.get(f"{_SETTINGS.openrouter_base_url}/credits", headers=_headers(api_key))
        if r.status_code != 200:
            return None
        return r.json().get("data", {})
    except Exception:
        return None


def fetch_models(api_key: str) -> tuple[list[dict[str, Any]], str | None]:
    """Fetch the full model list from OpenRouter.

    Returns (model_dicts, error_message). error_message is None on success.
    """
    try:
        with httpx.Client(timeout=30.0, follow_redirects=True) as client:
            r = client.get(f"{_SETTINGS.openrouter_base_url}/models", headers=_headers(api_key))
        if r.status_code != 200:
            return [], f"HTTP {r.status_code}"
        data = r.json().get("data", [])
        return data, None
    except Exception as e:
        return [], f"network error: {e}"


def _parse_price(value: Any) -> str:
    """OpenRouter prices are per-token strings. Normalize to a clean string."""
    if value is None:
        return "0"
    if isinstance(value, (int, float)):
        return str(value)
    s = str(value).strip()
    return s or "0"


def _supports_tools(model: dict[str, Any]) -> bool:
    params = model.get("supported_parameters") or []
    return "tools" in params


def model_from_or_dict(m: dict[str, Any]) -> Model:
    """Map an OpenRouter model dict to our ORM Model (idempotent on id)."""
    arch = m.get("architecture", {}) or {}
    in_mod = arch.get("input_modalities") or []
    out_mod = arch.get("output_modalities") or []
    pricing = m.get("pricing", {}) or {}
    prompt_price = _parse_price(pricing.get("prompt"))
    completion_price = _parse_price(pricing.get("completion"))
    try:
        is_free = float(prompt_price) == 0.0 and float(completion_price) == 0.0
    except ValueError:
        is_free = prompt_price == "0" and completion_price == "0"

    provider = ""
    mid = m.get("id", "")
    if "/" in mid:
        provider = mid.split("/", 1)[0]

    return Model(
        id=mid,
        name=m.get("name", mid),
        provider=provider,
        description=m.get("description", "") or "",
        context_length=int(m.get("context_length", 0) or 0),
        prompt_price=prompt_price,
        completion_price=completion_price,
        is_free=is_free,
        input_modalities=json.dumps(in_mod),
        output_modalities=json.dumps(out_mod),
        supports_vision="image" in in_mod,
        supports_tools=_supports_tools(m),
        supports_streaming=bool(m.get("architecture", {}).get("modality") is not None),
        architecture=json.dumps(m),
    )


def discover_and_upsert(db, api_key: str) -> dict[str, Any]:
    """Fetch models and upsert into the DB. Returns a sync report."""
    raw, err = fetch_models(api_key)
    if err:
        return {"ok": False, "error": err, "count": 0}
    seen: set[str] = set()
    now = datetime.now(timezone.utc)
    for m in raw:
        mid = m.get("id")
        if not mid:
            continue
        seen.add(mid)
        orm = model_from_or_dict(m)
        existing = db.get(Model, mid)
        if existing:
            # update mutable fields, keep enabled flag
            for attr in (
                "name", "provider", "description", "context_length",
                "prompt_price", "completion_price", "is_free",
                "input_modalities", "output_modalities",
                "supports_vision", "supports_tools", "supports_streaming",
                "architecture",
            ):
                setattr(existing, attr, getattr(orm, attr))
            existing.last_seen_at = now  # type: ignore
        else:
            orm.last_seen_at = now  # type: ignore
            db.add(orm)
    db.commit()
    return {"ok": True, "error": None, "count": len(seen)}
