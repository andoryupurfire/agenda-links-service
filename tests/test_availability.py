"""Disponibilidad = horarios − reservas activas − ocupado externo (AgendaProvider)."""

import uuid
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, date, datetime, time, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import text, update
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.ext.asyncio import AsyncSession

from app.agenda.base import BusyInterval, get_agenda_provider
from app.main import app
from app.models import Professional, Reservation
from app.seed import seed
from app.services.availability import TZ, ScheduleBlock, Slot, generate_slots, remove_busy
from tests.test_booking_links import bearer, create_link

# ---------- funciones puras ----------

MONDAY = date(2027, 3, 1)  # lunes


def local(d: date, h: int, m: int = 0) -> datetime:
    return datetime.combine(d, time(h, m), TZ)


def test_genera_slots_de_20_min_en_hora_de_bogota() -> None:
    blocks = [ScheduleBlock(1, 1, time(8, 0), time(12, 0))]
    slots = generate_slots(blocks, 20, MONDAY, MONDAY, not_before=local(MONDAY, 0))
    assert len(slots) == 12
    assert slots[0] == Slot(1, local(MONDAY, 8), local(MONDAY, 8, 20))
    assert slots[0].start.astimezone(UTC).hour == 13  # Bogotá es UTC-5
    assert slots[-1].end == local(MONDAY, 12)


def test_bloque_no_multiplo_descarta_el_resto() -> None:
    blocks = [ScheduleBlock(1, 1, time(8, 0), time(8, 50))]
    slots = generate_slots(blocks, 20, MONDAY, MONDAY, not_before=local(MONDAY, 0))
    assert [s.start for s in slots] == [local(MONDAY, 8), local(MONDAY, 8, 20)]


def test_solo_los_dias_del_horario() -> None:
    blocks = [ScheduleBlock(1, 1, time(8, 0), time(9, 0))]  # solo lunes
    slots = generate_slots(blocks, 20, MONDAY, MONDAY + timedelta(days=6), local(MONDAY, 0))
    assert {s.start.date() for s in slots} == {MONDAY}


def test_descarta_slots_que_ya_empezaron() -> None:
    blocks = [ScheduleBlock(1, 1, time(8, 0), time(9, 0))]
    slots = generate_slots(blocks, 20, MONDAY, MONDAY, not_before=local(MONDAY, 8, 5))
    assert [s.start for s in slots] == [local(MONDAY, 8, 20), local(MONDAY, 8, 40)]


def test_remove_busy_quita_solapes_parciales_y_respeta_contiguos() -> None:
    slots = [Slot(1, local(MONDAY, 8, m), local(MONDAY, 8, m + 20)) for m in (0, 20)] + [
        Slot(2, local(MONDAY, 8), local(MONDAY, 8, 20))
    ]
    busy = {1: [(local(MONDAY, 8, 10), local(MONDAY, 8, 20))]}  # termina justo donde empieza 8:20
    assert remove_busy(slots, busy) == slots[1:]


# ---------- GET /v1/public/booking/slots ----------


# Cupos por día con los datos semilla: 2 profesionales x (07-12: 15 + 14-20: 18).
DAY_SLOTS = 2 * (15 + 18)


def next_monday() -> date:
    today = datetime.now(TZ).date()
    return today + timedelta(days=7 - today.weekday())  # siempre en el futuro


class FakeAgenda:
    def __init__(self, busy: dict[str, list[BusyInterval]]) -> None:
        self._busy = busy
        self.calls: list[Sequence[str]] = []

    async def busy(
        self, calendar_ids: Sequence[str], start: datetime, end: datetime
    ) -> dict[str, list[BusyInterval]]:
        self.calls.append(list(calendar_ids))
        return {c: self._busy.get(c, []) for c in calendar_ids}


@pytest.fixture
async def ctx(api: AsyncClient, db: AsyncSession) -> AsyncIterator[dict]:
    await seed(db)
    token, data = await create_link(api)
    yield {"api": api, "db": db, "token": token, "sid": uuid.UUID(data["sessionId"])}
    app.dependency_overrides.pop(get_agenda_provider, None)


async def get_slots(ctx: dict, day: date, to: date | None = None, token: str | None = None):
    params = {"from": day.isoformat(), "to": (to or day).isoformat()}
    return await ctx["api"].get(
        "/v1/public/booking/slots", params=params, headers=bearer(token or ctx["token"])
    )


def starts(body: dict, prof_id: int) -> list[datetime]:
    return [
        datetime.fromisoformat(s["start"]) for s in body["slots"] if s["professionalId"] == prof_id
    ]


async def add_reservation(
    ctx: dict,
    prof: int,
    start: datetime,
    minutes: int = 20,
    status: str = "CONFIRMED",
    hold_minutes: int = 5,
    own: bool = False,
) -> None:
    db: AsyncSession = ctx["db"]
    if own:
        session_id = ctx["sid"]
    else:  # otra sesión (otro paciente)
        _, other = await create_link(ctx["api"])
        session_id = uuid.UUID(other["sessionId"])
    db.add(
        Reservation(
            session_id=session_id,
            professional_id=prof,
            service_id=await db.scalar(text("SELECT id FROM services")),
            period=Range(start, start + timedelta(minutes=minutes), bounds="[)"),
            status=status,
            hold_expires_at=(
                datetime.now(UTC) + timedelta(minutes=hold_minutes) if status == "HELD" else None
            ),
        )
    )
    await db.commit()


