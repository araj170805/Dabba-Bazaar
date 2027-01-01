"""Authentication and refresh-token session business logic."""

from datetime import datetime, timezone
import uuid

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import (
    AppException,
    BadRequestError,
    ConflictError,
    ForbiddenError,
    UnauthorizedError,
)
from app.core.logging import get_logger
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_jwt_token,
    hash_password,
    hash_token,
    tokens_match,
    verify_dummy_password,
    verify_password,
)
from app.models import (
    ProviderProfile,
    RefreshToken,
    User,
    UserRole,
    UserStatus,
    VerificationStatus,
)
from app.schemas.auth import (
    AuthResponse,
    CustomerRegisterRequest,
    LoginRequest,
    LogoutResponse,
    ProviderRegisterRequest,
    ProviderSummaryResponse,
    TokenPairResponse,
    UserPublicResponse,
)
from app.schemas.validators import validate_coordinate_pair

logger = get_logger(__name__)


def _issue_session_tokens(
    db: Session,
    user: User,
    settings: Settings,
    *,
    token_family_id: uuid.UUID | None = None,
) -> tuple[TokenPairResponse, uuid.UUID]:
    """Create access/refresh JWTs and stage the hashed RefreshToken row."""
    access_token, expires_in = create_access_token(user.id, settings)
    refresh_token, jti, expires_at = create_refresh_token(user.id, settings)
    family_id = token_family_id or uuid.uuid4()

    db.add(
        RefreshToken(
            user_id=user.id,
            jti=jti,
            token_family_id=family_id,
            token_hash=hash_token(refresh_token),
            expires_at=expires_at,
        )
    )
    tokens = TokenPairResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=expires_in,
    )
    return tokens, jti


def _map_registration_integrity_error(exc: IntegrityError) -> AppException:
    """Translate PostgreSQL constraint failures into safe application errors."""
    orig = getattr(exc, "orig", None)
    diag = getattr(orig, "diag", None)
    constraint_name = getattr(diag, "constraint_name", None) or ""
    sqlstate = getattr(orig, "sqlstate", None)

    if sqlstate == "23514" or constraint_name in {
        "ck_provider_profiles_coordinates_pair",
        "ck_provider_profiles_latitude_range",
        "ck_provider_profiles_longitude_range",
    }:
        return BadRequestError(
            message="Latitude and longitude must be valid paired coordinates",
            code="INVALID_COORDINATES",
        )

    diag_message = str(orig or exc).lower()
    if "phone" in constraint_name or "phone" in diag_message:
        return ConflictError(
            message="An account with this phone number already exists",
            code="PHONE_ALREADY_EXISTS",
        )
    return ConflictError(
        message="An account with this email already exists",
        code="EMAIL_ALREADY_EXISTS",
    )


def _check_account_duplicates(
    db: Session,
    *,
    email: str,
    phone_number: str | None,
) -> None:
    existing_email = db.scalar(
        select(User.id).where(func.lower(User.email) == email.lower())
    )
    if existing_email is not None:
        raise ConflictError(
            message="An account with this email already exists",
            code="EMAIL_ALREADY_EXISTS",
        )

    if phone_number is not None:
        existing_phone = db.scalar(
            select(User.id).where(User.phone_number == phone_number)
        )
        if existing_phone is not None:
            raise ConflictError(
                message="An account with this phone number already exists",
                code="PHONE_ALREADY_EXISTS",
            )


def _create_user_record(
    *,
    full_name: str,
    email: str,
    password: str,
    phone_number: str | None,
    role: UserRole,
) -> User:
    return User(
        full_name=full_name,
        email=email,
        phone_number=phone_number,
        password_hash=hash_password(password),
        role=role.value,
        status=UserStatus.ACTIVE.value,
    )


def register_customer(
    db: Session,
    payload: CustomerRegisterRequest,
    settings: Settings,
) -> AuthResponse:
    """Register a customer account and issue initial credentials."""
    _check_account_duplicates(
        db,
        email=payload.email,
        phone_number=payload.phone_number,
    )
    user = _create_user_record(
        full_name=payload.full_name,
        email=payload.email,
        password=payload.password,
        phone_number=payload.phone_number,
        role=UserRole.CUSTOMER,
    )
    try:
        db.add(user)
        db.flush()
        tokens, _ = _issue_session_tokens(db, user, settings)
        db.commit()
        db.refresh(user)
    except IntegrityError as exc:
        db.rollback()
        raise _map_registration_integrity_error(exc) from exc
    except Exception:
        db.rollback()
        raise

    logger.info("Customer account registered", extra={"user_id": str(user.id)})
    return AuthResponse(
        user=UserPublicResponse.model_validate(user),
        tokens=tokens,
    )


