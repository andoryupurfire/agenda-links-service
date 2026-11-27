from collections.abc import AsyncIterator

from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import OperationalError

from app.db import get_session
from app.main import create_app
from tests.conftest import make_test_settings


async def test_health_ok_verifica_la_base(api: AsyncClient) -> None:
    resp = await api.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "database": "ok"}


class BrokenSession:
    async def execute(self, *args: object, **kwargs: object) -> None:
        raise OperationalError("SELECT 1", {}, ConnectionRefusedError("sin base"))


async def test_health_da_503_si_la_base_no_responde() -> None:
    app = create_app(make_test_settings())

    async def _broken() -> AsyncIterator[BrokenSession]:
        yield BrokenSession()

    app.dependency_overrides[get_session] = _broken
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        resp = await c.get("/health")
    assert resp.status_code == 503
    assert resp.json() == {"status": "error", "database": "unavailable"}
    assert "sin base" not in resp.text  # no se filtra el detalle del error
