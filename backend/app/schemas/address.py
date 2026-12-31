"""Pydantic v2 schemas for customer delivery addresses."""

from datetime import datetime
from decimal import Decimal
import uuid

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from app.schemas.validators import (
    normalize_optional_text,
    normalize_required_text,
    validate_phone,
)

_REQUIRED_TEXT_MIN_LENGTHS = {
    "label": 1,
    "recipient_name": 2,
    "address_line": 3,
    "city": 2,
    "state": 2,
    "postal_code": 3,
}


class CustomerAddressResponse(BaseModel):
    """Serialized delivery address belonging to the authenticated customer."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    label: str
    recipient_name: str
    phone_number: str
    address_line: str
    landmark: str | None
    city: str
    state: str
    postal_code: str
    latitude: Decimal | None
    longitude: Decimal | None
    is_default: bool
    created_at: datetime
    updated_at: datetime


class CustomerAddressCreateRequest(BaseModel):
    """Request payload for creating a customer delivery address."""

    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=50)
    recipient_name: str = Field(min_length=2, max_length=150)
    phone_number: str = Field(min_length=7, max_length=20)
    address_line: str = Field(min_length=3, max_length=255)
    landmark: str | None = Field(default=None, max_length=150)
    city: str = Field(min_length=2, max_length=100)
    state: str = Field(min_length=2, max_length=100)
    postal_code: str = Field(min_length=3, max_length=20)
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
    is_default: bool = False

    @field_validator(
        "label", "recipient_name", "address_line", "city", "state", "postal_code"
    )
    @classmethod
    def validate_required_strings(cls, value: str, info) -> str:
        min_len = _REQUIRED_TEXT_MIN_LENGTHS[info.field_name]
        return normalize_required_text(value, info.field_name, min_length=min_len)

    @field_validator("phone_number")
    @classmethod
    def validate_phone_number(cls, value: str) -> str:
        validated = validate_phone(value, required=True)
        assert validated is not None
        return validated

    @field_validator("landmark")
    @classmethod
    def clean_landmark(cls, value: str | None) -> str | None:
        return normalize_optional_text(value)

    @model_validator(mode="after")
    def validate_coordinate_pair(self) -> "CustomerAddressCreateRequest":
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("Latitude and longitude must both be provided together")
        return self


class CustomerAddressUpdateRequest(BaseModel):
    """Partial update payload for an owned customer delivery address."""

    model_config = ConfigDict(extra="forbid")

    label: str | None = Field(default=None, min_length=1, max_length=50)
    recipient_name: str | None = Field(default=None, min_length=2, max_length=150)
    phone_number: str | None = Field(default=None, min_length=7, max_length=20)
    address_line: str | None = Field(default=None, min_length=3, max_length=255)
    landmark: str | None = Field(default=None, max_length=150)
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

    @field_validator(
        "label", "recipient_name", "address_line", "city", "state", "postal_code"
    )
    @classmethod
    def validate_non_nullable_strings(cls, value: str | None, info) -> str:
        if value is None:
            raise ValueError(f"{info.field_name} cannot be null")
        min_len = _REQUIRED_TEXT_MIN_LENGTHS[info.field_name]
        return normalize_required_text(value, info.field_name, min_length=min_len)

    @field_validator("phone_number")
    @classmethod
    def validate_phone_number(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("phone_number cannot be null")
        validated = validate_phone(value, required=True)
        assert validated is not None
        return validated

    @field_validator("landmark")
    @classmethod
    def clean_landmark(cls, value: str | None) -> str | None:
        return normalize_optional_text(value)

    @model_validator(mode="after")
    def require_at_least_one_field(self) -> "CustomerAddressUpdateRequest":
        if not self.model_fields_set:
            raise ValueError("At least one field must be provided for update")
        return self
