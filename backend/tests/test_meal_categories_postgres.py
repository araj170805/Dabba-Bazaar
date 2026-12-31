"""PostgreSQL integration tests for meal category listing endpoint."""

from collections.abc import Generator
import os
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.security import hash_password
from app.database.session import get_db
from app.main import create_application
from app.models import MealCategory, User, UserRole, UserStatus

BACKEND_DIR = Path(__file__).resolve().parent.parent
TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL is not set; PostgreSQL category tests require an isolated PostgreSQL database.",
)


def _alembic_config(database_url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return cfg


@pytest.fixture(scope="module")
def category_pg_engine() -> Generator[Engine, None, None]:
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
    category_pg_engine: Engine,
) -> Generator[sessionmaker[Session], None, None]:
    """Provide a sessionmaker and truncate tables after each test."""
    factory = sessionmaker(
        bind=category_pg_engine,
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


def _seed_categories(factory: sessionmaker[Session]) -> None:
    with factory() as db:
        db.add_all(
            [
                MealCategory(
                    name="South Indian",
                    slug="south-indian",
                    description="Idli, dosa, and sambar meals",
                    is_active=True,
                ),
                MealCategory(
                    name="Archived Specials",
                    slug="archived-specials",
                    description="Should not appear",
                    is_active=False,
                ),
                MealCategory(
                    name="Bengali Homestyle",
                    slug="bengali-homestyle",
                    description=None,
                    is_active=True,
                ),
                MealCategory(
                    name="North Indian Veg",
                    slug="north-indian-veg",
                    description="Roti, dal, and sabzi thalis",
                    is_active=True,
                ),
            ]
        )
        db.commit()


def test_customer_provider_and_admin_can_list_active_categories_alphabetically(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
) -> None:
    _seed_categories(pg_session_factory)

    # Customer
    cust_res = pg_client.post(
        "/api/v1/auth/register/customer",
        json={
            "full_name": "Customer User",
            "email": "cust@example.com",
            "password": "CustomerPass1",
        },
    )
    assert cust_res.status_code == 201
    cust_token = cust_res.json()["tokens"]["access_token"]

    # Provider
    prov_res = pg_client.post(
        "/api/v1/auth/register/provider",
        json={
            "full_name": "Provider User",
            "email": "prov@example.com",
            "password": "ProviderPass1",
            "phone_number": "+919811112222",
            "business_name": "Home Kitchen",
            "contact_phone": "+919811112222",
            "address_line_1": "42 Indiranagar",
            "city": "Bengaluru",
            "state": "Karnataka",
            "postal_code": "560038",
        },
    )
    assert prov_res.status_code == 201
    prov_token = prov_res.json()["tokens"]["access_token"]

    # Admin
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
        "/api/v1/auth/login",
        json={"email": "admin@example.com", "password": "AdminPass123"},
    )
    assert admin_login.status_code == 200
    admin_token = admin_login.json()["tokens"]["access_token"]

    expected_names = ["Bengali Homestyle", "North Indian Veg", "South Indian"]
    expected_slugs = ["bengali-homestyle", "north-indian-veg", "south-indian"]

    for token in (cust_token, prov_token, admin_token):
        res = pg_client.get(
            "/api/v1/meal-categories",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res.status_code == 200
        items = res.json()
        assert [item["name"] for item in items] == expected_names
        assert [item["slug"] for item in items] == expected_slugs
        for item in items:
            assert set(item.keys()) == {"id", "name", "slug", "description"}


def test_empty_category_table_returns_empty_list(pg_client: TestClient) -> None:
    cust_res = pg_client.post(
        "/api/v1/auth/register/customer",
        json={
            "full_name": "Empty Check User",
            "email": "empty@example.com",
            "password": "CustomerPass1",
        },
    )
    assert cust_res.status_code == 201
    token = cust_res.json()["tokens"]["access_token"]

    res = pg_client.get(
        "/api/v1/meal-categories",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.status_code == 200
    assert res.json() == []


def test_meal_categories_rejects_unauthenticated_and_inactive_users(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
) -> None:
    _seed_categories(pg_session_factory)

    # Unauthenticated -> 401 with Bearer challenge
    unauth = pg_client.get("/api/v1/meal-categories")
    assert unauth.status_code == 401
    assert unauth.headers.get("WWW-Authenticate") == "Bearer"

    reg = pg_client.post(
        "/api/v1/auth/register/customer",
        json={
            "full_name": "Status User",
            "email": "status@example.com",
            "password": "CustomerPass1",
        },
    )
    assert reg.status_code == 201
    user_id = reg.json()["user"]["id"]
    token = reg.json()["tokens"]["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Refresh token must be rejected with 401
    refresh_token = reg.json()["tokens"]["refresh_token"]
    refresh_res = pg_client.get(
        "/api/v1/meal-categories",
        headers={"Authorization": f"Bearer {refresh_token}"},
    )
    assert refresh_res.status_code == 401
    assert refresh_res.headers.get("WWW-Authenticate") == "Bearer"

    # Pending, suspended, and deactivated users are rejected with 403
    for inactive_status in (
        UserStatus.PENDING.value,
        UserStatus.SUSPENDED.value,
        UserStatus.DEACTIVATED.value,
    ):
        with pg_session_factory() as db:
            user = db.get(User, user_id)
            assert user is not None
            user.status = inactive_status
            db.commit()

        res = pg_client.get("/api/v1/meal-categories", headers=headers)
        assert res.status_code == 403
        assert res.json()["error"]["code"] == "ACCOUNT_INACTIVE"
