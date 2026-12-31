"""PostgreSQL integration tests for public meal discovery APIs."""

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
    reason="TEST_DATABASE_URL is not set; PostgreSQL discovery tests require an isolated PostgreSQL database.",
)


def _alembic_config(database_url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return cfg


@pytest.fixture(scope="module")
def discovery_pg_engine() -> Generator[Engine, None, None]:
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
    discovery_pg_engine: Engine,
) -> Generator[sessionmaker[Session], None, None]:
    """Provide a sessionmaker and truncate tables after each test."""
    factory = sessionmaker(
        bind=discovery_pg_engine,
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


def _create_provider_and_meal(
    db: Session,
    *,
    email: str,
    business_name: str,
    city: str = "Bengaluru",
    state: str = "Karnataka",
    user_role: str = UserRole.PROVIDER.value,
    user_status: str = UserStatus.ACTIVE.value,
    verification_status: str = VerificationStatus.VERIFIED.value,
    category: MealCategory,
    meal_name: str,
    price: Decimal = Decimal("150.00"),
    is_available: bool = True,
    created_at: datetime | None = None,
) -> Meal:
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
        postal_code="560038",
        latitude=Decimal("12.978369"),
        longitude=Decimal("77.640836"),
        verification_status=verification_status,
    )
    db.add(profile)
    db.flush()

    meal = Meal(
        provider_id=profile.id,
        category_id=category.id,
        name=meal_name,
        description="Dal, roti, sabzi, rice",
        price=price,
        image_url="https://cdn.example.com/meal.jpg",
        is_available=is_available,
        preparation_time_minutes=25,
    )
    if created_at is not None:
        meal.created_at = created_at
    db.add(meal)
    db.flush()
    return meal


def test_public_visibility_matrix_and_security_projection(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
) -> None:
    with pg_session_factory() as db:
        active_cat = MealCategory(
            name="North Indian Veg", slug="north-indian-veg", is_active=True
        )
        inactive_cat = MealCategory(
            name="Inactive Cat", slug="inactive-cat", is_active=False
        )
        db.add_all([active_cat, inactive_cat])
        db.flush()

        visible_meal = _create_provider_and_meal(
            db,
            email="visible@example.com",
            business_name="Annapurna Verified Kitchen",
            category=active_cat,
            meal_name="Visible Veg Thali",
        )
        hidden_meals = [
            _create_provider_and_meal(
                db,
                email="unavail@example.com",
                business_name="Verified Unavail Kitchen",
                category=active_cat,
                meal_name="Unavailable Meal",
                is_available=False,
            ),
            _create_provider_and_meal(
                db,
                email="pendingprov@example.com",
                business_name="Pending Kitchen",
                category=active_cat,
                meal_name="Pending Provider Meal",
                verification_status=VerificationStatus.PENDING.value,
            ),
            _create_provider_and_meal(
                db,
                email="rejectedprov@example.com",
                business_name="Rejected Kitchen",
                category=active_cat,
                meal_name="Rejected Provider Meal",
                verification_status=VerificationStatus.REJECTED.value,
            ),
            _create_provider_and_meal(
                db,
                email="suspprov@example.com",
                business_name="Suspended Verification Kitchen",
                category=active_cat,
                meal_name="Suspended Verification Meal",
                verification_status=VerificationStatus.SUSPENDED.value,
            ),
            _create_provider_and_meal(
                db,
                email="suspuser@example.com",
                business_name="Suspended User Kitchen",
                category=active_cat,
                meal_name="Suspended User Meal",
                user_status=UserStatus.SUSPENDED.value,
            ),
            _create_provider_and_meal(
                db,
                email="deactuser@example.com",
                business_name="Deactivated User Kitchen",
                category=active_cat,
                meal_name="Deactivated User Meal",
                user_status=UserStatus.DEACTIVATED.value,
            ),
            _create_provider_and_meal(
                db,
                email="nonprov@example.com",
                business_name="Customer Role Kitchen",
                category=active_cat,
                meal_name="Non Provider User Meal",
                user_role=UserRole.CUSTOMER.value,
            ),
            _create_provider_and_meal(
                db,
                email="inactcat@example.com",
                business_name="Verified Inactive Cat Kitchen",
                category=inactive_cat,
                meal_name="Inactive Category Meal",
            ),
        ]
        visible_id = visible_meal.id
        hidden_ids = [m.id for m in hidden_meals]
        db.commit()

    # Anonymous listing returns only the single fully eligible meal
    list_res = pg_client.get("/api/v1/discover/meals")
    assert list_res.status_code == 200
    body = list_res.json()
    assert body["has_more"] is False
    assert body["next_cursor"] is None
    assert len(body["items"]) == 1

    item = body["items"][0]
    assert item["id"] == str(visible_id)
    assert item["name"] == "Visible Veg Thali"
    assert Decimal(item["price"]) == Decimal("150.00")
    assert set(item["category"].keys()) == {"id", "name", "slug"}
    assert set(item["provider"].keys()) == {"id", "business_name", "city", "state"}

    # Ensure zero sensitive fields leak in listing or detail responses
    raw_list_text = list_res.text
    for sensitive in (
        "visible@example.com",
        "123 Secret Street",
        "Flat 4B",
        "+919800001111",
        "12.978369",
        "77.640836",
        "560038",
        "password_hash",
        "user_id",
        "contact_email",
        "contact_phone",
    ):
        assert sensitive not in raw_list_text

    # Anonymous detail returns 200 for visible meal and omits sensitive fields
    detail_res = pg_client.get(f"/api/v1/discover/meals/{visible_id}")
    assert detail_res.status_code == 200
    detail = detail_res.json()
    assert detail["id"] == str(visible_id)
    assert detail["provider"]["description"] == "Fresh homestyle meals"
    assert set(detail["provider"].keys()) == {
        "id",
        "business_name",
        "description",
        "city",
        "state",
    }
    assert "123 Secret Street" not in detail_res.text
    assert "12.978369" not in detail_res.text
    assert "+919800001111" not in detail_res.text

    # Missing, hidden, and invalid UUID detail checks
    assert pg_client.get(f"/api/v1/discover/meals/{uuid.uuid4()}").status_code == 404
    for hid in hidden_ids:
        hidden_res = pg_client.get(f"/api/v1/discover/meals/{hid}")
        assert hidden_res.status_code == 404
        assert hidden_res.json()["error"]["code"] == "MEAL_NOT_FOUND"

    assert pg_client.get("/api/v1/discover/meals/not-a-uuid").status_code == 422


