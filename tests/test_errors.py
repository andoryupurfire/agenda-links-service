"""Un solo sobre para todos los errores: {status, reasonCode, message, data}.

- status: el código HTTP (entero).
- reasonCode: MAYÚSCULAS_CON_GUION_BAJO.
- message: en español, apto para el usuario.
- data: null en errores de negocio; {"errors": [...]} en VALIDATION_ERROR.
Todos con Cache-Control: no-store.
"""

import pytest
from httpx import AsyncClient

from tests.test_booking_links import API_KEY, bearer

ENVELOPE = {"status", "reasonCode", "message", "data"}
VALIDATION_MESSAGE = "Algunos datos de la solicitud no son válidos."


def assert_envelope(resp, status: int, reason: str) -> dict:
    body = resp.json()
    assert resp.status_code == status
    assert set(body) == ENVELOPE, body
    assert (body["status"], body["reasonCode"]) == (status, reason)
    assert isinstance(body["message"], str) and body["message"]
    assert resp.headers["cache-control"] == "no-store"
    return body


# ---------- errores de negocio ----------


async def test_error_de_negocio_trae_status_y_data_null(api: AsyncClient) -> None:
    resp = await api.get("/v1/public/booking", headers=bearer("inventado"))
    body = assert_envelope(resp, 404, "LINK_NOT_FOUND")
    assert body == {
        "status": 404,
        "reasonCode": "LINK_NOT_FOUND",
        "message": "El enlace de agendamiento no existe.",
        "data": None,
    }


async def test_401_sin_token(api: AsyncClient) -> None:
    resp = await api.get("/v1/public/booking")
    assert_envelope(resp, 401, "MISSING_TOKEN")
    assert resp.headers["www-authenticate"] == "Bearer"


# ---------- 401 de la API key interna ----------


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "otra"}], ids=["sin-key", "key-mala"])
async def test_401_api_key_anuncia_esquema_api_key_no_bearer(
    api: AsyncClient, headers: dict
) -> None:
    resp = await api.post("/v1/booking-links", headers=headers, json={"cupsCode": "890201"})
    assert_envelope(resp, 401, "INVALID_API_KEY")
    challenge = resp.headers["www-authenticate"]
    assert challenge == 'ApiKey header="X-API-Key"'
    assert "Bearer" not in challenge


# ---------- 422 de validación ----------


async def test_body_invalido_da_validation_error(api: AsyncClient) -> None:
    resp = await api.post(
        "/v1/public/booking/hold",
        headers=bearer("cualquiera"),
        json={"start": "2026-11-30T08:00:00"},  # sin professionalId y sin zona horaria
    )
    body = assert_envelope(resp, 422, "VALIDATION_ERROR")
    assert body["message"] == VALIDATION_MESSAGE
    assert body["data"] == {
        "errors": [
            {"field": "body.professionalId", "type": "missing", "message": "Field required"},
            {
                "field": "body.start",
                "type": "timezone_aware",
                "message": "Input should have timezone info",
            },
        ]
    }


async def test_query_invalida_da_validation_error(api: AsyncClient) -> None:
    resp = await api.get(
        "/v1/public/booking/slots", headers=bearer("cualquiera"), params={"from": "2026-13-01"}
    )
    body = assert_envelope(resp, 422, "VALIDATION_ERROR")
    [error] = body["data"]["errors"]
    assert (error["field"], error["type"]) == ("query.from", "date_from_datetime_parsing")


async def test_validacion_en_endpoint_interno(api: AsyncClient) -> None:
    resp = await api.post("/v1/booking-links", headers=API_KEY, json={"ttlMinutes": "quince"})
    body = assert_envelope(resp, 422, "VALIDATION_ERROR")
    assert [(e["field"], e["type"]) for e in body["data"]["errors"]] == [
        ("body.cupsCode", "missing"),
        ("body.ttlMinutes", "int_parsing"),
    ]


async def test_validacion_no_devuelve_lo_que_mando_el_cliente(api: AsyncClient) -> None:
    # FastAPI por defecto repite `input`; aquí no, para no reflejar datos del paciente.
    resp = await api.post(
        "/v1/booking-links",
        headers=API_KEY,
        json={"cupsCode": "890201", "externalRef": "x" * 500},  # supera max_length=200
    )
    body = assert_envelope(resp, 422, "VALIDATION_ERROR")
    assert "x" * 50 not in resp.text
    assert all(set(e) == {"field", "type", "message"} for e in body["data"]["errors"])


async def test_json_malformado_da_validation_error(api: AsyncClient) -> None:
    resp = await api.post(
        "/v1/booking-links",
        headers={**API_KEY, "Content-Type": "application/json"},
        content=b"{no es json",
    )
    body = assert_envelope(resp, 422, "VALIDATION_ERROR")
    assert body["data"]["errors"][0]["type"] == "json_invalid"


# ---------- errores del framework ----------


async def test_ruta_inexistente(api: AsyncClient) -> None:
    resp = await api.get("/v1/no-existe")
    body = assert_envelope(resp, 404, "NOT_FOUND")
    assert body["data"] is None


async def test_metodo_no_permitido(api: AsyncClient) -> None:
    resp = await api.put("/v1/public/booking/hold", headers=bearer("x"))
    assert_envelope(resp, 405, "METHOD_NOT_ALLOWED")
    assert "allow" in resp.headers  # se conserva el header Allow de Starlette
