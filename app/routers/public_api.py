"""Public model-discovery API for gateway consumers.

GET /api/free-models?capability=text   -> free models, optionally filtered by output modality
GET /api/model-tokens                  -> total context tokens across free models

These are safe to expose to gateway users (no secrets, no admin data).
"""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import resolve_api_key
from app.models import Model

router = APIRouter()


@router.get("/api/free-models")
def free_models(request: Request, db: Session = Depends(get_db), capability: str | None = None):
    # Optional: require a gateway key (uncomment to lock down)
    # key = resolve_api_key(db, request.headers.get("authorization"))
    # if not key or key.revoked or key.disabled:
    #     return JSONResponse(status_code=401, content={"error": {"message": "Invalid key"}})
    q = db.query(Model).filter(Model.is_free == True, Model.enabled == True)  # noqa: E712
    if capability:
        q = q.filter(Model.output_modalities.contains(f'"{capability}"'))
    rows = q.order_by(Model.context_length.desc()).all()
    out = []
    for m in rows:
        out.append({
            "id": m.id,
            "name": m.name,
            "provider": m.provider,
            "context_length": m.context_length,
            "prompt_price": m.prompt_price,
            "completion_price": m.completion_price,
            "capabilities": json.loads(m.output_modalities or "[]"),
            "input_modalities": json.loads(m.input_modalities or "[]"),
            "supports_vision": m.supports_vision,
            "supports_tools": m.supports_tools,
        })
    return {"count": len(out), "capability": capability, "models": out}


@router.get("/api/model-tokens")
def model_tokens(db: Session = Depends(get_db)):
    rows = db.query(Model).filter(Model.is_free == True, Model.enabled == True).all()  # noqa: E712
    total = sum((m.context_length or 0) for m in rows)
    return {
        "count": len(rows),
        "total_context_tokens": total,
        "models": sorted(
            [{"id": m.id, "context_length": m.context_length, "name": m.name} for m in rows],
            key=lambda x: x["context_length"], reverse=True,
        ),
    }
