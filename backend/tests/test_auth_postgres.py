"""PostgreSQL integration tests for auth flows, RBAC, concurrency, and rollbacks."""

from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import uuid

from alembic import command
from alembic.config import Config
from fastapi import APIRouter, Depends
from fastapi.testclient import TestClient
import jwt
import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.api.dependencies.auth import (
    ensure_resource_ownership,
    get_current_active_user,
    get_current_provider_profile,
    require_admin,
    require_customer,
    require_provider,
)
from app.core.config import Settings, get_settings
from app.core.security import hash_password
from app.database.session import get_db
from app.main import create_application
from app.models import (
    ProviderProfile,
    RefreshToken,
    User,
    UserRole,
    UserStatus,
)

BACKEND_DIR = Path(__file__).resolve().parent.parent
TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL is not set; PostgreSQL auth integration tests require an isolated PostgreSQL database.",
)


def _alembic_config(database_url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return cfg


@pytest.fixture(scope="module")
def auth_pg_engine() -> Generator[Engine, None, None]:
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
        engine = create_engine(TEST_DATABASE_URL, pool_pre_ping=True, pool_size=10)
        yield engine
        engine.dispose()
    finally:
        if prev_db is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = prev_db
        get_settings.cache_clear()


@pytest.fixture
def pg_session_factory(auth_pg_engine: Engine) -> Generator[sessionmaker[Session], None, None]:
    """Provide a thread-safe sessionmaker and truncate tables after each test."""
    factory = sessionmaker(
        bind=auth_pg_engine,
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
    """FastAPI TestClient backed by isolated PostgreSQL sessions and RBAC probe routes."""
    app = create_application(settings=test_settings)

    probe = APIRouter(prefix="/_test-rbac")

    @probe.get("/customer")
    def customer_only(user: User = Depends(require_customer)) -> dict[str, str]:
        return {"id": str(user.id), "role": user.role}

    @probe.get("/provider")
    def provider_only(
        user: User = Depends(require_provider),
        profile: ProviderProfile = Depends(get_current_provider_profile),
    ) -> dict[str, str]:
        return {"id": str(user.id), "provider_id": str(profile.id)}

    @probe.get("/admin")
    def admin_only(user: User = Depends(require_admin)) -> dict[str, str]:
        return {"id": str(user.id), "role": user.role}

    @probe.get("/resources/{owner_id}")
    def ownership_check(
        owner_id: uuid.UUID,
        user: User = Depends(get_current_active_user),
    ) -> dict[str, str]:
        ensure_resource_ownership(owner_id, user)
        return {"owner_id": str(owner_id)}

    app.include_router(probe)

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


def _provider_payload(
    email: str = "kitchen@example.com",
    password: str = "KitchenPass123",
    **overrides,
) -> dict:
    data = {
        "full_name": "Annapurna Devi",
        "email": email,
        "password": password,
        "phone_number": "+919811112222",
        "business_name": "Annapurna Home Kitchen",
        "description": "Homestyle tiffins",
        "contact_email": "orders@annapurna.example.com",
        "contact_phone": "+919811112222",
        "address_line_1": "42 Indiranagar",
        "city": "Bengaluru",
        "state": "Karnataka",
        "postal_code": "560038",
    }
    data.update(overrides)
    return data


def test_customer_registration_normalizes_email_and_persists_hashed_tokens(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
) -> None:
    res = pg_client.post(
        "/api/v1/auth/register/customer",
        json={
            "full_name": "  Asha Rao  ",
            "email": "  Asha.Rao@Example.COM ",
            "password": "MyPassword1",
            "phone_number": "+91 98765-43210",
        },
    )
    assert res.status_code == 201
    body = res.json()
    assert body["user"]["full_name"] == "Asha Rao"
    assert body["user"]["email"] == "asha.rao@example.com"
    assert body["user"]["phone_number"] == "+919876543210"
    assert body["user"]["role"] == "customer"
    assert body["user"]["status"] == "active"
    assert "password_hash" not in body["user"]
    assert body["provider_profile"] is None
    assert body["tokens"]["token_type"] == "bearer"

    raw_refresh = body["tokens"]["refresh_token"]
    with pg_session_factory() as db:
        user = db.scalar(select(User).where(User.email == "asha.rao@example.com"))
        assert user is not None
        assert user.password_hash is not None
        assert user.password_hash.startswith("$argon2id$")
        assert db.scalar(select(ProviderProfile).where(ProviderProfile.user_id == user.id)) is None
        token_row = db.scalar(select(RefreshToken).where(RefreshToken.user_id == user.id))
        assert token_row is not None
        assert token_row.token_hash != raw_refresh
        assert len(token_row.token_hash) == 64

    # Case-insensitive duplicate email must be rejected
    dup_res = pg_client.post(
        "/api/v1/auth/register/customer",
        json={
            "full_name": "Asha Two",
            "email": "ASHA.RAO@example.com",
            "password": "MyPassword1",
        },
    )
    assert dup_res.status_code == 409
    assert dup_res.json()["error"]["code"] == "EMAIL_ALREADY_EXISTS"


def test_registration_validation_and_rejects_admin_escalation(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
) -> None:
    # Reject admin role or status injection
    admin_attempt = pg_client.post(
        "/api/v1/auth/register/customer",
        json={
            "full_name": "Attacker",
            "email": "attacker@example.com",
            "password": "StrongPass1",
            "role": "admin",
        },
    )
    assert admin_attempt.status_code == 422

    # Invalid email, weak password, missing fields, oversized password
    for bad_payload in [
        {"full_name": "Asha", "email": "not-an-email", "password": "StrongPass1"},
        {"full_name": "Asha", "email": "a@example.com", "password": "short1"},
        {"full_name": "Asha", "email": "a@example.com", "password": "onlyletters"},
        {"full_name": "Asha", "email": "a@example.com", "password": "12345678"},
        {"full_name": "Asha", "email": "a@example.com", "password": "A1" * 70},
        {"email": "a@example.com", "password": "StrongPass1"},
    ]:
        res = pg_client.post("/api/v1/auth/register/customer", json=bad_payload)
        assert res.status_code == 422

    with pg_session_factory() as db:
        assert db.scalars(select(User)).all() == []


def test_provider_registration_is_atomic_and_rolls_back_on_profile_failure(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Success path creates both User and ProviderProfile
    res = pg_client.post("/api/v1/auth/register/provider", json=_provider_payload())
    assert res.status_code == 201
    body = res.json()
    assert body["user"]["role"] == "provider"
    assert body["provider_profile"]["business_name"] == "Annapurna Home Kitchen"
    assert body["provider_profile"]["verification_status"] == "pending"

    # Simulate failure when creating ProviderProfile to verify User rollback
    from app.services import auth_service

    class ExplodingProfile:
        def __init__(self, **kwargs):
            raise RuntimeError("Simulated profile failure")

    monkeypatch.setattr(auth_service, "ProviderProfile", ExplodingProfile)

    fail_res = pg_client.post(
        "/api/v1/auth/register/provider",
        json=_provider_payload(
            email="rollback@example.com",
            phone_number="+919800009999",
            contact_phone="+919800009999",
        ),
    )
    assert fail_res.status_code == 500

    with pg_session_factory() as db:
        rolled_back = db.scalar(select(User).where(User.email == "rollback@example.com"))
        assert rolled_back is None


def test_concurrent_duplicate_registration_race_returns_single_201_and_409(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
) -> None:
    def attempt_register(email: str) -> int:
        resp = pg_client.post(
            "/api/v1/auth/register/customer",
            json={
                "full_name": "Race User",
                "email": email,
                "password": "RacePassword1",
            },
        )
        return resp.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(
            pool.map(attempt_register, ["race@example.com", "RACE@example.com"])
        )

    assert sorted(statuses) == [201, 409]
    with pg_session_factory() as db:
        users = db.scalars(select(User).where(User.email == "race@example.com")).all()
        assert len(users) == 1


def test_login_policy_updates_last_login_and_blocks_inactive_accounts(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
) -> None:
    reg = pg_client.post(
        "/api/v1/auth/register/customer",
        json={
            "full_name": "Login User",
            "email": "login@example.com",
            "password": "LoginPass123",
        },
    )
    assert reg.status_code == 201
    assert reg.json()["user"]["last_login_at"] is None

    # Wrong password & unknown email share identical generic 401
    wrong_pw = pg_client.post(
        "/api/v1/auth/login",
        json={"email": "login@example.com", "password": "WrongPassword1"},
    )
    unknown_email = pg_client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@example.com", "password": "WrongPassword1"},
    )
    assert wrong_pw.status_code == 401
    assert unknown_email.status_code == 401
    assert wrong_pw.headers.get("WWW-Authenticate") == "Bearer"
    assert wrong_pw.json()["error"]["code"] == unknown_email.json()["error"]["code"]
    assert wrong_pw.json()["error"]["message"] == unknown_email.json()["error"]["message"]

    # Missing credentials / malformed login
    assert pg_client.post("/api/v1/auth/login", json={"email": "login@example.com"}).status_code == 422

    # Valid login with mixed-case email updates last_login_at
    ok = pg_client.post(
        "/api/v1/auth/login",
        json={"email": "  LOGIN@Example.com ", "password": "LoginPass123"},
    )
    assert ok.status_code == 200
    assert ok.json()["user"]["last_login_at"] is not None

    # Pending, suspended, and deactivated accounts must be blocked
    for status_value in (
        UserStatus.PENDING.value,
        UserStatus.SUSPENDED.value,
        UserStatus.DEACTIVATED.value,
    ):
        with pg_session_factory() as db:
            user = db.scalar(select(User).where(User.email == "login@example.com"))
            assert user is not None
            user.status = status_value
            db.commit()

        blocked = pg_client.post(
            "/api/v1/auth/login",
            json={"email": "login@example.com", "password": "LoginPass123"},
        )
        assert blocked.status_code == 403
        assert blocked.json()["error"]["code"] == "ACCOUNT_INACTIVE"


def test_refresh_rotation_reuse_detection_logout_and_concurrent_refresh(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
    test_settings: Settings,
) -> None:
    reg = pg_client.post(
        "/api/v1/auth/register/customer",
        json={
            "full_name": "Token User",
            "email": "tokens@example.com",
            "password": "TokenPass123",
        },
    )
    assert reg.status_code == 201
    access_1 = reg.json()["tokens"]["access_token"]
    refresh_1 = reg.json()["tokens"]["refresh_token"]

    # Access token cannot be used on /refresh
    wrong_type = pg_client.post("/api/v1/auth/refresh", json={"refresh_token": access_1})
    assert wrong_type.status_code == 401

    # Expired refresh token rejected
    assert test_settings.JWT_SECRET_KEY is not None
    past = datetime.now(timezone.utc) - timedelta(days=1)
    expired_refresh = jwt.encode(
        {
            "sub": reg.json()["user"]["id"],
            "type": "refresh",
            "jti": str(uuid.uuid4()),
            "iat": int((past - timedelta(days=1)).timestamp()),
            "exp": int(past.timestamp()),
        },
        test_settings.JWT_SECRET_KEY,
        algorithm="HS256",
    )
    assert pg_client.post("/api/v1/auth/refresh", json={"refresh_token": expired_refresh}).status_code == 401

    # Rotate refresh_1 -> refresh_2
    rot_res = pg_client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_1})
    assert rot_res.status_code == 200
    refresh_2 = rot_res.json()["refresh_token"]
    assert refresh_2 != refresh_1

    # Reusing revoked refresh_1 fails AND revokes family (refresh_2 becomes unusable too!)
    reuse_res = pg_client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_1})
    assert reuse_res.status_code == 401
    assert reuse_res.json()["error"]["code"] == "TOKEN_REVOKED"

    family_revoked_res = pg_client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_2})
    assert family_revoked_res.status_code == 401

    # New login -> test concurrent refresh race (only ONE request may succeed!)
    login_res = pg_client.post(
        "/api/v1/auth/login",
        json={"email": "tokens@example.com", "password": "TokenPass123"},
    )
    assert login_res.status_code == 200
    race_refresh = login_res.json()["tokens"]["refresh_token"]

    def call_refresh(_: int) -> int:
        r = pg_client.post("/api/v1/auth/refresh", json={"refresh_token": race_refresh})
        return r.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        race_statuses = list(pool.map(call_refresh, [1, 2]))
    assert sorted(race_statuses) == [200, 401]

    # Logout & repeated logout + refresh after logout
    login_res2 = pg_client.post(
        "/api/v1/auth/login",
        json={"email": "tokens@example.com", "password": "TokenPass123"},
    )
    logout_token = login_res2.json()["tokens"]["refresh_token"]

    out1 = pg_client.post("/api/v1/auth/logout", json={"refresh_token": logout_token})
    out2 = pg_client.post("/api/v1/auth/logout", json={"refresh_token": logout_token})
    assert out1.status_code == 200
    assert out2.status_code == 200

    after_logout = pg_client.post("/api/v1/auth/refresh", json={"refresh_token": logout_token})
    assert after_logout.status_code == 401


