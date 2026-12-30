"""SQLAlchemy declarative base and model registration mechanism."""

from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase


NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy ORM models."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def register_models() -> None:
    """Import all domain model modules so Base.metadata discovers them.

    Future feature modules should import their ORM models here when added
    so Alembic autogenerate detects schema changes automatically.
    """
    import app.models  # noqa: F401
