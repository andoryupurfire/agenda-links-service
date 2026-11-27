"""Lógica de sesiones de agendamiento. El reloj es la BD: todo vencimiento usa now() de
PostgreSQL, nunca la hora del servidor."""

import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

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

GONE = {
    "USED": ("LINK_USED", "Este enlace ya se usó para agendar una cita."),
    "EXPIRED": ("LINK_EXPIRED", "El enlace venció. Pide uno nuevo por WhatsApp."),
    "REVOKED": ("LINK_REVOKED", "Este enlace fue anulado. Pide uno nuevo por WhatsApp."),
}


@dataclass(frozen=True)
class CreatedSession:
    token: str
    session_id: uuid.UUID
    expires_at: datetime


@dataclass(frozen=True)
class PublicView:
    service: Service
    sites: list[Site]
    expires_at: datetime
    remaining_seconds: int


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


async def require_active_session(db: AsyncSession, token_hash: bytes) -> ActiveSession:
    """Valida el link en cada request (status ACTIVE y expires_at > now() de la BD).
    404 si no existe; 410 si venció, se usó o se revocó."""
    row = (
        await db.execute(
            select(
                BookingSession,
                (BookingSession.expires_at > func.now()).label("live"),
                func.extract("epoch", BookingSession.expires_at - func.now()).label("remaining"),
            ).where(BookingSession.token_hash == token_hash)
        )
    ).one_or_none()
    if row is None:
        raise ApiError(404, "LINK_NOT_FOUND", "El enlace de agendamiento no existe.")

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
    )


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
