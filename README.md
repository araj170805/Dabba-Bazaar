# TiffinConnect

TiffinConnect is a hyperlocal multi-vendor tiffin marketplace connecting customers with local home-style meal providers. Customers can discover nearby providers, browse daily menus, place orders, and pay online, while providers manage kitchen profiles, menus, and incoming orders.

> **Current Status:** Step 6 — Public Meal & Provider Discovery with `pg_trgm` Typo-Tolerant Search.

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
    │   │   ├── dependencies/
    │   │   │   └── auth.py     # Auth, RBAC, and ownership dependencies
    │   │   ├── health.py       # /health and /health/ready endpoints
    │   │   └── v1/
    │   │       ├── addresses.py       # /api/v1/addresses endpoints
    │   │       ├── auth.py            # /api/v1/auth endpoints
    │   │       ├── discovery.py       # /api/v1/discover public endpoints
    │   │       ├── meal_categories.py # /api/v1/meal-categories endpoint
    │   │       ├── meals.py           # /api/v1/meals endpoints
    │   │       ├── providers.py       # /api/v1/providers endpoints
    │   │       └── router.py          # Versioned /api/v1 router
    │   ├── core/
    │   │   ├── config.py       # Pydantic Settings configuration
    │   │   ├── exceptions.py   # AppException & centralized error handlers
    │   │   ├── logging.py      # Structured JSON logging with request_id
    │   │   └── security.py     # Argon2id hashing, PyJWT, SHA-256 token digests
    │   ├── database/
    │   │   ├── base.py         # Declarative Base & model registration
    │   │   └── session.py      # Engine, pooling, SessionLocal, get_db
    │   ├── middleware/
    │   │   └── request_id.py   # X-Request-ID ASGI middleware
    │   ├── models/
    │   │   ├── address.py      # CustomerAddress ORM model
    │   │   ├── enums.py        # UserRole, UserStatus, VerificationStatus
    │   │   ├── meal.py         # Meal ORM model
    │   │   ├── meal_category.py# MealCategory ORM model
    │   │   ├── provider.py     # ProviderProfile ORM model
    │   │   ├── refresh_token.py# RefreshToken persistence ORM model
    │   │   └── user.py         # User ORM model
    │   ├── schemas/
    │   │   ├── address.py      # CustomerAddress request/response schemas
    │   │   ├── auth.py         # Auth & user response Pydantic v2 schemas
    │   │   ├── common.py       # Health, readiness, and error schemas
    │   │   ├── discovery.py    # Public discovery query/response schemas
    │   │   ├── meal.py         # Meal request/response schemas
    │   │   ├── meal_category.py# MealCategory response schema
    │   │   ├── provider.py     # ProviderProfile request/response schemas
    │   │   └── validators.py   # Shared text, email, and phone validators
    │   ├── services/
    │   │   ├── address_service.py       # Customer address CRUD & default lock
    │   │   ├── auth_service.py          # Registration, login, rotation, logout
    │   │   ├── discovery_service.py     # Public meal & provider discovery
    │   │   ├── meal_category_service.py # Active category listing
    │   │   ├── meal_service.py          # Meal CRUD & ownership enforcement
    │   │   └── provider_service.py      # Provider profile read & update
    │   ├── utils/
    │   │   └── geo.py          # Bounding-box & clamped SQL Haversine helpers
    │   └── main.py             # FastAPI app factory & lifespan
    ├── tests/
    │   ├── conftest.py         # Isolated test configuration & fixtures
    │   ├── test_addresses_postgres.py
    │   ├── test_auth_postgres.py
    │   ├── test_auth_unit.py
    │   ├── test_discovery_postgres.py
    │   ├── test_geo_postgres.py
    │   ├── test_geo_unit.py
    │   ├── test_health.py
    │   ├── test_meal_categories_postgres.py
    │   ├── test_meals_postgres.py
    │   ├── test_models_postgres.py
    │   ├── test_provider_discovery_postgres.py
    │   ├── test_providers_postgres.py
    │   ├── test_readiness.py
    │   └── test_search_postgres.py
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
| `JWT_SECRET_KEY` | *(required, >=32 chars)* | HMAC signing secret for JWTs (validated strictly in production) |
| `JWT_ALGORITHM` | `HS256` | Allowed JWT signing algorithm (`HS256`, `HS384`, `HS512`) |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `15` | Short-lived access token lifetime in minutes |
| `REFRESH_TOKEN_EXPIRE_DAYS` | `7` | Refresh token session lifetime in days |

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

## Authentication & Authorization

### Architecture & Flows

- **Password Hashing:** Argon2id via `pwdlib[argon2]`, with constant-time dummy verification on unknown-email login attempts.
- **Registration (`POST /api/v1/auth/register/customer`, `POST /api/v1/auth/register/provider`):**
  - Normalizes emails (`strip().lower()`) and enforces case-insensitive uniqueness via `uq_users_email_lower`.
  - Rejects unexpected fields (`extra="forbid"`) and never accepts `role` or `status` from clients (`admin` cannot register publicly).
  - Provider registration creates `User` (`role="provider"`, `status="active"`) and `ProviderProfile` (`verification_status="pending"`) atomically in one transaction.
