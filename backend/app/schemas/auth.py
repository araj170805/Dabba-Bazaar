"""Authentication and authorization Pydantic v2 schemas."""

from datetime import datetime
from decimal import Decimal
import re
from typing import Literal
import uuid

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


_PHONE_RE = re.compile(r"^\+?[0-9][0-9\s\-]{5,18}[0-9]$")


def _normalize_required_text(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} cannot be blank")
    return cleaned


def _normalize_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _normalize_email(value: str) -> str:
    return value.strip().lower()


def _validate_phone(value: str | None, *, required: bool = False) -> str | None:
    if value is None:
        if required:
            raise ValueError("Phone number is required")
        return None
    cleaned = re.sub(r"[\s\-]+", "", value.strip())
    if not cleaned:
        if required:
            raise ValueError("Phone number cannot be blank")
        return None
    if not _PHONE_RE.match(value.strip()) or len(cleaned) < 7 or len(cleaned) > 20:
        raise ValueError("Phone number must be 7 to 20 digits with optional '+' prefix")
    return cleaned


def _validate_password_policy(password: str) -> str:
    if len(password) < 8 or len(password) > 128:
        raise ValueError("Password must be between 8 and 128 characters")
    if password.isspace():
        raise ValueError("Password cannot be only whitespace")
    has_letter = any(ch.isalpha() for ch in password)
    has_digit = any(ch.isdigit() for ch in password)
    if not (has_letter and has_digit):
        raise ValueError("Password must contain at least one letter and one number")
    return password


class CustomerRegisterRequest(BaseModel):
    """Public registration payload for a customer account."""

    model_config = ConfigDict(extra="forbid")

    full_name: str = Field(min_length=2, max_length=150)
    email: EmailStr = Field(max_length=255)
    password: str = Field(min_length=8, max_length=128)
    phone_number: str | None = Field(default=None, max_length=20)

    @field_validator("full_name")
    @classmethod
    def validate_full_name(cls, value: str) -> str:
        cleaned = _normalize_required_text(value, "full_name")
        if len(cleaned) < 2:
            raise ValueError("full_name must be at least 2 characters")
        return cleaned

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return _normalize_email(str(value))

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        return _validate_password_policy(value)

    @field_validator("phone_number")
    @classmethod
    def validate_phone_number(cls, value: str | None) -> str | None:
        return _validate_phone(value, required=False)


class ProviderRegisterRequest(CustomerRegisterRequest):
    """Public registration payload creating a provider user and kitchen profile."""

    business_name: str = Field(min_length=2, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    contact_email: EmailStr | None = Field(default=None, max_length=255)
    contact_phone: str = Field(min_length=7, max_length=20)
    address_line_1: str = Field(min_length=3, max_length=255)
    address_line_2: str | None = Field(default=None, max_length=255)
    city: str = Field(min_length=2, max_length=100)
    state: str = Field(min_length=2, max_length=100)
    postal_code: str = Field(min_length=3, max_length=20)
    latitude: Decimal | None = Field(default=None, ge=Decimal("-90"), le=Decimal("90"))
    longitude: Decimal | None = Field(
        default=None, ge=Decimal("-180"), le=Decimal("180")
    )

    @field_validator("business_name", "address_line_1", "city", "state", "postal_code")
    @classmethod
    def validate_required_strings(cls, value: str, info) -> str:
        return _normalize_required_text(value, info.field_name)

    @field_validator("description", "address_line_2")
    @classmethod
    def clean_optional_strings(cls, value: str | None) -> str | None:
        return _normalize_optional_text(value)

    @field_validator("contact_email")
    @classmethod
    def normalize_contact_email(cls, value: EmailStr | None) -> str | None:
        if value is None:
            return None
        return _normalize_email(str(value))

    @field_validator("contact_phone")
    @classmethod
    def validate_contact_phone(cls, value: str) -> str:
        validated = _validate_phone(value, required=True)
        assert validated is not None
        return validated


class LoginRequest(BaseModel):
    """Email and password login request."""

    model_config = ConfigDict(extra="forbid")

    email: EmailStr = Field(max_length=255)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return _normalize_email(str(value))


class RefreshTokenRequest(BaseModel):
    """Refresh token rotation request."""

    model_config = ConfigDict(extra="forbid")

    refresh_token: str = Field(min_length=1, max_length=4096)

    @field_validator("refresh_token")
    @classmethod
    def strip_token(cls, value: str) -> str:
        return _normalize_required_text(value, "refresh_token")


class LogoutRequest(RefreshTokenRequest):
    """Logout request revoking the active refresh token."""


class UserPublicResponse(BaseModel):
    """Safe public representation of a user (never exposes secrets)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    full_name: str
    email: str
    phone_number: str | None
    role: str
    status: str
    is_email_verified: bool
    is_phone_verified: bool
    last_login_at: datetime | None
    created_at: datetime


class ProviderSummaryResponse(BaseModel):
    """Summary of the provider profile returned upon provider registration."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    business_name: str
    city: str
    state: str
    verification_status: str


class TokenPairResponse(BaseModel):
    """Access and refresh JWT pair returned upon login or refresh."""

    access_token: str
    refresh_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int


class AuthResponse(BaseModel):
    """Combined user and credential response for registration and login."""

    user: UserPublicResponse
    tokens: TokenPairResponse
    provider_profile: ProviderSummaryResponse | None = None


class LogoutResponse(BaseModel):
    """Logout confirmation response."""

    message: str
