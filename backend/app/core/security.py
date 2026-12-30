"""Cryptographic utilities for Argon2id password hashing, JWTs, and token digests."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import hashlib
import hmac
from typing import Literal
import uuid

import jwt
from jwt import InvalidTokenError
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

from app.core.config import Settings
from app.core.exceptions import UnauthorizedError

ALLOWED_JWT_ALGORITHMS = frozenset({"HS256", "HS384", "HS512"})
TokenType = Literal["access", "refresh"]

_password_hasher = PasswordHash((Argon2Hasher(),))


@dataclass(frozen=True, slots=True)
class TokenPayload:
    """Validated claims extracted from an application JWT."""

    sub: uuid.UUID
    jti: uuid.UUID
    token_type: TokenType
    iat: datetime
    exp: datetime


@lru_cache(maxsize=1)
def _get_dummy_password_hash() -> str:
    """Generate a one-time Argon2id hash for constant-time unknown-user checks."""
    return _password_hasher.hash("dummy-timing-mitigation-secret-value")


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _password_hasher.hash(password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against an Argon2id hash."""
    if not plain_password or not password_hash:
        return False
    try:
        return _password_hasher.verify(plain_password, password_hash)
    except Exception:
        return False


def verify_dummy_password(plain_password: str) -> None:
    """Perform constant-time Argon2id work when a user record does not exist."""
    verify_password(plain_password or "dummy", _get_dummy_password_hash())


def hash_token(raw_token: str) -> str:
    """Return a SHA-256 hex digest for persisting refresh tokens safely."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def tokens_match(expected_hash: str, actual_hash: str) -> bool:
    """Compare token hashes using constant-time comparison."""
    return hmac.compare_digest(expected_hash, actual_hash)


def _require_jwt_config(settings: Settings) -> tuple[str, str]:
    if settings.JWT_ALGORITHM not in ALLOWED_JWT_ALGORITHMS:
        raise RuntimeError("Configured JWT_ALGORITHM is not in allowed algorithms")
    if not settings.JWT_SECRET_KEY or len(settings.JWT_SECRET_KEY.strip()) < 32:
        raise RuntimeError(
            "JWT_SECRET_KEY must be configured with at least 32 characters"
        )
    return settings.JWT_SECRET_KEY, settings.JWT_ALGORITHM


def create_access_token(
    user_id: uuid.UUID,
    settings: Settings,
) -> tuple[str, int]:
    """Create a short-lived signed JWT access token and return (token, expires_in)."""
    secret, algorithm = _require_jwt_config(settings)
    now = datetime.now(timezone.utc)
    expires_delta = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    expires_at = now + expires_delta

    payload = {
        "sub": str(user_id),
        "type": "access",
        "jti": str(uuid.uuid4()),
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    encoded = jwt.encode(payload, secret, algorithm=algorithm)
    return encoded, int(expires_delta.total_seconds())


def create_refresh_token(
    user_id: uuid.UUID,
    settings: Settings,
    *,
    jti: uuid.UUID | None = None,
) -> tuple[str, uuid.UUID, datetime]:
    """Create a signed JWT refresh token and return (token, jti, expires_at)."""
    secret, algorithm = _require_jwt_config(settings)
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
    token_jti = jti or uuid.uuid4()

    payload = {
        "sub": str(user_id),
        "type": "refresh",
        "jti": str(token_jti),
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    encoded = jwt.encode(payload, secret, algorithm=algorithm)
    return encoded, token_jti, expires_at


def decode_jwt_token(
    token: str,
    settings: Settings,
    *,
    expected_type: TokenType,
) -> TokenPayload:
    """Validate JWT signature, algorithm allowlist, claims, expiry, and token type."""
    secret, algorithm = _require_jwt_config(settings)
    invalid_exc = UnauthorizedError(
        message="Invalid or expired authentication token",
        code="INVALID_TOKEN",
    )

    try:
        header = jwt.get_unverified_header(token)
        header_alg = header.get("alg")
        if header_alg not in ALLOWED_JWT_ALGORITHMS or header_alg != algorithm:
            raise invalid_exc

        decoded = jwt.decode(
            token,
            secret,
            algorithms=[algorithm],
            options={"require": ["sub", "exp", "iat", "jti", "type"]},
        )
    except InvalidTokenError as exc:
        raise invalid_exc from exc
    except UnauthorizedError:
        raise
    except Exception as exc:
        raise invalid_exc from exc

    if decoded.get("type") != expected_type:
        raise invalid_exc

    try:
        sub_uuid = uuid.UUID(str(decoded["sub"]))
        jti_uuid = uuid.UUID(str(decoded["jti"]))
        iat_dt = datetime.fromtimestamp(int(decoded["iat"]), tz=timezone.utc)
        exp_dt = datetime.fromtimestamp(int(decoded["exp"]), tz=timezone.utc)
    except (ValueError, TypeError, OverflowError) as exc:
        raise invalid_exc from exc

    return TokenPayload(
        sub=sub_uuid,
        jti=jti_uuid,
        token_type=expected_type,
        iat=iat_dt,
        exp=exp_dt,
    )
