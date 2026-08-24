"""Shared FastAPI dependencies: admin session auth, OpenRouter key access,
and audit logging.

The OpenRouter admin key is decrypted server-side from the DB and never
exposed to clients or the browser.
"""
from __future__ import annotations

import os
from typing import Optional

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app import security
from app.database import get_db
from app.models import Admin, ApiKey, OpenRouterConfig, Setting
from app.security import decrypt_secret

SESSION_COOKIE = "orfga_session"
_SENTINEL = object()


def get_or_create_config_row(db: Session) -> OpenRouterConfig | None:
    return db.query(OpenRouterConfig).order_by(OpenRouterConfig.configured_at.desc()).first()


def get_openrouter_key(db: Session) -> Optional[str]:
    """Decrypt and return the OpenRouter admin key, or None if not configured."""
    row = get_or_create_config_row(db)
    if not row or not row.encrypted_key:
        return None
    try:
        return decrypt_secret(row.encrypted_key)
    except Exception:
        return None


def require_admin(db: Session = Depends(get_db), request: Request = None) -> Admin:
    """Enforce an authenticated admin session via signed cookie."""
    token = None
    if request:
        token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    payload = security.unsign_session(token)
    if not payload:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid session")
    admin = db.get(Admin, payload)
    if not admin:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Admin not found")
    return admin


def setting_get(db: Session, key: str, default: str = "") -> str:
    row = db.get(Setting, key)
    return row.value if row else default


def setting_set(db: Session, key: str, value: str) -> None:
    row = db.get(Setting, key)
    if row:
        row.value = value
    else:
        db.add(Setting(key=key, value=value))
    db.commit()


def audit(db: Session, action: str, detail: str = "", actor: str = "system") -> None:
    from app.models import AuditEvent

    db.add(AuditEvent(actor=actor, action=action, detail=detail))
    db.commit()


def resolve_api_key(db: Session, authorization: Optional[str]) -> ApiKey | None:
    """Resolve a gateway API key from the Authorization header (Bearer sk-gw-...)."""
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer":
        return None
    token = token.strip()
    if not token.startswith("sk-gw-") and not token.startswith("sk-gw"):
        return None
    key_hash = security.hash_api_key(token)
    return db.query(ApiKey).filter(ApiKey.key_hash == key_hash).first()
