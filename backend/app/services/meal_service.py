"""Meal management business logic, ownership checks, and transaction boundaries."""

import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from app.core.logging import get_logger
from app.models import Meal, MealCategory, ProviderProfile
from app.schemas.meal import MealCreateRequest, MealResponse, MealUpdateRequest

logger = get_logger(__name__)


def _validate_active_category(db: Session, category_id: uuid.UUID) -> MealCategory:
    category = db.get(MealCategory, category_id)
    if category is None:
        raise NotFoundError(
            message="Meal category not found",
            code="CATEGORY_NOT_FOUND",
        )
    if not category.is_active:
        raise BadRequestError(
            message="Meal category is not active",
            code="CATEGORY_INACTIVE",
        )
    return category


def _get_owned_meal(
    db: Session,
    meal_id: uuid.UUID,
    provider: ProviderProfile,
) -> Meal:
    meal = db.get(Meal, meal_id)
    if meal is None:
        raise NotFoundError(
            message="Meal not found",
            code="MEAL_NOT_FOUND",
        )
    if meal.provider_id != provider.id:
        raise ForbiddenError(
            message="You do not have permission to access this meal",
            code="FORBIDDEN_RESOURCE",
        )
    return meal


def _map_meal_integrity_error(exc: IntegrityError) -> BadRequestError | ConflictError | NotFoundError:
    diag = str(getattr(exc, "orig", exc)).lower()
    if "uq_meals_provider_id_name" in diag or ("provider_id" in diag and "name" in diag):
        return ConflictError(
            message="A meal with this name already exists in your menu",
            code="MEAL_ALREADY_EXISTS",
        )
    if "fk_meals_category_id" in diag or "category_id" in diag:
        return NotFoundError(
            message="Meal category not found",
            code="CATEGORY_NOT_FOUND",
        )
    return BadRequestError(
        message="Meal data violates database constraints",
        code="INVALID_MEAL_DATA",
    )


def create_meal(
    db: Session,
    provider: ProviderProfile,
    payload: MealCreateRequest,
) -> MealResponse:
    """Create a new meal owned by the authenticated provider."""
    _validate_active_category(db, payload.category_id)

    duplicate = db.scalar(
        select(Meal.id).where(
            Meal.provider_id == provider.id,
            Meal.name == payload.name,
        )
    )
    if duplicate is not None:
        raise ConflictError(
            message="A meal with this name already exists in your menu",
            code="MEAL_ALREADY_EXISTS",
        )

    meal = Meal(
        provider_id=provider.id,
        category_id=payload.category_id,
        name=payload.name,
        description=payload.description,
        price=payload.price,
        image_url=payload.image_url,
        is_available=payload.is_available,
        preparation_time_minutes=payload.preparation_time_minutes,
    )
    try:
        db.add(meal)
        db.commit()
        db.refresh(meal)
    except IntegrityError as exc:
        db.rollback()
        raise _map_meal_integrity_error(exc) from exc
    except Exception:
        db.rollback()
        raise

    logger.info(
        "Meal created",
        extra={"meal_id": str(meal.id), "provider_id": str(provider.id)},
    )
    return MealResponse.model_validate(meal)


def list_provider_meals(
    db: Session,
    provider: ProviderProfile,
    *,
    is_available: bool | None = None,
    category_id: uuid.UUID | None = None,
) -> list[MealResponse]:
    """List meals belonging to the authenticated provider, newest first."""
    stmt = select(Meal).where(Meal.provider_id == provider.id)
    if is_available is not None:
        stmt = stmt.where(Meal.is_available.is_(is_available))
    if category_id is not None:
        stmt = stmt.where(Meal.category_id == category_id)
    stmt = stmt.order_by(Meal.created_at.desc(), Meal.id.desc())

    meals = db.scalars(stmt).all()
    return [MealResponse.model_validate(meal) for meal in meals]


def get_provider_meal(
    db: Session,
    provider: ProviderProfile,
    meal_id: uuid.UUID,
) -> MealResponse:
    """Fetch a single meal owned by the authenticated provider."""
    meal = _get_owned_meal(db, meal_id, provider)
    return MealResponse.model_validate(meal)


def update_provider_meal(
    db: Session,
    provider: ProviderProfile,
    meal_id: uuid.UUID,
    payload: MealUpdateRequest,
) -> MealResponse:
    """Partially update a meal owned by the authenticated provider."""
    meal = _get_owned_meal(db, meal_id, provider)
    updates = payload.model_dump(exclude_unset=True)

    if "category_id" in updates:
        _validate_active_category(db, updates["category_id"])

    if "name" in updates and updates["name"] != meal.name:
        duplicate = db.scalar(
            select(Meal.id).where(
                Meal.provider_id == provider.id,
                Meal.name == updates["name"],
                Meal.id != meal.id,
            )
        )
        if duplicate is not None:
            raise ConflictError(
                message="A meal with this name already exists in your menu",
                code="MEAL_ALREADY_EXISTS",
            )

    for field, value in updates.items():
        setattr(meal, field, value)

    try:
        db.commit()
        db.refresh(meal)
    except IntegrityError as exc:
        db.rollback()
        raise _map_meal_integrity_error(exc) from exc
    except Exception:
        db.rollback()
        raise

    logger.info(
        "Meal updated",
        extra={
            "meal_id": str(meal.id),
            "provider_id": str(provider.id),
            "updated_fields": sorted(updates.keys()),
        },
    )
    return MealResponse.model_validate(meal)


def delete_provider_meal(
    db: Session,
    provider: ProviderProfile,
    meal_id: uuid.UUID,
) -> None:
    """Hard-delete a meal owned by the authenticated provider."""
    meal = _get_owned_meal(db, meal_id, provider)
    try:
        db.delete(meal)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ConflictError(
            message="Meal cannot be deleted because it is referenced by other records",
            code="MEAL_IN_USE",
        ) from exc
    except Exception:
        db.rollback()
        raise

    logger.info(
        "Meal deleted",
        extra={"meal_id": str(meal_id), "provider_id": str(provider.id)},
    )
