"""POST/DELETE /v1/public/booking/hold y POST /v1/public/booking/confirm."""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agenda.base import BusyInterval, get_agenda_provider
from app.main import app
from app.models import BookingSession, Professional, Reservation, Site
from app.seed import seed
from tests.test_availability import FakeAgenda, add_reservation, local, next_monday
from tests.test_booking_links import bearer, create_link

HOLD = "/v1/public/booking/hold"
CONFIRM = "/v1/public/booking/confirm"


@pytest.fixture
async def ctx(api: AsyncClient, db: AsyncSession) -> AsyncIterator[dict]:
    await seed(db)
    token, data = await create_link(api)
    yield {"api": api, "db": db, "token": token, "sid": uuid.UUID(data["sessionId"])}
    app.dependency_overrides.pop(get_agenda_provider, None)


async def hold(ctx: dict, start: datetime, prof: int = 1, token: str | None = None):
    return await ctx["api"].post(
        HOLD,
        headers=bearer(token or ctx["token"]),
        json={"professionalId": prof, "start": start.isoformat()},
    )


async def confirm(ctx: dict, key: str = "key-1", token: str | None = None):
    headers = bearer(token or ctx["token"])
    if key:
        headers["Idempotency-Key"] = key
    return await ctx["api"].post(CONFIRM, headers=headers)


async def reservations(ctx: dict, session_id: uuid.UUID | None = None) -> list[Reservation]:
    db: AsyncSession = ctx["db"]
    db.expire_all()
    stmt = select(Reservation).order_by(Reservation.created_at)
    if session_id:
        stmt = stmt.where(Reservation.session_id == session_id)
    return list((await db.scalars(stmt)).all())


async def db_now(ctx: dict) -> datetime:
    return await ctx["db"].scalar(text("SELECT now()"))


async def set_session(ctx: dict, sql: str, session_id: uuid.UUID | None = None) -> None:
    await ctx["db"].execute(
        text(f"UPDATE booking_sessions SET {sql} WHERE id = :id"), {"id": session_id or ctx["sid"]}
    )
    await ctx["db"].commit()


async def expire_link(ctx: dict) -> None:
    await set_session(
        ctx, "created_at = now() - interval '20 minutes', expires_at = now() - interval '1 second'"
    )


# ---------- POST /hold ----------


async def test_hold_valido(ctx: dict) -> None:
    start = local(next_monday(), 8)
    resp = await hold(ctx, start)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert datetime.fromisoformat(body["start"]) == start
    assert datetime.fromisoformat(body["end"]) == start + timedelta(minutes=20)
    assert body["professionalId"] == 1
    remaining = datetime.fromisoformat(body["holdExpiresAt"]) - datetime.now(UTC)
    assert timedelta(minutes=4) < remaining <= timedelta(minutes=5, seconds=5)  # HOLD_TTL=5

    [r] = await reservations(ctx)
    assert (r.status, r.session_id, r.period.lower) == ("HELD", ctx["sid"], start)


async def test_hold_no_pasa_del_vencimiento_del_link(ctx: dict) -> None:
    await set_session(ctx, "expires_at = now() + interval '2 minutes'")
    resp = await hold(ctx, local(next_monday(), 8))
    assert resp.status_code == 201
    session = await ctx["db"].get(BookingSession, ctx["sid"])
    await ctx["db"].refresh(session)
    assert datetime.fromisoformat(resp.json()["holdExpiresAt"]) == session.expires_at


@pytest.mark.parametrize(
    ("day_offset", "hour", "minute", "prof"),
    [
        (0, 8, 10, 1),  # desalineado con la grilla de 20 min
        (0, 12, 0, 1),  # fuera del bloque (almuerzo)
        (0, 11, 50, 1),  # empieza dentro pero termina fuera del bloque
        (0, 6, 40, 1),  # antes de abrir (07:00)
        (6, 20, 0, 1),  # domingo, ya cerrado (20:00)
        (6, 19, 50, 1),  # domingo, termina después del cierre
        (0, 8, 0, 999),  # profesional inexistente
    ],
    ids=[
        "desalineado",
        "almuerzo",
        "se-sale-del-bloque",
        "antes-de-abrir",
        "despues-de-cerrar",
        "pasa-el-cierre",
        "prof-999",
    ],
)
async def test_hold_rechaza_cupo_fuera_del_horario(
    ctx: dict, day_offset: int, hour: int, minute: int, prof: int
) -> None:
    start = local(next_monday() + timedelta(days=day_offset), hour, minute)
    resp = await hold(ctx, start, prof=prof)
    assert resp.status_code == 422
    assert resp.json()["reasonCode"] == "SLOT_NOT_IN_SCHEDULE"
    assert await reservations(ctx) == []


