"""PostgreSQL integration tests for provider meal management endpoints."""

from collections.abc import Generator
from decimal import Decimal
import os
from pathlib import Path
import time
import uuid

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.security import hash_password
from app.database.session import get_db
from app.main import create_application
from app.models import Meal, MealCategory, ProviderProfile, User, UserRole, UserStatus

BACKEND_DIR = Path(__file__).resolve().parent.parent
TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL is not set; PostgreSQL meal tests require an isolated PostgreSQL database.",
)


def _alembic_config(database_url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return cfg


@pytest.fixture(scope="module")
def meal_pg_engine() -> Generator[Engine, None, None]:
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
    meal_pg_engine: Engine,
) -> Generator[sessionmaker[Session], None, None]:
    """Provide a sessionmaker and truncate tables after each test."""
    factory = sessionmaker(
        bind=meal_pg_engine,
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


def _register_provider(
    client: TestClient,
    *,
    email: str = "kitchen1@example.com",
    phone: str = "+919811112222",
    business_name: str = "Annapurna Home Kitchen",
) -> tuple[dict, str]:
    res = client.post(
        "/api/v1/auth/register/provider",
        json={
            "full_name": "Provider Owner",
            "email": email,
            "password": "KitchenPass123",
            "phone_number": phone,
            "business_name": business_name,
            "contact_phone": phone,
            "address_line_1": "42 Indiranagar",
            "city": "Bengaluru",
            "state": "Karnataka",
            "postal_code": "560038",
        },
    )
    assert res.status_code == 201
    body = res.json()
    return body, body["tokens"]["access_token"]


def _seed_categories(factory: sessionmaker[Session]) -> dict[str, uuid.UUID]:
    with factory() as db:
        veg = MealCategory(
            name="North Indian Veg",
            slug="north-indian-veg",
            description="Vegetarian meals",
            is_active=True,
        )
        south = MealCategory(
            name="South Indian",
            slug="south-indian",
            description="South Indian tiffins",
            is_active=True,
        )
        inactive = MealCategory(
            name="Seasonal Deprecated",
            slug="seasonal-deprecated",
            description="Disabled category",
            is_active=False,
        )
        db.add_all([veg, south, inactive])
        db.commit()
        return {
            "veg": veg.id,
            "south": south.id,
            "inactive": inactive.id,
        }


def test_create_meal_persistence_and_category_validation(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
) -> None:
    cats = _seed_categories(pg_session_factory)
    reg, token = _register_provider(pg_client)
    provider_id = reg["provider_profile"]["id"]
    headers = {"Authorization": f"Bearer {token}"}

    # Valid creation
    create_res = pg_client.post(
        "/api/v1/meals",
        headers=headers,
        json={
            "category_id": str(cats["veg"]),
            "name": "  Homestyle Veg Thali  ",
            "description": "  4 rotis, dal, paneer sabzi, rice  ",
            "price": "149.50",
            "image_url": "  https://cdn.example.com/meals/veg-thali.jpg ",
            "is_available": True,
            "preparation_time_minutes": 25,
        },
    )
    assert create_res.status_code == 201
    meal_json = create_res.json()
    assert meal_json["provider_id"] == provider_id
    assert meal_json["category_id"] == str(cats["veg"])
    assert meal_json["name"] == "Homestyle Veg Thali"
    assert meal_json["description"] == "4 rotis, dal, paneer sabzi, rice"
    assert Decimal(meal_json["price"]) == Decimal("149.50")
    assert meal_json["image_url"] == "https://cdn.example.com/meals/veg-thali.jpg"
    assert meal_json["is_available"] is True
    assert meal_json["preparation_time_minutes"] == 25

    with pg_session_factory() as db:
        row = db.get(Meal, uuid.UUID(meal_json["id"]))
        assert row is not None
        assert row.price == Decimal("149.50")

    # Valid creation including exact 500-character HTTPS image_url boundary
    exact_500_url = "https://cdn.example.com/meals/" + ("a" * (500 - len("https://cdn.example.com/meals/")))
    assert len(exact_500_url) == 500
    http_meal = pg_client.post(
        "/api/v1/meals",
        headers=headers,
        json={
            "category_id": str(cats["veg"]),
            "name": "HTTP Image Meal",
            "price": "95.00",
            "image_url": exact_500_url,
        },
    )
    assert http_meal.status_code == 201
    assert http_meal.json()["image_url"] == exact_500_url

    http_scheme_meal = pg_client.post(
        "/api/v1/meals",
        headers=headers,
        json={
            "category_id": str(cats["veg"]),
            "name": "Plain HTTP Meal",
            "price": "90.00",
            "image_url": "http://cdn.example.com/img.png",
        },
    )
    assert http_scheme_meal.status_code == 201
    assert http_scheme_meal.json()["image_url"] == "http://cdn.example.com/img.png"

    # Nonexistent category -> 404
    missing_cat = pg_client.post(
        "/api/v1/meals",
        headers=headers,
        json={
            "category_id": str(uuid.uuid4()),
            "name": "Ghost Category Meal",
            "price": "100.00",
        },
    )
    assert missing_cat.status_code == 404
    assert missing_cat.json()["error"]["code"] == "CATEGORY_NOT_FOUND"

    # Inactive category -> 400
    inactive_cat = pg_client.post(
        "/api/v1/meals",
        headers=headers,
        json={
            "category_id": str(cats["inactive"]),
            "name": "Inactive Category Meal",
            "price": "100.00",
        },
    )
    assert inactive_cat.status_code == 400
    assert inactive_cat.json()["error"]["code"] == "CATEGORY_INACTIVE"


def test_duplicate_meal_name_rules_across_and_within_providers(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
) -> None:
    cats = _seed_categories(pg_session_factory)
    _, token_1 = _register_provider(
        pg_client, email="p1@example.com", phone="+919811111111", business_name="Kitchen 1"
    )
    _, token_2 = _register_provider(
        pg_client, email="p2@example.com", phone="+919822222222", business_name="Kitchen 2"
    )

    payload = {
        "category_id": str(cats["veg"]),
        "name": "Special Thali",
        "price": "180.00",
    }
    first = pg_client.post(
        "/api/v1/meals", headers={"Authorization": f"Bearer {token_1}"}, json=payload
    )
    assert first.status_code == 201

    # Same provider duplicate name -> 409
    dup = pg_client.post(
        "/api/v1/meals",
        headers={"Authorization": f"Bearer {token_1}"},
        json={**payload, "name": "  Special Thali  "},
    )
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "MEAL_ALREADY_EXISTS"

    # Different provider with same meal name -> 201
    other = pg_client.post(
        "/api/v1/meals", headers={"Authorization": f"Bearer {token_2}"}, json=payload
    )
    assert other.status_code == 201

    # Provider 1 cannot rename another meal to an existing meal name -> 409
    second_meal = pg_client.post(
        "/api/v1/meals",
        headers={"Authorization": f"Bearer {token_1}"},
        json={"category_id": str(cats["veg"]), "name": "Mini Thali", "price": "120.00"},
    )
    assert second_meal.status_code == 201
    rename_conflict = pg_client.patch(
        f"/api/v1/meals/{second_meal.json()['id']}",
        headers={"Authorization": f"Bearer {token_1}"},
        json={"name": "Special Thali"},
    )
    assert rename_conflict.status_code == 409
    assert rename_conflict.json()["error"]["code"] == "MEAL_ALREADY_EXISTS"


def test_list_own_meals_ordering_and_filtering(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
) -> None:
    cats = _seed_categories(pg_session_factory)
    _, token_1 = _register_provider(
        pg_client, email="p1@example.com", phone="+919811111111", business_name="Kitchen 1"
    )
    _, token_2 = _register_provider(
        pg_client, email="p2@example.com", phone="+919822222222", business_name="Kitchen 2"
    )
    h1 = {"Authorization": f"Bearer {token_1}"}
    h2 = {"Authorization": f"Bearer {token_2}"}

    # Empty menu returns empty list
    assert pg_client.get("/api/v1/meals/mine", headers=h1).json() == []

    # Invalid query filters return 422
    assert (
        pg_client.get("/api/v1/meals/mine?is_available=maybe", headers=h1).status_code
        == 422
    )
    assert (
        pg_client.get("/api/v1/meals/mine?category_id=not-a-uuid", headers=h1).status_code
        == 422
    )

    m1 = pg_client.post(
        "/api/v1/meals",
        headers=h1,
        json={"category_id": str(cats["veg"]), "name": "Meal Old", "price": "100.00", "is_available": True},
    ).json()
    time.sleep(0.02)
    m2 = pg_client.post(
        "/api/v1/meals",
        headers=h1,
        json={"category_id": str(cats["south"]), "name": "Meal Mid", "price": "110.00", "is_available": False},
    ).json()
    time.sleep(0.02)
    m3 = pg_client.post(
        "/api/v1/meals",
        headers=h1,
        json={"category_id": str(cats["south"]), "name": "Meal New", "price": "130.00", "is_available": True},
    ).json()

    # Provider 2's meal must never appear in Provider 1's /mine list
    pg_client.post(
        "/api/v1/meals",
        headers=h2,
        json={"category_id": str(cats["veg"]), "name": "Other Provider Meal", "price": "99.00"},
    )

    all_res = pg_client.get("/api/v1/meals/mine", headers=h1)
    assert all_res.status_code == 200
    assert [m["id"] for m in all_res.json()] == [m3["id"], m2["id"], m1["id"]]

    avail_res = pg_client.get("/api/v1/meals/mine?is_available=true", headers=h1)
    assert avail_res.status_code == 200
    assert [m["id"] for m in avail_res.json()] == [m3["id"], m1["id"]]

    unavail_res = pg_client.get("/api/v1/meals/mine?is_available=false", headers=h1)
    assert unavail_res.status_code == 200
    assert [m["id"] for m in unavail_res.json()] == [m2["id"]]

    cat_res = pg_client.get(f"/api/v1/meals/mine?category_id={cats['south']}", headers=h1)
    assert cat_res.status_code == 200
    assert [m["id"] for m in cat_res.json()] == [m3["id"], m2["id"]]

    combo_res = pg_client.get(
        f"/api/v1/meals/mine?category_id={cats['south']}&is_available=true", headers=h1
    )
    assert combo_res.status_code == 200
    assert [m["id"] for m in combo_res.json()] == [m3["id"]]


def test_partial_updates_null_handling_and_validation_errors(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
) -> None:
    cats = _seed_categories(pg_session_factory)
    _, token = _register_provider(pg_client)
    headers = {"Authorization": f"Bearer {token}"}

    created = pg_client.post(
        "/api/v1/meals",
        headers=headers,
        json={
            "category_id": str(cats["veg"]),
            "name": "Deluxe Thali",
            "description": "Full meal",
            "price": "200.00",
            "image_url": "https://cdn.example.com/deluxe.jpg",
            "is_available": True,
            "preparation_time_minutes": 30,
        },
    ).json()
    meal_id = created["id"]

    # Partial update preserves omitted fields
    patch_price = pg_client.patch(
        f"/api/v1/meals/{meal_id}",
        headers=headers,
        json={"price": "225.50", "is_available": False, "category_id": str(cats["south"])},
    )
    assert patch_price.status_code == 200
    p_json = patch_price.json()
    assert Decimal(p_json["price"]) == Decimal("225.50")
    assert p_json["is_available"] is False
    assert p_json["category_id"] == str(cats["south"])
    assert p_json["name"] == "Deluxe Thali"
    assert p_json["description"] == "Full meal"
    assert p_json["image_url"] == "https://cdn.example.com/deluxe.jpg"
    assert p_json["preparation_time_minutes"] == 30

    # Clear nullable fields explicitly
    clear_res = pg_client.patch(
        f"/api/v1/meals/{meal_id}",
        headers=headers,
        json={
            "description": None,
            "image_url": "   ",
            "preparation_time_minutes": None,
        },
    )
    assert clear_res.status_code == 200
    c_json = clear_res.json()
    assert c_json["description"] is None
    assert c_json["image_url"] is None
    assert c_json["preparation_time_minutes"] is None

    # Inactive / nonexistent category rejected on PATCH
    assert (
        pg_client.patch(
            f"/api/v1/meals/{meal_id}",
            headers=headers,
            json={"category_id": str(cats["inactive"])},
        ).status_code
        == 400
    )
    assert (
        pg_client.patch(
            f"/api/v1/meals/{meal_id}",
            headers=headers,
            json={"category_id": str(uuid.uuid4())},
        ).status_code
        == 404
    )

    # Validation errors on POST
    invalid_creates = [
        {"category_id": str(cats["veg"]), "name": "   ", "price": "100.00"},
        {"category_id": str(cats["veg"]), "name": "A", "price": "100.00"},
        {"category_id": str(cats["veg"]), "name": "Zero Price", "price": "0"},
        {"category_id": str(cats["veg"]), "name": "Neg Price", "price": "-10.00"},
        {"category_id": str(cats["veg"]), "name": "NaN Price", "price": "NaN"},
        {"category_id": str(cats["veg"]), "name": "Inf Price", "price": "Infinity"},
        {"category_id": str(cats["veg"]), "name": "Three Decimals", "price": "10.123"},
        {"category_id": str(cats["veg"]), "name": "Too Expensive", "price": "100000000.00"},
        {"category_id": str(cats["veg"]), "name": "Bad URL", "price": "50.00", "image_url": "javascript:alert(1)"},
        {"category_id": str(cats["veg"]), "name": "Data URL", "price": "50.00", "image_url": "data:text/plain;base64,SGVsbG8="},
        {"category_id": str(cats["veg"]), "name": "FTP URL", "price": "50.00", "image_url": "ftp://example.com/a.jpg"},
        {"category_id": str(cats["veg"]), "name": "Relative URL", "price": "50.00", "image_url": "/relative/path.jpg"},
        {"category_id": str(cats["veg"]), "name": "Missing Host URL", "price": "50.00", "image_url": "https://"},
        {"category_id": str(cats["veg"]), "name": "Long URL", "price": "50.00", "image_url": "https://example.com/" + "a" * 500},
        {"category_id": str(cats["veg"]), "name": "Bool Prep", "price": "50.00", "preparation_time_minutes": True},
        {"category_id": str(cats["veg"]), "name": "Zero Prep", "price": "50.00", "preparation_time_minutes": 0},
        {"category_id": str(cats["veg"]), "name": "Over Prep", "price": "50.00", "preparation_time_minutes": 1441},
        {"category_id": str(cats["veg"]), "name": "Injected Provider", "price": "50.00", "provider_id": str(uuid.uuid4())},
        {"category_id": str(cats["veg"]), "name": "Extra Field", "price": "50.00", "discount": "10"},
    ]
    for bad in invalid_creates:
        res = pg_client.post("/api/v1/meals", headers=headers, json=bad)
        assert res.status_code == 422, f"Expected 422 for {bad}, got {res.status_code}"

    # Validation errors on PATCH (empty body, explicit nulls on required fields, extra/ownership fields)
    invalid_patches = [
        {},
        {"category_id": None},
        {"name": None},
        {"name": "   "},
        {"price": None},
        {"price": "0.00"},
        {"price": "12.345"},
        {"is_available": None},
        {"image_url": "not-a-url"},
        {"preparation_time_minutes": True},
        {"preparation_time_minutes": 0},
        {"preparation_time_minutes": 1500},
        {"provider_id": str(uuid.uuid4())},
        {"id": str(uuid.uuid4())},
        {"unknown": 123},
    ]
    for bad in invalid_patches:
        res = pg_client.patch(f"/api/v1/meals/{meal_id}", headers=headers, json=bad)
        assert res.status_code == 422, f"Expected 422 for patch {bad}, got {res.status_code}"

    # Invalid meal_id path parameter returns 422
    assert pg_client.get("/api/v1/meals/not-a-uuid", headers=headers).status_code == 422
    assert (
        pg_client.patch(
            "/api/v1/meals/not-a-uuid", headers=headers, json={"price": "10.00"}
        ).status_code
        == 422
    )
    assert pg_client.delete("/api/v1/meals/not-a-uuid", headers=headers).status_code == 422

    # Valid Numeric(10, 2) and prep-time boundaries succeed
    min_boundary = pg_client.post(
        "/api/v1/meals",
        headers=headers,
        json={
            "category_id": str(cats["veg"]),
            "name": "Min Boundary Meal",
            "price": "0.01",
            "preparation_time_minutes": 1,
        },
    )
    assert min_boundary.status_code == 201
    assert Decimal(min_boundary.json()["price"]) == Decimal("0.01")

    max_boundary = pg_client.post(
        "/api/v1/meals",
        headers=headers,
        json={
            "category_id": str(cats["veg"]),
            "name": "Max Boundary Meal",
            "price": "99999999.99",
            "preparation_time_minutes": 1440,
        },
    )
    assert max_boundary.status_code == 201
    assert Decimal(max_boundary.json()["price"]) == Decimal("99999999.99")

    # Updating non-category fields remains allowed even if the meal's current category is deactivated
    with pg_session_factory() as db:
        cat_row = db.get(MealCategory, cats["south"])
        assert cat_row is not None
        cat_row.is_active = False
        db.commit()

    keep_cat_patch = pg_client.patch(
        f"/api/v1/meals/{meal_id}",
        headers=headers,
        json={"price": "240.00"},
    )
    assert keep_cat_patch.status_code == 200
    assert Decimal(keep_cat_patch.json()["price"]) == Decimal("240.00")


def test_cross_provider_isolation_and_delete_behaviour(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
) -> None:
    cats = _seed_categories(pg_session_factory)
    _, token_1 = _register_provider(
        pg_client, email="owner@example.com", phone="+919811111111", business_name="Owner Kitchen"
    )
    _, token_2 = _register_provider(
        pg_client, email="other@example.com", phone="+919822222222", business_name="Other Kitchen"
    )
    h1 = {"Authorization": f"Bearer {token_1}"}
    h2 = {"Authorization": f"Bearer {token_2}"}

    meal = pg_client.post(
        "/api/v1/meals",
        headers=h1,
        json={"category_id": str(cats["veg"]), "name": "Owner Meal", "price": "150.00"},
    ).json()
    meal_id = meal["id"]

    # Owner can fetch
    own_get = pg_client.get(f"/api/v1/meals/{meal_id}", headers=h1)
    assert own_get.status_code == 200
    assert own_get.json()["id"] == meal_id

    # Another provider gets 404 MEAL_NOT_FOUND on GET, PATCH, DELETE
    for method, kwargs in [
        ("GET", {}),
        ("PATCH", {"json": {"price": "99.00"}}),
        ("DELETE", {}),
    ]:
        res = pg_client.request(method, f"/api/v1/meals/{meal_id}", headers=h2, **kwargs)
        assert res.status_code == 404
        assert res.json()["error"]["code"] == "MEAL_NOT_FOUND"

    # Meal remains unchanged in DB
    with pg_session_factory() as db:
        row = db.get(Meal, uuid.UUID(meal_id))
        assert row is not None
        assert row.price == Decimal("150.00")

    # Owner deletes meal -> 204 empty response
    del_res = pg_client.delete(f"/api/v1/meals/{meal_id}", headers=h1)
    assert del_res.status_code == 204
    assert del_res.content == b""

    # Deleted meal returns 404 on subsequent GET / PATCH / DELETE
    assert pg_client.get(f"/api/v1/meals/{meal_id}", headers=h1).status_code == 404
    assert pg_client.patch(f"/api/v1/meals/{meal_id}", headers=h1, json={"price": "100.00"}).status_code == 404
    assert pg_client.delete(f"/api/v1/meals/{meal_id}", headers=h1).status_code == 404


def test_meal_endpoints_enforce_auth_roles_and_inactive_provider_restrictions(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
) -> None:
    cats = _seed_categories(pg_session_factory)
    sample_id = str(uuid.uuid4())
    valid_body = {"category_id": str(cats["veg"]), "name": "Test Meal", "price": "100.00"}

    # Unauthenticated -> 401 with Bearer challenge
    for method, path, kwargs in [
        ("POST", "/api/v1/meals", {"json": valid_body}),
        ("GET", "/api/v1/meals/mine", {}),
        ("GET", f"/api/v1/meals/{sample_id}", {}),
        ("PATCH", f"/api/v1/meals/{sample_id}", {"json": {"price": "120.00"}}),
        ("DELETE", f"/api/v1/meals/{sample_id}", {}),
    ]:
        res = pg_client.request(method, path, **kwargs)
        assert res.status_code == 401
        assert res.headers.get("WWW-Authenticate") == "Bearer"

    # Customer -> 403
    cust_res = pg_client.post(
        "/api/v1/auth/register/customer",
        json={"full_name": "Cust", "email": "cust@example.com", "password": "CustomerPass1"},
    )
    cust_headers = {"Authorization": f"Bearer {cust_res.json()['tokens']['access_token']}"}
    assert pg_client.post("/api/v1/meals", headers=cust_headers, json=valid_body).status_code == 403
    assert pg_client.get("/api/v1/meals/mine", headers=cust_headers).status_code == 403

    # Admin -> 403
    with pg_session_factory() as db:
        db.add(
            User(
                full_name="Admin User",
                email="admin@example.com",
                password_hash=hash_password("AdminPass123"),
                role=UserRole.ADMIN.value,
                status=UserStatus.ACTIVE.value,
            )
        )
        db.commit()
    admin_login = pg_client.post(
        "/api/v1/auth/login", json={"email": "admin@example.com", "password": "AdminPass123"}
    )
    admin_headers = {"Authorization": f"Bearer {admin_login.json()['tokens']['access_token']}"}
    assert pg_client.post("/api/v1/meals", headers=admin_headers, json=valid_body).status_code == 403
    assert pg_client.get("/api/v1/meals/mine", headers=admin_headers).status_code == 403

    # Inactive provider (pending, suspended, deactivated) -> 403
    reg, prov_token = _register_provider(pg_client)
    prov_headers = {"Authorization": f"Bearer {prov_token}"}
    prov_user_id = uuid.UUID(reg["user"]["id"])

    for bad_status in (
        UserStatus.PENDING.value,
        UserStatus.SUSPENDED.value,
        UserStatus.DEACTIVATED.value,
    ):
        with pg_session_factory() as db:
            user = db.get(User, prov_user_id)
            assert user is not None
            user.status = bad_status
            db.commit()

        res_create = pg_client.post("/api/v1/meals", headers=prov_headers, json=valid_body)
        res_list = pg_client.get("/api/v1/meals/mine", headers=prov_headers)
        assert res_create.status_code == 403
        assert res_create.json()["error"]["code"] == "ACCOUNT_INACTIVE"
        assert res_list.status_code == 403
        assert res_list.json()["error"]["code"] == "ACCOUNT_INACTIVE"

    # Reactivate user without ProviderProfile -> 404
    with pg_session_factory() as db:
        user = db.get(User, prov_user_id)
        assert user is not None
        user.status = UserStatus.ACTIVE.value
        profile = db.scalar(select(ProviderProfile).where(ProviderProfile.user_id == user.id))
        assert profile is not None
        db.delete(profile)
        db.commit()

    missing_res = pg_client.get("/api/v1/meals/mine", headers=prov_headers)
    assert missing_res.status_code == 404
    assert missing_res.json()["error"]["code"] == "PROVIDER_PROFILE_NOT_FOUND"


def test_postgres_integrity_error_diagnostic_mapping_and_rollback(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from sqlalchemy.exc import IntegrityError
    from app.services import meal_service

    cats = _seed_categories(pg_session_factory)
    _, token = _register_provider(pg_client)
    headers = {"Authorization": f"Bearer {token}"}

    first = pg_client.post(
        "/api/v1/meals",
        headers=headers,
        json={"category_id": str(cats["veg"]), "name": "Diagnostic Thali", "price": "150.00"},
    )
    assert first.status_code == 201
    meal_id = first.json()["id"]

    # 1. Real PostgreSQL uq_meals_provider_id_name violation (bypassing pre-check select)
    orig_scalar = Session.scalar

    def bypass_duplicate_select(self, statement, *args, **kwargs):
        sql_text = str(statement)
        if "FROM meals" in sql_text and "meals.name =" in sql_text:
            return None
        return orig_scalar(self, statement, *args, **kwargs)

    monkeypatch.setattr(Session, "scalar", bypass_duplicate_select)
    dup_db_res = pg_client.post(
        "/api/v1/meals",
        headers=headers,
        json={"category_id": str(cats["veg"]), "name": "Diagnostic Thali", "price": "160.00"},
    )
    monkeypatch.undo()
    assert dup_db_res.status_code == 409
    assert dup_db_res.json()["error"]["code"] == "MEAL_ALREADY_EXISTS"

    # 2. Real PostgreSQL fk_meals_category_id_meal_categories violation
    monkeypatch.setattr(meal_service, "_validate_active_category", lambda db, cid: None)
    fk_db_res = pg_client.post(
        "/api/v1/meals",
        headers=headers,
        json={"category_id": str(uuid.uuid4()), "name": "FK Viol Meal", "price": "160.00"},
    )
    monkeypatch.undo()
    assert fk_db_res.status_code == 404
    assert fk_db_res.json()["error"]["code"] == "CATEGORY_NOT_FOUND"

    # 3. Unrelated IntegrityError on write (e.g. pk_meals) must NOT map to duplicate meal or missing category
    real_commit = Session.commit

    def raise_unrelated_write_integrity(self):
        fake_orig = SimpleNamespace(
            sqlstate="23505",
            diag=SimpleNamespace(constraint_name="pk_meals", table_name="meals"),
        )
        raise IntegrityError("INSERT INTO meals ...", {}, fake_orig)

    monkeypatch.setattr(Session, "commit", raise_unrelated_write_integrity)
    unrelated_write = pg_client.post(
        "/api/v1/meals",
        headers=headers,
        json={"category_id": str(cats["veg"]), "name": "Unrelated Error Meal", "price": "120.00"},
    )
    monkeypatch.setattr(Session, "commit", real_commit)
    assert unrelated_write.status_code == 500
    assert unrelated_write.json()["error"]["code"] == "INTERNAL_SERVER_ERROR"
    with pg_session_factory() as db:
        assert db.scalar(select(Meal).where(Meal.name == "Unrelated Error Meal")) is None

    # 4. Unrelated IntegrityError on DELETE must NOT map to 409 MEAL_IN_USE
    def raise_unrelated_delete_integrity(self):
        fake_orig = SimpleNamespace(
            sqlstate="23514",
            diag=SimpleNamespace(constraint_name="ck_unrelated", table_name="meals"),
        )
        raise IntegrityError("DELETE FROM meals ...", {}, fake_orig)

    monkeypatch.setattr(Session, "commit", raise_unrelated_delete_integrity)
    unrelated_del = pg_client.delete(f"/api/v1/meals/{meal_id}", headers=headers)
    monkeypatch.setattr(Session, "commit", real_commit)
    assert unrelated_del.status_code == 500
    assert unrelated_del.json()["error"]["code"] == "INTERNAL_SERVER_ERROR"

    # 5. Referencing FK violation (sqlstate=23503 from another table) on DELETE maps to 409 MEAL_IN_USE
    def raise_referencing_fk_delete(self):
        fake_orig = SimpleNamespace(
            sqlstate="23503",
            diag=SimpleNamespace(
                constraint_name="fk_order_items_meal_id_meals",
                table_name="order_items",
            ),
        )
        raise IntegrityError("DELETE FROM meals ...", {}, fake_orig)

    monkeypatch.setattr(Session, "commit", raise_referencing_fk_delete)
    fk_del = pg_client.delete(f"/api/v1/meals/{meal_id}", headers=headers)
    monkeypatch.setattr(Session, "commit", real_commit)
    assert fk_del.status_code == 409
    assert fk_del.json()["error"]["code"] == "MEAL_IN_USE"

    # Meal still exists because failed deletes rolled back cleanly
    with pg_session_factory() as db:
        assert db.get(Meal, uuid.UUID(meal_id)) is not None
