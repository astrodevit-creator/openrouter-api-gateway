# openrouter-api-gateway

A self-hosted API gateway for [OpenRouter](https://openrouter.ai) that turns a
single OpenRouter account into a multi-tenant, key-scoped proxy: admins create
per-consumer gateway keys, set rate limits and routing rules, and watch live
usage — without ever handing out the upstream OpenRouter key.

> This is an original project. It is built with FastAPI and was developed as a
> practical tool for managing shared LLM access across internal services and
> automation workflows.

## Overview

If you have one OpenRouter account but many scripts, agents, or teammates that
need model access, sharing the single upstream key is brittle and unauditable.
This gateway sits in front of OpenRouter, issues its own `sk-gw-...` keys, and
forwards requests upstream while keeping the real key encrypted at rest.

## Features

- **Admin console** (`/admin`) — onboarding flow, consumer key management, rate
  limits, routing rules, live request logs.
- **Gateway proxy** (`/v1/*`) — OpenAI-compatible chat/completion endpoint that
  forwards to OpenRouter using the admin's stored upstream key.
- **Per-key rate limiting** (requests/minute) and per-key enable/disable.
- **Auto-routing** — route `model: "auto"` to a configurable default model.
- **Security** — bcrypt password hashing, HMAC session signing, Fernet
  encryption of the stored upstream key, SSRF-resistant proxying.
- **SQLite by default**, Postgres-ready via `DATABASE_URL`.
- **Docker** — `Dockerfile` + `docker-compose.yml` included.

## Architecture

```
Browser / Admin API        Gateway API (FastAPI)
┌──────────────┐           ┌────────────────────────────┐
│  Admin UI    │  HTTPS    │  routers/admin.py          │
│  (static)    │ ────────▶ │  routers/gateway.py (proxy)│
└──────────────┘           │  routers/public_api.py     │
                           │  security.py (auth/crypto) │
   Consumer clients        │  openrouter.py (upstream)  │
┌──────────────┐           │  proxy.py / routing.py     │
│  sk-gw-...   │ ────────▶ │  database.py (SQLite/PG)   │
└──────────────┘           └──────────────┬─────────────┘
                                          │ encrypted upstream key
                                   ┌──────▼──────┐
                                   │  OpenRouter │
                                   └─────────────┘
```

Major components (`app/`):

| Module | Responsibility |
| --- | --- |
| `main.py` | App wiring, middleware, route mounting |
| `routers/gateway.py` | The `/v1` proxy endpoint |
| `routers/admin.py` | Admin console + key management |
| `routers/public_api.py` | Public status/metadata endpoints |
| `security.py` | Password hashing, key hashing, session signing, Fernet encryption |
| `openrouter.py` | Upstream client + request/response shaping |
| `proxy.py` / `routing.py` | Forwarding logic and model routing |
| `models.py` / `schemas.py` | ORM models and request/response schemas |
| `config.py` / `deps.py` | Settings (env-driven) and shared dependencies |

## Tech Stack

- Python 3.11+
- FastAPI + Uvicorn
- SQLAlchemy
- bcrypt, `cryptography` (Fernet)
- SQLite (default) / PostgreSQL (optional)
- Docker

## Installation

```bash
# local
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # adjust as needed
python run.py               # http://localhost:8000
```

```bash
# docker
docker compose up --build
```

## Environment Variables

See `.env.example`. Key variables:

| Variable | Purpose |
| --- | --- |
| `SECRET_KEY` | Signs sessions / encrypts the upstream key (auto-generated if empty) |
| `DATABASE_URL` | DB connection string (SQLite default) |
| `ADMIN_EMAIL` / `ADMIN_PASSWORD` | Initial admin (used on first onboarding) |
| `OPENROUTER_BASE_URL` | Upstream OpenRouter API base |
| `ENABLE_RATE_LIMIT` / `RATE_LIMIT_PER_MINUTE` | Gateway key rate limiting |
| `ENABLE_AUTO_ROUTING` / `DEFAULT_AUTO_MODEL` | `model: auto` handling |

The upstream **OpenRouter key is entered once in the onboarding UI and stored
encrypted** — it is never placed in `.env`.

## Usage

1. Start the server and open `http://localhost:8000/admin`.
2. Complete onboarding: set an admin password and paste your OpenRouter key
   (stored encrypted).
3. In the admin console, create a consumer key with a rate limit.
4. Call the gateway with that key:

```bash
curl http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer sk-gw-xxxxxxxxxxxxxxxxxxxx" \
  -H "Content-Type: application/json" \
  -d '{"model":"openai/gpt-4o-mini","messages":[{"role":"user","content":"Hello"}]}'
```

## API

| Method | Path | Description |
| --- | --- | --- |
| `POST` | `/v1/chat/completions` | OpenAI-compatible chat proxy |
| `POST` | `/v1/completions` | OpenAI-compatible completion proxy |
| `GET` | `/v1/models` | List upstream models |
| `GET` | `/admin` | Admin console (static UI) |
| `POST` | `/api/admin/...` | Admin management endpoints |
| `GET` | `/health` | Health check |

(Exact admin routes are defined in `app/routers/admin.py`.)

## Testing

```bash
pip install -r requirements.txt
python -m pytest tests/        # smoke + e2e (requires running server)
```

`tests/smoke.py` performs a no-auth, no-key health check; `tests/e2e.py`
exercises the proxy end-to-end against a live (or mocked) upstream.

## Security

- Never commit `.env`, `.secret_key`, or `gateway.db`.
- The upstream OpenRouter key is encrypted at rest with Fernet (key derived
  from `SECRET_KEY`).
- Consumer gateway keys are stored only as SHA-256 hashes; the plaintext is
  shown once at creation.
- Sessions are HMAC-signed; passwords are bcrypt-hashed.
- The proxy enforces a 16 MB request body cap and disables `x-powered-by`.

## License

MIT — see [LICENSE](LICENSE).

---

## Links

- 🌐 Website: [huggehub.com](https://www.huggehub.com)
- 💻 GitHub: [@astrodevit-creator](https://github.com/astrodevit-creator)
- 🔗 LinkedIn: [El Badaoui Hatim](https://www.linkedin.com/in/el-badaoui-hatim-it)
