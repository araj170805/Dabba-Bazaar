"""Pytest configuration and isolated test fixtures."""

from collections.abc import Generator
import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

# Ensure testing environment is set before importing app modules.
os.environ["ENVIRONMENT"] = "testing"
os.environ["DEBUG"] = "false"
os.environ["DATABASE_URL"] = "sqlite+pysqlite:///:memory:"
os.environ["LOG_LEVEL"] = "WARNING"
os.environ["JWT_SECRET_KEY"] = "test-suite-jwt-signing-key-at-least-32-chars"

from app.core.config import Settings, get_settings  # noqa: E402
from app.main import create_application  # noqa: E402


@pytest.fixture
def test_settings() -> Settings:
    """Return isolated Settings instance without reading developer .env files."""
    return Settings(
        _env_file=None,
        ENVIRONMENT="testing",
        DEBUG=False,
        DATABASE_URL="sqlite+pysqlite:///:memory:",
        CORS_ORIGINS=["http://localhost:3000"],
        LOG_LEVEL="WARNING",
        JWT_SECRET_KEY="test-suite-jwt-signing-key-at-least-32-chars",
    )


@pytest.fixture
def client(test_settings: Settings) -> Generator[TestClient, None, None]:
    """Return a FastAPI TestClient wired to isolated test settings."""
    app = create_application(settings=test_settings)
    app.dependency_overrides[get_settings] = lambda: test_settings
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def isolated_db_session() -> Generator[Session, None, None]:
    """Provide an isolated in-memory SQLAlchemy session for unit tests."""
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
    )
    TestingSessionLocal = sessionmaker(
        bind=engine,
        class_=Session,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()
