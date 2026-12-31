"""Provider meal management API v1 endpoints."""

import uuid

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.api.dependencies.auth import get_current_provider_profile
from app.database.session import get_db
from app.models import ProviderProfile
from app.schemas.meal import MealCreateRequest, MealResponse, MealUpdateRequest
from app.services import meal_service

router = APIRouter(prefix="/meals", tags=["Meals"])


@router.post(
    "",
    response_model=MealResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a meal for the authenticated provider",
)
def create_meal(
    payload: MealCreateRequest,
    provider: ProviderProfile = Depends(get_current_provider_profile),
    db: Session = Depends(get_db),
) -> MealResponse:
    """Create a new meal under the authenticated provider's kitchen profile."""
    return meal_service.create_meal(db, provider, payload)


@router.get(
    "/mine",
    response_model=list[MealResponse],
    status_code=status.HTTP_200_OK,
    summary="List meals owned by the authenticated provider",
)
def list_my_meals(
    is_available: bool | None = Query(default=None),
    category_id: uuid.UUID | None = Query(default=None),
    provider: ProviderProfile = Depends(get_current_provider_profile),
    db: Session = Depends(get_db),
) -> list[MealResponse]:
    """List the authenticated provider's meals, newest first, with optional filters."""
    return meal_service.list_provider_meals(
        db,
        provider,
        is_available=is_available,
        category_id=category_id,
    )


@router.get(
    "/{meal_id}",
    response_model=MealResponse,
    status_code=status.HTTP_200_OK,
    summary="Get a meal owned by the authenticated provider",
)
def get_my_meal(
    meal_id: uuid.UUID,
    provider: ProviderProfile = Depends(get_current_provider_profile),
    db: Session = Depends(get_db),
) -> MealResponse:
    """Retrieve a single meal owned by the authenticated provider."""
    return meal_service.get_provider_meal(db, provider, meal_id)


@router.patch(
    "/{meal_id}",
    response_model=MealResponse,
    status_code=status.HTTP_200_OK,
    summary="Update a meal owned by the authenticated provider",
)
def update_my_meal(
    meal_id: uuid.UUID,
    payload: MealUpdateRequest,
    provider: ProviderProfile = Depends(get_current_provider_profile),
    db: Session = Depends(get_db),
) -> MealResponse:
    """Partially update a meal owned by the authenticated provider."""
    return meal_service.update_provider_meal(db, provider, meal_id, payload)


@router.delete(
    "/{meal_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a meal owned by the authenticated provider",
)
def delete_my_meal(
    meal_id: uuid.UUID,
    provider: ProviderProfile = Depends(get_current_provider_profile),
    db: Session = Depends(get_db),
) -> Response:
    """Delete a meal owned by the authenticated provider."""
    meal_service.delete_provider_meal(db, provider, meal_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
