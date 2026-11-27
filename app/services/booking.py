"""Lógica de sesiones de agendamiento. El reloj es la BD: todo vencimiento usa now() de
PostgreSQL, nunca la hora del servidor."""

import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import ColumnElement, Row, func, insert, select, update
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.agenda.base import AgendaProvider
from app.errors import ApiError
from app.models import (
    BookingSession,
    Professional,
    ProfessionalService,
    Reservation,
    Service,
    Site,
)
from app.security import generate_token, hash_token
from app.services import availability

GONE = {
    "USED": ("LINK_USED", "Este enlace ya se usó para agendar una cita."),
    "EXPIRED": ("LINK_EXPIRED", "El enlace venció. Pide uno nuevo por WhatsApp."),
    "REVOKED": ("LINK_REVOKED", "Este enlace fue anulado. Pide uno nuevo por WhatsApp."),
}
NO_ACTIVE_HOLD = (
    "NO_ACTIVE_HOLD",
    "No tienes un horario apartado o el apartado venció. Elige un horario de nuevo.",
)
KEY_REUSED = ("IDEMPOTENCY_KEY_REUSED", "Esa Idempotency-Key ya se usó en otra solicitud.")
EXCLUSION_VIOLATION = "23P01"
UNIQUE_VIOLATION = "23505"


@dataclass(frozen=True)
class CreatedSession:
    token: str
    session_id: uuid.UUID
    expires_at: datetime


@dataclass(frozen=True)
class CurrentHold:
    professional: Professional
    start: datetime
    end: datetime
    hold_expires_at: datetime
    remaining_seconds: int


@dataclass(frozen=True)
class PublicView:
    service: Service
    sites: list[Site]
    expires_at: datetime
    remaining_seconds: int
    hold: CurrentHold | None


def _seconds_until(column: ColumnElement[datetime]) -> ColumnElement[float]:
    """Segundos (redondeados hacia abajo) hasta `column` según now() de la BD."""
    return func.floor(func.extract("epoch", column - func.now()))


async def create_session(
    db: AsyncSession, *, cups_code: str, external_ref: str | None, ttl_minutes: int
) -> CreatedSession:
    service = await db.scalar(
        select(Service).where(Service.cups_code == cups_code, Service.active.is_(True))
    )
    if service is None:
        raise ApiError(
            422, "SERVICE_NOT_FOUND", "El servicio solicitado no existe o no está activo."
        )

    token = generate_token()
    row = (
        await db.execute(
            insert(BookingSession)
            .values(
                token_hash=hash_token(token),
                service_id=service.id,
                external_ref=external_ref,
                expires_at=func.now() + timedelta(minutes=ttl_minutes),
            )
            .returning(BookingSession.id, BookingSession.expires_at)
        )
    ).one()
    await db.commit()
    return CreatedSession(token=token, session_id=row.id, expires_at=row.expires_at)


@dataclass(frozen=True)
class ActiveSession:
    session: BookingSession
    remaining_seconds: int


async def _load_session(db: AsyncSession, token_hash: bytes, *, for_update: bool) -> Row:
    """Sesión por sha256(token), con vigencia calculada por la BD. 404 si no existe.
    Con `for_update` bloquea la fila: serializa hold/release/confirm de una misma sesión."""
    stmt = (
        select(
            BookingSession,
            (BookingSession.expires_at > func.now()).label("live"),
            func.extract("epoch", BookingSession.expires_at - func.now()).label("remaining"),
        )
        .where(BookingSession.token_hash == token_hash)
        .execution_options(populate_existing=True)
    )
    if for_update:
        stmt = stmt.with_for_update(of=BookingSession)
    row = (await db.execute(stmt)).one_or_none()
    if row is None:
        raise ApiError(404, "LINK_NOT_FOUND", "El enlace de agendamiento no existe.")
    return row


async def require_active_session(
    db: AsyncSession, token_hash: bytes, *, for_update: bool = False
) -> ActiveSession:
    """Valida el link en cada request (status ACTIVE y expires_at > now() de la BD).
    404 si no existe; 410 si venció, se usó o se revocó."""
    return await _ensure_active(db, await _load_session(db, token_hash, for_update=for_update))


