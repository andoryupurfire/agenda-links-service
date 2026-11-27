"""Modelos SQLAlchemy. Las invariantes críticas (anti doble reserva, un hold por sesión,
estados válidos) se imponen con constraints en PostgreSQL, no en Python."""

import uuid
from datetime import datetime, time

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    SmallInteger,
    Text,
    Time,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import TSTZRANGE, UUID, ExcludeConstraint, Range
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

# Nombres estables para constraints e índices: Alembic genera migraciones reproducibles.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

SESSION_STATUSES = ("ACTIVE", "USED", "EXPIRED", "REVOKED")
RESERVATION_STATUSES = ("HELD", "CONFIRMED", "RELEASED", "EXPIRED", "CANCELLED")
BLOCKING_STATUSES = ("HELD", "CONFIRMED")


def _status_in(values: tuple[str, ...]) -> str:
    return "status IN (" + ", ".join(f"'{v}'" for v in values) + ")"


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


class Site(Base):
    """Sede de la IPS donde se atiende."""

    __tablename__ = "sites"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(Text, unique=True)
    address: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()

    professionals: Mapped[list["Professional"]] = relationship(back_populates="site")


class Professional(Base):
    __tablename__ = "professionals"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id"), index=True)
    full_name: Mapped[str] = mapped_column(Text)
    # Id del calendario en el AgendaProvider (hoy Google Calendar). Opcional.
    calendar_id: Mapped[str | None] = mapped_column(Text, unique=True)
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = _created_at()

    site: Mapped[Site] = relationship(back_populates="professionals")
    schedules: Mapped[list["WorkSchedule"]] = relationship(
        back_populates="professional", cascade="all, delete-orphan"
    )


class Service(Base):
    """Servicio agendable, identificado por su código CUPS."""

    __tablename__ = "services"
    __table_args__ = (CheckConstraint("duration_minutes > 0", name="duration_positive"),)

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    cups_code: Mapped[str] = mapped_column(Text, unique=True)
    name: Mapped[str] = mapped_column(Text)
    duration_minutes: Mapped[int] = mapped_column(SmallInteger)
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = _created_at()


class ProfessionalService(Base):
    """Qué servicios presta cada profesional."""

    __tablename__ = "professional_services"

    professional_id: Mapped[int] = mapped_column(
        ForeignKey("professionals.id", ondelete="CASCADE"), primary_key=True
    )
    service_id: Mapped[int] = mapped_column(
        ForeignKey("services.id", ondelete="CASCADE"), primary_key=True
    )


class WorkSchedule(Base):
    """Bloque semanal de atención. Horas de pared en America/Bogota (no timestamptz)."""

    __tablename__ = "work_schedules"
    __table_args__ = (
        CheckConstraint("weekday BETWEEN 1 AND 7", name="weekday_iso"),
        CheckConstraint("start_time < end_time", name="time_order"),
        UniqueConstraint("professional_id", "weekday", "start_time"),
    )

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    professional_id: Mapped[int] = mapped_column(
        ForeignKey("professionals.id", ondelete="CASCADE"), index=True
    )
    weekday: Mapped[int] = mapped_column(SmallInteger)  # ISO 8601: 1=lunes … 7=domingo
    start_time: Mapped[time] = mapped_column(Time)
    end_time: Mapped[time] = mapped_column(Time)

    professional: Mapped[Professional] = relationship(back_populates="schedules")


class BookingSession(Base):
    """Link de agendamiento. Solo se guarda sha256(token); el token nunca toca la BD."""

    __tablename__ = "booking_sessions"
    __table_args__ = (
        CheckConstraint(_status_in(SESSION_STATUSES), name="status"),
        CheckConstraint("octet_length(token_hash) = 32", name="token_hash_sha256"),
        CheckConstraint("expires_at > created_at", name="expires_after_created"),
        # Para el barrido: sesiones activas ordenadas por vencimiento.
        Index(
            "ix_booking_sessions_active_expires_at",
            "expires_at",
            postgresql_where=text("status = 'ACTIVE'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    status: Mapped[str] = mapped_column(Text, server_default=text("'ACTIVE'"))
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id"))
    # Referencia opaca de Kapso (conversación/paciente). Nunca la cédula ni datos clínicos.
    external_ref: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Reservation(Base):
    """Hold o cita. El EXCLUDE `no_overlap` es la única fuente de verdad anti doble reserva."""

    __tablename__ = "reservations"
    __table_args__ = (
        ExcludeConstraint(
            ("professional_id", "="),
            ("period", "&&"),
            name="no_overlap",
            using="gist",
            where=text(_status_in(BLOCKING_STATUSES)),
        ),
        CheckConstraint(_status_in(RESERVATION_STATUSES), name="status"),
        CheckConstraint("status <> 'HELD' OR hold_expires_at IS NOT NULL", name="held_has_expiry"),
        CheckConstraint(
            "NOT isempty(period) AND NOT lower_inf(period) AND NOT upper_inf(period)"
            " AND lower_inc(period) AND NOT upper_inc(period)",
            name="period_valid",
        ),
        # Una sesión: como máximo un hold activo y como máximo una cita.
        Index(
            "uq_reservations_session_active",
            "session_id",
            unique=True,
            postgresql_where=text(_status_in(BLOCKING_STATUSES)),
        ),
        Index(
            "ix_reservations_held_expiry",
            "hold_expires_at",
            postgresql_where=text("status = 'HELD'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    session_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("booking_sessions.id"))
    professional_id: Mapped[int] = mapped_column(ForeignKey("professionals.id"))
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id"))
    period: Mapped[Range[datetime]] = mapped_column(TSTZRANGE)
    status: Mapped[str] = mapped_column(Text, server_default=text("'HELD'"))
    hold_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Idempotency-Key del confirm: repetir la petición devuelve la misma cita.
    idempotency_key: Mapped[str | None] = mapped_column(Text, unique=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
