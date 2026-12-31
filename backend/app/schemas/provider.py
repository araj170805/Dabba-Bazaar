"""Pydantic v2 schemas for provider profile management."""

from datetime import datetime
from decimal import Decimal
import uuid

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    field_validator,
    model_validator,
)

from app.schemas.validators import (
    normalize_email,
    normalize_optional_text,
    normalize_required_text,
    validate_phone,
)

_REQUIRED_TEXT_MIN_LENGTHS = {
    "business_name": 2,
    "address_line_1": 3,
    "city": 2,
    "state": 2,
    "postal_code": 3,
}


class ProviderProfileResponse(BaseModel):
    """Public/provider representation of a kitchen profile."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    business_name: str
    description: str | None
    contact_email: str | None
    contact_phone: str
    address_line_1: str
    address_line_2: str | None
    city: str
    state: str
    postal_code: str
    latitude: Decimal | None
    longitude: Decimal | None
    verification_status: str
    created_at: datetime
    updated_at: datetime


class ProviderProfileUpdateRequest(BaseModel):
    """Partial update payload for the authenticated provider's own profile."""

    model_config = ConfigDict(extra="forbid")

    business_name: str | None = Field(default=None, min_length=2, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    contact_email: EmailStr | None = Field(default=None, max_length=255)
    contact_phone: str | None = Field(default=None, min_length=7, max_length=20)
    address_line_1: str | None = Field(default=None, min_length=3, max_length=255)
    address_line_2: str | None = Field(default=None, max_length=255)
    city: str | None = Field(default=None, min_length=2, max_length=100)
    state: str | None = Field(default=None, min_length=2, max_length=100)
    postal_code: str | None = Field(default=None, min_length=3, max_length=20)
    latitude: Decimal | None = Field(
        default=None,
        ge=Decimal("-90"),
        le=Decimal("90"),
        max_digits=9,
        decimal_places=6,
    )
    longitude: Decimal | None = Field(
        default=None,
        ge=Decimal("-180"),
        le=Decimal("180"),
        max_digits=9,
        decimal_places=6,
    )

    @field_validator("business_name", "address_line_1", "city", "state", "postal_code")
    @classmethod
    def validate_non_nullable_text(cls, value: str | None, info) -> str:
        if value is None:
            raise ValueError(f"{info.field_name} cannot be null")
        min_len = _REQUIRED_TEXT_MIN_LENGTHS[info.field_name]
        return normalize_required_text(value, info.field_name, min_length=min_len)

    @field_validator("description", "address_line_2")
    @classmethod
    def clean_nullable_text(cls, value: str | None) -> str | None:
        return normalize_optional_text(value)

    @field_validator("contact_email")
    @classmethod
    def normalize_contact_email(cls, value: EmailStr | None) -> str | None:
        if value is None:
            return None
        return normalize_email(str(value))

    @field_validator("contact_phone")
    @classmethod
    def validate_contact_phone(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("contact_phone cannot be null")
        validated = validate_phone(value, required=True)
        assert validated is not None
        return validated

    @model_validator(mode="after")
    def require_at_least_one_field(self) -> "ProviderProfileUpdateRequest":
        if not self.model_fields_set:
            raise ValueError("At least one field must be provided for update")
        return self
