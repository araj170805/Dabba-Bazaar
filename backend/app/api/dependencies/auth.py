"""FastAPI authentication, RBAC, and resource-ownership dependencies."""

from collections.abc import Callable
import uuid

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.exceptions import ForbiddenError, NotFoundError, UnauthorizedError
from app.core.security import decode_jwt_token
from app.database.session import get_db
from app.models import ProviderProfile, User, UserRole, UserStatus

_bearer_scheme = HTTPBearer(auto_error=False)


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> User:
    """Authenticate Bearer access JWT and load fresh user state from the database."""
    if (
        credentials is None
        or credentials.scheme.lower() != "bearer"
        or not credentials.credentials
    ):
        raise UnauthorizedError(
            message="Authentication credentials were not provided",
            code="MISSING_TOKEN",
        )

    payload = decode_jwt_token(
        credentials.credentials,
        settings,
        expected_type="access",
    )

    user = db.get(User, payload.sub)
    if user is None:
        raise UnauthorizedError(
            message="Invalid or expired authentication token",
            code="INVALID_TOKEN",
        )
    return user


def get_current_active_user(
    current_user: User = Depends(get_current_user),
) -> User:
    """Ensure the authenticated user account is active (reject pending/suspended/deactivated)."""
    if current_user.status != UserStatus.ACTIVE.value:
        raise ForbiddenError(
            message="Account is not active",
            code="ACCOUNT_INACTIVE",
        )
    return current_user


def require_roles(*allowed_roles: UserRole) -> Callable[[User], User]:
    """Build a dependency requiring current DB user role to match allowed_roles."""
    allowed_values = frozenset(role.value for role in allowed_roles)

    def _role_checker(
        current_user: User = Depends(get_current_active_user),
    ) -> User:
        if current_user.role not in allowed_values:
            raise ForbiddenError(
                message="You do not have permission to access this resource",
                code="INSUFFICIENT_PERMISSIONS",
            )
        return current_user

    return _role_checker


require_customer = require_roles(UserRole.CUSTOMER)
require_provider = require_roles(UserRole.PROVIDER)
require_admin = require_roles(UserRole.ADMIN)


def ensure_resource_ownership(
    owner_user_id: uuid.UUID,
    current_user: User,
    *,
    allow_admin: bool = True,
) -> None:
    """Verify the current active user owns a target resource (or is admin)."""
    if allow_admin and current_user.role == UserRole.ADMIN.value:
        return
    if owner_user_id != current_user.id:
        raise ForbiddenError(
            message="You do not have permission to access this resource",
            code="FORBIDDEN_RESOURCE",
        )


def get_current_provider_profile(
    current_user: User = Depends(require_provider),
    db: Session = Depends(get_db),
) -> ProviderProfile:
    """Resolve the ProviderProfile owned by the current authenticated provider."""
    profile = db.scalar(
        select(ProviderProfile).where(ProviderProfile.user_id == current_user.id)
    )
    if profile is None:
        raise NotFoundError(
            message="Provider profile not found",
            code="PROVIDER_PROFILE_NOT_FOUND",
        )
    return profile
