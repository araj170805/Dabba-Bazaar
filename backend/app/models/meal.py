"""Meal ORM model."""

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base

if TYPE_CHECKING:
    from app.models.meal_category import MealCategory
    from app.models.provider import ProviderProfile


class Meal(Base):
    """Tiffin meal item offered by a provider."""

    __tablename__ = "meals"
    __table_args__ = (
        CheckConstraint(
            "char_length(trim(name)) > 0",
            name="name_not_empty",
        ),
        CheckConstraint(
            "price > 0",
            name="price_positive",
        ),
        CheckConstraint(
            "preparation_time_minutes IS NULL OR "
            "(preparation_time_minutes > 0 AND preparation_time_minutes <= 1440)",
            name="preparation_time_valid",
        ),
        UniqueConstraint("provider_id", "name", name="uq_meals_provider_id_name"),
        Index("ix_meals_provider_available", "provider_id", "is_available"),
        Index("ix_meals_category_available", "category_id", "is_available"),
        Index(
            "ix_meals_name_trgm",
            "name",
            postgresql_using="gin",
            postgresql_ops={"name": "gin_trgm_ops"},
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    provider_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("provider_profiles.id", ondelete="CASCADE"),
        nullable=False,
    )
    category_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("meal_categories.id", ondelete="RESTRICT"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    image_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    is_available: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )
    preparation_time_minutes: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    provider: Mapped["ProviderProfile"] = relationship(
        back_populates="meals",
        lazy="select",
    )
    category: Mapped["MealCategory"] = relationship(
        back_populates="meals",
        lazy="select",
    )
