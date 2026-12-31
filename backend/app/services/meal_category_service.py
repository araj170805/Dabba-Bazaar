"""Meal category query service."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import MealCategory
from app.schemas.meal_category import MealCategoryResponse


def list_active_meal_categories(db: Session) -> list[MealCategoryResponse]:
    """Return all active meal categories sorted alphabetically by name."""
    stmt = (
        select(MealCategory)
        .where(MealCategory.is_active.is_(True))
        .order_by(MealCategory.name.asc())
    )
    categories = db.scalars(stmt).all()
    return [MealCategoryResponse.model_validate(category) for category in categories]
