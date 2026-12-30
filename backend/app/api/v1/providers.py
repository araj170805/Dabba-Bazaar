"""Provider profile API v1 endpoints."""

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.dependencies.auth import get_current_provider_profile
from app.database.session import get_db
from app.models import ProviderProfile
from app.schemas.provider import (
    ProviderProfileResponse,
    ProviderProfileUpdateRequest,
)
from app.services import provider_service

router = APIRouter(prefix="/providers", tags=["Providers"])


@router.get(
    "/me",
    response_model=ProviderProfileResponse,
    status_code=status.HTTP_200_OK,
    summary="Get authenticated provider's kitchen profile",
)
def get_my_provider_profile(
    profile: ProviderProfile = Depends(get_current_provider_profile),
) -> ProviderProfileResponse:
    """Return the kitchen profile owned by the authenticated active provider."""
    return provider_service.get_provider_profile(profile)


@router.patch(
    "/me",
    response_model=ProviderProfileResponse,
    status_code=status.HTTP_200_OK,
    summary="Update authenticated provider's kitchen profile",
)
def update_my_provider_profile(
    payload: ProviderProfileUpdateRequest,
    profile: ProviderProfile = Depends(get_current_provider_profile),
    db: Session = Depends(get_db),
) -> ProviderProfileResponse:
    """Partially update editable fields on the authenticated provider's profile."""
    return provider_service.update_provider_profile(db, profile, payload)