async def test_hold_rechaza_profesional_que_no_presta_el_servicio(ctx: dict) -> None:
    db: AsyncSession = ctx["db"]
    site_id = await db.scalar(select(Site.id))
    other = Professional(full_name="Dr. Sin Servicio", site_id=site_id)
    db.add(other)
    await db.commit()
    # Con horario propio, pero sin el servicio de la sesión.
    await db.execute(
        text(
            "INSERT INTO work_schedules (professional_id, weekday, start_time, end_time)"
            " VALUES (:p, 1, '08:00', '12:00')"
        ),
        {"p": other.id},
    )
    await db.commit()
    resp = await hold(ctx, local(next_monday(), 8), prof=other.id)
    assert resp.status_code == 422
    assert resp.json()["reasonCode"] == "SLOT_NOT_IN_SCHEDULE"


async def test_hold_rechaza_profesional_inactivo(ctx: dict) -> None:
    await ctx["db"].execute(update(Professional).where(Professional.id == 1).values(active=False))
    await ctx["db"].commit()
    resp = await hold(ctx, local(next_monday(), 8))
    assert resp.status_code == 422
    assert resp.json()["reasonCode"] == "SLOT_NOT_IN_SCHEDULE"


async def test_hold_rechaza_cupo_en_el_pasado(ctx: dict) -> None:
    last_monday = next_monday() - timedelta(days=7)
    resp = await hold(ctx, local(last_monday, 8))
    assert resp.status_code == 422
    assert resp.json()["reasonCode"] == "SLOT_IN_PAST"


async def test_hold_exige_fecha_con_zona_horaria(ctx: dict) -> None:
    naive = local(next_monday(), 8).replace(tzinfo=None).isoformat()
    resp = await ctx["api"].post(
        HOLD, headers=bearer(ctx["token"]), json={"professionalId": 1, "start": naive}
    )
    assert resp.status_code == 422


@pytest.mark.parametrize("status", ["CONFIRMED", "HELD"])
async def test_hold_sobre_cupo_tomado_da_409(ctx: dict, status: str) -> None:
    start = local(next_monday(), 8)
    await add_reservation(ctx, prof=1, start=start, status=status)
    resp = await hold(ctx, start)
    assert resp.status_code == 409
    assert resp.json()["reasonCode"] == "SLOT_TAKEN"


async def test_hold_sobre_cita_solapada_no_identica_da_409(ctx: dict) -> None:
    day = next_monday()
    await add_reservation(ctx, prof=1, start=local(day, 8, 10))  # 08:10-08:30
    assert (await hold(ctx, local(day, 8, 20))).status_code == 409


async def test_hold_vencido_de_otro_no_bloquea_y_queda_expired(ctx: dict) -> None:
    start = local(next_monday(), 8)
    await add_reservation(ctx, prof=1, start=start, status="HELD", hold_minutes=-1)
    resp = await hold(ctx, start)
    assert resp.status_code == 201
    statuses = sorted(r.status for r in await reservations(ctx))
    assert statuses == ["EXPIRED", "HELD"]


async def test_hold_ocupado_en_agenda_externa_da_409(ctx: dict) -> None:
    day = next_monday()
    await ctx["db"].execute(
        update(Professional).where(Professional.id == 1).values(calendar_id="cal-1")
    )
    await ctx["db"].commit()
    fake = FakeAgenda({"cal-1": [BusyInterval(local(day, 8, 10), local(day, 8, 15))]})
    app.dependency_overrides[get_agenda_provider] = lambda: fake
    resp = await hold(ctx, local(day, 8))
    assert resp.status_code == 409
    assert resp.json()["reasonCode"] == "SLOT_TAKEN"


async def test_nuevo_hold_libera_el_anterior(ctx: dict) -> None:
    day = next_monday()
    assert (await hold(ctx, local(day, 8))).status_code == 201
    assert (await hold(ctx, local(day, 9), prof=2)).status_code == 201
    rows = await reservations(ctx)
    assert [(r.status, r.professional_id) for r in rows] == [("RELEASED", 1), ("HELD", 2)]


async def test_repetir_el_mismo_hold_funciona(ctx: dict) -> None:
    start = local(next_monday(), 8)
    assert (await hold(ctx, start)).status_code == 201
    assert (await hold(ctx, start)).status_code == 201
    assert sorted(r.status for r in await reservations(ctx)) == ["HELD", "RELEASED"]


