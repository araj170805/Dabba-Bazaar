"""Tests for database readiness endpoint and session lifecycle behaviour."""

from collections.abc import Generator
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.database import session as db_session_module
from app.database.session import get_db
from app.main import create_application


def test_readiness_returns_ready_when_database_reachable(
    test_settings: Settings,
    isolated_db_session: Session,
) -> None:
    app = create_application(settings=test_settings)

    def override_get_db() -> Generator[Session, None, None]:
        yield isolated_db_session

    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app, raise_server_exceptions=False) as test_client:
        response = test_client.get("/health/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ready", "database": "connected"}
    assert response.headers.get("X-Request-ID")


def test_readiness_returns_503_and_masks_internals_on_db_failure(
    test_settings: Settings,
) -> None:
    app = create_application(settings=test_settings)
    failing_session = MagicMock(spec=Session)
    failing_session.execute.side_effect = OperationalError(
        statement="SELECT 1",
        params={},
        orig=Exception(
            "connection failed to postgresql+psycopg://secret:pass@10.0.0.5:5432/prod"
        ),
    )

    def override_get_db() -> Generator[Session, None, None]:
        yield failing_session

    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app, raise_server_exceptions=False) as test_client:
        response = test_client.get("/health/ready")

    assert response.status_code == 503
    payload = response.json()
    assert payload["error"]["code"] == "DATABASE_UNAVAILABLE"
    assert payload["error"]["message"] == "Database connection is unavailable"
    assert payload["error"]["request_id"] == response.headers.get("X-Request-ID")
    assert "10.0.0.5" not in response.text
    assert "secret" not in response.text
    assert "OperationalError" not in response.text


def test_get_db_closes_session_after_use(monkeypatch) -> None:
    closed = False

    class DummySession:
        def execute(self, stmt):
            return 1

        def close(self) -> None:
            nonlocal closed
            closed = True

    monkeypatch.setattr(db_session_module, "SessionLocal", lambda: DummySession())

    gen = db_session_module.get_db()
    session = next(gen)
    assert session.execute(text("SELECT 1")) == 1
    gen.close()
    assert closed is True