def test_discovery_filtering_and_price_validation(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
) -> None:
    with pg_session_factory() as db:
        cat_veg = MealCategory(name="Veg", slug="veg", is_active=True)
        cat_south = MealCategory(name="South", slug="south", is_active=True)
        db.add_all([cat_veg, cat_south])
        db.flush()

        m1 = _create_provider_and_meal(
            db,
            email="f1@example.com",
            business_name="BLR Veg",
            city="Bengaluru",
            category=cat_veg,
            meal_name="BLR Mini Veg",
            price=Decimal("100.00"),
        )
        m2 = _create_provider_and_meal(
            db,
            email="f2@example.com",
            business_name="BLR South",
            city="Bengaluru",
            category=cat_south,
            meal_name="BLR Deluxe South",
            price=Decimal("220.00"),
        )
        m3 = _create_provider_and_meal(
            db,
            email="f3@example.com",
            business_name="Pune Veg",
            city="Pune",
            category=cat_veg,
            meal_name="Pune Budget Veg",
            price=Decimal("140.00"),
        )
        ids = {"m1": str(m1.id), "m2": str(m2.id), "m3": str(m3.id)}
        cat_ids = {"veg": str(cat_veg.id), "south": str(cat_south.id)}
        db.commit()

    # category_id filter
    r_cat = pg_client.get(f"/api/v1/discover/meals?category_id={cat_ids['veg']}")
    assert r_cat.status_code == 200
    assert {item["id"] for item in r_cat.json()["items"]} == {ids["m1"], ids["m3"]}

    # Case-insensitive city filter with surrounding whitespace
    r_city = pg_client.get("/api/v1/discover/meals?city=%20%20bEnGaLuRu%20")
    assert r_city.status_code == 200
    assert {item["id"] for item in r_city.json()["items"]} == {ids["m1"], ids["m2"]}

    # min_price and max_price filters
    r_min = pg_client.get("/api/v1/discover/meals?min_price=140.00")
    assert {item["id"] for item in r_min.json()["items"]} == {ids["m2"], ids["m3"]}

    r_max = pg_client.get("/api/v1/discover/meals?max_price=140.00")
    assert {item["id"] for item in r_max.json()["items"]} == {ids["m1"], ids["m3"]}

    # Combined filters
    r_combo = pg_client.get(
        f"/api/v1/discover/meals?category_id={cat_ids['veg']}&city=bengaluru&min_price=90&max_price=150"
    )
    assert r_combo.status_code == 200
    assert [item["id"] for item in r_combo.json()["items"]] == [ids["m1"]]

    # min_price > max_price -> 422 VALIDATION_ERROR
    bad_range = pg_client.get("/api/v1/discover/meals?min_price=250.00&max_price=100.00")
    assert bad_range.status_code == 422
    assert bad_range.json()["error"]["code"] == "VALIDATION_ERROR"


