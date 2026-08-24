"""End-to-end test of the full SaaS flow using a mocked OpenRouter backend.

We monkeypatch app.openrouter.validate_key / fetch_models / fetch_credits so we
don't need a real (paid) key, while still exercising every real code path:
onboarding, model discovery+upsert, gateway key creation, authenticated chat
proxy with usage capture, and usage aggregation.
"""
import os, sys, json, types, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Use an isolated temp DB so tests don't depend on prior state.
_tmp = os.path.join(tempfile.gettempdir(), "orfga_test.db")
if os.path.exists(_tmp):
    os.remove(_tmp)
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}"

from fastapi.testclient import TestClient
from app import database, openrouter, models as orm_models
from app.main import app

database.init_db()

# ---- Mock OpenRouter integration ----
SAMPLE = [
    {"id": "z-ai/glm-5.2:free", "name": "GLM 5.2 Free", "context_length": 256000,
     "pricing": {"prompt": "0", "completion": "0"},
     "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
     "supported_parameters": ["tools"]},
    {"id": "nvidia/nemotron-3-ultra-550b-a55b:free", "name": "Nemotron 3 Ultra Free", "context_length": 1000000,
     "pricing": {"prompt": "0", "completion": "0"},
     "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
     "supported_parameters": ["tools"]},
    {"id": "liquid/lfm-2.5-2.6b:free", "name": "LFM2.5 Free", "context_length": 65536,
     "pricing": {"prompt": "0.00001", "completion": "0"},  # NOT free
     "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
     "supported_parameters": []},
]

def fake_validate(key):
    return (True, "ok") if key == "sk-or-v1-goodkeygoodkeygoodkeygoodkeygoodkey" else (False, "User not found.")

def fake_fetch_models(key):
    return (SAMPLE, None)

def fake_fetch_credits(key):
    return {"total_credits": 5.0, "total_usage": 0.0, "total_granted_credits": 5.0}

openrouter.validate_key = fake_validate
openrouter.fetch_models = fake_fetch_models
openrouter.fetch_credits = fake_fetch_credits

client = TestClient(app)
results = []

def check(name, cond, extra=""):
    results.append((name, cond, extra))
    print(("PASS" if cond else "FAIL"), name, extra)

# 1. Fresh setup status
r = client.get("/api/setup-status")
check("setup-status fresh", r.json() == {"configured": False, "admin_exists": False}, str(r.json()))

# 2. Onboard with BAD key -> 400
r = client.post("/api/admin/onboard", json={"email": "a@b.dev", "password": "pw123456", "openrouter_key": "sk-or-v1-bad"})
check("onboard rejects bad key", r.status_code == 400, str(r.status_code))
check("no admin created on bad key", client.get("/api/setup-status").json()["admin_exists"] is False)

# 3. Onboard with GOOD key -> 200 + session cookie
r = client.post("/api/admin/onboard", json={"email": "a@b.dev", "password": "pw123456", "openrouter_key": "sk-or-v1-goodkeygoodkeygoodkeygoodkeygoodkey"})
check("onboard success", r.status_code == 200, str(r.status_code))
cookie = r.cookies.get("orfga_session")
check("session cookie set", bool(cookie), str(bool(cookie)))

# 4. Models discovered
r = client.get("/api/admin/models", cookies={"orfga_session": cookie})
mods = r.json()
check("models discovered (2 free + 1 paid)", len(mods) == 3, f"count={len(mods)}")
check("free flag correct", all((m["is_free"] == (m["id"] != "liquid/lfm-2.5-2.6b:free")) for m in mods))
check("tools capability detected", any(m["supports_tools"] for m in mods))

# 5. Capability filter via admin API
r = client.get("/api/admin/models?capability=text", cookies={"orfga_session": cookie})
check("capability filter text", len(r.json()) == 3)
r = client.get("/api/admin/models?free_only=true", cookies={"orfga_session": cookie})
check("free_only filter", len(r.json()) == 2)

# 6. Create gateway API key
r = client.post("/api/admin/keys", json={"name": "test-app"}, cookies={"orfga_session": cookie})
check("key created", r.status_code == 200)
plain = r.json()["plaintext_key"]
check("plaintext returned once", plain.startswith("sk-gw-"))

# 7. Gateway chat with the key -> routed via auto to a free model
# Patch the upstream POST to avoid real network; we intercept via monkeypatching
# httpx.AsyncClient used in gateway. Simpler: monkeypatch route_model to a known id
# and check auth + usage logging works with a mocked streaming response.
import app.routers.gateway as gw
import httpx

class FakeStream:
    def __init__(self, chunks):
        self._c = chunks
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    async def aiter_bytes(self):
        for c in self._c:
            yield c

class FakeAsyncClient:
    def __init__(self, *a, **k): pass
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    def stream(self, *a, **k):
        sse = [
            b'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\n',
            b'data: {"choices":[{"delta":{"content":" there"}}],"usage":{"prompt_tokens":10,"completion_tokens":5,"total_tokens":15}}\n\n',
            b'data: [DONE]\n\n',
        ]
        return FakeStream(sse)
    async def post(self, *a, **k):
        return httpx.Response(200, json={"choices":[{"message":{"content":"hi"}}],"usage":{"prompt_tokens":10,"completion_tokens":5,"total_tokens":15}})

gw.httpx.AsyncClient = FakeAsyncClient

headers = {"Authorization": f"Bearer {plain}"}
r = client.post("/v1/chat/completions", headers=headers, json={"model": "auto", "stream": True, "messages": [{"role": "user", "content": "write a python function"}]})
check("gateway chat streams", r.status_code == 200 and b"[DONE]" in r.content, f"status={r.status_code}")
routed = r.headers.get("X-Routed-Model")
check("auto-routed to free model", (":free" in routed) or (routed == "openrouter/free"), str(routed))

# 8. Usage recorded
r = client.get("/api/admin/usage", cookies={"orfga_session": cookie})
u = r.json()
check("usage total tokens >= 15", u["total_tokens"] >= 15, str(u["total_tokens"]))
check("usage request counted", u["total_requests"] >= 1, str(u["total_requests"]))

# 9. Gateway without key -> 401
r = client.get("/v1/models")
check("gateway no-key 401", r.status_code == 401)

# 10. Logout
r = client.post("/api/admin/logout", cookies={"orfga_session": cookie})
check("logout ok", r.status_code == 200)

print("\n=== SUMMARY ===")
fails = [n for n, c, _ in results if not c]
print(f"{len(results)-len(fails)}/{len(results)} passed")
if fails:
    print("FAILED:", fails)
    sys.exit(1)
print("ALL E2E TESTS PASSED")
