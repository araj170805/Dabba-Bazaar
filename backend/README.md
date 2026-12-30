# TiffinConnect Backend

FastAPI backend foundation for TiffinConnect. See the [root README](../README.md) and [AGENTS.md](../AGENTS.md) for full architecture and engineering conventions.

## Quickstart

### 1. Run with Docker Compose

```bash
docker compose up -d --build
```

### 2. Run Locally with Virtual Environment

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
docker compose up -d db
uvicorn app.main:app --reload
```

### 3. Verify Migrations & Run Tests

```bash
alembic current
pytest -v
```