async def _ensure_active(db: AsyncSession, row: Row) -> ActiveSession:
    session: BookingSession = row.BookingSession
    if session.status == "ACTIVE" and not row.live:
        await _expire(db, session.id)
        raise ApiError(410, *GONE["EXPIRED"])
    if session.status != "ACTIVE":
        raise ApiError(410, *GONE[session.status])
    return ActiveSession(session=session, remaining_seconds=max(0, math.floor(row.remaining)))


async def get_public_view(db: AsyncSession, token_hash: bytes) -> PublicView:
    active = await require_active_session(db, token_hash)
    session = active.session
    service = await db.get_one(Service, session.service_id)
    sites = (
        await db.scalars(
            select(Site)
            .join(Professional, Professional.site_id == Site.id)
            .join(ProfessionalService, ProfessionalService.professional_id == Professional.id)
            .where(ProfessionalService.service_id == service.id, Professional.active.is_(True))
            .distinct()
            .order_by(Site.name)
        )
    ).all()
    return PublicView(
        service=service,
        sites=list(sites),
        expires_at=session.expires_at,
        remaining_seconds=active.remaining_seconds,
        hold=await _current_hold(db, session.id),
    )


async def _current_hold(db: AsyncSession, session_id: uuid.UUID) -> CurrentHold | None:
    """Hold vigente de la sesión (para que el frontend lo recupere al recargar la página)."""
    row = (
        await db.execute(
            select(
                Reservation, _seconds_until(Reservation.hold_expires_at).label("remaining")
            ).where(
                Reservation.session_id == session_id,
                Reservation.status == "HELD",
                Reservation.hold_expires_at > func.now(),
            )
        )
    ).one_or_none()
    if row is None:
        return None
    reservation: Reservation = row.Reservation
    professional = await db.get_one(
        Professional, reservation.professional_id, options=[selectinload(Professional.site)]
    )
    return CurrentHold(
        professional=professional,
        start=reservation.period.lower,
        end=reservation.period.upper,
        hold_expires_at=reservation.hold_expires_at,  # type: ignore[arg-type]  # HELD ⇒ no nulo
        remaining_seconds=max(0, int(row.remaining)),
    )


@dataclass(frozen=True)
class HoldResult:
    professional_id: int
    start: datetime
    end: datetime
    hold_expires_at: datetime
    remaining_seconds: int


async def hold_slot(
    db: AsyncSession,
    agenda: AgendaProvider,
    token_hash: bytes,
    *,
    professional_id: int,
    start: datetime,
    hold_ttl_minutes: int,
) -> HoldResult:
    """Aparta un cupo. Todo en UNA transacción con la sesión bloqueada (FOR UPDATE):
    (1) expira holds vencidos que se solapen, (2) libera el hold previo de la sesión,
    (3) inserta. Si el EXCLUDE `no_overlap` lo rechaza → 409 y se revierte todo, así que la
    sesión conserva su hold anterior."""
    session = (await require_active_session(db, token_hash, for_update=True)).session
    slot = await availability.validate_slot(db, agenda, session, professional_id, start)
    period = Range(slot.start, slot.end, bounds="[)")

    await db.execute(  # (1)
        update(Reservation)
        .where(
            Reservation.status == "HELD",
            Reservation.hold_expires_at <= func.now(),
            Reservation.professional_id == slot.professional_id,
            Reservation.period.overlaps(period),
        )
        .values(status="EXPIRED")
    )
    await db.execute(  # (2)
        update(Reservation)
        .where(Reservation.session_id == session.id, Reservation.status == "HELD")
        .values(status="RELEASED")
    )
    try:  # (3)
        row = (
            await db.execute(
                insert(Reservation)
                .values(
                    session_id=session.id,
                    professional_id=slot.professional_id,
                    service_id=session.service_id,
                    period=period,
                    status="HELD",
                    # Nunca más allá del link.
                    hold_expires_at=func.least(
                        func.now() + timedelta(minutes=hold_ttl_minutes), session.expires_at
                    ),
                )
                .returning(
                    Reservation.hold_expires_at,
                    _seconds_until(Reservation.hold_expires_at).label("remaining"),
                )
            )
        ).one()
    except IntegrityError as exc:
        await db.rollback()
        if _sqlstate(exc) == EXCLUSION_VIOLATION:
            raise ApiError(409, *availability.SLOT_TAKEN) from None
        raise
    await db.commit()
    return HoldResult(
        slot.professional_id,
        slot.start,
        slot.end,
        row.hold_expires_at,
        max(0, int(row.remaining)),
    )