- **Login (`POST /api/v1/auth/login`):**
  - Returns generic `401` (`INVALID_CREDENTIALS`) for wrong password or unknown email without revealing email existence.
  - Enforces active account policy: `pending`, `suspended`, and `deactivated` accounts are rejected with `403` (`ACCOUNT_INACTIVE`).
  - Updates `last_login_at` only upon successful login.
- **JWT & Refresh Token Persistence:**
  - Issues short-lived access JWTs (`type="access"`) and longer-lived refresh JWTs (`type="refresh"`) with `sub`, `jti`, `iat`, `exp`, and `type`.
  - `refresh_tokens` stores only SHA-256 digests (`token_hash`) linked to `token_family_id` (`ON DELETE CASCADE`).
  - `POST /api/v1/auth/refresh` acquires a PostgreSQL row lock (`SELECT ... FOR UPDATE`), validates `type="refresh"` and active DB user status, and atomically rotates the token. Reusing a revoked refresh token triggers family-wide revocation.
  - `POST /api/v1/auth/logout` idempotently revokes the refresh token session.
- **DB-Backed Authorization (`app/api/dependencies/auth.py`):**
  - `get_current_user` loads fresh `User` state from PostgreSQL on every protected request (never trusts stale token role claims), `get_current_active_user` enforces `status == "active"`, and `require_roles` / `require_customer` / `require_provider` / `require_admin` enforce RBAC (`401` with `WWW-Authenticate: Bearer`, `403` for unauthorized/inactive).
- **Documented Limitations (Step 3 Scope):**
  - Email and phone OTP verification delivery are not implemented yet (`is_email_verified` and `is_phone_verified` default to `false`).
  - Single-secret symmetric JWT signing (`HS256` default) is used rather than asymmetric JWKS key rotation.

## Database Schema & Domain Models

The relational schema (`227f03d892d9` → `588cb5ebec22` → `42992761fb1a`) defines six tables in PostgreSQL (`users`, `refresh_tokens`, `provider_profiles`, `customer_addresses`, `meal_categories`, `meals`) and enables the `pg_trgm` extension with GIN trigram indexes (`ix_meals_name_trgm`, `ix_provider_profiles_business_name_trgm`):

```mermaid
erDiagram
    users ||--o| provider_profiles : "has (1:1)"
    users ||--o{ customer_addresses : "owns (1:N)"
    provider_profiles ||--o{ meals : "offers (1:N)"
    meal_categories ||--o{ meals : "classifies (1:N)"

    users {
        uuid id PK
        varchar full_name
        varchar email UK
        varchar phone_number UK
        varchar password_hash
        boolean is_email_verified
        boolean is_phone_verified
        timestamptz last_login_at
        varchar role
        varchar status
        timestamptz created_at
        timestamptz updated_at
    }

    provider_profiles {
        uuid id PK
        uuid user_id FK,UK
        varchar business_name
        text description
        varchar contact_email
        varchar contact_phone
        varchar address_line_1
        varchar address_line_2
        varchar city
        varchar state
        varchar postal_code
        numeric latitude
        numeric longitude
        varchar verification_status
        timestamptz created_at
        timestamptz updated_at
    }

    customer_addresses {
        uuid id PK
        uuid user_id FK
        varchar label
        varchar recipient_name
        varchar phone_number
        varchar address_line
        varchar landmark
        varchar city
        varchar state
        varchar postal_code
        numeric latitude
        numeric longitude
        boolean is_default
        timestamptz created_at
        timestamptz updated_at
    }

    meal_categories {
        uuid id PK
        varchar name UK
        varchar slug UK
        text description
        boolean is_active
        timestamptz created_at
    }

    meals {
        uuid id PK
        uuid provider_id FK
        uuid category_id FK
        varchar name
        text description
        numeric price
        varchar image_url
        boolean is_available
        integer preparation_time_minutes
        timestamptz created_at
        timestamptz updated_at
    }
```

### Tables & Relationships

- **`users`**: Platform accounts (`customer`, `provider`, `admin`) with UUID PKs, unique `email`, partial unique `phone_number` (`WHERE phone_number IS NOT NULL`), and nullable auth-ready fields (`password_hash`, verification flags, `last_login_at`).
- **`provider_profiles`**: Kitchen/vendor profiles in a strict **1:1** relationship with `users` (`user_id` unique FK with `ON DELETE CASCADE`).
- **`customer_addresses`**: Customer delivery addresses in a **1:N** relationship with `users` (`ON DELETE CASCADE`), enforced with a partial unique index allowing at most one `is_default = TRUE` address per customer.
- **`meal_categories`**: Meal taxonomy with unique `name` and lowercase kebab-case `slug`.
- **`meals`**: Provider menu items linked **N:1** to `provider_profiles` (`ON DELETE CASCADE`) and **N:1** to `meal_categories` (`ON DELETE RESTRICT` so referenced categories cannot be removed accidentally), with `NUMERIC(10, 2)` pricing (`price > 0`) and `(provider_id, name)` uniqueness.