def test_cursor_pagination_and_single_query_no_n_plus_one(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
    discovery_pg_engine: Engine,
) -> None:
    base_time = datetime(2026, 12, 31, 12, 0, 0, tzinfo=timezone.utc)
    with pg_session_factory() as db:
        cat = MealCategory(name="Homestyle", slug="homestyle", is_active=True)
        db.add(cat)
        db.flush()

        # Include identical created_at timestamps on two meals to verify (created_at, id) tie-breaker
        meals = [
            _create_provider_and_meal(
                db,
                email=f"p{i}@example.com",
                business_name=f"Kitchen {i}",
                category=cat,
                meal_name=f"Meal {i}",
                created_at=base_time + timedelta(minutes=(i if i != 3 else 2)),
            )
            for i in range(5)
        ]
        db.commit()

        expected_order = [
            str(m.id)
            for m in sorted(meals, key=lambda x: (x.created_at, x.id), reverse=True)
        ]

    # Track SQL queries executed during a paginated GET /api/v1/discover/meals call
    executed_sql: list[str] = []

    def count_queries(conn, cursor, statement, parameters, context, executemany):
        executed_sql.append(statement)

    event.listen(discovery_pg_engine, "before_cursor_execute", count_queries)
    try:
        collected_ids: list[str] = []
        cursor: str | None = None
        page_num = 0

        while True:
            page_num += 1
            url = "/api/v1/discover/meals?limit=2"
            if cursor:
                url += f"&cursor={cursor}"
            executed_sql.clear()
            res = pg_client.get(url)
            assert res.status_code == 200
            # Single SQL query per page: zero N+1 lazy loads and zero COUNT(*) queries
            assert len(executed_sql) == 1
            assert "count(" not in executed_sql[0].lower()

            data = res.json()
            collected_ids.extend(item["id"] for item in data["items"])
            if not data["has_more"]:
                assert data["next_cursor"] is None
                break
            assert data["next_cursor"] is not None
            cursor = data["next_cursor"]
            assert page_num <= 5
    finally:
        event.remove(discovery_pg_engine, "before_cursor_execute", count_queries)

    assert page_num == 3
    assert collected_ids == expected_order
    assert len(set(collected_ids)) == 5

    # Invalid & tampered cursors -> 400 INVALID_CURSOR
    naive_cursor = base64.urlsafe_b64encode(
        json.dumps({"created_at": "2026-12-31T12:00:00", "id": str(uuid.uuid4())}).encode()
    ).decode()
    extra_key_cursor = base64.urlsafe_b64encode(
        json.dumps(
            {
                "created_at": "2026-12-31T12:00:00+00:00",
                "id": str(uuid.uuid4()),
                "sql": "DROP TABLE meals",
            }
        ).encode()
    ).decode()
    bad_uuid_cursor = base64.urlsafe_b64encode(
        json.dumps({"created_at": "2026-12-31T12:00:00+00:00", "id": "not-uuid"}).encode()
    ).decode()

    for bad_cursor in (
        "not-base64!!!",
        "   ",
        "",
        naive_cursor,
        extra_key_cursor,
        bad_uuid_cursor,
    ):
        res = pg_client.get(f"/api/v1/discover/meals?cursor={bad_cursor}")
        assert res.status_code == 400, f"Expected 400 for cursor={bad_cursor!r}, got {res.status_code}"
        assert res.json()["error"]["code"] == "INVALID_CURSOR"

    # Limit bounds < 1 and > 50 -> 422
    assert pg_client.get("/api/v1/discover/meals?limit=0").status_code == 422
    assert pg_client.get("/api/v1/discover/meals?limit=51").status_code == 422


def test_existing_provider_meal_management_routes_unchanged(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
) -> None:
    with pg_session_factory() as db:
        cat = MealCategory(name="Thali", slug="thali", is_active=True)
        db.add(cat)
        db.commit()
        cat_id = str(cat.id)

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
    headers = {"Authorization": f"Bearer {reg.json()['tokens']['access_token']}"}

    created = pg_client.post(
        "/api/v1/meals",
        headers=headers,
        json={"category_id": cat_id, "name": "Provider Only Meal", "price": "175.00"},
    )
    assert created.status_code == 201
    meal_id = created.json()["id"]

    # Provider can still read their own meal via /api/v1/meals/{meal_id}
    assert pg_client.get(f"/api/v1/meals/{meal_id}", headers=headers).status_code == 200
    assert len(pg_client.get("/api/v1/meals/mine", headers=headers).json()) == 1

    # Unverified provider's meal remains hidden on public discovery
    assert pg_client.get(f"/api/v1/discover/meals/{meal_id}").status_code == 404
    assert pg_client.get("/api/v1/discover/meals").json()["items"] == []
