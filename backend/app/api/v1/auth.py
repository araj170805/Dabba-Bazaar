"""Authentication API v1 endpoints."""

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.dependencies.auth import get_current_active_user
from app.core.config import Settings, get_settings
from app.database.session import get_db
from app.models import User
from app.schemas.auth import (
    AuthResponse,
    CustomerRegisterRequest,
    LoginRequest,
    LogoutRequest,
    LogoutResponse,
    ProviderRegisterRequest,
    RefreshTokenRequest,
    TokenPairResponse,
    UserPublicResponse,
)
from app.services import auth_service

router = APIRouter(prefix="/auth", tags=["Authentication"])


@router.post(
    "/register/customer",
    response_model=AuthResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new customer account",
)
def register_customer(
    payload: CustomerRegisterRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> AuthResponse:
    """Create a customer account and return initial JWT credentials."""
    return auth_service.register_customer(db, payload, settings)


@router.post(
    "/register/provider",
    response_model=AuthResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new tiffin provider account",
)
def register_provider(
    payload: ProviderRegisterRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> AuthResponse:
    """Atomically create a provider account and kitchen profile."""
    return auth_service.register_provider(db, payload, settings)


@router.post(
    "/login",
    response_model=AuthResponse,
    status_code=status.HTTP_200_OK,
    summary="Authenticate with email and password",
)
def login(
    payload: LoginRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> AuthResponse:
    """Authenticate an active user and issue access and refresh tokens."""
    return auth_service.login_user(db, payload, settings)


@router.post(
    "/refresh",
    response_model=TokenPairResponse,
    status_code=status.HTTP_200_OK,
    summary="Rotate refresh token and issue new credentials",
)
def refresh_tokens(
    payload: RefreshTokenRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> TokenPairResponse:
    """Validate and atomically rotate a refresh token."""
    return auth_service.refresh_session_tokens(db, payload.refresh_token, settings)


@router.post(
    "/logout",
    response_model=LogoutResponse,
    status_code=status.HTTP_200_OK,
    summary="Revoke active refresh token session",
)
def logout(
    payload: LogoutRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> LogoutResponse:
    """Revoke the supplied refresh token idempotently."""
    return auth_service.logout_session(db, payload.refresh_token, settings)


@router.get(
    "/me",
    response_model=UserPublicResponse,
    status_code=status.HTTP_200_OK,
    summary="Get current authenticated user profile",
)
def get_me(
    current_user: User = Depends(get_current_active_user),
) -> UserPublicResponse:
    """Return safe profile details for the authenticated active user."""
    return UserPublicResponse.model_validate(current_user)