async def test_si_el_nuevo_cupo_esta_tomado_conserva_el_hold_anterior(ctx: dict) -> None:
    day = next_monday()
    assert (await hold(ctx, local(day, 8))).status_code == 201
    await add_reservation(ctx, prof=1, start=local(day, 9))
    assert (await hold(ctx, local(day, 9))).status_code == 409
    [mine] = await reservations(ctx, ctx["sid"])
    assert (mine.status, mine.period.lower) == ("HELD", local(day, 8))


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("status = 'USED'", "LINK_USED"),
        ("status = 'REVOKED'", "LINK_REVOKED"),
        (
            "created_at = now() - interval '20 minutes', expires_at = now() - interval '1 second'",
            "LINK_EXPIRED",
        ),
    ],
    ids=["usado", "revocado", "vencido"],
)
async def test_hold_con_link_no_activo_da_410(ctx: dict, sql: str, reason: str) -> None:
    await set_session(ctx, sql)
    resp = await hold(ctx, local(next_monday(), 8))
    assert resp.status_code == 410
    assert resp.json()["reasonCode"] == reason


async def test_hold_devuelve_segundos_restantes(ctx: dict) -> None:
    resp = await hold(ctx, local(next_monday(), 8))
    assert resp.status_code == 201
    assert 4 * 60 < resp.json()["holdRemainingSeconds"] <= 5 * 60  # HOLD_TTL=5


async def test_segundos_del_hold_no_pasan_del_link(ctx: dict) -> None:
    await set_session(ctx, "expires_at = now() + interval '2 minutes'")
    body = (await hold(ctx, local(next_monday(), 8))).json()
    assert 60 < body["holdRemainingSeconds"] <= 120
    booking = (await get_booking(ctx)).json()
    assert body["holdRemainingSeconds"] - booking["remainingSeconds"] in (0, 1)  # mismo vencimiento


# ---------- GET /v1/public/booking: hold actual ----------


async def get_booking(ctx: dict):
    return await ctx["api"].get("/v1/public/booking", headers=bearer(ctx["token"]))


async def test_booking_sin_hold_trae_hold_null(ctx: dict) -> None:
    assert (await get_booking(ctx)).json()["hold"] is None


async def test_booking_trae_el_hold_actual_para_recuperarlo_al_recargar(ctx: dict) -> None:
    start = local(next_monday(), 8)
    created = (await hold(ctx, start)).json()
    body = (await get_booking(ctx)).json()
    h = body["hold"]
    assert set(h) == {
        "professionalId",
        "professionalName",
        "siteName",
        "start",
        "end",
        "holdExpiresAt",
        "holdRemainingSeconds",
    }
    assert (h["professionalId"], h["professionalName"], h["siteName"]) == (
        1,
        "Dra. Ana Gómez",
        "Sede Principal",
    )
    assert datetime.fromisoformat(h["start"]) == start
    assert datetime.fromisoformat(h["end"]) == start + timedelta(minutes=20)
    assert h["start"] == created["start"]  # mismo formato que /slots y /hold (-05:00)
    assert h["holdExpiresAt"] == created["holdExpiresAt"]
    assert 4 * 60 < h["holdRemainingSeconds"] <= 5 * 60
    assert h["holdRemainingSeconds"] <= body["remainingSeconds"]


async def test_booking_muestra_solo_el_hold_vigente(ctx: dict) -> None:
    day = next_monday()
    await hold(ctx, local(day, 8))
    await hold(ctx, local(day, 9), prof=2)  # el primero queda RELEASED
    h = (await get_booking(ctx)).json()["hold"]
    assert (h["professionalId"], datetime.fromisoformat(h["start"])) == (2, local(day, 9))


async def test_booking_con_hold_vencido_trae_hold_null(ctx: dict) -> None:
    await hold(ctx, local(next_monday(), 8))
    await ctx["db"].execute(
        text("UPDATE reservations SET hold_expires_at = now() - interval '1 second'")
    )
    await ctx["db"].commit()
    assert (await get_booking(ctx)).json()["hold"] is None


async def test_booking_tras_soltar_trae_hold_null(ctx: dict) -> None:
    await hold(ctx, local(next_monday(), 8))
    await ctx["api"].delete(HOLD, headers=bearer(ctx["token"]))
    assert (await get_booking(ctx)).json()["hold"] is None


# ---------- DELETE /hold ----------


async def test_soltar_hold_libera_el_cupo(ctx: dict) -> None:
    start = local(next_monday(), 8)
    await hold(ctx, start)
    resp = await ctx["api"].delete(HOLD, headers=bearer(ctx["token"]))
    assert resp.status_code == 204
    [r] = await reservations(ctx)
    assert r.status == "RELEASED"
    # Otro paciente ya puede tomarlo.
    other_token, _ = await create_link(ctx["api"])
    assert (await hold(ctx, start, token=other_token)).status_code == 201


async def test_soltar_sin_hold_es_idempotente(ctx: dict) -> None:
    resp = await ctx["api"].delete(HOLD, headers=bearer(ctx["token"]))
    assert resp.status_code == 204


