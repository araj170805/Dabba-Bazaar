"""Public meal discovery queries, visibility rules, and keyset cursor pagination."""

import base64
import binascii
from datetime import datetime
import json
import uuid

from sqlalchemy import Select, func, select, tuple_
from sqlalchemy.orm import Session, contains_eager

from app.core.exceptions import BadRequestError, NotFoundError
from app.models import (
    Meal,
    MealCategory,
    ProviderProfile,
    User,
    UserRole,
    UserStatus,
    VerificationStatus,
)
from app.schemas.discovery import (
    MealDiscoveryQueryParams,
    ProviderDiscoveryQueryParams,
    PublicMealDetailResponse,
    PublicMealListItemResponse,
    PublicMealListResponse,
    PublicProviderDetailResponse,
    PublicProviderListResponse,
    PublicProviderMealSummary,
    PublicProviderSummaryResponse,
)


def _encode_timestamp_cursor(created_at: datetime, item_id: uuid.UUID) -> str:
    payload = {
        "created_at": created_at.isoformat(),
        "id": str(item_id),
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _decode_timestamp_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    invalid_cursor = BadRequestError(
        message="Invalid pagination cursor",
        code="INVALID_CURSOR",
    )
    cleaned = cursor.strip()
    if not cleaned or len(cleaned) > 512:
        raise invalid_cursor

    try:
        decoded_bytes = base64.urlsafe_b64decode(cleaned.encode("ascii"))
        # Reject non-canonical base64 padding/characters
        if base64.urlsafe_b64encode(decoded_bytes).decode("ascii") != cleaned:
            raise invalid_cursor
        payload = json.loads(decoded_bytes.decode("utf-8"))
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise invalid_cursor from exc

    if not isinstance(payload, dict) or set(payload.keys()) != {"created_at", "id"}:
        raise invalid_cursor

    raw_created_at = payload["created_at"]
    raw_id = payload["id"]
    if not isinstance(raw_created_at, str) or not isinstance(raw_id, str):
        raise invalid_cursor

    try:
        parsed_created_at = datetime.fromisoformat(raw_created_at)
        parsed_id = uuid.UUID(raw_id)
    except ValueError as exc:
        raise invalid_cursor from exc

    if parsed_created_at.tzinfo is None:
        raise invalid_cursor

    return parsed_created_at, parsed_id


def _discoverable_meals_base_query() -> Select[tuple[Meal]]:
    """Build single-JOIN query enforcing all mandatory public discoverability rules."""
    return (
        select(Meal)
        .join(Meal.provider)
        .join(ProviderProfile.user)
        .join(Meal.category)
        .options(
            contains_eager(Meal.provider),
            contains_eager(Meal.category),
        )
        .where(
            Meal.is_available.is_(True),
            MealCategory.is_active.is_(True),
            ProviderProfile.verification_status == VerificationStatus.VERIFIED.value,
            User.status == UserStatus.ACTIVE.value,
            User.role == UserRole.PROVIDER.value,
        )
    )


def list_public_meals(
    db: Session,
    params: MealDiscoveryQueryParams,
) -> PublicMealListResponse:
    """List publicly discoverable meals newest-first using keyset cursor pagination."""
    stmt = _discoverable_meals_base_query()

    if params.category_id is not None:
        stmt = stmt.where(Meal.category_id == params.category_id)
    if params.city is not None:
        stmt = stmt.where(func.lower(ProviderProfile.city) == params.city.lower())
    if params.min_price is not None:
        stmt = stmt.where(Meal.price >= params.min_price)
    if params.max_price is not None:
        stmt = stmt.where(Meal.price <= params.max_price)

    if params.cursor is not None:
        cursor_created_at, cursor_id = _decode_timestamp_cursor(params.cursor)
        stmt = stmt.where(
            tuple_(Meal.created_at, Meal.id) < (cursor_created_at, cursor_id)
        )

    stmt = stmt.order_by(Meal.created_at.desc(), Meal.id.desc()).limit(params.limit + 1)

    rows = list(db.scalars(stmt).all())
    has_more = len(rows) > params.limit
    page_rows = rows[: params.limit]

    next_cursor: str | None = None
    if has_more and page_rows:
        last_meal = page_rows[-1]
        next_cursor = _encode_timestamp_cursor(last_meal.created_at, last_meal.id)

    return PublicMealListResponse(
        items=[PublicMealListItemResponse.model_validate(meal) for meal in page_rows],
        next_cursor=next_cursor,
        has_more=has_more,
    )


def get_public_meal_detail(
    db: Session,
    meal_id: uuid.UUID,
) -> PublicMealDetailResponse:
    """Fetch a single publicly discoverable meal or raise 404 without leaking hidden reasons."""
    stmt = _discoverable_meals_base_query().where(Meal.id == meal_id)
    meal = db.scalar(stmt)
    if meal is None:
        raise NotFoundError(
            message="Meal not found",
            code="MEAL_NOT_FOUND",
        )
    return PublicMealDetailResponse.model_validate(meal)


def _eligible_providers_base_query() -> Select[tuple[ProviderProfile]]:
    """Build query selecting only verified providers with active provider accounts."""
    return (
        select(ProviderProfile)
        .join(ProviderProfile.user)
        .where(
            ProviderProfile.verification_status == VerificationStatus.VERIFIED.value,
            User.status == UserStatus.ACTIVE.value,
            User.role == UserRole.PROVIDER.value,
        )
    )


def list_public_providers(
    db: Session,
    params: ProviderDiscoveryQueryParams,
) -> PublicProviderListResponse:
    """List publicly eligible providers newest-first using keyset cursor pagination."""
    stmt = _eligible_providers_base_query()

    if params.city is not None:
        stmt = stmt.where(func.lower(ProviderProfile.city) == params.city.lower())

    if params.cursor is not None:
        cursor_created_at, cursor_id = _decode_timestamp_cursor(params.cursor)
        stmt = stmt.where(
            tuple_(ProviderProfile.created_at, ProviderProfile.id)
            < (cursor_created_at, cursor_id)
        )

    stmt = stmt.order_by(
        ProviderProfile.created_at.desc(), ProviderProfile.id.desc()
    ).limit(params.limit + 1)

    rows = list(db.scalars(stmt).all())
    has_more = len(rows) > params.limit
    page_rows = rows[: params.limit]

    next_cursor: str | None = None
    if has_more and page_rows:
        last_provider = page_rows[-1]
        next_cursor = _encode_timestamp_cursor(
            last_provider.created_at, last_provider.id
        )

    return PublicProviderListResponse(
        items=[
            PublicProviderSummaryResponse.model_validate(provider)
            for provider in page_rows
        ],
        next_cursor=next_cursor,
        has_more=has_more,
    )


def get_public_provider_detail(
    db: Session,
    provider_id: uuid.UUID,
) -> PublicProviderDetailResponse:
    """Fetch an eligible provider and its publicly discoverable meals."""
    provider = db.scalar(
        _eligible_providers_base_query().where(ProviderProfile.id == provider_id)
    )
    if provider is None:
        raise NotFoundError(
            message="Provider not found",
            code="PROVIDER_NOT_FOUND",
        )

    meals_stmt = (
        select(Meal)
        .join(Meal.category)
        .options(contains_eager(Meal.category))
        .where(
            Meal.provider_id == provider.id,
            Meal.is_available.is_(True),
            MealCategory.is_active.is_(True),
        )
        .order_by(Meal.created_at.desc(), Meal.id.desc())
    )
    meals = list(db.scalars(meals_stmt).all())

    return PublicProviderDetailResponse(
        id=provider.id,
        business_name=provider.business_name,
        description=provider.description,
        city=provider.city,
        state=provider.state,
        postal_code=provider.postal_code,
        meals=[PublicProviderMealSummary.model_validate(meal) for meal in meals],
    )
