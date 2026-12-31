"""Meal management business logic, ownership checks, and transaction boundaries."""

import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import (
    BadRequestError,
    ConflictError,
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


_MEAL_NAME_UNIQUE_CONSTRAINT = "uq_meals_provider_id_name"
_MEAL_CATEGORY_FK_CONSTRAINT = "fk_meals_category_id_meal_categories"
_MEAL_PROVIDER_FK_CONSTRAINT = "fk_meals_provider_id_provider_profiles"
_MEAL_CHECK_CONSTRAINTS = frozenset(
    {
        "ck_meals_name_not_empty",
        "ck_meals_price_positive",
        "ck_meals_preparation_time_valid",
    }
)
_PG_FOREIGN_KEY_VIOLATION_SQLSTATE = "23503"


def _get_owned_meal(
    db: Session,
    meal_id: uuid.UUID,
    provider: ProviderProfile,
) -> Meal:
    meal = db.scalar(
        select(Meal).where(
            Meal.id == meal_id,
            Meal.provider_id == provider.id,
        )
    )
    if meal is None:
        raise NotFoundError(
            message="Meal not found",
            code="MEAL_NOT_FOUND",
        )
    return meal


def _extract_pg_diag(exc: IntegrityError) -> tuple[str | None, str | None, str | None]:
    orig = getattr(exc, "orig", None)
    sqlstate = getattr(orig, "sqlstate", None)
    diag = getattr(orig, "diag", None)
    constraint_name = getattr(diag, "constraint_name", None)
    table_name = getattr(diag, "table_name", None)
    return sqlstate, constraint_name, table_name


def _map_meal_write_integrity_error(
    exc: IntegrityError,
) -> BadRequestError | ConflictError | NotFoundError | None:
    _, constraint_name, _ = _extract_pg_diag(exc)
    if constraint_name == _MEAL_NAME_UNIQUE_CONSTRAINT:
        return ConflictError(
            message="A meal with this name already exists in your menu",
            code="MEAL_ALREADY_EXISTS",
        )
    if constraint_name == _MEAL_CATEGORY_FK_CONSTRAINT:
        return NotFoundError(
            message="Meal category not found",
            code="CATEGORY_NOT_FOUND",
        )
    if constraint_name in _MEAL_CHECK_CONSTRAINTS:
        return BadRequestError(
            message="Meal data violates database constraints",
            code="INVALID_MEAL_DATA",
        )
    return None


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
        mapped = _map_meal_write_integrity_error(exc)
        if mapped is not None:
            raise mapped from exc
        raise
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
        mapped = _map_meal_write_integrity_error(exc)
        if mapped is not None:
            raise mapped from exc
        raise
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
        sqlstate, constraint_name, table_name = _extract_pg_diag(exc)
        is_referencing_fk = (
            sqlstate == _PG_FOREIGN_KEY_VIOLATION_SQLSTATE
            and constraint_name is not None
            and constraint_name
            not in {_MEAL_CATEGORY_FK_CONSTRAINT, _MEAL_PROVIDER_FK_CONSTRAINT}
            and table_name != "meals"
        )
        if is_referencing_fk:
            raise ConflictError(
                message="Meal cannot be deleted because it is referenced by other records",
                code="MEAL_IN_USE",
            ) from exc
        raise
    except Exception:
        db.rollback()
        raise

    logger.info(
        "Meal deleted",
        extra={"meal_id": str(meal_id), "provider_id": str(provider.id)},
    )
