"""Shared pytest fixtures for V3 Backend using real PostgreSQL 16 (svs_migrator + svs_app) and real dual Redis."""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import clear_settings_cache, get_settings
from app.core.database import close_db, get_session_factory, init_db
from app.core.redis_client import close_redis, get_redis_cache, get_redis_queue, init_redis
from app.core.security import create_access_token, hash_password, normalize_email
from app.main import app
from app.models.admin import AdminUser
from app.models.auth import User
from app.routers.health import clear_health_cache

BACKEND_DIR = Path(__file__).resolve().parents[1]
V3_ROOT = BACKEND_DIR.parent


def _build_local_pg_url(driver: str, role: str, secret: str, dbname: str) -> str:
    host = os.environ.get("SVS_TEST_PG_HOST", "127.0.0.1")
    port = os.environ.get("SVS_TEST_PG_PORT", "5432")
    return f"postgresql+{driver}://{role}:{secret}@{host}:{port}/{dbname}"


def get_test_migration_url() -> str:
    env_url = os.environ.get("MIGRATION_DATABASE_URL", "").strip()
    if env_url:
        return env_url
    dbname = os.environ.get("SVS_TEST_PG_DB", "svs_v3_test_becore")
    role = os.environ.get("SVS_PG_MIGRATOR_USER", "svs_migrator")
    secret = os.environ.get("SVS_PG_MIGRATOR_PASS", "svs_migrator_local_dev")
    return _build_local_pg_url("psycopg", role, secret, dbname)


def get_test_app_database_url() -> str:
    env_url = os.environ.get("DATABASE_URL", "").strip()
    if env_url:
        return env_url
    dbname = os.environ.get("SVS_TEST_PG_DB", "svs_v3_test_becore")
    role = os.environ.get("SVS_PG_APP_USER", "svs_app")
    secret = os.environ.get("SVS_PG_APP_PASS", "svs_app_local_dev")
    return _build_local_pg_url("asyncpg", role, secret, dbname)


def get_test_migrator_async_url() -> str:
    raw = get_test_migration_url()
    if raw.startswith("postgresql+psycopg://"):
        return raw.replace("postgresql+psycopg://", "postgresql+asyncpg://", 1)
    if raw.startswith("postgresql://"):
        return raw.replace("postgresql://", "postgresql+asyncpg://", 1)
    return raw


@pytest.fixture(scope="session", autouse=True)
def apply_alembic_migrations() -> None:
    """Ensure the target PostgreSQL 16 test database is migrated to head via svs_migrator."""
    env = os.environ.copy()
    env["MIGRATION_DATABASE_URL"] = get_test_migration_url()
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.returncode == 0, f"Alembic upgrade head failed:\n{proc.stdout}"


