"""Liveness and readiness endpoints."""

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.exceptions import ServiceUnavailableError
from app.core.logging import get_logger
from app.database.session import get_db
from app.schemas.common import HealthResponse, ReadinessResponse

logger = get_logger(__name__)

router = APIRouter(tags=["Health"])


@router.get(
    "/health",
    response_model=HealthResponse,
    summary="Liveness check",
)
def health_check(settings: Settings = Depends(get_settings)) -> HealthResponse:
    """Confirm that the FastAPI application process is running."""
    return HealthResponse(
        status="ok",
        service=settings.APP_NAME,
        version=settings.APP_VERSION,
    )


@router.get(
    "/health/ready",
    response_model=ReadinessResponse,
    summary="Readiness check",
)
def readiness_check(db: Session = Depends(get_db)) -> ReadinessResponse:
    """Verify PostgreSQL connectivity by executing a lightweight query."""
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        logger.error(
            "Database readiness check failed",
            extra={"error_type": type(exc).__name__},
        )
        raise ServiceUnavailableError(
            message="Database connection is unavailable",
            code="DATABASE_UNAVAILABLE",
        ) from exc

    return ReadinessResponse(status="ready", database="connected")
