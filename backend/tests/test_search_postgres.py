"""PostgreSQL integration tests for pg_trgm typo-tolerant search and ranking."""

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
    reason="TEST_DATABASE_URL is not set; PostgreSQL search tests require an isolated PostgreSQL database.",
)


def _alembic_config(database_url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return cfg


@pytest.fixture(scope="module")
def search_pg_engine() -> Generator[Engine, None, None]:
    """Create an isolated PostgreSQL engine migrated to Alembic head (with pg_trgm)."""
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
    search_pg_engine: Engine,
) -> Generator[sessionmaker[Session], None, None]:
    """Provide a sessionmaker and truncate tables after each test."""
    factory = sessionmaker(
        bind=search_pg_engine,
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


def _seed_provider(
    db: Session,
    *,
    email: str,
    business_name: str,
    city: str = "Bengaluru",
    user_status: str = UserStatus.ACTIVE.value,
    verification_status: str = VerificationStatus.VERIFIED.value,
    created_at: datetime | None = None,
) -> ProviderProfile:
    user = User(
        full_name="Kitchen Owner",
        email=email,
        phone_number=f"+9198{str(uuid.uuid4().int)[:8]}",
        password_hash=hash_password("KitchenPass123"),
        role=UserRole.PROVIDER.value,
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
        city=city,
        state="Karnataka",
        postal_code="560038",
        latitude=Decimal("12.978369"),
        longitude=Decimal("77.640836"),
        verification_status=verification_status,
    )
    if created_at is not None:
        profile.created_at = created_at
    db.add(profile)
    db.flush()
    return profile


def _seed_meal(
    db: Session,
    *,
    provider: ProviderProfile,
    category: MealCategory,
    name: str,
    price: Decimal = Decimal("150.00"),
    is_available: bool = True,
    created_at: datetime | None = None,
) -> Meal:
    meal = Meal(
        provider_id=provider.id,
        category_id=category.id,
        name=name,
        description="Delicious tiffin meal",
        price=price,
        is_available=is_available,
    )
    if created_at is not None:
        meal.created_at = created_at
    db.add(meal)
    db.flush()
    return meal


def test_meal_search_exact_prefix_substring_typos_and_provider_matching(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
) -> None:
    with pg_session_factory() as db:
        cat = MealCategory(name="North Indian", slug="north-indian", is_active=True)
        db.add(cat)
        db.flush()

        p_annapurna = _seed_provider(
            db, email="annapurna@example.com", business_name="Annapurna Tiffin Service"
        )
        p_spice = _seed_provider(
            db, email="spice@example.com", business_name="Spice Garden Kitchen"
        )

        # Tier meals for "paneer" ranking
        _seed_meal(db, provider=p_spice, category=cat, name="Paneer")
        _seed_meal(db, provider=p_spice, category=cat, name="Paneer Tikka Masala")
        _seed_meal(db, provider=p_spice, category=cat, name="Homestyle Paneer Curry")
        _seed_meal(db, provider=p_spice, category=cat, name="Hyderabadi Chicken Biryani")
        _seed_meal(db, provider=p_annapurna, category=cat, name="Dal Khichdi Bowl")
        _seed_meal(db, provider=p_spice, category=cat, name="Gulab Jamun")
        db.commit()

    # Exact > Prefix > Substring ranking on "paneer"
    res_paneer = pg_client.get("/api/v1/discover/meals?q=paneer")
    assert res_paneer.status_code == 200
    names_paneer = [m["name"] for m in res_paneer.json()["items"]]
    assert names_paneer == [
        "Paneer",
        "Paneer Tikka Masala",
        "Homestyle Paneer Curry",
    ]

    # Single-character missing typo: "paner" finds Paneer meals, excludes unrelated
    res_paner = pg_client.get("/api/v1/discover/meals?q=paner")
    assert res_paner.status_code == 200
    names_paner = [m["name"] for m in res_paner.json()["items"]]
    assert set(names_paner) == {
        "Paneer",
        "Paneer Tikka Masala",
        "Homestyle Paneer Curry",
    }
    assert "Gulab Jamun" not in names_paner

    # Multi-word typo + extra whitespace: "  paneer   tikka   masla "
    res_multi = pg_client.get(
        "/api/v1/discover/meals?q=%20%20paneer%20%20%20tikka%20%20masla%20"
    )
    assert res_multi.status_code == 200
    assert [m["name"] for m in res_multi.json()["items"]] == ["Paneer Tikka Masala"]

    # Multi-word exact & typo chicken biryani
    res_biryani = pg_client.get("/api/v1/discover/meals?q=chicken%20biryani")
    assert res_biryani.status_code == 200
    assert [m["name"] for m in res_biryani.json()["items"]] == [
        "Hyderabadi Chicken Biryani"
    ]

    res_biryani_typo = pg_client.get("/api/v1/discover/meals?q=chiken%20biriyani")
    assert res_biryani_typo.status_code == 200
    assert [m["name"] for m in res_biryani_typo.json()["items"]] == [
        "Hyderabadi Chicken Biryani"
    ]

    # Searching by provider business name with typo ("annapurna tifin") surfaces its meals
    res_prov_meal = pg_client.get("/api/v1/discover/meals?q=annapurna%20tifin")
    assert res_prov_meal.status_code == 200
    assert [m["name"] for m in res_prov_meal.json()["items"]] == ["Dal Khichdi Bowl"]

    # Unrelated search returns empty list
    res_none = pg_client.get("/api/v1/discover/meals?q=sushi%20platter")
    assert res_none.status_code == 200
    assert res_none.json() == {"items": [], "next_cursor": None, "has_more": False}


def test_meal_name_match_outranks_provider_name_match(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
) -> None:
    with pg_session_factory() as db:
        cat = MealCategory(name="Combos", slug="combos", is_active=True)
        db.add(cat)
        db.flush()

        p_tiffin = _seed_provider(
            db, email="tiffin@example.com", business_name="Tiffin"
        )
        p_other = _seed_provider(
            db, email="other@example.com", business_name="Spice Kitchen"
        )

        # Provider name is an EXACT match for "tiffin", but meal name is unrelated
        _seed_meal(db, provider=p_tiffin, category=cat, name="Dal Fry Combo")
        # Meal name matches "tiffin" as a substring/fuzzy match
        _seed_meal(db, provider=p_other, category=cat, name="Special Tiffin Box")
        db.commit()

    res = pg_client.get("/api/v1/discover/meals?q=tifin")
    assert res.status_code == 200
    names = [m["name"] for m in res.json()["items"]]
    assert names == ["Special Tiffin Box", "Dal Fry Combo"]


def test_provider_search_exact_partial_typos_and_multiword(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
) -> None:
    with pg_session_factory() as db:
        _seed_provider(
            db, email="p1@example.com", business_name="Annapurna Tiffin Service"
        )
        _seed_provider(
            db, email="p2@example.com", business_name="Annapurna"
        )
        _seed_provider(
            db, email="p3@example.com", business_name="Maa Annapurna Kitchen"
        )
        _seed_provider(
            db, email="p4@example.com", business_name="South Indian Dosa Corner"
        )
        db.commit()

    # Exact > Prefix > Substring ranking for "annapurna"
    r_ann = pg_client.get("/api/v1/discover/providers?q=annapurna")
    assert r_ann.status_code == 200
    assert [p["business_name"] for p in r_ann.json()["items"]] == [
        "Annapurna",
        "Annapurna Tiffin Service",
        "Maa Annapurna Kitchen",
    ]

    # Typo "tifin" matches Annapurna Tiffin Service and excludes Dosa Corner
    r_tifin = pg_client.get("/api/v1/discover/providers?q=tifin")
    assert r_tifin.status_code == 200
    assert [p["business_name"] for p in r_tifin.json()["items"]] == [
        "Annapurna Tiffin Service"
    ]

    # Multi-word typos: "annapurna tifin" and "annapurna tifin service" rank best match #1 and exclude unrelated
    for query in ("annapurna%20tifin", "annapurna%20tifin%20service"):
        res = pg_client.get(f"/api/v1/discover/providers?q={query}")
        assert res.status_code == 200
        names = [p["business_name"] for p in res.json()["items"]]
        assert names[0] == "Annapurna Tiffin Service"
        assert "South Indian Dosa Corner" not in names

    # Unrelated query returns empty list
    r_none = pg_client.get("/api/v1/discover/providers?q=pizzeria")
    assert r_none.status_code == 200
    assert r_none.json()["items"] == []


def test_search_input_validation_short_queries_wildcards_and_unicode(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
) -> None:
    with pg_session_factory() as db:
        cat = MealCategory(name="Specials", slug="specials", is_active=True)
        db.add(cat)
        db.flush()
        prov = _seed_provider(
            db, email="wild@example.com", business_name="Café Kitchen"
        )
        _seed_meal(db, provider=prov, category=cat, name="100% Pure Ghee Roti")
        _seed_meal(db, provider=prov, category=cat, name="Paneer_Special")
        _seed_meal(db, provider=prov, category=cat, name="Regular Dal Rice")
        _seed_meal(db, provider=prov, category=cat, name="पनीर टिक्का थाली")
        db.commit()

    # Empty, whitespace-only, and >100 char queries rejected with 422 on both endpoints
    too_long = "a" * 101
    for endpoint in ("/api/v1/discover/meals", "/api/v1/discover/providers"):
        for bad_q in ("", "   ", too_long):
            res = pg_client.get(f"{endpoint}?q={bad_q}")
            assert res.status_code == 422, f"Expected 422 for {endpoint}?q={bad_q!r}"
            assert res.json()["error"]["code"] == "VALIDATION_ERROR"

    # Short query (<3 chars) uses safe substring matching without pg_trgm errors
    r_short = pg_client.get("/api/v1/discover/meals?q=pa")
    assert r_short.status_code == 200
    assert [m["name"] for m in r_short.json()["items"]] == ["Paneer_Special"]

    r_short_prov = pg_client.get("/api/v1/discover/providers?q=ca")
    assert r_short_prov.status_code == 200
    assert [p["business_name"] for p in r_short_prov.json()["items"]] == [
        "Café Kitchen"
    ]

    # SQL LIKE wildcards (% and _) are escaped literally and do NOT match unrelated rows
    r_pct = pg_client.get("/api/v1/discover/meals?q=100%25")
    assert r_pct.status_code == 200
    assert [m["name"] for m in r_pct.json()["items"]] == ["100% Pure Ghee Roti"]

    r_only_pct = pg_client.get("/api/v1/discover/meals?q=%25")
    assert r_only_pct.status_code == 200
    assert [m["name"] for m in r_only_pct.json()["items"]] == ["100% Pure Ghee Roti"]

    r_underscore = pg_client.get("/api/v1/discover/meals?q=_")
    assert r_underscore.status_code == 200
    assert [m["name"] for m in r_underscore.json()["items"]] == ["Paneer_Special"]

    # Unicode input handled cleanly
    r_unicode = pg_client.get("/api/v1/discover/meals?q=पनीर")
    assert r_unicode.status_code == 200
    assert [m["name"] for m in r_unicode.json()["items"]] == ["पनीर टिक्का थाली"]


def test_search_enforces_visibility_security_and_pagination(
    pg_client: TestClient,
    pg_session_factory: sessionmaker[Session],
    search_pg_engine: Engine,
) -> None:
    base_time = datetime(2026, 12, 31, 9, 0, 0, tzinfo=timezone.utc)
    with pg_session_factory() as db:
        active_cat = MealCategory(name="Veg", slug="veg", is_active=True)
        inactive_cat = MealCategory(name="Hidden", slug="hidden", is_active=False)
        db.add_all([active_cat, inactive_cat])
        db.flush()

        p_verified = _seed_provider(
            db,
            email="verified@example.com",
            business_name="Paneer Palace Verified",
            created_at=base_time,
        )
        p_pending = _seed_provider(
            db,
            email="pending@example.com",
            business_name="Paneer Pending Kitchen",
            verification_status=VerificationStatus.PENDING.value,
        )
        p_suspended_user = _seed_provider(
            db,
            email="suspuser@example.com",
            business_name="Paneer Suspended User Kitchen",
            user_status=UserStatus.SUSPENDED.value,
        )

        # Hidden meals that match "paneer" textually but must NEVER appear
        _seed_meal(
            db, provider=p_verified, category=active_cat, name="Paneer Unavailable", is_available=False
        )
        _seed_meal(
            db, provider=p_verified, category=inactive_cat, name="Paneer Inactive Cat", is_available=True
        )
        _seed_meal(db, provider=p_pending, category=active_cat, name="Paneer Pending Prov")
        _seed_meal(db, provider=p_suspended_user, category=active_cat, name="Paneer Suspended User")

        # 4 visible meals with IDENTICAL relevance score & IDENTICAL created_at (tie-broken by id DESC)
        tied_meals = [
            _seed_meal(
                db,
                provider=p_verified,
                category=active_cat,
                name=f"Paneer Bowl {chr(65 + i)}",
                created_at=base_time,
            )
            for i in range(4)
        ]
        # Higher-relevance prefix match
        top_meal = _seed_meal(
            db,
            provider=p_verified,
            category=active_cat,
            name="Paneer",
            created_at=base_time - timedelta(hours=1),
        )
        db.commit()

        expected_meal_ids = [str(top_meal.id)] + [
            str(m.id)
            for m in sorted(tied_meals, key=lambda x: (x.created_at, x.id), reverse=True)
        ]

    # Paginate search results (limit=2) and check SQL query count (set_config + 1 SELECT)
    executed_sql: list[str] = []

    def count_queries(conn, cursor, statement, parameters, context, executemany):
        executed_sql.append(statement)

    event.listen(search_pg_engine, "before_cursor_execute", count_queries)
    try:
        collected_ids: list[str] = []
        cursor: str | None = None
        first_cursor: str | None = None
        while True:
            url = "/api/v1/discover/meals?q=paneer&limit=2"
            if cursor:
                url += f"&cursor={cursor}"
            executed_sql.clear()
            res = pg_client.get(url)
            assert res.status_code == 200
            # No N+1 lazy-loading: only set_config + single SELECT query
            assert len(executed_sql) == 2
            assert "123 Secret Street" not in res.text
            assert "verified@example.com" not in res.text
            assert "password_hash" not in res.text

            data = res.json()
            collected_ids.extend(item["id"] for item in data["items"])
            if not data["has_more"]:
                assert data["next_cursor"] is None
                break
            cursor = data["next_cursor"]
            if first_cursor is None:
                first_cursor = cursor
    finally:
        event.remove(search_pg_engine, "before_cursor_execute", count_queries)

    assert collected_ids == expected_meal_ids
    assert len(set(collected_ids)) == 5

    # Provider search excludes pending and suspended users and hides private fields
    prov_search = pg_client.get("/api/v1/discover/providers?q=paneer")
    assert prov_search.status_code == 200
    assert [p["business_name"] for p in prov_search.json()["items"]] == [
        "Paneer Palace Verified"
    ]
    assert "123 Secret Street" not in prov_search.text
    assert "verified@example.com" not in prov_search.text

    # Tampered, mismatched-query, NaN-score, and non-search cursors return 400 INVALID_CURSOR
    assert first_cursor is not None
    mismatch_res = pg_client.get(f"/api/v1/discover/meals?q=paner&cursor={first_cursor}")
    assert mismatch_res.status_code == 400
    assert mismatch_res.json()["error"]["code"] == "INVALID_CURSOR"

    non_search_with_search_cursor = pg_client.get(
        f"/api/v1/discover/meals?cursor={first_cursor}"
    )
    assert non_search_with_search_cursor.status_code == 400
    assert non_search_with_search_cursor.json()["error"]["code"] == "INVALID_CURSOR"

    nan_cursor = base64.urlsafe_b64encode(
        json.dumps(
            {
                "q": "paneer",
                "score": "NaN",
                "created_at": "2026-12-31T09:00:00+00:00",
                "id": str(uuid.uuid4()),
            }
        ).encode()
    ).decode()
    assert (
        pg_client.get(f"/api/v1/discover/meals?q=paneer&cursor={nan_cursor}").status_code
        == 400
    )

    non_search_cursor = base64.urlsafe_b64encode(
        json.dumps(
            {"created_at": "2026-12-31T09:00:00+00:00", "id": str(uuid.uuid4())}
        ).encode()
    ).decode()
    assert (
        pg_client.get(
            f"/api/v1/discover/meals?q=paneer&cursor={non_search_cursor}"
        ).status_code
        == 400
    )
