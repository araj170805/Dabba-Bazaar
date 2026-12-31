"""Meal category API v1 endpoints."""

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.dependencies.auth import get_current_active_user
from app.database.session import get_db
from app.models import User
from app.schemas.meal_category import MealCategoryResponse
from app.services import meal_category_service

router = APIRouter(prefix="/meal-categories", tags=["Meal Categories"])


@router.get(
    "",
    response_model=list[MealCategoryResponse],
    status_code=status.HTTP_200_OK,
    summary="List active meal categories",
)
def list_meal_categories(
    _: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
) -> list[MealCategoryResponse]:
    """Return all active meal categories sorted alphabetically by name."""
    return meal_category_service.list_active_meal_categories(db)
