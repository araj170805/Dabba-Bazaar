"""Common API response and error schemas."""

from typing import Any, Literal

from pydantic import BaseModel


class HealthResponse(BaseModel):
    """Liveness check response."""

    status: Literal["ok"]
    service: str
    version: str


class ReadinessResponse(BaseModel):
    """Readiness check response including core dependency status."""

    status: Literal["ready"]
    database: Literal["connected"]


class ErrorDetail(BaseModel):
    """Structured error payload returned for all API error responses."""

    code: str
    message: str
    request_id: str | None = None
    details: Any = None


class ErrorResponse(BaseModel):
    """Top-level error response envelope."""

    error: ErrorDetail