@pytest_asyncio.fixture(autouse=True)
async def isolated_runtime(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    """Reset PostgreSQL tables & Redis test DBs before every test and configure svs_app runtime."""
    app_db_url = get_test_app_database_url()
    redis_q_url = os.environ.get("REDIS_QUEUE_URL", "redis://127.0.0.1:6379/1")
    redis_c_url = os.environ.get("REDIS_CACHE_URL", "redis://127.0.0.1:6380/1")
    redis_prefix = os.environ.get("REDIS_KEY_PREFIX", "becore:")

    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("DATABASE_URL", app_db_url)
    monkeypatch.setenv("REDIS_QUEUE_URL", redis_q_url)
    monkeypatch.setenv("REDIS_CACHE_URL", redis_c_url)
    monkeypatch.setenv("REDIS_KEY_PREFIX", redis_prefix)
    monkeypatch.setenv("JWT_SECRET", "unit-test-" + "jwt-" + ("k" * 32))
    monkeypatch.setenv("SVS_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("INTERNAL_SECRET", "unit-test-" + "int-" + ("s" * 24))
    monkeypatch.setenv("SIGNER_POOL_SECRET", "unit-test-" + "sgn-" + ("p" * 24))
    monkeypatch.setenv("SMTP_HOST", "")

    clear_settings_cache()
    clear_health_cache()

    # Clean data and restore seeded 4 plans via svs_migrator
    mig_engine = create_async_engine(get_test_migrator_async_url(), future=True)
    try:
        async with mig_engine.begin() as conn:
            await conn.execute(
                text(
                    """
                    TRUNCATE TABLE
                        admin_audit_logs,
                        admin_sessions,
                        admin_users,
                        users,
                        email_outbox,
                        shopee_uid_registry,
                        prewarmed_profiles
                    RESTART IDENTITY CASCADE;
                    """
                )
            )
            await conn.execute(
                text(
                    """
                    DELETE FROM plans WHERE code NOT IN ('free', 'vip1', 'vip2', 'vip3');
                    """
                )
            )
            await conn.execute(
                text(
                    """
                    INSERT INTO plans (
                        code, display_name, max_shopee_accounts, daily_publish_per_account,
                        daily_api_units_limit, max_tiktok_channels, max_desktop_devices,
                        price_vnd_monthly, is_active, duration_days, fair_use_json
                    )
                    VALUES
                        ('free', 'Dùng thử', 1,  2,   30,   3, 1, 0, TRUE, NULL, '{"max_new_channels_per_day": 3, "tiktok_crawl_cooldown_sec": 180, "tiktok_crawls_per_hour": 10}'::jsonb),
                        ('vip1', 'VIP 1',    2,  5,  200,  10, 2, 0, TRUE, NULL, '{"max_new_channels_per_day": 10, "tiktok_crawl_cooldown_sec": 180, "tiktok_crawls_per_hour": 20}'::jsonb),
                        ('vip2', 'VIP 2',    3, 50, 1000,  30, 3, 0, TRUE, NULL, '{"max_new_channels_per_day": 25, "tiktok_crawl_cooldown_sec": 120, "tiktok_crawls_per_hour": 40}'::jsonb),
                        ('vip3', 'VIP 3',   10, 50, 5000, 100, 5, 0, TRUE, NULL, '{"max_new_channels_per_day": 50, "tiktok_crawl_cooldown_sec": 60, "tiktok_crawls_per_hour": 60}'::jsonb)
                    ON CONFLICT (code) DO UPDATE SET
                        display_name = EXCLUDED.display_name,
                        max_shopee_accounts = EXCLUDED.max_shopee_accounts,
                        daily_publish_per_account = EXCLUDED.daily_publish_per_account,
                        daily_api_units_limit = EXCLUDED.daily_api_units_limit,
                        max_tiktok_channels = EXCLUDED.max_tiktok_channels,
                        max_desktop_devices = EXCLUDED.max_desktop_devices,
                        price_vnd_monthly = EXCLUDED.price_vnd_monthly,
                        is_active = EXCLUDED.is_active,
                        duration_days = EXCLUDED.duration_days,
                        fair_use_json = EXCLUDED.fair_use_json;
                    """
                )
            )
    finally:
        await mig_engine.dispose()

    settings = get_settings()
    init_db(settings)
    rq, rc = init_redis(settings)
    await rq.flushdb()
    await rc.flushdb()

    app.state.tunnel_hub = None
    app.state.realtime_hub = None

    try:
        yield
    finally:
        await get_redis_queue(settings).flushdb()
        await get_redis_cache(settings).flushdb()
        await close_redis()
        await close_db()
        clear_health_cache()
        clear_settings_cache()


@pytest_asyncio.fixture
async def db_session() -> AsyncIterator[AsyncSession]:
    """Runtime AsyncSession connected as `svs_app` (NOSUPERUSER NOBYPASSRLS)."""
    factory = get_session_factory()
    async with factory() as session:
        yield session


@pytest_asyncio.fixture
async def migrator_session() -> AsyncIterator[AsyncSession]:
    """Administrative AsyncSession connected as `svs_migrator` for schema/catalog assertions."""
    engine = create_async_engine(get_test_migrator_async_url(), future=True)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with factory() as session:
            yield session
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def async_client() -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


UserFactory = Callable[..., Awaitable[tuple[User, str, str]]]
AdminFactory = Callable[..., Awaitable[tuple[AdminUser, str, str]]]


@pytest_asyncio.fixture
async def create_verified_user() -> UserFactory:
    async def _factory(
        *,
        email: str | None = None,
        password: str = "StrongPass123!",
        name: str = "Test User",
        plan_code: str = "free",
        plan_expires_at: datetime | None = None,
        is_suspended: bool = False,
        suspended_reason: str | None = None,
        email_verified: bool = True,
    ) -> tuple[User, str, str]:
        actual_email = normalize_email(email or f"user_{uuid.uuid4().hex[:8]}@test.local")
        now = datetime.now(UTC)
        factory = get_session_factory()
        async with factory() as s:
            user = User(
                email=actual_email,
                password_hash=hash_password(password),
                name=name,
                email_verified=email_verified,
                email_verified_at=now if email_verified else None,
                plan_code=plan_code,
                plan_expires_at=plan_expires_at,
                is_suspended=is_suspended,
                suspended_reason=suspended_reason,
            )
            s.add(user)
            await s.commit()
            await s.refresh(user)
        token = create_access_token(user_id=user.id, email=user.email, audience="customer")
        return user, token, password

    return _factory


@pytest_asyncio.fixture
async def create_admin_user() -> AdminFactory:
    async def _factory(
        *,
        email: str | None = None,
        password: str = "AdminPass123!",
        name: str = "Admin User",
        role: str = "super_admin",
        is_active: bool = True,
    ) -> tuple[AdminUser, str, str]:
        actual_email = normalize_email(email or f"admin_{uuid.uuid4().hex[:8]}@test.local")
        factory = get_session_factory()
        async with factory() as s:
            admin = AdminUser(
                email=actual_email,
                password_hash=hash_password(password),
                full_name=name,
                role=role,
                is_active=is_active,
            )
            s.add(admin)
            await s.commit()
            await s.refresh(admin)
        token = create_access_token(
            user_id=admin.id,
            email=admin.email,
            audience="admin",
            role=admin.role,
        )
        return admin, token, password

    return _factory


@pytest_asyncio.fixture
async def user_a(create_verified_user: UserFactory) -> tuple[User, str, str]:
    return await create_verified_user(email="usera@test.local", name="User A", plan_code="free")


@pytest_asyncio.fixture
async def user_b(create_verified_user: UserFactory) -> tuple[User, str, str]:
    return await create_verified_user(email="userb@test.local", name="User B", plan_code="free")


@pytest_asyncio.fixture
async def admin_user(create_admin_user: AdminFactory) -> tuple[AdminUser, str, str]:
    return await create_admin_user(email="admin@test.local", name="Super Admin", role="super_admin")


@pytest_asyncio.fixture
async def operator_user(create_admin_user: AdminFactory) -> tuple[AdminUser, str, str]:
    return await create_admin_user(email="operator@test.local", name="Operator Admin", role="operator")
