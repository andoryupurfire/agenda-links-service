import os

# Variables mínimas antes de importar la app (get_settings se evalúa al importar app.db).
os.environ.setdefault("FRONTEND_BASE_URL", "http://localhost:5173")
os.environ.setdefault("INTERNAL_API_KEY", "test-key")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://agenda:agenda@localhost:5432/agenda")

from collections.abc import AsyncIterator  # noqa: E402

import pytest  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
