"""PostgreSQL integration tests for public provider discovery APIs."""

import base64
from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import uuid

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.security import hash_password
from app.database.session import get_db
from app.main import create_application
from app.models import (
    Meal,
    MealCategory,
    ProviderProfile,
    User,
    UserRole,
    UserStatus,
    VerificationStatus,
)

BACKEND_DIR = Path(__file__).resolve().parent.parent
TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL is not set; PostgreSQL provider discovery tests require an isolated PostgreSQL database.",
)


def _alembic_config(database_url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return cfg


@pytest.fixture(scope="module")
def provider_disc_pg_engine() -> Generator[Engine, None, None]:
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
    provider_disc_pg_engine: Engine,
) -> Generator[sessionmaker[Session], None, None]:
    """Provide a sessionmaker and truncate tables after each test."""
    factory = sessionmaker(
        bind=provider_disc_pg_engine,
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


def _create_provider(
    db: Session,
    *,
    email: str,
    business_name: str,
    city: str = "Bengaluru",
    state: str = "Karnataka",
    postal_code: str = "560038",
    user_role: str = UserRole.PROVIDER.value,
    user_status: str = UserStatus.ACTIVE.value,
    verification_status: str = VerificationStatus.VERIFIED.value,
    created_at: datetime | None = None,
) -> ProviderProfile:
    user = User(
        full_name="Kitchen Owner",
        email=email,
        phone_number=f"+9198{str(uuid.uuid4().int)[:8]}",
        password_hash=hash_password("KitchenPass123"),
        role=user_role,
        status=user_status,
    )
    db.add(user)
    db.flush()

    profile = ProviderProfile(
        user_id=user.id,
        business_name=business_name,
        description="Fresh homestyle meals",
        contact_email=f"contact+{email}",
        contact_phone="+919800001111",
        address_line_1="123 Secret Street",
        address_line_2="Flat 4B",
        city=city,
        state=state,
        postal_code=postal_code,
        latitude=Decimal("12.978369"),
        longitude=Decimal("77.640836"),
        verification_status=verification_status,
    )
    if created_at is not None:
        profile.created_at = created_at
    db.add(profile)
    db.flush()
    return profile


def test_provider_visibility_matrix_and_security_projection(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
) -> None:
    with pg_session_factory() as db:
        visible = _create_provider(
            db,
            email="visible@example.com",
            business_name="Annapurna Verified Kitchen",
        )
        hidden = [
            _create_provider(
                db,
                email="pending@example.com",
                business_name="Pending Kitchen",
                verification_status=VerificationStatus.PENDING.value,
            ),
            _create_provider(
                db,
                email="rejected@example.com",
                business_name="Rejected Kitchen",
                verification_status=VerificationStatus.REJECTED.value,
            ),
            _create_provider(
                db,
                email="suspver@example.com",
                business_name="Suspended Verif Kitchen",
                verification_status=VerificationStatus.SUSPENDED.value,
            ),
            _create_provider(
                db,
                email="suspuser@example.com",
                business_name="Suspended User Kitchen",
                user_status=UserStatus.SUSPENDED.value,
            ),
            _create_provider(
                db,
                email="deactuser@example.com",
                business_name="Deactivated User Kitchen",
                user_status=UserStatus.DEACTIVATED.value,
            ),
            _create_provider(
                db,
                email="nonprov@example.com",
                business_name="Customer Role Kitchen",
                user_role=UserRole.CUSTOMER.value,
            ),
        ]
        visible_id = visible.id
        hidden_ids = [p.id for p in hidden]
        db.commit()

    # Anonymous user can list eligible providers
    list_res = pg_client.get("/api/v1/discover/providers")
    assert list_res.status_code == 200
    body = list_res.json()
    assert body["has_more"] is False
    assert body["next_cursor"] is None
    assert len(body["items"]) == 1

    item = body["items"][0]
    assert item["id"] == str(visible_id)
    assert item["business_name"] == "Annapurna Verified Kitchen"
    assert set(item.keys()) == {
        "id",
        "business_name",
        "description",
        "city",
        "state",
        "postal_code",
        "created_at",
    }

    # No private user/contact/address/coordinate fields exposed
    for sensitive in (
        "visible@example.com",
        "123 Secret Street",
        "Flat 4B",
        "+919800001111",
        "12.978369",
        "77.640836",
        "password_hash",
        "user_id",
        "contact_email",
        "contact_phone",
    ):
        assert sensitive not in list_res.text

    # Eligible provider with no meals returns 200 and empty meals array
    detail_res = pg_client.get(f"/api/v1/discover/providers/{visible_id}")
    assert detail_res.status_code == 200
    detail = detail_res.json()
    assert detail["id"] == str(visible_id)
    assert detail["meals"] == []
    assert set(detail.keys()) == {
        "id",
        "business_name",
        "description",
        "city",
        "state",
        "postal_code",
        "meals",
    }
    for sensitive in (
        "visible@example.com",
        "123 Secret Street",
        "Flat 4B",
        "+919800001111",
        "12.978369",
        "77.640836",
    ):
        assert sensitive not in detail_res.text

    # Missing, hidden, and invalid UUID detail checks
    assert pg_client.get(f"/api/v1/discover/providers/{uuid.uuid4()}").status_code == 404
    for hid in hidden_ids:
        hidden_res = pg_client.get(f"/api/v1/discover/providers/{hid}")
        assert hidden_res.status_code == 404
        assert hidden_res.json()["error"]["code"] == "PROVIDER_NOT_FOUND"

    assert pg_client.get("/api/v1/discover/providers/not-a-uuid").status_code == 422


def test_provider_detail_meal_visibility_ordering_and_query_count(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
    provider_disc_pg_engine: Engine,
) -> None:
    base_time = datetime(2026, 12, 31, 10, 0, 0, tzinfo=timezone.utc)
    with pg_session_factory() as db:
        active_cat = MealCategory(name="Veg", slug="veg", is_active=True)
        inactive_cat = MealCategory(name="Old Cat", slug="old-cat", is_active=False)
        db.add_all([active_cat, inactive_cat])
        db.flush()

        p1 = _create_provider(
            db, email="p1@example.com", business_name="Kitchen One"
        )
        p2 = _create_provider(
            db, email="p2@example.com", business_name="Kitchen Two"
        )

        # Multiple discoverable meals on p1 + hidden meals on p1 + meal on p2
        visible_meals = []
        for idx in range(4):
            m = Meal(
                provider_id=p1.id,
                category_id=active_cat.id,
                name=f"Visible Meal {idx}",
                price=Decimal("120.00") + idx,
                is_available=True,
                created_at=base_time + timedelta(minutes=idx),
            )
            db.add(m)
            visible_meals.append(m)

        unavail_meal = Meal(
            provider_id=p1.id,
            category_id=active_cat.id,
            name="Unavailable Meal",
            price=Decimal("100.00"),
            is_available=False,
        )
        inactive_cat_meal = Meal(
            provider_id=p1.id,
            category_id=inactive_cat.id,
            name="Inactive Category Meal",
            price=Decimal("100.00"),
            is_available=True,
        )
        other_provider_meal = Meal(
            provider_id=p2.id,
            category_id=active_cat.id,
            name="Other Provider Meal",
            price=Decimal("100.00"),
            is_available=True,
        )
        db.add_all([unavail_meal, inactive_cat_meal, other_provider_meal])
        db.flush()

        expected_meal_ids = [
            str(m.id)
            for m in sorted(visible_meals, key=lambda x: (x.created_at, x.id), reverse=True)
        ]
        p1_id = str(p1.id)
        db.commit()

    executed_sql: list[str] = []

    def count_queries(conn, cursor, statement, parameters, context, executemany):
        executed_sql.append(statement)

    event.listen(provider_disc_pg_engine, "before_cursor_execute", count_queries)
    try:
        res = pg_client.get(f"/api/v1/discover/providers/{p1_id}")
        assert res.status_code == 200
        # 1 query for eligible provider + 1 query for discoverable meals (zero N+1)
        assert len(executed_sql) == 2
    finally:
        event.remove(provider_disc_pg_engine, "before_cursor_execute", count_queries)

    meals_json = res.json()["meals"]
    assert [m["id"] for m in meals_json] == expected_meal_ids
    for m in meals_json:
        assert set(m["category"].keys()) == {"id", "name", "slug"}


def test_provider_city_filtering_pagination_and_query_count(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
    provider_disc_pg_engine: Engine,
) -> None:
    base_time = datetime(2026, 12, 31, 8, 0, 0, tzinfo=timezone.utc)
    with pg_session_factory() as db:
        blr_providers = [
            _create_provider(
                db,
                email=f"blr{i}@example.com",
                business_name=f"BLR Kitchen {i}",
                city="Bengaluru",
                created_at=base_time + timedelta(minutes=(i if i != 3 else 2)),
            )
            for i in range(5)
        ]
        _create_provider(
            db,
            email="pune@example.com",
            business_name="Pune Kitchen",
            city="Pune",
            created_at=base_time + timedelta(minutes=10),
        )
        db.commit()

        expected_blr_order = [
            str(p.id)
            for p in sorted(
                blr_providers, key=lambda x: (x.created_at, x.id), reverse=True
            )
        ]

    # Case-insensitive & whitespace-normalized city filter + single SQL query check
    executed_sql: list[str] = []

    def count_queries(conn, cursor, statement, parameters, context, executemany):
        executed_sql.append(statement)

    event.listen(provider_disc_pg_engine, "before_cursor_execute", count_queries)
    try:
        collected_ids: list[str] = []
        cursor: str | None = None
        pages = 0

        while True:
            pages += 1
            url = "/api/v1/discover/providers?city=%20%20bEnGaLuRu%20&limit=2"
            if cursor:
                url += f"&cursor={cursor}"
            executed_sql.clear()
            res = pg_client.get(url)
            assert res.status_code == 200
            assert len(executed_sql) == 1
            assert "count(" not in executed_sql[0].lower()

            data = res.json()
            collected_ids.extend(item["id"] for item in data["items"])
            if not data["has_more"]:
                assert data["next_cursor"] is None
                break
            assert data["next_cursor"] is not None
            cursor = data["next_cursor"]
            assert pages <= 5
    finally:
        event.remove(provider_disc_pg_engine, "before_cursor_execute", count_queries)

    assert pages == 3
    assert collected_ids == expected_blr_order
    assert len(set(collected_ids)) == 5

    # Unmatched city returns empty results
    no_city = pg_client.get("/api/v1/discover/providers?city=Jaipur")
    assert no_city.status_code == 200
    assert no_city.json() == {"items": [], "next_cursor": None, "has_more": False}

    # Invalid & tampered cursors -> 400 INVALID_CURSOR
    naive_cursor = base64.urlsafe_b64encode(
        json.dumps({"created_at": "2026-12-31T08:00:00", "id": str(uuid.uuid4())}).encode()
    ).decode()
    for bad_cursor in ("bad!!!", "   ", "", naive_cursor):
        res = pg_client.get(f"/api/v1/discover/providers?cursor={bad_cursor}")
        assert res.status_code == 400
        assert res.json()["error"]["code"] == "INVALID_CURSOR"

    # Limits outside 1..50 -> 422
    assert pg_client.get("/api/v1/discover/providers?limit=0").status_code == 422
    assert pg_client.get("/api/v1/discover/providers?limit=51").status_code == 422


def test_existing_provider_management_and_meal_discovery_unaffected(
    pg_client: TestClient,
) -> None:
    reg = pg_client.post(
        "/api/v1/auth/register/provider",
        json={
            "full_name": "Provider Owner",
            "email": "prov@example.com",
            "password": "KitchenPass123",
            "phone_number": "+919811112222",
            "business_name": "Pending Kitchen",
            "contact_phone": "+919811112222",
            "address_line_1": "42 Indiranagar",
            "city": "Bengaluru",
            "state": "Karnataka",
            "postal_code": "560038",
        },
    )
    assert reg.status_code == 201
    provider_id = reg.json()["provider_profile"]["id"]
    headers = {"Authorization": f"Bearer {reg.json()['tokens']['access_token']}"}

    # Provider still manages own profile via /api/v1/providers/me
    me_res = pg_client.get("/api/v1/providers/me", headers=headers)
    assert me_res.status_code == 200
    assert me_res.json()["id"] == provider_id

    # Pending provider remains hidden on public discovery
    assert pg_client.get(f"/api/v1/discover/providers/{provider_id}").status_code == 404
    assert pg_client.get("/api/v1/discover/providers").json()["items"] == []
    assert pg_client.get("/api/v1/discover/meals").json()["items"] == []
