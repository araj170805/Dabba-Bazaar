"""PostgreSQL integration tests for coordinate constraints, registration, and Haversine SQL."""

from collections.abc import Generator
from decimal import Decimal
import math
import os
from pathlib import Path
import uuid

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.exceptions import BadRequestError
from app.database.session import get_db
from app.main import create_application
from app.models import CustomerAddress, ProviderProfile, User, UserRole
from app.schemas.auth import ProviderRegisterRequest
from app.services import auth_service
from app.utils.geo import (
    EARTH_RADIUS_KM,
    bounding_box_predicate,
    calculate_bounding_box,
    haversine_distance_km,
    haversine_distance_numeric_sql,
    haversine_distance_sql,
)

BACKEND_DIR = Path(__file__).resolve().parent.parent
TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL is not set; PostgreSQL geo tests require an isolated PostgreSQL database.",
)


def _alembic_config(database_url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return cfg


@pytest.fixture(scope="module")
def geo_pg_engine() -> Generator[Engine, None, None]:
    """Create an isolated PostgreSQL engine migrated to Alembic head."""
    assert TEST_DATABASE_URL is not None
    if not TEST_DATABASE_URL.startswith("postgresql"):
        pytest.fail("TEST_DATABASE_URL must point to PostgreSQL")

    prev_db = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = TEST_DATABASE_URL
    get_settings.cache_clear()
    try:
        cfg = _alembic_config(TEST_DATABASE_URL)
        command.upgrade(cfg, "head")
        engine = create_engine(TEST_DATABASE_URL, pool_pre_ping=True, pool_size=5)
        yield engine
        engine.dispose()
    finally:
        if prev_db is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = prev_db
        get_settings.cache_clear()


@pytest.fixture
def pg_session_factory(
    geo_pg_engine: Engine,
) -> Generator[sessionmaker[Session], None, None]:
    """Provide a sessionmaker and truncate tables after each test."""
    factory = sessionmaker(
        bind=geo_pg_engine,
        class_=Session,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    yield factory
    with factory() as cleanup:
        cleanup.execute(
            text(
                "TRUNCATE TABLE refresh_tokens, meals, provider_profiles, "
                "customer_addresses, meal_categories, users RESTART IDENTITY CASCADE"
            )
        )
        cleanup.commit()


@pytest.fixture
def pg_client(
    pg_session_factory: sessionmaker[Session],
    test_settings: Settings,
) -> Generator[TestClient, None, None]:
    """FastAPI TestClient backed by isolated PostgreSQL sessions."""
    app = create_application(settings=test_settings)

    def override_get_db() -> Generator[Session, None, None]:
        db = pg_session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = lambda: test_settings
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client
    app.dependency_overrides.clear()


def _provider_payload(**overrides) -> dict:
    payload = {
        "full_name": "Annapurna Devi",
        "email": f"provider-{uuid.uuid4().hex[:8]}@example.com",
        "password": "KitchenPass123",
        "phone_number": "+919811112222",
        "business_name": "Annapurna Kitchen",
        "description": "Home style meals",
        "contact_email": "orders@annapurna.example.com",
        "contact_phone": "+919811112222",
        "address_line_1": "42 Indiranagar",
        "city": "Bengaluru",
        "state": "Karnataka",
        "postal_code": "560038",
    }
    payload.update(overrides)
    return payload


def _insert_provider(
    db: Session,
    *,
    business_name: str,
    latitude: Decimal | None,
    longitude: Decimal | None,
) -> ProviderProfile:
    suffix = uuid.uuid4().hex[:8]
    user = User(
        full_name=f"Owner {suffix}",
        email=f"owner-{suffix}@example.com",
        role=UserRole.PROVIDER.value,
    )
    db.add(user)
    db.flush()

    profile = ProviderProfile(
        user_id=user.id,
        business_name=business_name,
        contact_phone="+919800000000",
        address_line_1="12 Main Road",
        city="Bengaluru",
        state="Karnataka",
        postal_code="560001",
        latitude=latitude,
        longitude=longitude,
    )
    db.add(profile)
    db.flush()
    return profile


def test_provider_registration_coordinate_validation_http_and_service(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
    test_settings: Settings,
) -> None:
    # 1. Both coordinates omitted remains supported with existing auth contract
    omitted_res = pg_client.post(
        "/api/v1/auth/register/provider",
        json=_provider_payload(email="  MixedCase.Kitchen@Example.COM  "),
    )
    assert omitted_res.status_code == 201
    omitted_body = omitted_res.json()
    assert omitted_body["user"]["email"] == "mixedcase.kitchen@example.com"
    assert omitted_body["user"]["role"] == "provider"
    assert omitted_body["provider_profile"]["business_name"] == "Annapurna Kitchen"
    assert omitted_body["provider_profile"]["verification_status"] == "pending"
    assert omitted_body["tokens"]["token_type"] == "bearer"

    # 2. Both valid 6-decimal coordinates persist cleanly
    paired_res = pg_client.post(
        "/api/v1/auth/register/provider",
        json=_provider_payload(
            phone_number="+919811112223",
            latitude="12.971600",
            longitude="77.594600",
        ),
    )
    assert paired_res.status_code == 201
    provider_id = uuid.UUID(paired_res.json()["provider_profile"]["id"])
    with pg_session_factory() as db:
        profile = db.get(ProviderProfile, provider_id)
        assert profile is not None
        assert profile.latitude == Decimal("12.971600")
        assert profile.longitude == Decimal("77.594600")

    # 3. Invalid coordinate inputs rejected with 422 over HTTP
    invalid_http_cases = [
        {"latitude": "12.971600"},
        {"longitude": "77.594600"},
        {"latitude": "12.971600", "longitude": None},
        {"latitude": None, "longitude": "77.594600"},
        {"latitude": "-90.000001", "longitude": "77.594600"},
        {"latitude": "90.000001", "longitude": "77.594600"},
        {"latitude": "12.971600", "longitude": "-180.000001"},
        {"latitude": "12.971600", "longitude": "180.000001"},
        {"latitude": "12.9716001", "longitude": "77.594600"},
        {"latitude": "12.971600", "longitude": "77.5946001"},
        {"latitude": "NaN", "longitude": "77.594600"},
        {"latitude": "Infinity", "longitude": "77.594600"},
        {"latitude": "12.971600", "longitude": "-Infinity"},
    ]
    for coords in invalid_http_cases:
        res = pg_client.post(
            "/api/v1/auth/register/provider",
            json=_provider_payload(**coords),
        )
        assert res.status_code == 422, f"Expected 422 for {coords}, got {res.status_code}"
        assert res.json()["error"]["code"] == "VALIDATION_ERROR"

    # 4. Direct service call cannot bypass coordinate validation via model_construct
    bypass_cases = [
        {"latitude": Decimal("12.971600"), "longitude": None},
        {"latitude": None, "longitude": Decimal("77.594600")},
        {"latitude": Decimal("91.0"), "longitude": Decimal("77.594600")},
        {"latitude": Decimal("12.9716001"), "longitude": Decimal("77.594600")},
        {"latitude": Decimal("NaN"), "longitude": Decimal("77.594600")},
        {"latitude": Decimal("Infinity"), "longitude": Decimal("77.594600")},
    ]
    with pg_session_factory() as db:
        for coords in bypass_cases:
            unvalidated_payload = ProviderRegisterRequest.model_construct(
                **_provider_payload(**coords)
            )
            with pytest.raises(BadRequestError) as exc_info:
                auth_service.register_provider(db, unvalidated_payload, test_settings)
            assert exc_info.value.code == "INVALID_COORDINATES"


def test_postgres_coordinate_pairing_and_range_constraints(
    pg_session_factory: sessionmaker[Session],
) -> None:
    with pg_session_factory() as db:
        constraints = db.execute(
            text(
                "SELECT conrelid::regclass::text, conname "
                "FROM pg_constraint "
                "WHERE conname IN ("
                "'ck_provider_profiles_coordinates_pair', "
                "'ck_customer_addresses_coordinates_pair'"
                ") ORDER BY conrelid::regclass::text"
            )
        ).all()
        assert set(constraints) == {
            ("customer_addresses", "ck_customer_addresses_coordinates_pair"),
            ("provider_profiles", "ck_provider_profiles_coordinates_pair"),
        }

        # Valid: NULL/NULL and paired boundary coords for provider_profiles
        p_null = _insert_provider(
            db, business_name="Null Coords", latitude=None, longitude=None
        )
        p_valid = _insert_provider(
            db,
            business_name="Boundary Coords",
            latitude=Decimal("-90.000000"),
            longitude=Decimal("180.000000"),
        )
        assert p_null.latitude is None and p_null.longitude is None
        assert p_valid.latitude == Decimal("-90.000000")

        # Valid: NULL/NULL and paired coords for customer_addresses
        customer = User(
            full_name="Customer One",
            email=f"cust-{uuid.uuid4().hex[:8]}@example.com",
            role=UserRole.CUSTOMER.value,
        )
        db.add(customer)
        db.flush()

        db.add(
            CustomerAddress(
                user_id=customer.id,
                label="Home",
                recipient_name="Customer One",
                phone_number="+919800000001",
                address_line="10 MG Road",
                city="Bengaluru",
                state="Karnataka",
                postal_code="560001",
                latitude=None,
                longitude=None,
            )
        )
        db.add(
            CustomerAddress(
                user_id=customer.id,
                label="Work",
                recipient_name="Customer One",
                phone_number="+919800000001",
                address_line="20 Residency Road",
                city="Bengaluru",
                state="Karnataka",
                postal_code="560025",
                latitude=Decimal("12.971600"),
                longitude=Decimal("77.594600"),
            )
        )
        db.commit()

    # Invalid provider_profiles: lat only, lon only, out-of-range
    for lat, lon, expected_constraint in [
        (Decimal("12.971600"), None, "ck_provider_profiles_coordinates_pair"),
        (None, Decimal("77.594600"), "ck_provider_profiles_coordinates_pair"),
        (Decimal("91.000000"), Decimal("77.594600"), "ck_provider_profiles_latitude_range"),
        (Decimal("12.971600"), Decimal("-181.000000"), "ck_provider_profiles_longitude_range"),
    ]:
        with pg_session_factory() as db:
            with pytest.raises(IntegrityError) as exc_info:
                _insert_provider(db, business_name="Bad Coords", latitude=lat, longitude=lon)
            assert exc_info.value.orig.diag.constraint_name == expected_constraint
            db.rollback()

    # Invalid customer_addresses: lat only, lon only, out-of-range
    for lat, lon, expected_constraint in [
        (Decimal("12.971600"), None, "ck_customer_addresses_coordinates_pair"),
        (None, Decimal("77.594600"), "ck_customer_addresses_coordinates_pair"),
        (Decimal("-91.000000"), Decimal("77.594600"), "ck_customer_addresses_latitude_range"),
        (Decimal("12.971600"), Decimal("181.000000"), "ck_customer_addresses_longitude_range"),
    ]:
        with pg_session_factory() as db:
            cust = User(
                full_name="Customer Bad",
                email=f"bad-{uuid.uuid4().hex[:8]}@example.com",
                role=UserRole.CUSTOMER.value,
            )
            db.add(cust)
            db.flush()
            db.add(
                CustomerAddress(
                    user_id=cust.id,
                    label="Bad",
                    recipient_name="Customer Bad",
                    phone_number="+919800000002",
                    address_line="99 Church St",
                    city="Bengaluru",
                    state="Karnataka",
                    postal_code="560001",
                    latitude=lat,
                    longitude=lon,
                )
            )
            with pytest.raises(IntegrityError) as exc_info:
                db.flush()
            assert exc_info.value.orig.diag.constraint_name == expected_constraint
            db.rollback()


def test_postgres_haversine_sql_and_bounding_box_expressions(
    pg_session_factory: sessionmaker[Session],
) -> None:
    with pg_session_factory() as db:
        p_same = _insert_provider(
            db,
            business_name="Same Point",
            latitude=Decimal("12.971600"),
            longitude=Decimal("77.594600"),
        )
        p_near = _insert_provider(
            db,
            business_name="Near Point",
            latitude=Decimal("12.980600"),
            longitude=Decimal("77.594600"),
        )
        p_antipodal = _insert_provider(
            db,
            business_name="Antipodal Equator",
            latitude=Decimal("-12.971600"),
            longitude=Decimal("-102.405400"),
        )
        p_dateline_west = _insert_provider(
            db,
            business_name="DateLine West",
            latitude=Decimal("0.000000"),
            longitude=Decimal("-179.900000"),
        )
        p_north_pole_edge = _insert_provider(
            db,
            business_name="Arctic Kitchen",
            latitude=Decimal("89.800000"),
            longitude=Decimal("-135.000000"),
        )
        p_null = _insert_provider(
            db,
            business_name="Null Kitchen",
            latitude=None,
            longitude=None,
        )
        db.commit()

        # 1. Haversine distance (float8 and Numeric(12,6)) for same, small, antipodal points
        dist_float = haversine_distance_sql(
            ProviderProfile.latitude,
            ProviderProfile.longitude,
            Decimal("12.971600"),
            Decimal("77.594600"),
        )
        dist_num = haversine_distance_numeric_sql(
            ProviderProfile.latitude,
            ProviderProfile.longitude,
            Decimal("12.971600"),
            Decimal("77.594600"),
        )
        rows = db.execute(
            select(ProviderProfile.id, dist_float, dist_num).where(
                ProviderProfile.id.in_([p_same.id, p_near.id, p_antipodal.id])
            )
        ).all()
        by_id = {row[0]: (row[1], row[2]) for row in rows}

        same_f, same_n = by_id[p_same.id]
        assert same_f == 0.0
        assert same_n == Decimal("0.000000")

        near_f, near_n = by_id[p_near.id]
        expected_near = haversine_distance_km(12.9716, 77.5946, 12.9806, 77.5946)
        assert near_f == pytest.approx(expected_near, rel=1e-9)
        assert isinstance(near_n, Decimal)
        assert near_n.as_tuple().exponent == -6
        assert float(near_n) == pytest.approx(expected_near, abs=1e-6)

        anti_f, anti_n = by_id[p_antipodal.id]
        assert anti_f == pytest.approx(math.pi * EARTH_RADIUS_KM, rel=1e-9)
        assert float(anti_n) == pytest.approx(math.pi * EARTH_RADIUS_KM, abs=1e-5)

        # Equator exact antipodes (0, 0) vs (0, 180) must clamp cleanly without SQL 22003 error
        p_origin = _insert_provider(
            db,
            business_name="Origin",
            latitude=Decimal("0.000000"),
            longitude=Decimal("0.000000"),
        )
        p_180 = _insert_provider(
            db,
            business_name="Antimeridian",
            latitude=Decimal("0.000000"),
            longitude=Decimal("180.000000"),
        )
        db.flush()
        eq_anti_dist = db.scalar(
            select(
                haversine_distance_numeric_sql(
                    ProviderProfile.latitude,
                    ProviderProfile.longitude,
                    p_origin.latitude,
                    p_origin.longitude,
                )
            ).where(ProviderProfile.id == p_180.id)
        )
        assert float(eq_anti_dist) == pytest.approx(math.pi * EARTH_RADIUS_KM, abs=1e-5)

        # 2. Bounding box filtering excludes NULLs and handles date line & polar circles
        dl_bbox = calculate_bounding_box(0.0, 179.9, 50.0)
        dl_dist = haversine_distance_numeric_sql(
            ProviderProfile.latitude, ProviderProfile.longitude, 0.0, 179.9
        )
        dl_matches = list(
            db.scalars(
                select(ProviderProfile.id).where(
                    bounding_box_predicate(
                        ProviderProfile.latitude, ProviderProfile.longitude, dl_bbox
                    ),
                    dl_dist <= Decimal("50.0"),
                )
            ).all()
        )
        assert set(dl_matches) == {p_dateline_west.id, p_180.id}
        assert p_null.id not in dl_matches

        pole_bbox = calculate_bounding_box(89.9, 45.0, 60.0)
        pole_dist = haversine_distance_numeric_sql(
            ProviderProfile.latitude, ProviderProfile.longitude, 89.9, 45.0
        )
        pole_matches = list(
            db.scalars(
                select(ProviderProfile.id).where(
                    bounding_box_predicate(
                        ProviderProfile.latitude, ProviderProfile.longitude, pole_bbox
                    ),
                    pole_dist <= Decimal("60.0"),
                )
            ).all()
        )
        assert pole_matches == [p_north_pole_edge.id]


def test_migration_precheck_rejects_unpaired_rows_with_clear_error(
    geo_pg_engine: Engine,
    pg_session_factory: sessionmaker[Session],
) -> None:
    """Verify the pairing migration pre-check aborts cleanly if invalid data exists."""
    assert TEST_DATABASE_URL is not None
    cfg = _alembic_config(TEST_DATABASE_URL)
    prev_db = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = TEST_DATABASE_URL
    get_settings.cache_clear()

    try:
        command.downgrade(cfg, "-1")
        with pg_session_factory() as db:
            _insert_provider(
                db,
                business_name="Legacy Unpaired",
                latitude=Decimal("12.971600"),
                longitude=None,
            )
            db.commit()

        with pytest.raises((ProgrammingError, IntegrityError, Exception)) as exc_info:
            command.upgrade(cfg, "head")
        assert "ck_provider_profiles_coordinates_pair" in str(exc_info.value)
        assert "only one coordinate set" in str(exc_info.value)
    finally:
        with pg_session_factory() as cleanup:
            cleanup.execute(
                text(
                    "TRUNCATE TABLE refresh_tokens, meals, provider_profiles, "
                    "customer_addresses, meal_categories, users RESTART IDENTITY CASCADE"
                )
            )
            cleanup.commit()
        command.upgrade(cfg, "head")
        if prev_db is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = prev_db
        get_settings.cache_clear()
