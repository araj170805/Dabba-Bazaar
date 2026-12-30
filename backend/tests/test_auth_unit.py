"""Unit tests for password hashing, JWT validation, and auth config rules."""

from datetime import datetime, timedelta, timezone
import uuid

import jwt
from pydantic import ValidationError
import pytest

from app.core.config import Settings
from app.core.exceptions import UnauthorizedError
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_jwt_token,
    hash_password,
    hash_token,
    tokens_match,
    verify_password,
)


def test_argon2id_password_hashing_and_verification() -> None:
    raw = "StrongPass123!"
    hashed = hash_password(raw)

    assert hashed.startswith("$argon2id$")
    assert raw not in hashed
    assert verify_password(raw, hashed) is True
    assert verify_password("WrongPass123!", hashed) is False
    assert verify_password("", hashed) is False
    assert verify_password(raw, "not-a-valid-hash") is False


def test_token_hashing_is_deterministic_and_non_reversible() -> None:
    raw_token = "sample-jwt-token-value"
    digest = hash_token(raw_token)

    assert len(digest) == 64
    assert digest != raw_token
    assert tokens_match(digest, hash_token(raw_token)) is True
    assert tokens_match(digest, hash_token("other-token")) is False


def test_access_and_refresh_jwt_generation_and_validation(
    test_settings: Settings,
) -> None:
    user_id = uuid.uuid4()
    access_token, expires_in = create_access_token(user_id, test_settings)
    refresh_token, refresh_jti, refresh_exp = create_refresh_token(
        user_id, test_settings
    )

    assert expires_in == test_settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60
    assert refresh_exp > datetime.now(timezone.utc)

    access_payload = decode_jwt_token(
        access_token, test_settings, expected_type="access"
    )
    assert access_payload.sub == user_id
    assert access_payload.token_type == "access"

    refresh_payload = decode_jwt_token(
        refresh_token, test_settings, expected_type="refresh"
    )
    assert refresh_payload.sub == user_id
    assert refresh_payload.jti == refresh_jti
    assert refresh_payload.token_type == "refresh"

    # Cross-type usage must always fail
    with pytest.raises(UnauthorizedError):
        decode_jwt_token(access_token, test_settings, expected_type="refresh")
    with pytest.raises(UnauthorizedError):
        decode_jwt_token(refresh_token, test_settings, expected_type="access")


def test_jwt_rejects_malformed_wrong_sig_expired_alg_and_bad_claims(
    test_settings: Settings,
) -> None:
    assert test_settings.JWT_SECRET_KEY is not None
    user_id = uuid.uuid4()
    now = datetime.now(timezone.utc)

    # Malformed token
    with pytest.raises(UnauthorizedError):
        decode_jwt_token("not.a.jwt", test_settings, expected_type="access")

    # Wrong signature
    wrong_sig = jwt.encode(
        {
            "sub": str(user_id),
            "type": "access",
            "jti": str(uuid.uuid4()),
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=10)).timestamp()),
        },
        "a-completely-different-secret-key-with-32-chars",
        algorithm="HS256",
    )
    with pytest.raises(UnauthorizedError):
        decode_jwt_token(wrong_sig, test_settings, expected_type="access")

    # Expired token
    expired = jwt.encode(
        {
            "sub": str(user_id),
            "type": "access",
            "jti": str(uuid.uuid4()),
            "iat": int((now - timedelta(minutes=20)).timestamp()),
            "exp": int((now - timedelta(minutes=5)).timestamp()),
        },
        test_settings.JWT_SECRET_KEY,
        algorithm="HS256",
    )
    with pytest.raises(UnauthorizedError):
        decode_jwt_token(expired, test_settings, expected_type="access")

    # Unsupported / mismatched algorithm ('none' and 'HS512')
    none_alg = jwt.encode(
        {
            "sub": str(user_id),
            "type": "access",
            "jti": str(uuid.uuid4()),
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=10)).timestamp()),
        },
        "",
        algorithm="none",
    )
    with pytest.raises(UnauthorizedError):
        decode_jwt_token(none_alg, test_settings, expected_type="access")

    hs512_alg = jwt.encode(
        {
            "sub": str(user_id),
            "type": "access",
            "jti": str(uuid.uuid4()),
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=10)).timestamp()),
        },
        "a-64-byte-test-secret-key-for-hs512-algorithm-rejection-test-0001",
        algorithm="HS512",
    )
    with pytest.raises(UnauthorizedError):
        decode_jwt_token(hs512_alg, test_settings, expected_type="access")

    # Missing required claims (no jti)
    missing_jti = jwt.encode(
        {
            "sub": str(user_id),
            "type": "access",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=10)).timestamp()),
        },
        test_settings.JWT_SECRET_KEY,
        algorithm="HS256",
    )
    with pytest.raises(UnauthorizedError):
        decode_jwt_token(missing_jti, test_settings, expected_type="access")

    # Invalid UUID in sub
    bad_sub = jwt.encode(
        {
            "sub": "not-a-uuid",
            "type": "access",
            "jti": str(uuid.uuid4()),
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=10)).timestamp()),
        },
        test_settings.JWT_SECRET_KEY,
        algorithm="HS256",
    )
    with pytest.raises(UnauthorizedError):
        decode_jwt_token(bad_sub, test_settings, expected_type="access")


def test_jwt_production_configuration_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
    valid_db = "postgresql+psycopg://prod:strongpass@db.internal:5432/tiffin"
    valid_origins = ["https://tiffinconnect.example.com"]
    valid_secret = "9f8d7c6b5a4e3d2c1b0a9f8e7d6c5b4a3f2e1d0c"

    # Reject short secret
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            ENVIRONMENT="production",
            DEBUG=False,
            DATABASE_URL=valid_db,
            CORS_ORIGINS=valid_origins,
            JWT_SECRET_KEY="too-short",
        )

    # Reject insecure placeholder secret in production
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            ENVIRONMENT="production",
            DEBUG=False,
            DATABASE_URL=valid_db,
            CORS_ORIGINS=valid_origins,
            JWT_SECRET_KEY="replace-with-a-secure-random-32-plus-char-secret",
        )

    # Reject invalid algorithm
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            ENVIRONMENT="production",
            DEBUG=False,
            DATABASE_URL=valid_db,
            CORS_ORIGINS=valid_origins,
            JWT_SECRET_KEY=valid_secret,
            JWT_ALGORITHM="none",  # type: ignore[arg-type]
        )

    # Reject invalid lifetimes
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            ENVIRONMENT="production",
            DEBUG=False,
            DATABASE_URL=valid_db,
            CORS_ORIGINS=valid_origins,
            JWT_SECRET_KEY=valid_secret,
            ACCESS_TOKEN_EXPIRE_MINUTES=0,
        )
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            ENVIRONMENT="production",
            DEBUG=False,
            DATABASE_URL=valid_db,
            CORS_ORIGINS=valid_origins,
            JWT_SECRET_KEY=valid_secret,
            REFRESH_TOKEN_EXPIRE_DAYS=0,
        )