def register_provider(
    db: Session,
    payload: ProviderRegisterRequest,
    settings: Settings,
) -> AuthResponse:
    """Atomically register a provider user and their kitchen profile."""
    try:
        validated_latitude, validated_longitude = validate_coordinate_pair(
            payload.latitude,
            payload.longitude,
        )
    except ValueError as exc:
        raise BadRequestError(
            message=str(exc),
            code="INVALID_COORDINATES",
        ) from exc

    _check_account_duplicates(
        db,
        email=payload.email,
        phone_number=payload.phone_number,
    )
    user = _create_user_record(
        full_name=payload.full_name,
        email=payload.email,
        password=payload.password,
        phone_number=payload.phone_number,
        role=UserRole.PROVIDER,
    )
    try:
        db.add(user)
        db.flush()

        profile = ProviderProfile(
            user_id=user.id,
            business_name=payload.business_name,
            description=payload.description,
            contact_email=payload.contact_email,
            contact_phone=payload.contact_phone,
            address_line_1=payload.address_line_1,
            address_line_2=payload.address_line_2,
            city=payload.city,
            state=payload.state,
            postal_code=payload.postal_code,
            latitude=validated_latitude,
            longitude=validated_longitude,
            verification_status=VerificationStatus.PENDING.value,
        )
        db.add(profile)
        db.flush()

        tokens, _ = _issue_session_tokens(db, user, settings)
        db.commit()
        db.refresh(user)
        db.refresh(profile)
    except IntegrityError as exc:
        db.rollback()
        raise _map_registration_integrity_error(exc) from exc
    except Exception:
        db.rollback()
        raise

    logger.info(
        "Provider account registered",
        extra={"user_id": str(user.id), "provider_id": str(profile.id)},
    )
    return AuthResponse(
        user=UserPublicResponse.model_validate(user),
        tokens=tokens,
        provider_profile=ProviderSummaryResponse.model_validate(profile),
    )


def login_user(
    db: Session,
    payload: LoginRequest,
    settings: Settings,
) -> AuthResponse:
    """Authenticate user credentials and issue access/refresh tokens."""
    invalid_credentials = UnauthorizedError(
        message="Invalid email or password",
        code="INVALID_CREDENTIALS",
    )

    user = db.scalar(
        select(User).where(func.lower(User.email) == payload.email.lower())
    )
    if user is None or not user.password_hash:
        verify_dummy_password(payload.password)
        raise invalid_credentials

    if not verify_password(payload.password, user.password_hash):
        raise invalid_credentials

    if user.status != UserStatus.ACTIVE.value:
        logger.warning(
            "Blocked login for inactive account",
            extra={"user_id": str(user.id), "status": user.status},
        )
        raise ForbiddenError(
            message="Account is not active",
            code="ACCOUNT_INACTIVE",
        )

    try:
        user.last_login_at = datetime.now(timezone.utc)
        tokens, _ = _issue_session_tokens(db, user, settings)
        db.commit()
        db.refresh(user)
    except Exception:
        db.rollback()
        raise

    logger.info("User logged in", extra={"user_id": str(user.id)})
    return AuthResponse(
        user=UserPublicResponse.model_validate(user),
        tokens=tokens,
    )


def refresh_session_tokens(
    db: Session,
    raw_refresh_token: str,
    settings: Settings,
) -> TokenPairResponse:
    """Validate and atomically rotate a persisted refresh token."""
    token_payload = decode_jwt_token(
        raw_refresh_token,
        settings,
        expected_type="refresh",
    )
    presented_hash = hash_token(raw_refresh_token)
    now = datetime.now(timezone.utc)

    token_row = db.scalar(
        select(RefreshToken)
        .where(RefreshToken.jti == token_payload.jti)
        .with_for_update()
    )

    if token_row is None or not tokens_match(token_row.token_hash, presented_hash):
        raise UnauthorizedError(
            message="Invalid or expired refresh token",
            code="INVALID_TOKEN",
        )

    if token_row.revoked_at is not None:
        # Reuse of a revoked refresh token triggers family-wide revocation.
        db.execute(
            update(RefreshToken)
            .where(
                RefreshToken.token_family_id == token_row.token_family_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )
        db.commit()
        logger.warning(
            "Refresh token reuse detected; token family revoked",
            extra={"user_id": str(token_row.user_id)},
        )
        raise UnauthorizedError(
            message="Refresh token has been revoked",
            code="TOKEN_REVOKED",
        )

    if token_row.expires_at <= now:
        token_row.revoked_at = now
        db.commit()
        raise UnauthorizedError(
            message="Refresh token has expired",
            code="TOKEN_EXPIRED",
        )

    user = db.get(User, token_row.user_id)
    if user is None or user.id != token_payload.sub:
        token_row.revoked_at = now
        db.commit()
        raise UnauthorizedError(
            message="Invalid or expired refresh token",
            code="INVALID_TOKEN",
        )

    if user.status != UserStatus.ACTIVE.value:
        token_row.revoked_at = now
        db.commit()
        raise ForbiddenError(
            message="Account is not active",
            code="ACCOUNT_INACTIVE",
        )

    try:
        tokens, new_jti = _issue_session_tokens(
            db,
            user,
            settings,
            token_family_id=token_row.token_family_id,
        )
        token_row.revoked_at = now
        token_row.replaced_by_jti = new_jti
        db.commit()
    except Exception:
        db.rollback()
        raise

    return tokens


def logout_session(
    db: Session,
    raw_refresh_token: str,
    settings: Settings,
) -> LogoutResponse:
    """Revoke the provided refresh token session idempotently."""
    token_payload = decode_jwt_token(
        raw_refresh_token,
        settings,
        expected_type="refresh",
    )
    presented_hash = hash_token(raw_refresh_token)

    token_row = db.scalar(
        select(RefreshToken)
        .where(RefreshToken.jti == token_payload.jti)
        .with_for_update()
    )

    if (
        token_row is not None
        and tokens_match(token_row.token_hash, presented_hash)
        and token_row.revoked_at is None
    ):
        token_row.revoked_at = datetime.now(timezone.utc)
        db.commit()

    return LogoutResponse(message="Logged out successfully")