async def release_hold(db: AsyncSession, token_hash: bytes) -> None:
    """Suelta el hold activo de la sesión, si lo hay. Idempotente."""
    session = (await require_active_session(db, token_hash, for_update=True)).session
    await db.execute(
        update(Reservation)
        .where(Reservation.session_id == session.id, Reservation.status == "HELD")
        .values(status="RELEASED")
    )
    await db.commit()


@dataclass(frozen=True)
class Confirmation:
    reservation: Reservation
    professional: Professional
    service: Service


async def confirm(db: AsyncSession, token_hash: bytes, idempotency_key: str) -> Confirmation:
    """Convierte el hold en cita CONFIRMED y marca la sesión USED (link de un solo uso).
    Idempotente: con la misma Idempotency-Key devuelve la misma cita aunque la sesión ya
    esté USED. La sesión se bloquea primero, así un doble click espera al primero y luego
    encuentra la key ya guardada."""
    row = await _load_session(db, token_hash, for_update=True)
    session: BookingSession = row.BookingSession

    existing = await db.scalar(
        select(Reservation).where(Reservation.idempotency_key == idempotency_key)
    )
    if existing is not None:
        if existing.session_id != session.id:
            raise ApiError(422, *KEY_REUSED)
        return await _confirmation(db, existing)

    await _ensure_active(db, row)
    held = (
        await db.execute(
            select(Reservation, (Reservation.hold_expires_at > func.now()).label("live"))
            .where(Reservation.session_id == session.id, Reservation.status == "HELD")
            .with_for_update(of=Reservation)
        )
    ).one_or_none()
    if held is None or not held.live:
        if held is not None:
            await db.execute(
                update(Reservation)
                .where(Reservation.id == held.Reservation.id)
                .values(status="EXPIRED")
            )
            await db.commit()
        raise ApiError(409, *NO_ACTIVE_HOLD)

    reservation: Reservation = held.Reservation
    try:
        await db.execute(
            update(Reservation)
            .where(Reservation.id == reservation.id)
            .values(
                status="CONFIRMED",
                hold_expires_at=None,
                confirmed_at=func.now(),
                idempotency_key=idempotency_key,
            )
        )
    except IntegrityError as exc:  # otra sesión guardó la misma key en paralelo
        await db.rollback()
        if _sqlstate(exc) == UNIQUE_VIOLATION:
            raise ApiError(422, *KEY_REUSED) from None
        raise
    await db.execute(
        update(BookingSession)
        .where(BookingSession.id == session.id)
        .values(status="USED", used_at=func.now())
    )
    await db.commit()
    # TODO(outbox): encolar la sincronización con el AgendaProvider (Google no es la fuente
    # de verdad; si falla, la cita sigue confirmada aquí).
    await db.refresh(reservation)
    return await _confirmation(db, reservation)


async def _confirmation(db: AsyncSession, reservation: Reservation) -> Confirmation:
    professional = await db.get_one(
        Professional, reservation.professional_id, options=[selectinload(Professional.site)]
    )
    service = await db.get_one(Service, reservation.service_id)
    return Confirmation(reservation=reservation, professional=professional, service=service)


def _sqlstate(exc: IntegrityError) -> str | None:
    return getattr(exc.orig, "sqlstate", None) or getattr(exc.orig.__cause__, "sqlstate", None)


async def _expire(db: AsyncSession, session_id: uuid.UUID) -> None:
    """Expiración perezosa: marca la sesión EXPIRED y suelta su hold. Idempotente."""
    await db.execute(
        update(BookingSession)
        .where(
            BookingSession.id == session_id,
            BookingSession.status == "ACTIVE",
            BookingSession.expires_at <= func.now(),
        )
        .values(status="EXPIRED")
    )
    await db.execute(
        update(Reservation)
        .where(Reservation.session_id == session_id, Reservation.status == "HELD")
        .values(status="EXPIRED")
    )
    await db.commit()
