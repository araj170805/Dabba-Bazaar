"""Public meal discovery API v1 endpoints."""

from typing import Annotated
import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.schemas.discovery import (
    MealDiscoveryQueryParams,
    ProviderDiscoveryQueryParams,
    PublicMealDetailResponse,
    PublicMealListResponse,
    PublicProviderDetailResponse,
    PublicProviderListResponse,
)
from app.services import discovery_service

router = APIRouter(prefix="/discover", tags=["Discovery"])


@router.get(
    "/meals",
    response_model=PublicMealListResponse,
    status_code=status.HTTP_200_OK,
    summary="Discover publicly available meals",
)
def discover_meals(
    params: Annotated[MealDiscoveryQueryParams, Query()],
    db: Session = Depends(get_db),
) -> PublicMealListResponse:
    """Browse publicly discoverable meals with filtering and keyset cursor pagination."""
    return discovery_service.list_public_meals(db, params)


@router.get(
    "/meals/{meal_id}",
    response_model=PublicMealDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Get public detail for a discoverable meal",
)
def discover_meal_detail(
    meal_id: uuid.UUID,
    db: Session = Depends(get_db),
) -> PublicMealDetailResponse:
    """Retrieve public details for a discoverable meal."""
    return discovery_service.get_public_meal_detail(db, meal_id)


@router.get(
    "/providers",
    response_model=PublicProviderListResponse,
    status_code=status.HTTP_200_OK,
    summary="Discover eligible tiffin providers",
)
def discover_providers(
    params: Annotated[ProviderDiscoveryQueryParams, Query()],
    db: Session = Depends(get_db),
) -> PublicProviderListResponse:
    """Browse eligible verified providers with city filtering and cursor pagination."""
    return discovery_service.list_public_providers(db, params)


@router.get(
    "/providers/{provider_id}",
    response_model=PublicProviderDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Get public detail and discoverable menu for an eligible provider",
)
def discover_provider_detail(
    provider_id: uuid.UUID,
    db: Session = Depends(get_db),
) -> PublicProviderDetailResponse:
    """Retrieve public details and available menu for an eligible provider."""
    return discovery_service.get_public_provider_detail(db, provider_id)
