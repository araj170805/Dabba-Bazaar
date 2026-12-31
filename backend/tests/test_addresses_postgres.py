"""PostgreSQL integration tests for customer address management endpoints."""

from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import os
from pathlib import Path
import time
from types import SimpleNamespace
import uuid

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.security import hash_password
from app.database.session import get_db
from app.main import create_application
from app.models import CustomerAddress, User, UserRole, UserStatus

BACKEND_DIR = Path(__file__).resolve().parent.parent
TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL is not set; PostgreSQL address tests require an isolated PostgreSQL database.",
)


def _alembic_config(database_url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return cfg


@pytest.fixture(scope="module")
def address_pg_engine() -> Generator[Engine, None, None]:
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
def pg_session_factory(
    address_pg_engine: Engine,
) -> Generator[sessionmaker[Session], None, None]:
    """Provide a thread-safe sessionmaker and truncate tables after each test."""
    factory = sessionmaker(
        bind=address_pg_engine,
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


def _register_customer(
    client: TestClient,
    *,
    email: str = "cust@example.com",
    full_name: str = "Asha Rao",
) -> tuple[dict, str]:
    res = client.post(
        "/api/v1/auth/register/customer",
        json={
            "full_name": full_name,
            "email": email,
            "password": "CustomerPass1",
        },
    )
    assert res.status_code == 201
    body = res.json()
    return body, body["tokens"]["access_token"]


def _address_payload(**overrides) -> dict:
    data = {
        "label": "Home",
        "recipient_name": "Asha Rao",
        "phone_number": "+91 98765-43210",
        "address_line": "21B Koramangala 4th Block",
        "landmark": "Near Sony Signal",
        "city": "Bengaluru",
        "state": "Karnataka",
        "postal_code": "560034",
        "latitude": "12.935193",
        "longitude": "77.624481",
        "is_default": False,
    }
    data.update(overrides)
    return data


def test_create_list_retrieve_and_default_ordering(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
) -> None:
    reg, token = _register_customer(pg_client)
    user_id = uuid.UUID(reg["user"]["id"])
    headers = {"Authorization": f"Bearer {token}"}

    # 5. Empty address list returns []
    empty_res = pg_client.get("/api/v1/addresses", headers=headers)
    assert empty_res.status_code == 200
    assert empty_res.json() == []

    # 1 & 2. Create multiple addresses
    addr_1 = pg_client.post(
        "/api/v1/addresses",
        headers=headers,
        json=_address_payload(label="  Home  ", is_default=True),
    )
    assert addr_1.status_code == 201
    a1 = addr_1.json()
    assert a1["label"] == "Home"
    assert a1["phone_number"] == "+919876543210"
    assert a1["is_default"] is True
    assert "user_id" not in a1

    time.sleep(0.02)
    addr_2 = pg_client.post(
        "/api/v1/addresses",
        headers=headers,
        json=_address_payload(
            label="Office",
            address_line="Tower B, Outer Ring Road",
            landmark=None,
            latitude=None,
            longitude=None,
            is_default=False,
        ),
    )
    assert addr_2.status_code == 201
    a2 = addr_2.json()
    assert a2["is_default"] is False

    time.sleep(0.02)
    addr_3 = pg_client.post(
        "/api/v1/addresses",
        headers=headers,
        json=_address_payload(
            label="Parents",
            address_line="15 Jayanagar 3rd Block",
            is_default=False,
        ),
    )
    assert addr_3.status_code == 201
    a3 = addr_3.json()

    # 4. List returns default-first, then newest-first
    list_res = pg_client.get("/api/v1/addresses", headers=headers)
    assert list_res.status_code == 200
    assert [item["id"] for item in list_res.json()] == [a1["id"], a3["id"], a2["id"]]

    # 3. Creating a new default address clears the previous default atomically
    time.sleep(0.02)
    addr_4 = pg_client.post(
        "/api/v1/addresses",
        headers=headers,
        json=_address_payload(
            label="Gym",
            address_line="100 Feet Road Indiranagar",
            is_default=True,
        ),
    )
    assert addr_4.status_code == 201
    a4 = addr_4.json()
    assert a4["is_default"] is True

    list_after = pg_client.get("/api/v1/addresses", headers=headers)
    assert list_after.status_code == 200
    assert [item["id"] for item in list_after.json()] == [
        a4["id"],
        a3["id"],
        a2["id"],
        a1["id"],
    ]
    assert [item["is_default"] for item in list_after.json()] == [
        True,
        False,
        False,
        False,
    ]

    with pg_session_factory() as db:
        defaults = db.scalars(
            select(CustomerAddress).where(
                CustomerAddress.user_id == user_id,
                CustomerAddress.is_default.is_(True),
            )
        ).all()
        assert len(defaults) == 1
        assert str(defaults[0].id) == a4["id"]

    # 6. Retrieve one owned address
    get_res = pg_client.get(f"/api/v1/addresses/{a2['id']}", headers=headers)
    assert get_res.status_code == 200
    assert get_res.json()["id"] == a2["id"]
    assert get_res.json()["label"] == "Office"


def test_partial_updates_null_handling_and_validation_rules(
    pg_client: TestClient,
) -> None:
    _, token = _register_customer(pg_client)
    headers = {"Authorization": f"Bearer {token}"}

    created = pg_client.post(
        "/api/v1/addresses",
        headers=headers,
        json=_address_payload(is_default=True),
    ).json()
    address_id = created["id"]

    # 7 & 8. Partial update preserves omitted fields
    patch_res = pg_client.patch(
        f"/api/v1/addresses/{address_id}",
        headers=headers,
        json={
            "label": "  Flat  ",
            "phone_number": "+91 99887-76655",
            "city": " Mysuru ",
        },
    )
    assert patch_res.status_code == 200
    updated = patch_res.json()
    assert updated["label"] == "Flat"
    assert updated["phone_number"] == "+919988776655"
    assert updated["city"] == "Mysuru"
    assert updated["recipient_name"] == "Asha Rao"
    assert updated["address_line"] == "21B Koramangala 4th Block"
    assert updated["landmark"] == "Near Sony Signal"
    assert updated["is_default"] is True

    # 9. Nullable landmark can be cleared via explicit null or blank whitespace
    clear_landmark = pg_client.patch(
        f"/api/v1/addresses/{address_id}",
        headers=headers,
        json={"landmark": None},
    )
    assert clear_landmark.status_code == 200
    assert clear_landmark.json()["landmark"] is None

    set_landmark = pg_client.patch(
        f"/api/v1/addresses/{address_id}",
        headers=headers,
        json={"landmark": "Opposite Park"},
    )
    assert set_landmark.status_code == 200
    assert set_landmark.json()["landmark"] == "Opposite Park"

    clear_landmark_blank = pg_client.patch(
        f"/api/v1/addresses/{address_id}",
        headers=headers,
        json={"landmark": "   "},
    )
    assert clear_landmark_blank.status_code == 200
    assert clear_landmark_blank.json()["landmark"] is None

    # 13. Coordinate precision, bounds, and pair validation on PATCH & POST
    # Single coordinate update succeeds when the other already exists
    update_lat = pg_client.patch(
        f"/api/v1/addresses/{address_id}",
        headers=headers,
        json={"latitude": "12.940000"},
    )
    assert update_lat.status_code == 200
    assert Decimal(update_lat.json()["latitude"]) == Decimal("12.940000")
    assert Decimal(update_lat.json()["longitude"]) == Decimal("77.624481")

    # Clearing only one coordinate is rejected (400 INVALID_COORDINATES)
    clear_one = pg_client.patch(
        f"/api/v1/addresses/{address_id}",
        headers=headers,
        json={"longitude": None},
    )
    assert clear_one.status_code == 400
    assert clear_one.json()["error"]["code"] == "INVALID_COORDINATES"

    # Clearing both coordinates together succeeds
    clear_both = pg_client.patch(
        f"/api/v1/addresses/{address_id}",
        headers=headers,
        json={"latitude": None, "longitude": None},
    )
    assert clear_both.status_code == 200
    assert clear_both.json()["latitude"] is None
    assert clear_both.json()["longitude"] is None

    # Setting only one coordinate when neither exists is rejected (400)
    set_one = pg_client.patch(
        f"/api/v1/addresses/{address_id}",
        headers=headers,
        json={"latitude": "12.940000"},
    )
    assert set_one.status_code == 400
    assert set_one.json()["error"]["code"] == "INVALID_COORDINATES"

    # Boundary 6-decimal coordinates succeed
    boundary = pg_client.patch(
        f"/api/v1/addresses/{address_id}",
        headers=headers,
        json={"latitude": "-90.000000", "longitude": "180.000000"},
    )
    assert boundary.status_code == 200

    # Invalid POST payloads -> 422
    invalid_creates = [
        _address_payload(label="   "),
        _address_payload(recipient_name="  "),
        _address_payload(phone_number="12345"),
        _address_payload(phone_number="abc-1234567"),
        _address_payload(address_line="  ab "),
        _address_payload(city="   "),
        _address_payload(state=" "),
        _address_payload(postal_code="  "),
        _address_payload(latitude="12.935193", longitude=None),
        _address_payload(latitude=None, longitude="77.624481"),
        _address_payload(latitude="91.0", longitude="77.0"),
        _address_payload(latitude="12.0", longitude="-181.0"),
        _address_payload(latitude="12.9351931", longitude="77.624481"),
        _address_payload(latitude="12.935193", longitude="77.6244819"),
        _address_payload(user_id=str(uuid.uuid4())),
        _address_payload(id=str(uuid.uuid4())),
        _address_payload(unknown_field="x"),
    ]
    for bad in invalid_creates:
        res = pg_client.post("/api/v1/addresses", headers=headers, json=bad)
        assert res.status_code == 422, f"Expected 422 for create={bad}, got {res.status_code}"

    # 10, 11, 12, 13, 14. Invalid PATCH payloads -> 422
    invalid_patches = [
        {},
        {"label": None},
        {"label": "   "},
        {"recipient_name": None},
        {"recipient_name": "  "},
        {"phone_number": None},
        {"phone_number": "123"},
        {"address_line": None},
        {"address_line": "  "},
        {"city": None},
        {"city": " "},
        {"state": None},
        {"state": " "},
        {"postal_code": None},
        {"postal_code": "  "},
        {"latitude": "91.0", "longitude": "77.0"},
        {"latitude": "12.9351931", "longitude": "77.624481"},
        {"is_default": True},
        {"is_default": False},
        {"user_id": str(uuid.uuid4())},
        {"id": str(uuid.uuid4())},
        {"unknown_field": "x"},
    ]
    for bad in invalid_patches:
        res = pg_client.patch(
            f"/api/v1/addresses/{address_id}", headers=headers, json=bad
        )
        assert res.status_code == 422, f"Expected 422 for patch={bad}, got {res.status_code}"

    # 15. Invalid address UUID path param -> 422
    for method, suffix, kwargs in [
        ("GET", "", {}),
        ("PATCH", "", {"json": {"city": "Pune"}}),
        ("DELETE", "", {}),
        ("PATCH", "/default", {}),
    ]:
        res = pg_client.request(
            method, f"/api/v1/addresses/not-a-uuid{suffix}", headers=headers, **kwargs
        )
        assert res.status_code == 422
        assert res.json()["error"]["code"] == "VALIDATION_ERROR"


def test_default_switching_idempotency_concurrency_and_delete_behaviour(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
) -> None:
    reg, token = _register_customer(pg_client)
    user_id = uuid.UUID(reg["user"]["id"])
    headers = {"Authorization": f"Bearer {token}"}

    a1 = pg_client.post(
        "/api/v1/addresses",
        headers=headers,
        json=_address_payload(label="Home", is_default=True),
    ).json()
    a2 = pg_client.post(
        "/api/v1/addresses",
        headers=headers,
        json=_address_payload(label="Office", is_default=False),
    ).json()
    a3 = pg_client.post(
        "/api/v1/addresses",
        headers=headers,
        json=_address_payload(label="Parents", is_default=False),
    ).json()

    # 22. Idempotent default switch on already-default address
    idem = pg_client.patch(f"/api/v1/addresses/{a1['id']}/default", headers=headers)
    assert idem.status_code == 200
    assert idem.json()["is_default"] is True

    # Switch to a2
    switched = pg_client.patch(
        f"/api/v1/addresses/{a2['id']}/default", headers=headers
    )
    assert switched.status_code == 200
    assert switched.json()["is_default"] is True
    assert pg_client.get(f"/api/v1/addresses/{a1['id']}", headers=headers).json()["is_default"] is False

    # 23. Concurrent default-setting requests serialize cleanly without 500 or multiple defaults
    def switch_default(target_id: str) -> int:
        res = pg_client.patch(
            f"/api/v1/addresses/{target_id}/default", headers=headers
        )
        return res.status_code

    with ThreadPoolExecutor(max_workers=4) as pool:
        statuses = list(
            pool.map(switch_default, [a1["id"], a2["id"], a3["id"], a1["id"]])
        )
    assert all(code == 200 for code in statuses)

    with pg_session_factory() as db:
        defaults = db.scalars(
            select(CustomerAddress).where(
                CustomerAddress.user_id == user_id,
                CustomerAddress.is_default.is_(True),
            )
        ).all()
        assert len(defaults) == 1

    # Also test concurrent POST creations with is_default=True
    def create_default(idx: int) -> int:
        res = pg_client.post(
            "/api/v1/addresses",
            headers=headers,
            json=_address_payload(label=f"Concurrent-{idx}", is_default=True),
        )
        return res.status_code

    with ThreadPoolExecutor(max_workers=3) as pool:
        create_statuses = list(pool.map(create_default, [1, 2, 3]))
    assert create_statuses == [201, 201, 201]

    with pg_session_factory() as db:
        defaults = db.scalars(
            select(CustomerAddress).where(
                CustomerAddress.user_id == user_id,
                CustomerAddress.is_default.is_(True),
            )
        ).all()
        assert len(defaults) == 1

    # 16 & 17. Deleting the current default address returns 204 and does NOT promote another
    current_default_id = str(defaults[0].id)
    del_res = pg_client.delete(
        f"/api/v1/addresses/{current_default_id}", headers=headers
    )
    assert del_res.status_code == 204
    assert del_res.content == b""

    assert pg_client.get(f"/api/v1/addresses/{current_default_id}", headers=headers).status_code == 404

    with pg_session_factory() as db:
        remaining = db.scalars(
            select(CustomerAddress).where(CustomerAddress.user_id == user_id)
        ).all()
        assert len(remaining) == 5
        assert all(not addr.is_default for addr in remaining)


def test_cross_customer_isolation_auth_and_rbac(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
) -> None:
    cust1_reg, token_1 = _register_customer(pg_client, email="c1@example.com")
    _, token_2 = _register_customer(pg_client, email="c2@example.com", full_name="Other Cust")
    h1 = {"Authorization": f"Bearer {token_1}"}
    h2 = {"Authorization": f"Bearer {token_2}"}

    addr = pg_client.post(
        "/api/v1/addresses",
        headers=h1,
        json=_address_payload(is_default=True),
    ).json()
    addr_id = addr["id"]

    # 18. Cross-customer GET / PATCH / DELETE / default all return 404 ADDRESS_NOT_FOUND
    for method, suffix, kwargs in [
        ("GET", "", {}),
        ("PATCH", "", {"json": {"city": "Hacked"}}),
        ("DELETE", "", {}),
        ("PATCH", "/default", {}),
    ]:
        res = pg_client.request(
            method, f"/api/v1/addresses/{addr_id}{suffix}", headers=h2, **kwargs
        )
        assert res.status_code == 404
        assert res.json()["error"]["code"] == "ADDRESS_NOT_FOUND"

    # Customer 2 list remains empty
    assert pg_client.get("/api/v1/addresses", headers=h2).json() == []

    # 19. Unauthenticated and refresh-token requests return 401 with Bearer challenge
    refresh_headers = {"Authorization": f"Bearer {cust1_reg['tokens']['refresh_token']}"}
    for method, path, kwargs in [
        ("POST", "/api/v1/addresses", {"json": _address_payload()}),
        ("GET", "/api/v1/addresses", {}),
        ("GET", f"/api/v1/addresses/{addr_id}", {}),
        ("PATCH", f"/api/v1/addresses/{addr_id}", {"json": {"city": "Pune"}}),
        ("DELETE", f"/api/v1/addresses/{addr_id}", {}),
        ("PATCH", f"/api/v1/addresses/{addr_id}/default", {}),
    ]:
        unauth = pg_client.request(method, path, **kwargs)
        assert unauth.status_code == 401
        assert unauth.headers.get("WWW-Authenticate") == "Bearer"

        ref_res = pg_client.request(method, path, headers=refresh_headers, **kwargs)
        assert ref_res.status_code == 401
        assert ref_res.headers.get("WWW-Authenticate") == "Bearer"

    # 20. Provider and admin access return 403 INSUFFICIENT_PERMISSIONS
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
    prov_headers = {"Authorization": f"Bearer {prov_res.json()['tokens']['access_token']}"}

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

    for non_customer_headers in (prov_headers, admin_headers):
        r_list = pg_client.get("/api/v1/addresses", headers=non_customer_headers)
        r_create = pg_client.post(
            "/api/v1/addresses", headers=non_customer_headers, json=_address_payload()
        )
        assert r_list.status_code == 403
        assert r_list.json()["error"]["code"] == "INSUFFICIENT_PERMISSIONS"
        assert r_create.status_code == 403
        assert r_create.json()["error"]["code"] == "INSUFFICIENT_PERMISSIONS"

    # 21. Pending, suspended, and deactivated customers return 403 ACCOUNT_INACTIVE
    cust1_id = uuid.UUID(cust1_reg["user"]["id"])
    for bad_status in (
        UserStatus.PENDING.value,
        UserStatus.SUSPENDED.value,
        UserStatus.DEACTIVATED.value,
    ):
        with pg_session_factory() as db:
            u = db.get(User, cust1_id)
            assert u is not None
            u.status = bad_status
            db.commit()

        res = pg_client.get("/api/v1/addresses", headers=h1)
        assert res.status_code == 403
        assert res.json()["error"]["code"] == "ACCOUNT_INACTIVE"


def test_address_integrity_error_mapping_and_rollback(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, token = _register_customer(pg_client)
    headers = {"Authorization": f"Bearer {token}"}

    created = pg_client.post(
        "/api/v1/addresses",
        headers=headers,
        json=_address_payload(is_default=False),
    )
    assert created.status_code == 201
    address_id = created.json()["id"]
    real_commit = Session.commit

    # 24. Referencing FK SQLSTATE 23503 on DELETE maps to 409 ADDRESS_IN_USE
    def raise_referencing_fk_delete(self):
        fake_orig = SimpleNamespace(
            sqlstate="23503",
            diag=SimpleNamespace(
                constraint_name="fk_orders_delivery_address_id_customer_addresses",
                table_name="orders",
            ),
        )
        raise IntegrityError("DELETE FROM customer_addresses ...", {}, fake_orig)

    monkeypatch.setattr(Session, "commit", raise_referencing_fk_delete)
    fk_res = pg_client.delete(f"/api/v1/addresses/{address_id}", headers=headers)
    monkeypatch.setattr(Session, "commit", real_commit)
    assert fk_res.status_code == 409
    assert fk_res.json()["error"]["code"] == "ADDRESS_IN_USE"

    # 25a. Unrelated IntegrityError on DELETE is rolled back and NOT misclassified
    def raise_unrelated_delete(self):
        fake_orig = SimpleNamespace(
            sqlstate="23514",
            diag=SimpleNamespace(constraint_name="ck_unrelated", table_name="customer_addresses"),
        )
        raise IntegrityError("DELETE FROM customer_addresses ...", {}, fake_orig)

    monkeypatch.setattr(Session, "commit", raise_unrelated_delete)
    unrel_del = pg_client.delete(f"/api/v1/addresses/{address_id}", headers=headers)
    monkeypatch.setattr(Session, "commit", real_commit)
    assert unrel_del.status_code == 500
    assert unrel_del.json()["error"]["code"] == "INTERNAL_SERVER_ERROR"

    # 25b. Unrelated IntegrityError on CREATE is rolled back and NOT misclassified
    def raise_unrelated_create(self):
        fake_orig = SimpleNamespace(
            sqlstate="23505",
            diag=SimpleNamespace(
                constraint_name="pk_customer_addresses",
                table_name="customer_addresses",
            ),
        )
        raise IntegrityError("INSERT INTO customer_addresses ...", {}, fake_orig)

    monkeypatch.setattr(Session, "commit", raise_unrelated_create)
    unrel_create = pg_client.post(
        "/api/v1/addresses",
        headers=headers,
        json=_address_payload(label="ShouldRollback"),
    )
    monkeypatch.setattr(Session, "commit", real_commit)
    assert unrel_create.status_code == 500
    assert unrel_create.json()["error"]["code"] == "INTERNAL_SERVER_ERROR"

    with pg_session_factory() as db:
        assert (
            db.scalar(
                select(CustomerAddress).where(CustomerAddress.label == "ShouldRollback")
            )
            is None
        )
        assert db.get(CustomerAddress, uuid.UUID(address_id)) is not None
