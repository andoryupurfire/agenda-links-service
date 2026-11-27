"""CORS para el frontend: origen permitido, métodos GET/POST/DELETE y headers Authorization,
Content-Type e Idempotency-Key. Se prueba con preflights (OPTIONS) como los del navegador."""

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import create_app
from tests.conftest import make_test_settings

FRONTEND = "http://localhost:5173"
HEADERS = ["Authorization", "Content-Type", "Idempotency-Key"]


@pytest.fixture
async def client() -> AsyncClient:
    app = create_app(make_test_settings(CORS_ORIGINS=[FRONTEND]))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c


def preflight_headers(method: str, origin: str = FRONTEND, headers: str | None = None) -> dict:
    return {
        "Origin": origin,
        "Access-Control-Request-Method": method,
        "Access-Control-Request-Headers": headers or ", ".join(h.lower() for h in HEADERS),
    }


def csv(value: str) -> set[str]:
    return {v.strip().lower() for v in value.split(",") if v.strip()}


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/v1/public/booking"),
        ("GET", "/v1/public/booking/slots"),
        ("POST", "/v1/public/booking/hold"),
        ("DELETE", "/v1/public/booking/hold"),
        ("POST", "/v1/public/booking/confirm"),
    ],
)
async def test_preflight_permite_metodo_y_los_tres_headers(
    client: AsyncClient, method: str, path: str
) -> None:
    resp = await client.options(path, headers=preflight_headers(method))
    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == FRONTEND
    assert csv(resp.headers["access-control-allow-methods"]) >= {"get", "post", "delete"}
    assert csv(resp.headers["access-control-allow-headers"]) >= {h.lower() for h in HEADERS}


async def test_metodos_permitidos_son_exactamente_get_post_delete(client: AsyncClient) -> None:
    resp = await client.options("/v1/public/booking/hold", headers=preflight_headers("POST"))
    assert csv(resp.headers["access-control-allow-methods"]) == {"get", "post", "delete"}


@pytest.mark.parametrize("method", ["PUT", "PATCH"])
async def test_preflight_rechaza_otros_metodos(client: AsyncClient, method: str) -> None:
    resp = await client.options("/v1/public/booking/hold", headers=preflight_headers(method))
    assert resp.status_code == 400


async def test_preflight_rechaza_header_no_listado(client: AsyncClient) -> None:
    resp = await client.options(
        "/v1/public/booking/hold", headers=preflight_headers("POST", headers="x-otro-header")
    )
    assert resp.status_code == 400


async def test_preflight_rechaza_origen_no_listado(client: AsyncClient) -> None:
    resp = await client.options(
        "/v1/public/booking", headers=preflight_headers("GET", origin="https://evil.example")
    )
    assert resp.status_code == 400
    assert "access-control-allow-origin" not in resp.headers


async def test_respuesta_real_lleva_allow_origin(client: AsyncClient) -> None:
    resp = await client.get("/v1/public/booking", headers={"Origin": FRONTEND})
    assert resp.status_code == 401  # sin token, pero el navegador puede leer el error
    assert resp.headers["access-control-allow-origin"] == FRONTEND
