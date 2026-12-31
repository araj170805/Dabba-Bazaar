"""Pydantic v2 schemas for provider meal management."""

from datetime import datetime
from decimal import Decimal
import uuid

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)

from app.schemas.validators import normalize_optional_text, normalize_required_text

_IMAGE_URL_ADAPTER = TypeAdapter(HttpUrl)


def _validate_image_url(value: str | None) -> str | None:
    cleaned = normalize_optional_text(value)
    if cleaned is None:
        return None
    if len(cleaned) > 500:
        raise ValueError("image_url must be at most 500 characters")
    try:
        _IMAGE_URL_ADAPTER.validate_python(cleaned)
    except ValidationError as exc:
        raise ValueError("image_url must be a valid HTTP or HTTPS URL") from exc
    return cleaned


class MealResponse(BaseModel):
    """Serialized meal resource returned to providers."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    provider_id: uuid.UUID
    category_id: uuid.UUID
    name: str
    description: str | None
    price: Decimal
    image_url: str | None
    is_available: bool
    preparation_time_minutes: int | None
    created_at: datetime
    updated_at: datetime


class MealCreateRequest(BaseModel):
    """Request payload for creating a provider meal."""

    model_config = ConfigDict(extra="forbid")

    category_id: uuid.UUID
    name: str = Field(min_length=2, max_length=150)
    description: str | None = Field(default=None, max_length=2000)
    price: Decimal = Field(
        gt=Decimal("0"),
        max_digits=10,
        decimal_places=2,
    )
    image_url: str | None = Field(default=None, max_length=500)
    is_available: bool = True
    preparation_time_minutes: int | None = Field(default=None, ge=1, le=1440)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return normalize_required_text(value, "name", min_length=2)

    @field_validator("description")
    @classmethod
    def clean_description(cls, value: str | None) -> str | None:
        return normalize_optional_text(value)

    @field_validator("preparation_time_minutes", mode="before")
    @classmethod
    def reject_bool_preparation_time(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("preparation_time_minutes must be an integer")
        return value

    @field_validator("image_url")
    @classmethod
    def validate_image_url(cls, value: str | None) -> str | None:
        return _validate_image_url(value)


class MealUpdateRequest(BaseModel):
    """Partial update payload for an owned meal."""

    model_config = ConfigDict(extra="forbid")

    category_id: uuid.UUID | None = None
    name: str | None = Field(default=None, min_length=2, max_length=150)
    description: str | None = Field(default=None, max_length=2000)
    price: Decimal | None = Field(
        default=None,
        gt=Decimal("0"),
        max_digits=10,
        decimal_places=2,
    )
    image_url: str | None = Field(default=None, max_length=500)
    is_available: bool | None = None
    preparation_time_minutes: int | None = Field(default=None, ge=1, le=1440)

    @field_validator("category_id")
    @classmethod
    def validate_category_id(cls, value: uuid.UUID | None) -> uuid.UUID:
        if value is None:
            raise ValueError("category_id cannot be null")
        return value

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("name cannot be null")
        return normalize_required_text(value, "name", min_length=2)

    @field_validator("price")
    @classmethod
    def validate_price(cls, value: Decimal | None) -> Decimal:
        if value is None:
            raise ValueError("price cannot be null")
        return value

    @field_validator("is_available")
    @classmethod
    def validate_is_available(cls, value: bool | None) -> bool:
        if value is None:
            raise ValueError("is_available cannot be null")
        return value

    @field_validator("description")
    @classmethod
    def clean_description(cls, value: str | None) -> str | None:
        return normalize_optional_text(value)

    @field_validator("preparation_time_minutes", mode="before")
    @classmethod
    def reject_bool_preparation_time(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("preparation_time_minutes must be an integer")
        return value

    @field_validator("image_url")
    @classmethod
    def validate_image_url(cls, value: str | None) -> str | None:
        return _validate_image_url(value)

    @model_validator(mode="after")
    def require_at_least_one_field(self) -> "MealUpdateRequest":
        if not self.model_fields_set:
            raise ValueError("At least one field must be provided for update")
        return self
