"""Las invariantes de reservas viven en la BD: estos tests las ejercitan directamente."""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import BookingSession, Professional, Reservation, Service, Site

EXCLUSION_VIOLATION = "23P01"
UNIQUE_VIOLATION = "23505"
CHECK_VIOLATION = "23514"

# 2026-12-01 09:00 America/Bogota (UTC-5)
T0 = datetime(2026, 12, 1, 14, 0, tzinfo=UTC)


def slot(start_min: int, end_min: int) -> Range[datetime]:
    return Range(T0 + timedelta(minutes=start_min), T0 + timedelta(minutes=end_min), bounds="[)")


def pg_error(exc: IntegrityError) -> tuple[str | None, str | None]:
    """(sqlstate, constraint_name) de la excepción original de asyncpg."""
    cause = exc.orig.__cause__  # type: ignore[union-attr]
    return getattr(cause, "sqlstate", None), getattr(cause, "constraint_name", None)


async def expect_violation(db: AsyncSession, sqlstate: str, constraint: str) -> None:
    with pytest.raises(IntegrityError) as info:
        await db.commit()
    await db.rollback()
    assert pg_error(info.value) == (sqlstate, constraint)


@pytest.fixture
async def world(db: AsyncSession) -> dict:
    site = Site(name="Sede Test")
    service = Service(cups_code="890201", name="Consulta", duration_minutes=20)
    p1 = Professional(full_name="Prof Uno", site=site)
    p2 = Professional(full_name="Prof Dos", site=site)
    db.add_all([site, service, p1, p2])
    await db.flush()
    sessions = [new_session(service) for _ in range(3)]
    db.add_all(sessions)
    await db.commit()
    return {"service": service, "p1": p1, "p2": p2, "sessions": sessions}


def new_session(service: Service) -> BookingSession:
    token = secrets.token_urlsafe(32)
    return BookingSession(
        token_hash=hashlib.sha256(token.encode()).digest(),
        service_id=service.id,
        expires_at=datetime.now(UTC) + timedelta(minutes=15),
    )


def reservation(w: dict, *, session: int, prof: str, period: Range, status: str = "HELD"):
    return Reservation(
        session_id=w["sessions"][session].id,
        professional_id=w[prof].id,
        service_id=w["service"].id,
        period=period,
        status=status,
        hold_expires_at=datetime.now(UTC) + timedelta(minutes=5) if status == "HELD" else None,
    )


async def test_btree_gist_instalado(db: AsyncSession) -> None:
    ext = await db.scalar(text("SELECT extname FROM pg_extension WHERE extname = 'btree_gist'"))
    assert ext == "btree_gist"


@pytest.mark.parametrize("blocking", ["HELD", "CONFIRMED"])
async def test_no_overlap_rechaza_solape_mismo_profesional(
    db: AsyncSession, world: dict, blocking: str
) -> None:
    db.add(reservation(world, session=0, prof="p1", period=slot(0, 20), status=blocking))
    await db.commit()
    db.add(reservation(world, session=1, prof="p1", period=slot(10, 30)))
    await expect_violation(db, EXCLUSION_VIOLATION, "no_overlap")


async def test_no_overlap_rechaza_cupo_identico(db: AsyncSession, world: dict) -> None:
    db.add(reservation(world, session=0, prof="p1", period=slot(0, 20)))
    await db.commit()
    db.add(reservation(world, session=1, prof="p1", period=slot(0, 20)))
    await expect_violation(db, EXCLUSION_VIOLATION, "no_overlap")


async def test_no_overlap_permite_otro_profesional(db: AsyncSession, world: dict) -> None:
    db.add(reservation(world, session=0, prof="p1", period=slot(0, 20)))
    db.add(reservation(world, session=1, prof="p2", period=slot(0, 20)))
    await db.commit()


async def test_no_overlap_permite_cupos_contiguos(db: AsyncSession, world: dict) -> None:
    db.add(reservation(world, session=0, prof="p1", period=slot(0, 20)))
    db.add(reservation(world, session=1, prof="p1", period=slot(20, 40)))
    await db.commit()


@pytest.mark.parametrize("inactive", ["RELEASED", "EXPIRED", "CANCELLED"])
async def test_reservas_inactivas_no_bloquean(db: AsyncSession, world: dict, inactive: str) -> None:
    db.add(reservation(world, session=0, prof="p1", period=slot(0, 20), status=inactive))
    db.add(reservation(world, session=1, prof="p1", period=slot(0, 20)))
    await db.commit()


async def test_una_reserva_activa_por_sesion(db: AsyncSession, world: dict) -> None:
    db.add(reservation(world, session=0, prof="p1", period=slot(0, 20)))
    await db.commit()
    db.add(reservation(world, session=0, prof="p2", period=slot(60, 80)))
    await expect_violation(db, UNIQUE_VIOLATION, "uq_reservations_session_active")


async def test_sesion_puede_reapartar_tras_liberar(db: AsyncSession, world: dict) -> None:
    db.add(reservation(world, session=0, prof="p1", period=slot(0, 20), status="RELEASED"))
    db.add(reservation(world, session=0, prof="p1", period=slot(20, 40)))
    await db.commit()


async def test_held_exige_hold_expires_at(db: AsyncSession, world: dict) -> None:
    r = reservation(world, session=0, prof="p1", period=slot(0, 20))
    r.hold_expires_at = None
    db.add(r)
    await expect_violation(db, CHECK_VIOLATION, "ck_reservations_held_has_expiry")


async def test_estado_de_reserva_invalido(db: AsyncSession, world: dict) -> None:
    db.add(reservation(world, session=0, prof="p1", period=slot(0, 20), status="PENDING"))
    await expect_violation(db, CHECK_VIOLATION, "ck_reservations_status")


@pytest.mark.parametrize(
    "period",
    [
        Range(T0, T0 + timedelta(minutes=20), bounds="[]"),
        Range(T0, T0, bounds="[)"),
        Range(T0, None, bounds="[)"),
    ],
    ids=["cerrado", "vacio", "infinito"],
)
async def test_periodo_invalido(db: AsyncSession, world: dict, period: Range) -> None:
    db.add(reservation(world, session=0, prof="p1", period=period))
    await expect_violation(db, CHECK_VIOLATION, "ck_reservations_period_valid")


async def test_estado_de_sesion_invalido(db: AsyncSession, world: dict) -> None:
    s = new_session(world["service"])
    s.status = "OPEN"
    db.add(s)
    await expect_violation(db, CHECK_VIOLATION, "ck_booking_sessions_status")


async def test_token_hash_unico(db: AsyncSession, world: dict) -> None:
    dup = new_session(world["service"])
    dup.token_hash = world["sessions"][0].token_hash
    db.add(dup)
    await expect_violation(db, UNIQUE_VIOLATION, "uq_booking_sessions_token_hash")


async def test_token_hash_debe_ser_sha256(db: AsyncSession, world: dict) -> None:
    s = new_session(world["service"])
    s.token_hash = b"corto"
    db.add(s)
    await expect_violation(db, CHECK_VIOLATION, "ck_booking_sessions_token_hash_sha256")


async def test_sesion_nueva_queda_activa(db: AsyncSession, world: dict) -> None:
    s = world["sessions"][0]
    await db.refresh(s)
    assert s.status == "ACTIVE"
    assert s.expires_at > s.created_at