### Key Design Decisions

- **UUIDv4 Primary Keys (`gen_random_uuid()`)**: Avoids sequential ID enumeration on public resources while generating defaults at both application and database layers.
- **Exact Numeric Types**: `NUMERIC(10, 2)` for monetary `price` prevents floating-point rounding drift; `NUMERIC(9, 6)` for `latitude`/`longitude` provides sub-meter precision with `CHECK` bounds, database-enforced coordinate pairing (`ck_*_coordinates_pair`), and leaves a clean migration path to PostGIS `GEOGRAPHY(POINT, 4326)` later.
- **VARCHAR + `CHECK` Constraints for States**: Enforces valid values (`role`, `status`, `verification_status`) at the database level without native PostgreSQL `ENUM` migration lock-in.
- **Selective Indexing**: Only foreign keys and real query predicates are indexed (`users(role, status)`, `provider_profiles(city, verification_status)`, partial coordinates index, `customer_addresses(user_id)`, `meals(provider_id, is_available)`, `meals(category_id, is_available)`), avoiding bloat on low-cardinality standalone boolean flags.

## Database Migration Commands

Run from `backend/`:

```bash
# Check current revision
alembic current

# Check Alembic heads
alembic heads

# Verify models match database schema (zero drift)
alembic check

# Apply all migrations
alembic upgrade head

# Roll back one or all migrations
alembic downgrade -1
alembic downgrade base

# Create a new migration (after adding models in future steps)
alembic revision --autogenerate -m "describe_change"
```

### Inspecting the Schema in PostgreSQL

```bash
# Using Docker Compose db service
docker compose exec db psql -U postgres -d tiffinconnect -c "\dt"
docker compose exec db psql -U postgres -d tiffinconnect -c "\d+ meals"

# Or using local psql
psql -h localhost -p 5432 -U postgres -d tiffinconnect -c "\d+ users"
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
# Unit & API foundation tests
pytest -v

# Full suite including isolated PostgreSQL migration & constraint tests
# Windows PowerShell:
$env:TEST_DATABASE_URL="postgresql+psycopg://postgres:postgres@localhost:5432/tiffinconnect_test"; pytest -v
# Linux/macOS:
# TEST_DATABASE_URL="postgresql+psycopg://postgres:postgres@localhost:5432/tiffinconnect_test" pytest -v
```

## Endpoints & Documentation URLs

- **Swagger UI:** `http://localhost:8000/docs`
- **ReDoc:** `http://localhost:8000/redoc`
- **OpenAPI Schema:** `http://localhost:8000/openapi.json`
- **Liveness Probe:** `GET http://localhost:8000/health`
- **Readiness Probe:** `GET http://localhost:8000/health/ready`
- **Authentication Endpoints (`/api/v1/auth`):**
  - `POST /api/v1/auth/register/customer` (`201`)
  - `POST /api/v1/auth/register/provider` (`201`)
  - `POST /api/v1/auth/login` (`200`)
  - `POST /api/v1/auth/refresh` (`200`)
  - `POST /api/v1/auth/logout` (`200`)
  - `GET /api/v1/auth/me` (`200`, Bearer access token required)
- **Provider Profile Endpoints (`/api/v1/providers`):**
  - `GET /api/v1/providers/me` (`200`, active provider required)
  - `PATCH /api/v1/providers/me` (`200`, active provider required)
- **Meal Management Endpoints (`/api/v1/meals`):**
  - `POST /api/v1/meals` (`201`, active provider required)
  - `GET /api/v1/meals/mine` (`200`, active provider required)
  - `GET /api/v1/meals/{meal_id}` (`200`, active provider owner required)
  - `PATCH /api/v1/meals/{meal_id}` (`200`, active provider owner required)
  - `DELETE /api/v1/meals/{meal_id}` (`204`, active provider owner required)
- **Meal Category Endpoints (`/api/v1/meal-categories`):**
  - `GET /api/v1/meal-categories` (`200`, active authenticated user required)
- **Customer Address Endpoints (`/api/v1/addresses`):**
  - `POST /api/v1/addresses` (`201`, active customer required)
  - `GET /api/v1/addresses` (`200`, active customer required)
  - `GET /api/v1/addresses/{address_id}` (`200`, active customer owner required)
  - `PATCH /api/v1/addresses/{address_id}` (`200`, active customer owner required)
  - `DELETE /api/v1/addresses/{address_id}` (`204`, active customer owner required)
  - `PATCH /api/v1/addresses/{address_id}/default` (`200`, active customer owner required)
- **Public Discovery Endpoints (`/api/v1/discover`):**
  - `GET /api/v1/discover/meals` (`200`, public; supports `q` typo-tolerant search, `category_id`, `city`, `min_price`, `max_price`, `limit`, `cursor`)
  - `GET /api/v1/discover/meals/{meal_id}` (`200`, public; `404` when missing or ineligible)
  - `GET /api/v1/discover/providers` (`200`, public; supports `q` typo-tolerant search, `city`, `limit`, `cursor`)
  - `GET /api/v1/discover/providers/{provider_id}` (`200`, public; `404` when missing or ineligible)
