"""Pydantic v2 schemas for public meal discovery."""

from datetime import datetime
from decimal import Decimal
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.validators import normalize_optional_text


def _normalize_search_query(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = " ".join(value.split())
    if not cleaned:
        raise ValueError("q cannot be empty or whitespace-only")
    if len(cleaned) > 100:
        raise ValueError("q must be at most 100 characters")
    return cleaned


class MealDiscoveryQueryParams(BaseModel):
    """Query parameters for public meal discovery listing."""

    model_config = ConfigDict(extra="forbid")

    q: str | None = Field(default=None, max_length=200)
    category_id: uuid.UUID | None = None
    city: str | None = Field(default=None, max_length=100)
    min_price: Decimal | None = Field(
        default=None,
        ge=Decimal("0"),
        max_digits=10,
        decimal_places=2,
    )
    max_price: Decimal | None = Field(
        default=None,
        ge=Decimal("0"),
        max_digits=10,
        decimal_places=2,
    )
    limit: int = Field(default=20, ge=1, le=50)
    cursor: str | None = Field(default=None, max_length=512)

    @field_validator("q")
    @classmethod
    def clean_query(cls, value: str | None) -> str | None:
        return _normalize_search_query(value)

    @field_validator("city")
    @classmethod
    def clean_city(cls, value: str | None) -> str | None:
        return normalize_optional_text(value)

    @model_validator(mode="after")
    def validate_price_range(self) -> "MealDiscoveryQueryParams":
        if (
            self.min_price is not None
            and self.max_price is not None
            and self.min_price > self.max_price
        ):
            raise ValueError("min_price cannot be greater than max_price")
        return self


class PublicMealCategorySummary(BaseModel):
    """Safe public meal category projection."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str


class PublicMealProviderSummary(BaseModel):
    """Safe public provider projection for meal listings (omits private/contact/address fields)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    business_name: str
    city: str
    state: str


class PublicMealProviderDetail(PublicMealProviderSummary):
    """Safe public provider projection for meal detail responses."""

    description: str | None


class PublicMealListItemResponse(BaseModel):
    """Public meal item returned in discovery listings."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None
    price: Decimal
    image_url: str | None
    preparation_time_minutes: int | None
    created_at: datetime
    category: PublicMealCategorySummary
    provider: PublicMealProviderSummary


class PublicMealDetailResponse(BaseModel):
    """Public detailed meal view with non-sensitive category and provider metadata."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None
    price: Decimal
    image_url: str | None
    preparation_time_minutes: int | None
    created_at: datetime
    updated_at: datetime
    category: PublicMealCategorySummary
    provider: PublicMealProviderDetail


class PublicMealListResponse(BaseModel):
    """Cursor-paginated public meal discovery response."""

    items: list[PublicMealListItemResponse]
    next_cursor: str | None
    has_more: bool


class ProviderDiscoveryQueryParams(BaseModel):
    """Query parameters for public provider discovery listing."""

    model_config = ConfigDict(extra="forbid")

    q: str | None = Field(default=None, max_length=200)
    city: str | None = Field(default=None, max_length=100)
    limit: int = Field(default=20, ge=1, le=50)
    cursor: str | None = Field(default=None, max_length=512)

    @field_validator("q")
    @classmethod
    def clean_query(cls, value: str | None) -> str | None:
        return _normalize_search_query(value)

    @field_validator("city")
    @classmethod
    def clean_city(cls, value: str | None) -> str | None:
        return normalize_optional_text(value)


class PublicProviderSummaryResponse(BaseModel):
    """Safe public provider summary (excludes private, contact, and exact address fields)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    business_name: str
    description: str | None
    city: str
    state: str
    postal_code: str
    created_at: datetime


class PublicProviderListResponse(BaseModel):
    """Cursor-paginated public provider discovery response."""

    items: list[PublicProviderSummaryResponse]
    next_cursor: str | None
    has_more: bool


class PublicProviderMealSummary(BaseModel):
    """Public meal summary returned inside an eligible provider's menu."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None
    price: Decimal
    image_url: str | None
    preparation_time_minutes: int | None
    created_at: datetime
    category: PublicMealCategorySummary


class PublicProviderDetailResponse(BaseModel):
    """Safe public provider detail with publicly discoverable meals."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    business_name: str
    description: str | None
    city: str
    state: str
    postal_code: str
    meals: list[PublicProviderMealSummary]
