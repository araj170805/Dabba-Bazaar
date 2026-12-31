"""Public meal & provider discovery queries, pg_trgm search, and cursor pagination."""

import base64
import binascii
from datetime import datetime
from decimal import Decimal, InvalidOperation
import json
import uuid

from sqlalchemy import (
    Numeric,
    Select,
    case,
    cast,
    func,
    literal,
    or_,
    select,
    text,
    tuple_,
)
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

# Minimum character length before activating pg_trgm fuzzy matching.
_TRIGRAM_MIN_LENGTH = 3
# Word-similarity threshold tuned empirically on PostgreSQL pg_trgm to tolerate
# 1-2 character typos ("paner", "tifin", "chiken biriyani") while excluding unrelated words.
_WORD_SIMILARITY_THRESHOLD = "0.4"


def _escape_like_pattern(value: str) -> str:
    """Escape LIKE/ILIKE special wildcards so user input is treated literally."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _encode_timestamp_cursor(created_at: datetime, item_id: uuid.UUID) -> str:
    payload = {
        "created_at": created_at.isoformat(),
        "id": str(item_id),
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _encode_search_cursor(
    query: str,
    score: Decimal,
    created_at: datetime,
    item_id: uuid.UUID,
) -> str:
    payload = {
        "q": query,
        "score": str(score),
        "created_at": created_at.isoformat(),
        "id": str(item_id),
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _decode_cursor_json(cursor: str) -> dict:
    invalid_cursor = BadRequestError(
        message="Invalid pagination cursor",
        code="INVALID_CURSOR",
    )
    cleaned = cursor.strip()
    if not cleaned or len(cleaned) > 512:
        raise invalid_cursor

    try:
        decoded_bytes = base64.urlsafe_b64decode(cleaned.encode("ascii"))
        if base64.urlsafe_b64encode(decoded_bytes).decode("ascii") != cleaned:
            raise invalid_cursor
        payload = json.loads(decoded_bytes.decode("utf-8"))
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise invalid_cursor from exc

    if not isinstance(payload, dict):
        raise invalid_cursor
    return payload


def _decode_timestamp_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    invalid_cursor = BadRequestError(
        message="Invalid pagination cursor",
        code="INVALID_CURSOR",
    )
    payload = _decode_cursor_json(cursor)
    if set(payload.keys()) != {"created_at", "id"}:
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


def _decode_search_cursor(
    cursor: str,
    expected_query: str,
) -> tuple[Decimal, datetime, uuid.UUID]:
    invalid_cursor = BadRequestError(
        message="Invalid pagination cursor",
        code="INVALID_CURSOR",
    )
    payload = _decode_cursor_json(cursor)
    if set(payload.keys()) != {"q", "score", "created_at", "id"}:
        raise invalid_cursor

    raw_q = payload["q"]
    raw_score = payload["score"]
    raw_created_at = payload["created_at"]
    raw_id = payload["id"]
    if not all(
        isinstance(val, str) for val in (raw_q, raw_score, raw_created_at, raw_id)
    ):
        raise invalid_cursor

    if raw_q != expected_query:
        raise invalid_cursor

    try:
        parsed_score = Decimal(raw_score)
        parsed_created_at = datetime.fromisoformat(raw_created_at)
        parsed_id = uuid.UUID(raw_id)
    except (InvalidOperation, ValueError) as exc:
        raise invalid_cursor from exc

    if not parsed_score.is_finite() or parsed_created_at.tzinfo is None:
        raise invalid_cursor

    return parsed_score, parsed_created_at, parsed_id


def _configure_trigram_threshold(db: Session, query: str) -> bool:
    """Enable pg_trgm word-similarity threshold locally when query >= 3 chars."""
    use_trgm = len(query) >= _TRIGRAM_MIN_LENGTH
    if use_trgm:
        db.execute(
            text("SELECT set_config('pg_trgm.word_similarity_threshold', :thresh, true)"),
            {"thresh": _WORD_SIMILARITY_THRESHOLD},
        )
    return use_trgm


def _column_match_predicate(column, query: str, use_trgm: bool):
    """Build index-friendly ILIKE + optional pg_trgm <% predicate."""
    escaped = _escape_like_pattern(query)
    substring_expr = column.ilike(f"%{escaped}%", escape="\\")
    if not use_trgm:
        return substring_expr
    return or_(substring_expr, literal(query).op("<%")(column))


def _column_relevance_expr(column, query: str, use_trgm: bool):
    """Tiered relevance expression: Exact (30) > Prefix (20) > Substring (10) > Fuzzy (0..1)."""
    escaped = _escape_like_pattern(query)
    tier_score = case(
        (func.lower(column) == query.lower(), literal(30)),
        (column.ilike(f"{escaped}%", escape="\\"), literal(20)),
        (column.ilike(f"%{escaped}%", escape="\\"), literal(10)),
        else_=literal(0),
    )
    if not use_trgm:
        return tier_score
    return tier_score + func.word_similarity(query, column)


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
    """List publicly discoverable meals by newest or pg_trgm relevance with cursor pagination."""
    stmt = _discoverable_meals_base_query()

    if params.category_id is not None:
        stmt = stmt.where(Meal.category_id == params.category_id)
    if params.city is not None:
        stmt = stmt.where(func.lower(ProviderProfile.city) == params.city.lower())
    if params.min_price is not None:
        stmt = stmt.where(Meal.price >= params.min_price)
    if params.max_price is not None:
        stmt = stmt.where(Meal.price <= params.max_price)

    if params.q is None:
        if params.cursor is not None:
            cursor_created_at, cursor_id = _decode_timestamp_cursor(params.cursor)
            stmt = stmt.where(
                tuple_(Meal.created_at, Meal.id) < (cursor_created_at, cursor_id)
            )

        stmt = stmt.order_by(Meal.created_at.desc(), Meal.id.desc()).limit(
            params.limit + 1
        )
        rows = list(db.scalars(stmt).all())
        has_more = len(rows) > params.limit
        page_rows = rows[: params.limit]

        next_cursor = (
            _encode_timestamp_cursor(page_rows[-1].created_at, page_rows[-1].id)
            if has_more and page_rows
            else None
        )
        return PublicMealListResponse(
            items=[PublicMealListItemResponse.model_validate(meal) for meal in page_rows],
            next_cursor=next_cursor,
            has_more=has_more,
        )

    use_trgm = _configure_trigram_threshold(db, params.q)
    meal_pred = _column_match_predicate(Meal.name, params.q, use_trgm)
    provider_pred = _column_match_predicate(
        ProviderProfile.business_name, params.q, use_trgm
    )

    # Prioritize any meal-name match (+100 base) ahead of provider-only matches (* 0.5).
    meal_component = case(
        (meal_pred, literal(100) + _column_relevance_expr(Meal.name, params.q, use_trgm)),
        else_=literal(0),
    )
    provider_component = case(
        (
            provider_pred,
            _column_relevance_expr(ProviderProfile.business_name, params.q, use_trgm)
            * literal(0.5),
        ),
        else_=literal(0),
    )
    score_col = cast(meal_component + provider_component, Numeric(12, 6)).label(
        "relevance_score"
    )

    stmt = stmt.add_columns(score_col).where(or_(meal_pred, provider_pred))

    if params.cursor is not None:
        cursor_score, cursor_created_at, cursor_id = _decode_search_cursor(
            params.cursor, params.q
        )
        stmt = stmt.where(
            tuple_(score_col, Meal.created_at, Meal.id)
            < (cursor_score, cursor_created_at, cursor_id)
        )

    stmt = stmt.order_by(
        score_col.desc(), Meal.created_at.desc(), Meal.id.desc()
    ).limit(params.limit + 1)

    result_rows = list(db.execute(stmt).all())
    has_more = len(result_rows) > params.limit
    page_rows = result_rows[: params.limit]

    next_cursor = None
    if has_more and page_rows:
        last_meal, last_score = page_rows[-1]
        next_cursor = _encode_search_cursor(
            params.q, last_score, last_meal.created_at, last_meal.id
        )

    return PublicMealListResponse(
        items=[
            PublicMealListItemResponse.model_validate(meal) for meal, _ in page_rows
        ],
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
    """List publicly eligible providers by newest or pg_trgm relevance with cursor pagination."""
    stmt = _eligible_providers_base_query()

    if params.city is not None:
        stmt = stmt.where(func.lower(ProviderProfile.city) == params.city.lower())

    if params.q is None:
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

        next_cursor = (
            _encode_timestamp_cursor(page_rows[-1].created_at, page_rows[-1].id)
            if has_more and page_rows
            else None
        )
        return PublicProviderListResponse(
            items=[
                PublicProviderSummaryResponse.model_validate(provider)
                for provider in page_rows
            ],
            next_cursor=next_cursor,
            has_more=has_more,
        )

    use_trgm = _configure_trigram_threshold(db, params.q)
    provider_pred = _column_match_predicate(
        ProviderProfile.business_name, params.q, use_trgm
    )
    score_col = cast(
        _column_relevance_expr(ProviderProfile.business_name, params.q, use_trgm),
        Numeric(12, 6),
    ).label("relevance_score")

    stmt = stmt.add_columns(score_col).where(provider_pred)

    if params.cursor is not None:
        cursor_score, cursor_created_at, cursor_id = _decode_search_cursor(
            params.cursor, params.q
        )
        stmt = stmt.where(
            tuple_(score_col, ProviderProfile.created_at, ProviderProfile.id)
            < (cursor_score, cursor_created_at, cursor_id)
        )

    stmt = stmt.order_by(
        score_col.desc(), ProviderProfile.created_at.desc(), ProviderProfile.id.desc()
    ).limit(params.limit + 1)

    result_rows = list(db.execute(stmt).all())
    has_more = len(result_rows) > params.limit
    page_rows = result_rows[: params.limit]

    next_cursor = None
    if has_more and page_rows:
        last_provider, last_score = page_rows[-1]
        next_cursor = _encode_search_cursor(
            params.q, last_score, last_provider.created_at, last_provider.id
        )

    return PublicProviderListResponse(
        items=[
            PublicProviderSummaryResponse.model_validate(provider)
            for provider, _ in page_rows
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
