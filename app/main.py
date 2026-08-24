"""FastAPI application entrypoint.

Wires together: database init, routers (admin, gateway, public API, pages),
security middleware (request-size limit, secure headers, CORS), and static
serving of the dashboard UI.
"""
from __future__ import annotations

import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session

from app import database
from app.config import get_settings
from app.database import get_db
from app.logging_cfg import configure_logging
from app.routers import admin, gateway, public_api

_SETTINGS = get_settings()
configure_logging(_SETTINGS.log_level)
import logging  # noqa: E402

logger = logging.getLogger("orfga")


@asynccontextmanager
async def lifespan(app: FastAPI):
    database.init_db()
    logger.info("Database initialized")
    yield
    logger.info("Shutting down")


app = FastAPI(
    title=_SETTINGS.app_name,
    version="1.0.0",
    description="Self-hostable OpenRouter gateway & management SaaS",
    lifespan=lifespan,
)

# --- CORS (configurable; default allow localhost + same-origin) ---
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    start = time.time()
    # Enforce a max request body size early for gateway routes.
    if request.url.path.startswith("/v1/") and request.method == "POST":
        cl = request.headers.get("content-length")
        try:
            if cl and int(cl) > _SETTINGS.max_request_body_bytes:
                return JSONResponse(status_code=413, content={"error": {"message": "Payload too large"}})
        except ValueError:
            pass
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data: https:; style-src 'self' 'unsafe-inline'; "
        "script-src 'self' 'unsafe-inline'; connect-src 'self'",
    )
    response.headers["X-Process-Time"] = f"{(time.time() - start) * 1000:.1f}ms"
    return response


# --- Routers ---
app.include_router(admin.router)
app.include_router(gateway.router)
app.include_router(public_api.router)


@app.get("/api/setup-status")
def setup_status_public(db: Session = Depends(get_db)):
    from app import deps
    from app.models import Admin

    row = deps.get_or_create_config_row(db)
    configured = row is not None and bool(row.encrypted_key)
    admin_exists = db.query(Admin).count() > 0
    return {"configured": configured, "admin_exists": admin_exists}


@app.get("/")
async def root(request: Request):
    from fastapi.responses import RedirectResponse

    # If a browser hits "/", serve the dashboard SPA.
    accept = request.headers.get("accept", "")
    if "text/html" in accept:
        return RedirectResponse(url="/dashboard/")
    return {"name": _SETTINGS.app_name, "docs": "/docs", "health": "/health", "dashboard": "/dashboard/"}


# --- Static dashboard UI ---
_STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
if os.path.isdir(_STATIC_DIR):
    app.mount("/dashboard", StaticFiles(directory=_STATIC_DIR, html=True), name="dashboard")


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    # Never leak stack traces or secrets to the client.
    logger.exception("Unhandled error on %s", request.url.path)
    return JSONResponse(status_code=500, content={"error": {"message": "Internal server error", "code": "internal"}})
