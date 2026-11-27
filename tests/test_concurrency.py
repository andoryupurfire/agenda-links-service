"""Concurrencia real contra PostgreSQL (basado en poc_holds_concurrencia.py).

N sesiones pidiendo el mismo cupo a la vez → exactamente 1 recibe 201. La garantía la da el
EXCLUDE `no_overlap`, no Python: estas peticiones corren en paralelo, cada una con su propia
conexión y transacción.
"""

import asyncio
from collections import Counter
from collections.abc import AsyncIterator

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Reservation
from app.seed import seed
from tests.test_availability import local, next_monday
from tests.test_booking_links import bearer, create_link

N = 50
HOLD = "/v1/public/booking/hold"


@pytest.fixture
async def tokens(api: AsyncClient, db: AsyncSession) -> AsyncIterator[list[str]]:
    await seed(db)
    yield [(await create_link(api))[0] for _ in range(N)]


async def hold(api: AsyncClient, token: str, start, prof: int = 1):
    return await api.post(
        HOLD, headers=bearer(token), json={"professionalId": prof, "start": start.isoformat()}
    )


async def held_count(db: AsyncSession) -> int:
    db.expire_all()
    return len((await db.scalars(select(Reservation).where(Reservation.status == "HELD"))).all())


async def test_50_sesiones_por_el_mismo_cupo_gana_exactamente_una(
    api: AsyncClient, db: AsyncSession, tokens: list[str]
) -> None:
    start = local(next_monday(), 8)
    responses = await asyncio.gather(*(hold(api, t, start) for t in tokens))

    codes = Counter(r.status_code for r in responses)
    assert codes == {201: 1, 409: N - 1}, codes
    assert {r.json()["reasonCode"] for r in responses if r.status_code == 409} == {"SLOT_TAKEN"}
    assert await held_count(db) == 1


async def test_el_ganador_confirma_y_el_link_no_se_reutiliza(
    api: AsyncClient, db: AsyncSession, tokens: list[str]
) -> None:
    start = local(next_monday(), 8)
    responses = await asyncio.gather(*(hold(api, t, start) for t in tokens))
    winner = tokens[[r.status_code for r in responses].index(201)]

    headers = {**bearer(winner), "Idempotency-Key": "k1"}
    assert (await api.post("/v1/public/booking/confirm", headers=headers)).status_code == 200
    again = await api.post(
        "/v1/public/booking/confirm", headers={**bearer(winner), "Idempotency-Key": "k2"}
    )
    assert again.status_code == 410
    # Ya confirmado, los perdedores siguen sin poder tomarlo.
    loser = next(t for t in tokens if t != winner)
    assert (await hold(api, loser, start)).status_code == 409


async def test_doble_click_en_confirmar_devuelve_la_misma_cita(
    api: AsyncClient, db: AsyncSession, tokens: list[str]
) -> None:
    token = tokens[0]
    assert (await hold(api, token, local(next_monday(), 8))).status_code == 201
    headers = {**bearer(token), "Idempotency-Key": "doble-click"}
    a, b = await asyncio.gather(
        api.post("/v1/public/booking/confirm", headers=headers),
        api.post("/v1/public/booking/confirm", headers=headers),
    )
    assert (a.status_code, b.status_code) == (200, 200)
    assert a.json()["appointmentId"] == b.json()["appointmentId"]


async def test_hold_vencido_no_bloquea_a_otro(
    api: AsyncClient, db: AsyncSession, tokens: list[str]
) -> None:
    a, b = tokens[0], tokens[1]
    start = local(next_monday(), 8)
    assert (await hold(api, a, start)).status_code == 201
    await db.execute(text("UPDATE reservations SET hold_expires_at = now() - interval '1 second'"))
    await db.commit()

    assert (await hold(api, b, start)).status_code == 201
    late = await api.post(
        "/v1/public/booking/confirm", headers={**bearer(a), "Idempotency-Key": "tarde"}
    )
    assert late.status_code == 409
    assert late.json()["reasonCode"] == "NO_ACTIVE_HOLD"


async def test_una_sesion_disparando_holds_en_paralelo_queda_con_uno_solo(
    api: AsyncClient, db: AsyncSession, tokens: list[str]
) -> None:
    """FOR UPDATE sobre la sesión serializa sus holds: nunca dos HELD de la misma sesión."""
    token = tokens[0]
    day = next_monday()
    starts = [local(day, 8, m) for m in (0, 20, 40)] + [local(day, 9, m) for m in (0, 20, 40)]
    responses = await asyncio.gather(*(hold(api, token, s) for s in starts))
    assert all(r.status_code == 201 for r in responses)
    rows = (await db.scalars(select(Reservation))).all()
    assert Counter(r.status for r in rows) == {"HELD": 1, "RELEASED": len(starts) - 1}
