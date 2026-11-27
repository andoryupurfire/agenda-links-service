"""POST /v1/booking-links (Kapso) y GET /v1/public/booking (frontend)."""

import hashlib
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import BookingSession, Reservation
from app.seed import seed

API_KEY = {"X-API-Key": "test-key"}  # coincide con INTERNAL_API_KEY de conftest
CUPS = "890201"


@pytest.fixture
async def seeded(db: AsyncSession) -> AsyncSession:
    await seed(db)
    return db


async def create_link(api: AsyncClient, **body) -> tuple[str, dict]:
    resp = await api.post("/v1/booking-links", headers=API_KEY, json={"cupsCode": CUPS, **body})
    assert resp.status_code == 201, resp.text
    data = resp.json()
    token = data["url"].rsplit("/agendar/", 1)[1]
    return token, data


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def set_session(db: AsyncSession, session_id: str, sql: str) -> None:
    await db.execute(text(f"UPDATE booking_sessions SET {sql} WHERE id = :id"), {"id": session_id})
    await db.commit()


# ---------- POST /v1/booking-links ----------


async def test_crear_link(api: AsyncClient, seeded: AsyncSession) -> None:
    token, data = await create_link(api, externalRef="kapso-conv-123")

    assert data["url"] == f"http://localhost:5173/agendar/{token}"
    assert len(token) >= 43  # token_urlsafe(32)
    uuid.UUID(data["sessionId"])
    expires = datetime.fromisoformat(data["expiresAt"])
    assert timedelta(minutes=14) < expires - datetime.now(UTC) <= timedelta(minutes=15, seconds=5)

    # En BD solo vive el hash.
    s = await seeded.get(BookingSession, uuid.UUID(data["sessionId"]))
    assert s.token_hash == hashlib.sha256(token.encode()).digest()
    assert s.status == "ACTIVE"
    assert s.external_ref == "kapso-conv-123"


async def test_crear_link_de_30_minutos(api: AsyncClient, seeded: AsyncSession) -> None:
    _, data = await create_link(api, ttlMinutes=30)
    expires = datetime.fromisoformat(data["expiresAt"])
    assert timedelta(minutes=29) < expires - datetime.now(UTC) <= timedelta(minutes=30, seconds=5)


@pytest.mark.parametrize("ttl", [2, 20, 45])
async def test_en_produccion_solo_15_o_30(api: AsyncClient, seeded: AsyncSession, ttl: int) -> None:
    resp = await api.post(
        "/v1/booking-links", headers=API_KEY, json={"cupsCode": CUPS, "ttlMinutes": ttl}
    )
    assert resp.status_code == 422
    assert resp.json()["reasonCode"] == "TTL_NOT_ALLOWED"
    assert resp.json()["message"] == "La vigencia del enlace debe ser de 15 o 30 minutos."


@pytest.mark.parametrize("ttl", [0, -5, "quince"])
async def test_ttl_no_numerico_o_no_positivo(api: AsyncClient, seeded: AsyncSession, ttl) -> None:
    resp = await api.post(
        "/v1/booking-links", headers=API_KEY, json={"cupsCode": CUPS, "ttlMinutes": ttl}
    )
    assert resp.status_code == 422


async def test_en_demo_se_permite_link_de_2_minutos(
    api: AsyncClient, seeded: AsyncSession, settings_override
) -> None:
    settings_override(ENV="demo")
    _, data = await create_link(api, ttlMinutes=2)
    expires = datetime.fromisoformat(data["expiresAt"])
    assert timedelta(minutes=1) < expires - datetime.now(UTC) <= timedelta(minutes=2, seconds=5)


async def test_en_demo_sigue_rechazando_ttl_no_listado(
    api: AsyncClient, seeded: AsyncSession, settings_override
) -> None:
    settings_override(ENV="demo")
    resp = await api.post(
        "/v1/booking-links", headers=API_KEY, json={"cupsCode": CUPS, "ttlMinutes": 5}
    )
    assert resp.status_code == 422
    assert resp.json()["message"] == "La vigencia del enlace debe ser de 2, 15 o 30 minutos."


