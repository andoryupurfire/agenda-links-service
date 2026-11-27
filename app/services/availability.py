"""Slots disponibles = horarios semanales − reservas activas − ocupado externo.

Los horarios son horas de pared en America/Bogota; los slots se devuelven como timestamptz.
"Ahora" lo da PostgreSQL (el reloj es la BD). Esto solo informa: la garantía anti doble
reserva sigue siendo el EXCLUDE `no_overlap` al hacer el hold.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.agenda.base import AgendaProvider
from app.errors import ApiError
from app.models import BookingSession, Professional, ProfessionalService, Reservation, Service

TZ = ZoneInfo("America/Bogota")
DEFAULT_RANGE_DAYS = 7
MAX_RANGE_DAYS = 14

Interval = tuple[datetime, datetime]


@dataclass(frozen=True)
class ScheduleBlock:
    professional_id: int
    weekday: int  # ISO: 1=lunes … 7=domingo
    start_time: time
    end_time: time


@dataclass(frozen=True)
class Slot:
    professional_id: int
    start: datetime
    end: datetime


@dataclass(frozen=True)
class AvailableSlot:
    slot: Slot
    professional: Professional
    held_by_me: bool


@dataclass(frozen=True)
class Availability:
    service: Service
    slots: list[AvailableSlot]


def generate_slots(
    blocks: Iterable[ScheduleBlock],
    duration_minutes: int,
    date_from: date,
    date_to: date,
    not_before: datetime,
) -> list[Slot]:
    """Parte cada bloque en slots de `duration_minutes`; descarta los que no caben enteros y
    los que empiezan antes de `not_before`."""
    step = timedelta(minutes=duration_minutes)
    blocks = list(blocks)
    out: list[Slot] = []
    day = date_from
    while day <= date_to:
        for b in blocks:
            if b.weekday != day.isoweekday():
                continue
            start = datetime.combine(day, b.start_time, TZ)
            block_end = datetime.combine(day, b.end_time, TZ)
            while start + step <= block_end:
                if start >= not_before:
                    out.append(Slot(b.professional_id, start, start + step))
                start += step
        day += timedelta(days=1)
    return out


def _overlaps(a: Interval, b: Interval) -> bool:
    return a[0] < b[1] and b[0] < a[1]  # intervalos [inicio, fin)


def remove_busy(slots: Iterable[Slot], busy: Mapping[int, Sequence[Interval]]) -> list[Slot]:
    return [
        s
        for s in slots
        if not any(_overlaps((s.start, s.end), b) for b in busy.get(s.professional_id, ()))
    ]


def resolve_range(date_from: date | None, date_to: date | None, today: date) -> tuple[date, date]:
    date_from = date_from or today
    date_to = date_to or date_from + timedelta(days=DEFAULT_RANGE_DAYS - 1)
    if date_to < date_from:
        raise ApiError(
            422, "INVALID_RANGE", "La fecha final debe ser igual o posterior a la inicial."
        )
    if (date_to - date_from).days + 1 > MAX_RANGE_DAYS:
        raise ApiError(
            422,
            "RANGE_TOO_LARGE",
            f"Solo se pueden consultar hasta {MAX_RANGE_DAYS} días a la vez.",
        )
    return date_from, date_to


async def available_slots(
    db: AsyncSession,
    agenda: AgendaProvider,
    session: BookingSession,
    date_from: date | None,
    date_to: date | None,
) -> Availability:
    now: datetime = await db.scalar(select(func.now()))
    date_from, date_to = resolve_range(date_from, date_to, today=now.astimezone(TZ).date())
    range_start = datetime.combine(date_from, time.min, TZ)
    range_end = datetime.combine(date_to + timedelta(days=1), time.min, TZ)

    service = await db.get_one(Service, session.service_id)
    professionals = (
        await db.scalars(
            select(Professional)
            .join(ProfessionalService, ProfessionalService.professional_id == Professional.id)
            .where(ProfessionalService.service_id == service.id, Professional.active.is_(True))
            .options(selectinload(Professional.schedules), selectinload(Professional.site))
        )
    ).all()
    if not professionals:
        return Availability(service=service, slots=[])
    by_id = {p.id: p for p in professionals}

    blocks = [
        ScheduleBlock(p.id, s.weekday, s.start_time, s.end_time)
        for p in professionals
        for s in p.schedules
    ]
    slots = generate_slots(blocks, service.duration_minutes, date_from, date_to, not_before=now)

    # Reservas que bloquean: citas confirmadas y holds vigentes (según el reloj de la BD).
    # Un hold vencido aún no barrido no bloquea: el próximo hold lo marcará EXPIRED.
    reservations = (
        await db.execute(
            select(Reservation.professional_id, Reservation.session_id, Reservation.period).where(
                Reservation.professional_id.in_(by_id),
                Reservation.period.overlaps(Range(range_start, range_end, bounds="[)")),
                or_(
                    Reservation.status == "CONFIRMED",
                    and_(Reservation.status == "HELD", Reservation.hold_expires_at > func.now()),
                ),
            )
        )
    ).all()
    busy: dict[int, list[Interval]] = {}
    mine: dict[int, list[Interval]] = {}
    for r in reservations:
        target = mine if r.session_id == session.id else busy
        target.setdefault(r.professional_id, []).append((r.period.lower, r.period.upper))

    by_calendar = {p.calendar_id: p.id for p in professionals if p.calendar_id}
    if by_calendar:
        external = await agenda.busy(list(by_calendar), range_start, range_end)
        for calendar_id, intervals in external.items():
            prof_id = by_calendar.get(calendar_id)
            if prof_id is not None:
                busy.setdefault(prof_id, []).extend((i.start, i.end) for i in intervals)

    free = remove_busy(slots, busy)
    result = [
        AvailableSlot(
            slot=s,
            professional=by_id[s.professional_id],
            held_by_me=any(_overlaps((s.start, s.end), m) for m in mine.get(s.professional_id, ())),
        )
        for s in free
    ]
    result.sort(key=lambda a: (a.slot.start, a.professional.full_name))
    return Availability(service=service, slots=result)
