"""PostgreSQL integration tests for provider profile endpoints."""

from collections.abc import Generator
from decimal import Decimal
import os
from pathlib import Path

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
from app.models import ProviderProfile, User, UserRole, UserStatus

BACKEND_DIR = Path(__file__).resolve().parent.parent
TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL is not set; PostgreSQL provider tests require an isolated PostgreSQL database.",
)


def _alembic_config(database_url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return cfg


@pytest.fixture(scope="module")
def provider_pg_engine() -> Generator[Engine, None, None]:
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
    provider_pg_engine: Engine,
) -> Generator[sessionmaker[Session], None, None]:
    """Provide a sessionmaker and truncate tables after each test."""
    factory = sessionmaker(
        bind=provider_pg_engine,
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


def _register_provider(client: TestClient, **overrides) -> tuple[dict, str]:
    payload = {
        "full_name": "Annapurna Devi",
        "email": "kitchen@example.com",
        "password": "KitchenPass123",
        "phone_number": "+919811112222",
        "business_name": "Annapurna Home Kitchen",
        "description": "Homestyle vegetarian tiffins",
        "contact_email": "orders@annapurna.example.com",
        "contact_phone": "+91 98111-12222",
        "address_line_1": "42 Indiranagar 2nd Stage",
        "address_line_2": "Near Metro Station",
        "city": "Bengaluru",
        "state": "Karnataka",
        "postal_code": "560038",
    }
    payload.update(overrides)
    res = client.post("/api/v1/auth/register/provider", json=payload)
    assert res.status_code == 201
    body = res.json()
    return body, body["tokens"]["access_token"]


def test_get_and_patch_own_provider_profile_and_clear_nullables(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
) -> None:
    reg_body, token = _register_provider(pg_client)
    provider_id = reg_body["provider_profile"]["id"]
    headers = {"Authorization": f"Bearer {token}"}

    # Fetch own profile
    get_res = pg_client.get("/api/v1/providers/me", headers=headers)
    assert get_res.status_code == 200
    profile_json = get_res.json()
    assert profile_json["id"] == provider_id
    assert profile_json["business_name"] == "Annapurna Home Kitchen"
    assert profile_json["contact_phone"] == "+919811112222"
    assert profile_json["verification_status"] == "pending"
    assert "user_id" not in profile_json

    # Partial update persists in PostgreSQL
    patch_res = pg_client.patch(
        "/api/v1/providers/me",
        headers=headers,
        json={
            "business_name": "  Annapurna Gourmet Tiffins  ",
            "contact_phone": "+91 99001-12233",
            "contact_email": "  HELLO@Annapurna.Example.COM ",
            "city": " Mysuru ",
        },
    )
    assert patch_res.status_code == 200
    updated = patch_res.json()
    assert updated["business_name"] == "Annapurna Gourmet Tiffins"
    assert updated["contact_phone"] == "+919900112233"
    assert updated["contact_email"] == "hello@annapurna.example.com"
    assert updated["city"] == "Mysuru"
    assert updated["state"] == "Karnataka"
    assert updated["verification_status"] == "pending"

    with pg_session_factory() as db:
        row = db.scalar(select(ProviderProfile).where(ProviderProfile.id == provider_id))
        assert row is not None
        assert row.business_name == "Annapurna Gourmet Tiffins"
        assert row.contact_phone == "+919900112233"
        assert row.city == "Mysuru"

    # Clear nullable fields via explicit null and blank optional text
    clear_res = pg_client.patch(
        "/api/v1/providers/me",
        headers=headers,
        json={
            "description": None,
            "contact_email": None,
            "address_line_2": "   ",
        },
    )
    assert clear_res.status_code == 200
    cleared = clear_res.json()
    assert cleared["description"] is None
    assert cleared["contact_email"] is None
    assert cleared["address_line_2"] is None


def test_provider_coordinate_validation_rules(
    pg_client: TestClient,
) -> None:
    _, token = _register_provider(pg_client)
    headers = {"Authorization": f"Bearer {token}"}

    # Setting only one coordinate when neither exists is rejected
    only_lat = pg_client.patch(
        "/api/v1/providers/me",
        headers=headers,
        json={"latitude": "12.978369"},
    )
    assert only_lat.status_code == 400
    assert only_lat.json()["error"]["code"] == "INVALID_COORDINATES"

    # Setting both valid coordinates succeeds
    both_res = pg_client.patch(
        "/api/v1/providers/me",
        headers=headers,
        json={"latitude": "12.978369", "longitude": "77.640836"},
    )
    assert both_res.status_code == 200
    assert Decimal(both_res.json()["latitude"]) == Decimal("12.978369")
    assert Decimal(both_res.json()["longitude"]) == Decimal("77.640836")

    # Updating only one coordinate when the other already exists succeeds
    update_one = pg_client.patch(
        "/api/v1/providers/me",
        headers=headers,
        json={"latitude": "12.980000"},
    )
    assert update_one.status_code == 200
    assert Decimal(update_one.json()["latitude"]) == Decimal("12.980000")
    assert Decimal(update_one.json()["longitude"]) == Decimal("77.640836")

    # Clearing one coordinate while the other remains is rejected
    clear_one = pg_client.patch(
        "/api/v1/providers/me",
        headers=headers,
        json={"longitude": None},
    )
    assert clear_one.status_code == 400
    assert clear_one.json()["error"]["code"] == "INVALID_COORDINATES"

    # Clearing both coordinates together succeeds
    clear_both = pg_client.patch(
        "/api/v1/providers/me",
        headers=headers,
        json={"latitude": None, "longitude": None},
    )
    assert clear_both.status_code == 200
    assert clear_both.json()["latitude"] is None
    assert clear_both.json()["longitude"] is None

    # Out-of-range coordinates rejected with 422
    assert (
        pg_client.patch(
            "/api/v1/providers/me",
            headers=headers,
            json={"latitude": "91.0", "longitude": "77.0"},
        ).status_code
        == 422
    )
    assert (
        pg_client.patch(
            "/api/v1/providers/me",
            headers=headers,
            json={"latitude": "12.0", "longitude": "-181.0"},
        ).status_code
        == 422
    )

    # Boundary 6-decimal-place coordinates succeed
    boundary_res = pg_client.patch(
        "/api/v1/providers/me",
        headers=headers,
        json={"latitude": "-90.000000", "longitude": "180.000000"},
    )
    assert boundary_res.status_code == 200
    assert Decimal(boundary_res.json()["latitude"]) == Decimal("-90.000000")
    assert Decimal(boundary_res.json()["longitude"]) == Decimal("180.000000")

    # Excessive decimal precision (>6 decimal places) rejected with 422
    excessive_lat = pg_client.patch(
        "/api/v1/providers/me",
        headers=headers,
        json={"latitude": "12.9783691", "longitude": "77.640836"},
    )
    assert excessive_lat.status_code == 422
    assert excessive_lat.json()["error"]["code"] == "VALIDATION_ERROR"

    excessive_lon = pg_client.patch(
        "/api/v1/providers/me",
        headers=headers,
        json={"latitude": 12.978369, "longitude": 77.6408361},
    )
    assert excessive_lon.status_code == 422
    assert excessive_lon.json()["error"]["code"] == "VALIDATION_ERROR"


def test_provider_patch_rejects_invalid_inputs_empty_body_nulls_and_immutable_fields(
    pg_client: TestClient,
) -> None:
    _, token = _register_provider(pg_client)
    headers = {"Authorization": f"Bearer {token}"}

    # Empty PATCH rejected
    empty_res = pg_client.patch("/api/v1/providers/me", headers=headers, json={})
    assert empty_res.status_code == 422
    assert empty_res.json()["error"]["code"] == "VALIDATION_ERROR"

    # Blank strings, invalid email, invalid phone
    invalid_payloads = [
        {"business_name": "   "},
        {"address_line_1": "  ab  "},
        {"city": "   "},
        {"state": " "},
        {"postal_code": "   "},
        {"contact_email": "not-an-email"},
        {"contact_phone": "12345"},
        {"contact_phone": "abc-1234567"},
        # Explicit null on non-nullable fields
        {"business_name": None},
        {"contact_phone": None},
        {"address_line_1": None},
        {"city": None},
        {"state": None},
        {"postal_code": None},
        # Extra / immutable fields rejected (extra="forbid")
        {"verification_status": "verified"},
        {"role": "admin"},
        {"status": "suspended"},
        {"user_id": "00000000-0000-0000-0000-000000000001"},
        {"id": "00000000-0000-0000-0000-000000000001"},
        {"unknown_field": "value"},
    ]
    for payload in invalid_payloads:
        res = pg_client.patch("/api/v1/providers/me", headers=headers, json=payload)
        assert res.status_code == 422, f"Expected 422 for payload={payload}, got {res.status_code}"


def test_provider_endpoints_enforce_auth_roles_status_and_missing_profile(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
) -> None:
    # Unauthenticated requests -> 401 with Bearer challenge
    unauth_get = pg_client.get("/api/v1/providers/me")
    unauth_patch = pg_client.patch("/api/v1/providers/me", json={"city": "Pune"})
    assert unauth_get.status_code == 401
    assert unauth_get.headers.get("WWW-Authenticate") == "Bearer"
    assert unauth_patch.status_code == 401
    assert unauth_patch.headers.get("WWW-Authenticate") == "Bearer"

    # Customer -> 403
    cust_res = pg_client.post(
        "/api/v1/auth/register/customer",
        json={
            "full_name": "Customer One",
            "email": "cust1@example.com",
            "password": "CustomerPass1",
        },
    )
    cust_headers = {"Authorization": f"Bearer {cust_res.json()['tokens']['access_token']}"}
    assert pg_client.get("/api/v1/providers/me", headers=cust_headers).status_code == 403
    assert (
        pg_client.patch(
            "/api/v1/providers/me", headers=cust_headers, json={"city": "Pune"}
        ).status_code
        == 403
    )

    # Admin -> 403 (provider-only endpoints)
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
    admin_headers = {
        "Authorization": f"Bearer {admin_login.json()['tokens']['access_token']}"
    }
    assert pg_client.get("/api/v1/providers/me", headers=admin_headers).status_code == 403
    assert (
        pg_client.patch(
            "/api/v1/providers/me", headers=admin_headers, json={"city": "Pune"}
        ).status_code
        == 403
    )

    # Inactive provider (pending, suspended, deactivated) -> 403
    reg_body, prov_token = _register_provider(pg_client)
    prov_headers = {"Authorization": f"Bearer {prov_token}"}
    prov_user_id = reg_body["user"]["id"]

    for inactive_status in (
        UserStatus.PENDING.value,
        UserStatus.SUSPENDED.value,
        UserStatus.DEACTIVATED.value,
    ):
        with pg_session_factory() as db:
            user = db.get(User, prov_user_id)
            assert user is not None
            user.status = inactive_status
            db.commit()

        res_get = pg_client.get("/api/v1/providers/me", headers=prov_headers)
        res_patch = pg_client.patch(
            "/api/v1/providers/me", headers=prov_headers, json={"city": "Pune"}
        )
        assert res_get.status_code == 403
        assert res_get.json()["error"]["code"] == "ACCOUNT_INACTIVE"
        assert res_patch.status_code == 403
        assert res_patch.json()["error"]["code"] == "ACCOUNT_INACTIVE"

    # Reactivate user but delete ProviderProfile -> 404 PROVIDER_PROFILE_NOT_FOUND
    with pg_session_factory() as db:
        user = db.get(User, prov_user_id)
        assert user is not None
        user.status = UserStatus.ACTIVE.value
        profile = db.scalar(
            select(ProviderProfile).where(ProviderProfile.user_id == user.id)
        )
        assert profile is not None
        db.delete(profile)
        db.commit()

    missing_get = pg_client.get("/api/v1/providers/me", headers=prov_headers)
    missing_patch = pg_client.patch(
        "/api/v1/providers/me", headers=prov_headers, json={"city": "Pune"}
    )
    assert missing_get.status_code == 404
    assert missing_get.json()["error"]["code"] == "PROVIDER_PROFILE_NOT_FOUND"
    assert missing_patch.status_code == 404
    assert missing_patch.json()["error"]["code"] == "PROVIDER_PROFILE_NOT_FOUND"


def test_provider_rejects_refresh_token_and_rolls_back_on_db_error(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from sqlalchemy.exc import IntegrityError

    reg_body, _ = _register_provider(pg_client)
    refresh_token = reg_body["tokens"]["refresh_token"]
    access_token = reg_body["tokens"]["access_token"]
    provider_id = reg_body["provider_profile"]["id"]

    # Refresh token must never be accepted as a Bearer access token
    refresh_headers = {"Authorization": f"Bearer {refresh_token}"}
    assert pg_client.get("/api/v1/providers/me", headers=refresh_headers).status_code == 401
    assert (
        pg_client.patch(
            "/api/v1/providers/me", headers=refresh_headers, json={"city": "Pune"}
        ).status_code
        == 401
    )

    # DB IntegrityError during PATCH rolls back and preserves persisted state
    def failing_commit(self):
        raise IntegrityError(
            "UPDATE provider_profiles ...",
            {},
            SimpleNamespace(sqlstate="23514", diag=SimpleNamespace(constraint_name="ck_provider")),
        )

    monkeypatch.setattr(Session, "commit", failing_commit)
    err_res = pg_client.patch(
        "/api/v1/providers/me",
        headers={"Authorization": f"Bearer {access_token}"},
        json={"city": "ShouldNotPersist"},
    )
    monkeypatch.undo()
    assert err_res.status_code == 400
    assert err_res.json()["error"]["code"] == "INVALID_PROVIDER_UPDATE"

    with pg_session_factory() as db:
        row = db.scalar(select(ProviderProfile).where(ProviderProfile.id == provider_id))
        assert row is not None
        assert row.city == "Bengaluru"