async def test_dia_completo_sin_reservas(ctx: dict) -> None:
    day = next_monday()
    resp = await get_slots(ctx, day)
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"
    body = resp.json()
    assert body["timezone"] == "America/Bogota"
    assert body["durationMinutes"] == 20
    assert len(body["slots"]) == DAY_SLOTS
    first = body["slots"][0]
    assert first["start"] == local(day, 7).isoformat()  # con offset -05:00
    assert first["professionalName"] in {"Dra. Ana Gómez", "Dr. Carlos Ruiz"}
    assert first["siteName"] == "Sede Principal"
    assert first["heldByMe"] is False


async def test_dia_sin_horario_no_tiene_slots(ctx: dict) -> None:
    await ctx["db"].execute(text("DELETE FROM work_schedules WHERE weekday = 6"))
    await ctx["db"].commit()
    resp = await get_slots(ctx, next_monday() + timedelta(days=5))  # sábado
    assert resp.status_code == 200
    assert resp.json()["slots"] == []


async def test_cita_confirmada_bloquea_solo_a_su_profesional(ctx: dict) -> None:
    day = next_monday()
    await add_reservation(ctx, prof=1, start=local(day, 8))
    body = (await get_slots(ctx, day)).json()
    assert local(day, 8) not in starts(body, 1)
    assert local(day, 8) in starts(body, 2)
    assert len(body["slots"]) == DAY_SLOTS - 1


async def test_cita_desalineada_bloquea_dos_slots(ctx: dict) -> None:
    day = next_monday()
    await add_reservation(ctx, prof=1, start=local(day, 8, 10))  # 08:10-08:30
    s1 = starts((await get_slots(ctx, day)).json(), 1)
    assert local(day, 8) not in s1
    assert local(day, 8, 20) not in s1
    assert local(day, 8, 40) in s1


async def test_hold_activo_de_otra_sesion_bloquea(ctx: dict) -> None:
    day = next_monday()
    await add_reservation(ctx, prof=1, start=local(day, 9), status="HELD")
    assert local(day, 9) not in starts((await get_slots(ctx, day)).json(), 1)


async def test_hold_vencido_no_bloquea(ctx: dict) -> None:
    day = next_monday()
    await add_reservation(ctx, prof=1, start=local(day, 9), status="HELD", hold_minutes=-1)
    assert local(day, 9) in starts((await get_slots(ctx, day)).json(), 1)


@pytest.mark.parametrize("status", ["RELEASED", "EXPIRED", "CANCELLED"])
async def test_reservas_inactivas_no_bloquean(ctx: dict, status: str) -> None:
    day = next_monday()
    await add_reservation(ctx, prof=1, start=local(day, 9), status=status)
    assert local(day, 9) in starts((await get_slots(ctx, day)).json(), 1)


async def test_mi_propio_hold_aparece_marcado(ctx: dict) -> None:
    day = next_monday()
    await add_reservation(ctx, prof=1, start=local(day, 9), status="HELD", own=True)
    body = (await get_slots(ctx, day)).json()
    mine = [s for s in body["slots"] if s["heldByMe"]]
    assert len(mine) == 1
    assert mine[0]["professionalId"] == 1
    assert datetime.fromisoformat(mine[0]["start"]) == local(day, 9)
    assert len(body["slots"]) == DAY_SLOTS


async def test_ocupado_externo_bloquea(ctx: dict) -> None:
    day = next_monday()
    db: AsyncSession = ctx["db"]
    await db.execute(update(Professional).where(Professional.id == 1).values(calendar_id="cal-1"))
    await db.commit()
    fake = FakeAgenda({"cal-1": [BusyInterval(local(day, 10), local(day, 11))]})
    app.dependency_overrides[get_agenda_provider] = lambda: fake

    s1 = starts((await get_slots(ctx, day)).json(), 1)
    assert fake.calls == [["cal-1"]]  # solo se consulta a quien tiene calendario
    for m in (0, 20, 40):
        assert local(day, 10, m) not in s1
    assert local(day, 11) in s1


async def test_varios_dias_ordenados(ctx: dict) -> None:
    day = next_monday()
    body = (await get_slots(ctx, day, to=day + timedelta(days=6))).json()
    assert len(body["slots"]) == DAY_SLOTS * 7  # lunes a domingo
    keys = [(s["start"], s["professionalName"]) for s in body["slots"]]
    assert keys == sorted(keys)


async def test_sin_rango_usa_la_semana_desde_hoy(ctx: dict) -> None:
    resp = await ctx["api"].get("/v1/public/booking/slots", headers=bearer(ctx["token"]))
    assert resp.status_code == 200
    now = datetime.now(UTC)
    for s in resp.json()["slots"]:
        start = datetime.fromisoformat(s["start"])
        assert start > now
        assert start.astimezone(TZ).date() <= datetime.now(TZ).date() + timedelta(days=6)


@pytest.mark.parametrize(("offset_to", "reason"), [(-1, "INVALID_RANGE"), (14, "RANGE_TOO_LARGE")])
async def test_rango_invalido(ctx: dict, offset_to: int, reason: str) -> None:
    day = next_monday()
    resp = await get_slots(ctx, day, to=day + timedelta(days=offset_to))
    assert resp.status_code == 422
    assert resp.json()["reasonCode"] == reason


async def test_link_vencido_da_410(ctx: dict) -> None:
    await ctx["db"].execute(
        text(
            "UPDATE booking_sessions SET created_at = now() - interval '20 minutes',"
            " expires_at = now() - interval '1 second' WHERE id = :id"
        ),
        {"id": ctx["sid"]},
    )
    await ctx["db"].commit()
    resp = await get_slots(ctx, next_monday())
    assert resp.status_code == 410
    assert resp.json()["reasonCode"] == "LINK_EXPIRED"


async def test_token_inventado_da_404(ctx: dict) -> None:
    resp = await get_slots(ctx, next_monday(), token="inventado")
    assert resp.status_code == 404
