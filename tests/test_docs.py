"""/docs, /redoc y /openapi.json: apagados con ENV=prod, visibles con ENV=demo."""

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import create_app
from tests.conftest import make_test_settings

DOC_PATHS = ["/docs", "/redoc", "/openapi.json"]


async def get(env: str, path: str) -> int:
    app = create_app(make_test_settings(ENV=env))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        return (await c.get(path)).status_code


@pytest.mark.parametrize("path", DOC_PATHS)
async def test_prod_no_expone_documentacion(path: str) -> None:
    assert await get("prod", path) == 404


@pytest.mark.parametrize("path", DOC_PATHS)
async def test_demo_expone_documentacion(path: str) -> None:
    assert await get("demo", path) == 200


async def test_prod_sigue_sirviendo_la_api() -> None:
    app = create_app(make_test_settings(ENV="prod"))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        resp = await c.get("/v1/public/booking")
    assert resp.status_code == 401  # la ruta existe; solo falta el token
