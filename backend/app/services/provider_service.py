"""Provider profile business logic and transaction boundaries."""

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import BadRequestError
from app.core.logging import get_logger
from app.models import ProviderProfile
from app.schemas.provider import (
    ProviderProfileResponse,
    ProviderProfileUpdateRequest,
)

logger = get_logger(__name__)


def get_provider_profile(profile: ProviderProfile) -> ProviderProfileResponse:
    """Return the serialized provider profile for the authenticated provider."""
    return ProviderProfileResponse.model_validate(profile)


def update_provider_profile(
    db: Session,
    profile: ProviderProfile,
    payload: ProviderProfileUpdateRequest,
) -> ProviderProfileResponse:
    """Partially update the authenticated provider's profile in a transaction."""
    updates = payload.model_dump(exclude_unset=True)

    resulting_latitude = (
        updates["latitude"] if "latitude" in updates else profile.latitude
    )
    resulting_longitude = (
        updates["longitude"] if "longitude" in updates else profile.longitude
    )
    if (resulting_latitude is None) != (resulting_longitude is None):
        raise BadRequestError(
            message="Latitude and longitude must both be set or both be null",
            code="INVALID_COORDINATES",
        )

    for field, value in updates.items():
        setattr(profile, field, value)

    try:
        db.commit()
        db.refresh(profile)
    except IntegrityError as exc:
        db.rollback()
        raise BadRequestError(
            message="Provider profile update violates data constraints",
            code="INVALID_PROVIDER_UPDATE",
        ) from exc
    except Exception:
        db.rollback()
        raise

    logger.info(
        "Provider profile updated",
        extra={
            "provider_id": str(profile.id),
            "updated_fields": sorted(updates.keys()),
        },
    )
    return ProviderProfileResponse.model_validate(profile)
