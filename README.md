# TiffinConnect

TiffinConnect is a hyperlocal multi-vendor tiffin marketplace connecting customers with local home-style meal providers. Customers can discover nearby providers, browse daily menus, place orders, and pay online, while providers manage kitchen profiles, menus, and incoming orders.

> **Current Status:** Step 1 — Backend Project Foundation & Infrastructure.

## Technology Stack

- **Backend:** Python 3.13, FastAPI, Uvicorn, Pydantic v2, `pydantic-settings`
- **Database:** PostgreSQL 16, SQLAlchemy 2.x (synchronous), `psycopg` v3, Alembic
- **Testing:** Pytest, FastAPI `TestClient` (`httpx`)
- **Containers:** Docker, Docker Compose
- **Planned Frontend:** Next.js + TypeScript

## Architecture Overview

TiffinConnect uses a **modular monolith** architecture. All backend infrastructure and future domain modules live inside `backend/app/`, separated by responsibility (`api`, `core`, `database`, `middleware`, `schemas`, and future `services`/`models`).

```mermaid
flowchart LR
    Client["Client / Next.js (Future)"] -->|HTTP + X-Request-ID| Middleware["RequestID & CORS Middleware"]
    Middleware --> API["FastAPI App (/health, /api/v1)"]
    API --> Core["Core (Config, Logging, Exceptions)"]
    API --> DB["SQLAlchemy 2.x Session Pool"]
    DB --> Postgres[("PostgreSQL 16")]
    Alembic["Alembic Migrations"] --> Postgres
```

## Project Structure

```text
tiffin/
├── AGENTS.md                   # Permanent engineering rules and architecture conventions
├── README.md                   # Root project documentation
├── .gitignore
└── backend/
    ├── alembic/                # Alembic migration environment and versions
    ├── alembic.ini
    ├── app/
    │   ├── api/
    │   │   ├── health.py       # /health and /health/ready endpoints
    │   │   └── v1/
    │   │       └── router.py   # Versioned /api/v1 router
    │   ├── core/
    │   │   ├── config.py       # Pydantic Settings configuration
    │   │   ├── exceptions.py   # AppException & centralized error handlers
    │   │   └── logging.py      # Structured JSON logging with request_id
    │   ├── database/
    │   │   ├── base.py         # Declarative Base & model registration
    │   │   └── session.py      # Engine, pooling, SessionLocal, get_db
    │   ├── middleware/
    │   │   └── request_id.py   # X-Request-ID ASGI middleware
    │   ├── schemas/
    │   │   └── common.py       # Health, readiness, and error schemas
    │   └── main.py             # FastAPI app factory & lifespan
    ├── tests/
    │   ├── conftest.py         # Isolated test configuration & fixtures
    │   ├── test_health.py
    │   └── test_readiness.py
    ├── .dockerignore
    ├── .env.example
    ├── Dockerfile
    ├── docker-compose.yml
    ├── README.md
    └── requirements.txt
```

## Prerequisites

- Python 3.13+
- Docker and Docker Compose (for containerized PostgreSQL / backend)

## Environment Setup

Copy the example environment file before running locally:

```bash
cd backend
cp .env.example .env
```

Key environment variables (defined in `backend/.env.example`):

| Variable | Default (Dev) | Description |
| --- | --- | --- |
| `APP_NAME` | `TiffinConnect API` | Service name in OpenAPI & `/health` |
| `APP_VERSION` | `0.1.0` | Application version |
| `ENVIRONMENT` | `development` | `development`, `testing`, or `production` |
| `DEBUG` | `true` (`.env.example`) | Debug mode (`false` required in production) |
| `API_V1_PREFIX` | `/api/v1` | Versioned API prefix |
| `DATABASE_URL` | `postgresql+psycopg://postgres:postgres@localhost:5432/tiffinconnect` | SQLAlchemy PostgreSQL connection string |
| `CORS_ORIGINS` | `http://localhost:3000,http://127.0.0.1:3000` | Allowed CORS origins (JSON list or comma-separated) |
| `LOG_LEVEL` | `INFO` | Logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`) |

## Installation (Local Virtual Environment)

```bash
cd backend
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Linux/macOS:
# source .venv/bin/activate
pip install -r requirements.txt
```

## Docker Commands

Start PostgreSQL and the FastAPI backend:

```bash
cd backend
docker compose up -d --build
```

Start only PostgreSQL (when running FastAPI locally on host):

```bash
cd backend
docker compose up -d db
```

View logs or stop containers:

```bash
docker compose logs -f
docker compose down
```

## Database Migration Commands

Run from `backend/`:

```bash
# Check current revision
alembic current

# Check Alembic heads
alembic heads

# Apply all migrations
alembic upgrade head

# Create a new migration (after adding models in future steps)
alembic revision --autogenerate -m "describe_change"
```

## Local Development Commands

Run FastAPI locally (with PostgreSQL running via Docker or locally):

```bash
cd backend
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

## Testing Commands

Tests run with isolated `testing` configuration and do not touch development or production databases:

```bash
cd backend
pytest -v
```

## Endpoints & Documentation URLs

- **Swagger UI:** `http://localhost:8000/docs`
- **ReDoc:** `http://localhost:8000/redoc`
- **OpenAPI Schema:** `http://localhost:8000/openapi.json`
- **Liveness Probe:** `GET http://localhost:8000/health`
- **Readiness Probe:** `GET http://localhost:8000/health/ready`
