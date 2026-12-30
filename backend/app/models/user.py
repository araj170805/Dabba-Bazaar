"""User ORM model."""

from datetime import datetime
from typing import TYPE_CHECKING
import uuid

from sqlalchemy import Boolean, CheckConstraint, DateTime, Index, String, Uuid, func, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base
from app.models.enums import UserRole, UserStatus

if TYPE_CHECKING:
    from app.models.address import CustomerAddress
    from app.models.provider import ProviderProfile
    from app.models.refresh_token import RefreshToken


class User(Base):
    """Platform user account (customer, provider, or admin)."""

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "role IN ('customer', 'provider', 'admin')",
            name="role_valid",
        ),
        CheckConstraint(
            "status IN ('pending', 'active', 'suspended', 'deactivated')",
            name="status_valid",
        ),
        CheckConstraint(
            "char_length(trim(full_name)) > 0",
            name="full_name_not_empty",
        ),
        CheckConstraint(
            "char_length(trim(email)) > 0",
            name="email_not_empty",
        ),
        CheckConstraint(
            "phone_number IS NULL OR char_length(phone_number) >= 7",
            name="phone_number_min_length",
        ),
        Index(
            "uq_users_email_lower",
            text("lower(email)"),
            unique=True,
        ),
        Index(
            "uq_users_phone_number_not_null",
            "phone_number",
            unique=True,
            postgresql_where=text("phone_number IS NOT NULL"),
        ),
        Index("ix_users_role_status", "role", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    full_name: Mapped[str] = mapped_column(String(150), nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    phone_number: Mapped[str | None] = mapped_column(String(20), nullable=True)

    # Auth-ready fields reserved for future authentication step (unused in Step 2).
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_email_verified: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    is_phone_verified: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    role: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default=UserRole.CUSTOMER.value,
        server_default=text("'customer'"),
    )
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default=UserStatus.ACTIVE.value,
        server_default=text("'active'"),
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

    provider_profile: Mapped["ProviderProfile | None"] = relationship(
        back_populates="user",
        uselist=False,
        lazy="select",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    addresses: Mapped[list["CustomerAddress"]] = relationship(
        back_populates="user",
        lazy="select",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    refresh_tokens: Mapped[list["RefreshToken"]] = relationship(
        back_populates="user",
        lazy="select",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
