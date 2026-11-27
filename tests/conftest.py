import asyncio
import os

# Variables mínimas antes de importar la app (get_settings se evalúa al importar app.db).
os.environ.setdefault("FRONTEND_BASE_URL", "http://localhost:5173")
os.environ.setdefault("INTERNAL_API_KEY", "test-key")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://agenda:agenda@localhost:5432/agenda")

# Base aparte para no tocar los datos de desarrollo.
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://agenda:agenda@localhost:5432/agenda_test"
)

from collections.abc import AsyncIterator, Callable, Iterator  # noqa: E402

import asyncpg  # noqa: E402
import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy import make_url, text  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import Settings, get_settings  # noqa: E402
from app.db import get_session  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Base  # noqa: E402


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def _ensure_test_database() -> None:
    url = make_url(TEST_DATABASE_URL)
    conn = await asyncpg.connect(
        user=url.username,
        password=url.password,
        host=url.host,
        port=url.port,
        database="postgres",
        timeout=3,
    )
    try:
        exists = await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", url.database)
        if not exists:
            await conn.execute(f'CREATE DATABASE "{url.database}"')
    finally:
        await conn.close()


@pytest.fixture(scope="session")
def migrated_db() -> str:
    """Crea agenda_test si falta y la deja en head pasando por base (prueba el downgrade)."""
    try:
        asyncio.run(_ensure_test_database())
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"Postgres no disponible ({exc!r}); corre `docker compose up -d db`")
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", TEST_DATABASE_URL)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    return TEST_DATABASE_URL


@pytest.fixture(scope="session")
async def db_engine(migrated_db: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(migrated_db)
    yield engine
    await engine.dispose()


@pytest.fixture
async def db(db_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """Sesión sobre una BD vacía: cada test arranca con todas las tablas truncadas."""
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    async with db_engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    async with async_sessionmaker(db_engine, expire_on_commit=False)() as session:
        yield session


def make_test_settings(**overrides: object) -> Settings:
    """Configuración fija para los tests: no lee el .env de quien los corre."""
    values = {
        "APP_ENV": "production",
        "FRONTEND_BASE_URL": "http://localhost:5173",
        "INTERNAL_API_KEY": "test-key",
        "DATABASE_URL": TEST_DATABASE_URL,
        **overrides,
    }
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


def _default_test_settings() -> Settings:
    # Sin parámetros: FastAPI tomaría **overrides de make_test_settings como query param.
    return make_test_settings()


@pytest.fixture
def settings_override() -> Iterator[Callable[..., Settings]]:
    """settings_override(APP_ENV="demo") cambia la config que ve la app en este test."""

    def _apply(**overrides: object) -> Settings:
        settings = make_test_settings(**overrides)
        app.dependency_overrides[get_settings] = lambda: settings
        return settings

    yield _apply
    app.dependency_overrides[get_settings] = _default_test_settings


@pytest.fixture
async def api(db: AsyncSession, db_engine: AsyncEngine) -> AsyncIterator[AsyncClient]:
    """Cliente HTTP cuya app usa la BD de test (vacía, ver fixture `db`)."""
    maker = async_sessionmaker(db_engine, expire_on_commit=False)

    async def _session() -> AsyncIterator[AsyncSession]:
        async with maker() as s:
            yield s

    app.dependency_overrides[get_session] = _session
    app.dependency_overrides[get_settings] = _default_test_settings
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            yield c
    finally:
        app.dependency_overrides.pop(get_session, None)
        app.dependency_overrides.pop(get_settings, None)