def test_failed_refresh_rotation_rolls_back_without_revoking_token(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reg = pg_client.post(
        "/api/v1/auth/register/customer",
        json={
            "full_name": "Rollback Refresh User",
            "email": "refresh-rollback@example.com",
            "password": "RefreshPass123",
        },
    )
    assert reg.status_code == 201
    refresh_token = reg.json()["tokens"]["refresh_token"]

    from app.services import auth_service

    def failing_issue(*args, **kwargs):
        raise RuntimeError("Simulated token issuance failure")

    monkeypatch.setattr(auth_service, "_issue_session_tokens", failing_issue)
    fail_res = pg_client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_token})
    assert fail_res.status_code == 500

    # Because transaction rolled back, original refresh token remains unrevoked
    monkeypatch.undo()
    ok_res = pg_client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_token})
    assert ok_res.status_code == 200


def test_me_and_rbac_and_dynamic_db_state_enforcement(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
) -> None:
    # Anonymous access returns 401 with Bearer challenge
    anon_me = pg_client.get("/api/v1/auth/me")
    assert anon_me.status_code == 401
    assert anon_me.headers.get("WWW-Authenticate") == "Bearer"
    assert pg_client.get("/_test-rbac/admin").status_code == 401

    # Register customer & provider
    cust_res = pg_client.post(
        "/api/v1/auth/register/customer",
        json={
            "full_name": "Cust User",
            "email": "cust@example.com",
            "password": "CustPass123",
        },
    )
    prov_res = pg_client.post(
        "/api/v1/auth/register/provider",
        json=_provider_payload(
            email="prov@example.com",
            phone_number="+919844445555",
            contact_phone="+919844445555",
        ),
    )
    cust_id = cust_res.json()["user"]["id"]
    cust_token = cust_res.json()["tokens"]["access_token"]
    cust_refresh = cust_res.json()["tokens"]["refresh_token"]
    prov_id = prov_res.json()["user"]["id"]
    prov_token = prov_res.json()["tokens"]["access_token"]

    # Create admin directly in DB (never via public registration)
    with pg_session_factory() as db:
        admin_user = User(
            full_name="Platform Admin",
            email="admin@example.com",
            password_hash=hash_password("AdminPass123"),
            role=UserRole.ADMIN.value,
            status=UserStatus.ACTIVE.value,
        )
        db.add(admin_user)
        db.commit()
    admin_login = pg_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@example.com", "password": "AdminPass123"},
    )
    admin_token = admin_login.json()["tokens"]["access_token"]

    # /me returns safe user profile
    me_res = pg_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {cust_token}"},
    )
    assert me_res.status_code == 200
    assert me_res.json()["email"] == "cust@example.com"
    assert "password_hash" not in me_res.json()

    # Refresh token cannot be used as access token
    assert (
        pg_client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {cust_refresh}"},
        ).status_code
        == 401
    )

    # RBAC checks
    assert pg_client.get("/_test-rbac/customer", headers={"Authorization": f"Bearer {cust_token}"}).status_code == 200
    assert pg_client.get("/_test-rbac/provider", headers={"Authorization": f"Bearer {cust_token}"}).status_code == 403
    assert pg_client.get("/_test-rbac/admin", headers={"Authorization": f"Bearer {cust_token}"}).status_code == 403

    assert pg_client.get("/_test-rbac/provider", headers={"Authorization": f"Bearer {prov_token}"}).status_code == 200
    assert pg_client.get("/_test-rbac/customer", headers={"Authorization": f"Bearer {prov_token}"}).status_code == 403
    assert pg_client.get("/_test-rbac/admin", headers={"Authorization": f"Bearer {prov_token}"}).status_code == 403

    assert pg_client.get("/_test-rbac/admin", headers={"Authorization": f"Bearer {admin_token}"}).status_code == 200

    # Resource ownership pattern
    assert pg_client.get(f"/_test-rbac/resources/{cust_id}", headers={"Authorization": f"Bearer {cust_token}"}).status_code == 200
    assert pg_client.get(f"/_test-rbac/resources/{prov_id}", headers={"Authorization": f"Bearer {cust_token}"}).status_code == 403
    assert pg_client.get(f"/_test-rbac/resources/{cust_id}", headers={"Authorization": f"Bearer {admin_token}"}).status_code == 200

    # DB role change takes effect immediately on existing access token
    with pg_session_factory() as db:
        u = db.get(User, uuid.UUID(cust_id))
        assert u is not None
        u.role = UserRole.PROVIDER.value
        db.commit()
    assert pg_client.get("/_test-rbac/customer", headers={"Authorization": f"Bearer {cust_token}"}).status_code == 403

    # Account suspension takes effect immediately on existing access token & refresh token
    with pg_session_factory() as db:
        u = db.get(User, uuid.UUID(cust_id))
        assert u is not None
        u.status = UserStatus.SUSPENDED.value
        db.commit()
    assert pg_client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {cust_token}"}).status_code == 403
    assert pg_client.post("/api/v1/auth/refresh", json={"refresh_token": cust_refresh}).status_code == 403

    # Deleted user rejected with 401
    with pg_session_factory() as db:
        u = db.get(User, uuid.UUID(cust_id))
        assert u is not None
        db.delete(u)
        db.commit()
    assert pg_client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {cust_token}"}).status_code == 401
