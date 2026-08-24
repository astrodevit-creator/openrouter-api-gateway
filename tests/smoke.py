"""Smoke test: DB init, setup-status (no admin), and that endpoints are wired."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient
from app.database import init_db, engine
from app import models  # register mappers
from app.main import app

# fresh sqlite in-memory file
import app.database as dbmod
dbmod.engine = engine
init_db()

client = TestClient(app)

print("== setup-status (fresh) ==")
r = client.get("/api/setup-status")
print(r.status_code, r.json())

print("== health (public) ==")
r = client.get("/health")
print(r.status_code, r.json())

print("== onboard with bad key (should 400, not 500) ==")
r = client.post("/api/admin/onboard", json={
    "email": "admin@local.dev",
    "password": "supersecret123",
    "openrouter_key": "sk-or-v1-deadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdead",
})
print(r.status_code, r.json())

print("== models list with no key (should 401) ==")
r = client.get("/v1/models")
print(r.status_code, r.json())

print("ALL SMOKE CHECKS DONE")
