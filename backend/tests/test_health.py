"""Tests for application startup, liveness, config validation, and error handling."""

from fastapi import APIRouter
from fastapi.testclient import TestClient
from pydantic import BaseModel, ValidationError
import pytest

from app.core.config import Settings
from app.core.exceptions import AppException
from app.main import create_application


def test_health_endpoint_returns_ok(client: TestClient) -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "TiffinConnect API",
        "version": "0.1.0",
    }
    assert response.headers.get("X-Request-ID")


def test_request_id_is_echoed_when_valid(client: TestClient) -> None:
    custom_id = "req-test-12345"
    response = client.get("/health", headers={"X-Request-ID": custom_id})

    assert response.status_code == 200
    assert response.headers.get("X-Request-ID") == custom_id


def test_invalid_request_id_is_replaced(client: TestClient) -> None:
    invalid_id = "bad id with spaces!"
    response = client.get("/health", headers={"X-Request-ID": invalid_id})

    assert response.status_code == 200
    returned_id = response.headers.get("X-Request-ID")
    assert returned_id is not None
    assert returned_id != invalid_id


def test_openapi_docs_and_schema_available(client: TestClient) -> None:
    docs_response = client.get("/docs")
    schema_response = client.get("/openapi.json")

    assert docs_response.status_code == 200
    assert schema_response.status_code == 200
    schema = schema_response.json()
    assert schema["info"]["title"] == "TiffinConnect API"
    assert "/health" in schema["paths"]
    assert "/health/ready" in schema["paths"]


def test_not_found_returns_consistent_error_payload(client: TestClient) -> None:
    response = client.get("/api/v1/nonexistent")

    assert response.status_code == 404
    payload = response.json()
    assert payload["error"]["code"] == "HTTP_404"
    assert payload["error"]["message"] == "Not Found"
    assert payload["error"]["request_id"] == response.headers.get("X-Request-ID")


def test_validation_and_unhandled_exceptions_are_sanitized(
    test_settings: Settings,
) -> None:
    app = create_application(settings=test_settings)
    test_router = APIRouter()

    class SampleBody(BaseModel):
        quantity: int

    @test_router.post("/_test/validate")
    def validate_endpoint(body: SampleBody) -> dict[str, int]:
        return {"quantity": body.quantity}

    @test_router.get("/_test/app-error")
    def app_error_endpoint() -> None:
        raise AppException("Invalid request state", status_code=400, code="BAD_STATE")

    @test_router.get("/_test/crash")
    def crash_endpoint() -> None:
        raise RuntimeError("postgresql://secret_user:secret_pass@db:5432/prod_db")

    app.include_router(test_router)

    with TestClient(app, raise_server_exceptions=False) as test_client:
        val_res = test_client.post("/_test/validate", json={"quantity": "not-an-int"})
        assert val_res.status_code == 422
        val_json = val_res.json()
        assert val_json["error"]["code"] == "VALIDATION_ERROR"
        assert val_json["error"]["request_id"] == val_res.headers.get("X-Request-ID")
        assert isinstance(val_json["error"]["details"], list)

        app_err_res = test_client.get("/_test/app-error")
        assert app_err_res.status_code == 400
        assert app_err_res.json()["error"]["code"] == "BAD_STATE"
        assert app_err_res.json()["error"]["message"] == "Invalid request state"

        crash_res = test_client.get("/_test/crash")
        assert crash_res.status_code == 500
        crash_json = crash_res.json()
        assert crash_json["error"]["code"] == "INTERNAL_SERVER_ERROR"
        assert crash_json["error"]["request_id"] == crash_res.headers.get("X-Request-ID")
        assert "secret_pass" not in crash_res.text
        assert "postgresql://" not in crash_res.text
        assert "RuntimeError" not in crash_res.text


def test_production_settings_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
    valid_secret = "9f8d7c6b5a4e3d2c1b0a9f8e7d6c5b4a3f2e1d0c"

    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            ENVIRONMENT="production",
            DEBUG=True,
            DATABASE_URL="postgresql+psycopg://prod:strongpass@db.internal:5432/tiffin",
            CORS_ORIGINS=["https://tiffinconnect.example.com"],
            JWT_SECRET_KEY=valid_secret,
        )

    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            ENVIRONMENT="production",
            DEBUG=False,
            CORS_ORIGINS=["https://tiffinconnect.example.com"],
            JWT_SECRET_KEY=valid_secret,
        )

    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            ENVIRONMENT="production",
            DEBUG=False,
            DATABASE_URL="postgresql+psycopg://prod:strongpass@db.internal:5432/tiffin",
            CORS_ORIGINS=["*"],
            JWT_SECRET_KEY=valid_secret,
        )

    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            ENVIRONMENT="production",
            DEBUG=False,
            DATABASE_URL="postgresql+psycopg://prod:strongpass@db.internal:5432/tiffin",
            CORS_ORIGINS=["https://tiffinconnect.example.com"],
        )

    prod_settings = Settings(
        _env_file=None,
        ENVIRONMENT="production",
        DEBUG=False,
        DATABASE_URL="postgresql+psycopg://prod:strongpass@db.internal:5432/tiffin",
        CORS_ORIGINS="https://app.tiffinconnect.example.com,https://admin.tiffinconnect.example.com",
        JWT_SECRET_KEY=valid_secret,
    )
    assert prod_settings.is_production is True
    assert prod_settings.CORS_ORIGINS == [
        "https://app.tiffinconnect.example.com",
        "https://admin.tiffinconnect.example.com",
    ]