async def test_sin_ttl_usa_link_ttl_minutes(
    api: AsyncClient, seeded: AsyncSession, settings_override
) -> None:
    settings_override(ENV="demo", LINK_TTL_MINUTES=2)
    _, data = await create_link(api)
    expires = datetime.fromisoformat(data["expiresAt"])
    assert expires - datetime.now(UTC) <= timedelta(minutes=2, seconds=5)


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "otra"}], ids=["sin-key", "key-mala"])
async def test_crear_link_exige_api_key(
    api: AsyncClient, seeded: AsyncSession, headers: dict
) -> None:
    resp = await api.post("/v1/booking-links", headers=headers, json={"cupsCode": CUPS})
    assert resp.status_code == 401
    assert resp.json()["reasonCode"] == "INVALID_API_KEY"


async def test_crear_link_con_servicio_inexistente(api: AsyncClient, seeded: AsyncSession) -> None:
    resp = await api.post("/v1/booking-links", headers=API_KEY, json={"cupsCode": "000000"})
    assert resp.status_code == 422
    assert resp.json()["reasonCode"] == "SERVICE_NOT_FOUND"


# ---------- GET /v1/public/booking ----------


async def test_link_valido_da_200(api: AsyncClient, seeded: AsyncSession) -> None:
    token, _ = await create_link(api)
    resp = await api.get("/v1/public/booking", headers=bearer(token))

    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"
    body = resp.json()
    assert body["status"] == "ACTIVE"
    assert body["service"] == {
        "name": "Consulta de primera vez por medicina general",
        "durationMinutes": 20,
    }
    assert body["sites"] == [{"name": "Sede Principal", "address": None}]
    assert 14 * 60 < body["remainingSeconds"] <= 15 * 60
    # Lo mínimo (Ley 1581): ni token, ni ids internos, ni datos del paciente.
    assert token not in resp.text
    assert set(body) == {"status", "service", "sites", "expiresAt", "remainingSeconds", "hold"}
    assert body["hold"] is None  # todavía no ha apartado cupo


async def test_token_inventado_da_404(api: AsyncClient, seeded: AsyncSession) -> None:
    resp = await api.get("/v1/public/booking", headers=bearer("inventado-" + "x" * 40))
    assert resp.status_code == 404
    assert resp.json()["reasonCode"] == "LINK_NOT_FOUND"


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Basic abc"}], ids=["sin", "basic"])
async def test_sin_bearer_da_401(api: AsyncClient, headers: dict) -> None:
    resp = await api.get("/v1/public/booking", headers=headers)
    assert resp.status_code == 401
    assert resp.json()["reasonCode"] == "MISSING_TOKEN"


async def test_link_vencido_da_410_y_se_marca_expired(
    api: AsyncClient, seeded: AsyncSession
) -> None:
    token, data = await create_link(api)
    sid = data["sessionId"]
    # Un hold vivo de esa sesión debe liberarse al detectar el vencimiento.
    prof_id = await seeded.scalar(text("SELECT min(id) FROM professionals"))
    seeded.add(
        Reservation(
            session_id=uuid.UUID(sid),
            professional_id=prof_id,
            service_id=await seeded.scalar(text("SELECT id FROM services")),
            period=Range(
                datetime(2026, 12, 1, 14, 0, tzinfo=UTC),
                datetime(2026, 12, 1, 14, 20, tzinfo=UTC),
            ),
            hold_expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )
    )
    await seeded.commit()
    await set_session(
        seeded,
        sid,
        "created_at = now() - interval '20 minutes', expires_at = now() - interval '1 second'",
    )

    resp = await api.get("/v1/public/booking", headers=bearer(token))
    assert resp.status_code == 410
    assert resp.json()["reasonCode"] == "LINK_EXPIRED"

    seeded.expire_all()
    session = await seeded.get(BookingSession, uuid.UUID(sid))
    assert session.status == "EXPIRED"
    statuses = (await seeded.scalars(select(Reservation.status))).all()
    assert statuses == ["EXPIRED"]


@pytest.mark.parametrize(
    ("status", "reason"),
    [("USED", "LINK_USED"), ("EXPIRED", "LINK_EXPIRED"), ("REVOKED", "LINK_REVOKED")],
)
async def test_link_usado_vencido_o_revocado_da_410(
    api: AsyncClient, seeded: AsyncSession, status: str, reason: str
) -> None:
    token, data = await create_link(api)
    await set_session(seeded, data["sessionId"], f"status = '{status}'")

    resp = await api.get("/v1/public/booking", headers=bearer(token))
    assert resp.status_code == 410
    assert resp.json()["reasonCode"] == reason
    assert resp.json()["message"]  # mensaje en español para el usuario
