"""PostgreSQL integration tests for Alembic migrations, models, and constraints."""

from collections.abc import Generator
from decimal import Decimal
import os
from pathlib import Path
import uuid

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.models import (
    CustomerAddress,
    Meal,
    MealCategory,
    ProviderProfile,
    User,
    UserRole,
    VerificationStatus,
)

BACKEND_DIR = Path(__file__).resolve().parent.parent
TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL is not set; PostgreSQL verification requires an isolated PostgreSQL database.",
)


def _alembic_config(database_url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return cfg


@pytest.fixture(scope="module")
def pg_engine() -> Generator[Engine, None, None]:
    """Provide an isolated PostgreSQL engine initialized via Alembic migrations."""
    assert TEST_DATABASE_URL is not None
    if not TEST_DATABASE_URL.startswith("postgresql"):
        pytest.fail("TEST_DATABASE_URL must point to an isolated PostgreSQL database")

    # Apply Alembic migrations cleanly from scratch (without Base.metadata.create_all).
    previous_db_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = TEST_DATABASE_URL
    get_settings.cache_clear()
    try:
        cfg = _alembic_config(TEST_DATABASE_URL)
        command.downgrade(cfg, "base")
        command.upgrade(cfg, "head")

        engine = create_engine(TEST_DATABASE_URL, pool_pre_ping=True)
        yield engine
        engine.dispose()
    finally:
        if previous_db_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous_db_url
        get_settings.cache_clear()


@pytest.fixture
def pg_session(pg_engine: Engine) -> Generator[Session, None, None]:
    """Provide a clean PostgreSQL session per test by truncating tables afterwards."""
    SessionFactory = sessionmaker(
        bind=pg_engine,
        class_=Session,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    session = SessionFactory()
    try:
        yield session
    finally:
        session.rollback()
        session.execute(
            text(
                "TRUNCATE TABLE meals, provider_profiles, customer_addresses, "
                "meal_categories, users RESTART IDENTITY CASCADE"
            )
        )
        session.commit()
        session.close()


def test_postgres_connection_and_migrated_tables(pg_engine: Engine) -> None:
    with pg_engine.connect() as conn:
        assert conn.execute(text("SELECT 1")).scalar_one() == 1

    inspector = inspect(pg_engine)
    tables = set(inspector.get_table_names())
    assert {
        "alembic_version",
        "users",
        "provider_profiles",
        "customer_addresses",
        "meal_categories",
        "meals",
    }.issubset(tables)


def test_alembic_downgrade_and_upgrade_cycle(pg_engine: Engine) -> None:
    assert TEST_DATABASE_URL is not None
    previous_db_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = TEST_DATABASE_URL
    get_settings.cache_clear()
    try:
        cfg = _alembic_config(TEST_DATABASE_URL)
        command.downgrade(cfg, "base")
        assert set(inspect(pg_engine).get_table_names()) == {"alembic_version"}

        command.upgrade(cfg, "head")
        assert {
            "users",
            "provider_profiles",
            "customer_addresses",
            "meal_categories",
            "meals",
        }.issubset(set(inspect(pg_engine).get_table_names()))
    finally:
        if previous_db_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous_db_url
        get_settings.cache_clear()


def test_primary_key_and_unique_email_and_partial_phone_constraints(
    pg_session: Session,
) -> None:
    user1 = User(
        full_name="Asha Rao",
        email="asha@example.com",
        phone_number=None,
        role=UserRole.CUSTOMER.value,
    )
    user2 = User(
        full_name="Vikram Sen",
        email="vikram@example.com",
        phone_number=None,
        role=UserRole.CUSTOMER.value,
    )
    pg_session.add_all([user1, user2])
    pg_session.commit()

    assert isinstance(user1.id, uuid.UUID)
    assert isinstance(user2.id, uuid.UUID)
    assert user1.id != user2.id

    # Duplicate PK must fail at the PostgreSQL primary key constraint level
    user1_id = user1.id
    pg_session.expunge_all()
    dup_pk_user = User(
        id=user1_id,
        full_name="Duplicate PK",
        email="duppk@example.com",
    )
    pg_session.add(dup_pk_user)
    with pytest.raises(IntegrityError):
        pg_session.commit()
    pg_session.rollback()

    # Duplicate email must fail
    dup_email_user = User(
        full_name="Duplicate Email",
        email="asha@example.com",
    )
    pg_session.add(dup_email_user)
    with pytest.raises(IntegrityError):
        pg_session.commit()
    pg_session.rollback()

    # Non-null phone number must be unique
    user3 = User(
        full_name="Meera Patel",
        email="meera@example.com",
        phone_number="+919876543210",
    )
    pg_session.add(user3)
    pg_session.commit()

    dup_phone_user = User(
        full_name="Another Meera",
        email="meera2@example.com",
        phone_number="+919876543210",
    )
    pg_session.add(dup_phone_user)
    with pytest.raises(IntegrityError):
        pg_session.commit()
    pg_session.rollback()


def test_foreign_key_constraints_reject_orphans(pg_session: Session) -> None:
    missing_uuid = uuid.uuid4()

    bad_profile = ProviderProfile(
        user_id=missing_uuid,
        business_name="Ghost Kitchen",
        contact_phone="+919900112233",
        address_line_1="12 MG Road",
        city="Bengaluru",
        state="Karnataka",
        postal_code="560001",
    )
    pg_session.add(bad_profile)
    with pytest.raises(IntegrityError):
        pg_session.commit()
    pg_session.rollback()

    bad_address = CustomerAddress(
        user_id=missing_uuid,
        label="Home",
        recipient_name="Nobody",
        phone_number="+919900112233",
        address_line="10 Park Street",
        city="Pune",
        state="Maharashtra",
        postal_code="411001",
    )
    pg_session.add(bad_address)
    with pytest.raises(IntegrityError):
        pg_session.commit()
    pg_session.rollback()

    bad_meal = Meal(
        provider_id=missing_uuid,
        category_id=missing_uuid,
        name="Orphan Thali",
        price=Decimal("120.00"),
    )
    pg_session.add(bad_meal)
    with pytest.raises(IntegrityError):
        pg_session.commit()
    pg_session.rollback()


def test_provider_profile_one_to_one_relationship(pg_session: Session) -> None:
    provider_user = User(
        full_name="Annapurna Devi",
        email="kitchen@example.com",
        phone_number="+919811112222",
        role=UserRole.PROVIDER.value,
    )
    pg_session.add(provider_user)
    pg_session.commit()

    profile = ProviderProfile(
        user_id=provider_user.id,
        business_name="Annapurna Home Kitchen",
        description="Fresh homestyle vegetarian tiffins",
        contact_email="orders@annapurna.example.com",
        contact_phone="+919811112222",
        address_line_1="42 Indiranagar 2nd Stage",
        city="Bengaluru",
        state="Karnataka",
        postal_code="560038",
        latitude=Decimal("12.978369"),
        longitude=Decimal("77.640836"),
        verification_status=VerificationStatus.VERIFIED.value,
    )
    pg_session.add(profile)
    pg_session.commit()
    pg_session.refresh(provider_user)

    assert provider_user.provider_profile is not None
    assert provider_user.provider_profile.id == profile.id

    # Second profile for same user must be rejected (1-to-1 constraint)
    duplicate_profile = ProviderProfile(
        user_id=provider_user.id,
        business_name="Second Kitchen",
        contact_phone="+919811113333",
        address_line_1="43 Indiranagar",
        city="Bengaluru",
        state="Karnataka",
        postal_code="560038",
    )
    pg_session.add(duplicate_profile)
    with pytest.raises(IntegrityError):
        pg_session.commit()
    pg_session.rollback()


def test_customer_multiple_addresses_and_single_default_constraint(
    pg_session: Session,
) -> None:
    customer = User(
        full_name="Rohan Verma",
        email="rohan@example.com",
        phone_number="+919822223333",
        role=UserRole.CUSTOMER.value,
    )
    pg_session.add(customer)
    pg_session.commit()

    addr_home = CustomerAddress(
        user_id=customer.id,
        label="Home",
        recipient_name="Rohan Verma",
        phone_number="+919822223333",
        address_line="21B Koramangala 4th Block",
        landmark="Near Sony Signal",
        city="Bengaluru",
        state="Karnataka",
        postal_code="560034",
        latitude=Decimal("12.935193"),
        longitude=Decimal("77.624481"),
        is_default=True,
    )
    addr_office = CustomerAddress(
        user_id=customer.id,
        label="Office",
        recipient_name="Rohan Verma",
        phone_number="+919822223333",
        address_line="Tower B, Outer Ring Road",
        city="Bengaluru",
        state="Karnataka",
        postal_code="560103",
        is_default=False,
    )
    addr_parents = CustomerAddress(
        user_id=customer.id,
        label="Parents",
        recipient_name="Suresh Verma",
        phone_number="+919822224444",
        address_line="15 Jayanagar 3rd Block",
        city="Bengaluru",
        state="Karnataka",
        postal_code="560011",
        is_default=False,
    )
    pg_session.add_all([addr_home, addr_office, addr_parents])
    pg_session.commit()
    pg_session.refresh(customer)

    assert len(customer.addresses) == 3

    # Second default address for the same customer must fail partial unique index
    second_default = CustomerAddress(
        user_id=customer.id,
        label="Gym",
        recipient_name="Rohan Verma",
        phone_number="+919822223333",
        address_line="100 Feet Road",
        city="Bengaluru",
        state="Karnataka",
        postal_code="560038",
        is_default=True,
    )
    pg_session.add(second_default)
    with pytest.raises(IntegrityError):
        pg_session.commit()
    pg_session.rollback()


def test_multiple_meals_price_checks_and_deletion_behaviour(
    pg_session: Session,
) -> None:
    provider_user = User(
        full_name="Sita Kitchen Owner",
        email="sita@example.com",
        role=UserRole.PROVIDER.value,
    )
    category_veg = MealCategory(
        name="North Indian Veg",
        slug="north-indian-veg",
        description="Wholesome North Indian vegetarian tiffins",
        is_active=True,
    )
    category_unused = MealCategory(
        name="Jain Special",
        slug="jain-special",
        description="No onion, no garlic meals",
        is_active=True,
    )
    pg_session.add_all([provider_user, category_veg, category_unused])
    pg_session.commit()

    profile = ProviderProfile(
        user_id=provider_user.id,
        business_name="Sita Tiffins",
        contact_phone="+919833334444",
        address_line_1="88 HSR Layout",
        city="Bengaluru",
        state="Karnataka",
        postal_code="560102",
    )
    pg_session.add(profile)
    pg_session.commit()

    meal_1 = Meal(
        provider_id=profile.id,
        category_id=category_veg.id,
        name="Standard Veg Thali",
        description="4 rotis, dal, sabzi, rice, salad",
        price=Decimal("149.50"),
        preparation_time_minutes=25,
    )
    meal_2 = Meal(
        provider_id=profile.id,
        category_id=category_veg.id,
        name="Deluxe Paneer Meal",
        description="Paneer butter masala, 4 rotis, jeera rice, gulab jamun",
        price=Decimal("210.00"),
        preparation_time_minutes=35,
    )
    pg_session.add_all([meal_1, meal_2])
    pg_session.commit()
    pg_session.refresh(profile)

    assert len(profile.meals) == 2
    assert meal_1.price == Decimal("149.50")

    # Zero and negative prices must be rejected by CHECK constraint
    for bad_price in (Decimal("0.00"), Decimal("-15.00")):
        invalid_meal = Meal(
            provider_id=profile.id,
            category_id=category_veg.id,
            name=f"Bad Price {bad_price}",
            price=bad_price,
        )
        pg_session.add(invalid_meal)
        with pytest.raises(IntegrityError):
            pg_session.commit()
        pg_session.rollback()

    # Deleting a category referenced by meals must be rejected (ON DELETE RESTRICT)
    pg_session.delete(category_veg)
    with pytest.raises(IntegrityError):
        pg_session.commit()
    pg_session.rollback()

    # Unused category can be deleted
    pg_session.delete(category_unused)
    pg_session.commit()

    # Deleting provider user cascades to provider_profile and its meals
    pg_session.delete(provider_user)
    pg_session.commit()

    assert pg_session.scalars(select(ProviderProfile)).all() == []
    assert pg_session.scalars(select(Meal)).all() == []
    # Referenced category remains intact
    assert pg_session.scalar(select(MealCategory).where(MealCategory.id == category_veg.id)) is not None