async def test_soltar_con_link_vencido_da_410_y_libera(ctx: dict) -> None:
    await hold(ctx, local(next_monday(), 8))
    await expire_link(ctx)
    resp = await ctx["api"].delete(HOLD, headers=bearer(ctx["token"]))
    assert resp.status_code == 410
    [r] = await reservations(ctx)
    assert r.status == "EXPIRED"


# ---------- POST /confirm ----------


async def test_confirmar(ctx: dict) -> None:
    start = local(next_monday(), 8)
    await hold(ctx, start)
    resp = await confirm(ctx)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "CONFIRMED"
    assert datetime.fromisoformat(body["start"]) == start
    assert body["professionalName"] == "Dra. Ana Gómez"
    assert body["siteName"] == "Sede Principal"
    assert body["serviceName"] == "Consulta de primera vez por medicina general"

    [r] = await reservations(ctx)
    assert str(r.id) == body["appointmentId"]
    assert (r.status, r.hold_expires_at, r.idempotency_key) == ("CONFIRMED", None, "key-1")
    assert r.confirmed_at is not None
    session = await ctx["db"].get(BookingSession, ctx["sid"])
    await ctx["db"].refresh(session)
    assert (session.status, session.used_at is not None) == ("USED", True)

    # Link de un solo uso.
    after = await ctx["api"].get("/v1/public/booking", headers=bearer(ctx["token"]))
    assert after.status_code == 410
    assert after.json()["reasonCode"] == "LINK_USED"


async def test_confirmar_es_idempotente(ctx: dict) -> None:
    await hold(ctx, local(next_monday(), 8))
    first = await confirm(ctx, key="abc")
    second = await confirm(ctx, key="abc")
    assert (first.status_code, second.status_code) == (200, 200)
    assert first.json() == second.json()
    assert len(await reservations(ctx)) == 1


async def test_confirmar_con_otra_key_tras_confirmar_da_410(ctx: dict) -> None:
    await hold(ctx, local(next_monday(), 8))
    assert (await confirm(ctx, key="abc")).status_code == 200
    resp = await confirm(ctx, key="otra")
    assert resp.status_code == 410
    assert resp.json()["reasonCode"] == "LINK_USED"


async def test_confirmar_sin_idempotency_key_da_422(ctx: dict) -> None:
    await hold(ctx, local(next_monday(), 8))
    resp = await confirm(ctx, key="")
    assert resp.status_code == 422
    assert resp.json()["reasonCode"] == "MISSING_IDEMPOTENCY_KEY"


async def test_key_de_otra_sesion_da_422(ctx: dict) -> None:
    await hold(ctx, local(next_monday(), 8))
    assert (await confirm(ctx, key="compartida")).status_code == 200
    other_token, _ = await create_link(ctx["api"])
    await hold(ctx, local(next_monday(), 9), token=other_token)
    resp = await confirm(ctx, key="compartida", token=other_token)
    assert resp.status_code == 422
    assert resp.json()["reasonCode"] == "IDEMPOTENCY_KEY_REUSED"


async def test_confirmar_sin_hold_da_409(ctx: dict) -> None:
    resp = await confirm(ctx)
    assert resp.status_code == 409
    assert resp.json()["reasonCode"] == "NO_ACTIVE_HOLD"


async def test_confirmar_con_hold_vencido_da_409_y_lo_expira(ctx: dict) -> None:
    await hold(ctx, local(next_monday(), 8))
    await ctx["db"].execute(
        text("UPDATE reservations SET hold_expires_at = now() - interval '1 second'")
    )
    await ctx["db"].commit()
    resp = await confirm(ctx)
    assert resp.status_code == 409
    assert resp.json()["reasonCode"] == "NO_ACTIVE_HOLD"
    [r] = await reservations(ctx)
    assert r.status == "EXPIRED"
    session = await ctx["db"].get(BookingSession, ctx["sid"])
    await ctx["db"].refresh(session)
    assert session.status == "ACTIVE"  # el link sigue sirviendo para elegir otro cupo


async def test_confirmar_con_link_vencido_da_410(ctx: dict) -> None:
    await hold(ctx, local(next_monday(), 8))
    await expire_link(ctx)
    resp = await confirm(ctx)
    assert resp.status_code == 410
    assert resp.json()["reasonCode"] == "LINK_EXPIRED"
    [r] = await reservations(ctx)
    assert r.status == "EXPIRED"


async def test_confirmar_con_token_inventado_da_404(ctx: dict) -> None:
    resp = await confirm(ctx, token="inventado")
    assert resp.status_code == 404
    assert resp.json()["reasonCode"] == "LINK_NOT_FOUND"
