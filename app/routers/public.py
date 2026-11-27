"""Endpoints para el frontend (autenticados con el token del link como Bearer)."""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.agenda.base import AgendaProvider, get_agenda_provider
from app.config import Settings, get_settings
from app.db import get_session
from app.errors import ApiError
from app.schemas import (
    ConfirmResponse,
    HoldRequest,
    HoldResponse,
    PublicBooking,
    PublicHold,
    PublicService,
    PublicSite,
    PublicSlot,
    PublicSlots,
)
from app.security import bearer_token_hash
from app.services import availability, booking

router = APIRouter(prefix="/v1/public/booking", tags=["public"])

GONE_RESPONSES = {401: {}, 404: {}, 410: {"description": "Link vencido, usado o revocado"}}


@router.get("", response_model=PublicBooking, responses=GONE_RESPONSES)
async def get_booking(
    response: Response,
    token_hash: Annotated[bytes, Depends(bearer_token_hash)],
    db: Annotated[AsyncSession, Depends(get_session)],
) -> PublicBooking:
    response.headers["Cache-Control"] = "no-store"
    view = await booking.get_public_view(db, token_hash)
    return PublicBooking(
        status="ACTIVE",
        service=PublicService(
            name=view.service.name, duration_minutes=view.service.duration_minutes
        ),
        sites=[PublicSite(name=s.name, address=s.address) for s in view.sites],
        expires_at=view.expires_at,
        remaining_seconds=view.remaining_seconds,
        hold=(
            PublicHold(
                professional_id=view.hold.professional.id,
                professional_name=view.hold.professional.full_name,
                site_name=view.hold.professional.site.name,
                start=view.hold.start.astimezone(availability.TZ),
                end=view.hold.end.astimezone(availability.TZ),
                hold_expires_at=view.hold.hold_expires_at,
                hold_remaining_seconds=view.hold.remaining_seconds,
            )
            if view.hold
            else None
        ),
    )


@router.post(
    "/hold",
    status_code=status.HTTP_201_CREATED,
    response_model=HoldResponse,
    responses={**GONE_RESPONSES, 409: {"description": "Cupo tomado"}, 422: {}},
)
async def create_hold(
    response: Response,
    body: HoldRequest,
    token_hash: Annotated[bytes, Depends(bearer_token_hash)],
    db: Annotated[AsyncSession, Depends(get_session)],
    agenda: Annotated[AgendaProvider, Depends(get_agenda_provider)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> HoldResponse:
    response.headers["Cache-Control"] = "no-store"
    result = await booking.hold_slot(
        db,
        agenda,
        token_hash,
        professional_id=body.professional_id,
        start=body.start,
        hold_ttl_minutes=settings.HOLD_TTL_MINUTES,
    )
    return HoldResponse(
        professional_id=result.professional_id,
        start=result.start.astimezone(availability.TZ),
        end=result.end.astimezone(availability.TZ),
        hold_expires_at=result.hold_expires_at,
        hold_remaining_seconds=result.remaining_seconds,
    )


@router.delete("/hold", status_code=status.HTTP_204_NO_CONTENT, responses=GONE_RESPONSES)
async def delete_hold(
    token_hash: Annotated[bytes, Depends(bearer_token_hash)],
    db: Annotated[AsyncSession, Depends(get_session)],
) -> Response:
    await booking.release_hold(db, token_hash)
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers={"Cache-Control": "no-store"})


@router.post(
    "/confirm",
    response_model=ConfirmResponse,
    responses={**GONE_RESPONSES, 409: {"description": "Sin hold vigente"}, 422: {}},
)
async def confirm_booking(
    response: Response,
    token_hash: Annotated[bytes, Depends(bearer_token_hash)],
    db: Annotated[AsyncSession, Depends(get_session)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key", max_length=200)] = None,
) -> ConfirmResponse:
    response.headers["Cache-Control"] = "no-store"
    if not idempotency_key:
        raise ApiError(
            422, "MISSING_IDEMPOTENCY_KEY", "Falta el header Idempotency-Key para confirmar."
        )
    c = await booking.confirm(db, token_hash, idempotency_key)
    return ConfirmResponse(
        appointment_id=c.reservation.id,
        status=c.reservation.status,
        start=c.reservation.period.lower.astimezone(availability.TZ),
        end=c.reservation.period.upper.astimezone(availability.TZ),
        professional_name=c.professional.full_name,
        site_name=c.professional.site.name,
        service_name=c.service.name,
    )


@router.get("/slots", response_model=PublicSlots, responses={**GONE_RESPONSES, 422: {}})
async def get_slots(
    response: Response,
    token_hash: Annotated[bytes, Depends(bearer_token_hash)],
    db: Annotated[AsyncSession, Depends(get_session)],
    agenda: Annotated[AgendaProvider, Depends(get_agenda_provider)],
    date_from: Annotated[
        date | None, Query(alias="from", description="Fecha inicial (Bogotá); por defecto hoy")
    ] = None,
    date_to: Annotated[
        date | None, Query(alias="to", description="Fecha final inclusive; por defecto +6 días")
    ] = None,
) -> PublicSlots:
    response.headers["Cache-Control"] = "no-store"
    active = await booking.require_active_session(db, token_hash)
    result = await availability.available_slots(db, agenda, active.session, date_from, date_to)
    return PublicSlots(
        timezone=str(availability.TZ),
        duration_minutes=result.service.duration_minutes,
        slots=[
            PublicSlot(
                start=a.slot.start,
                end=a.slot.end,
                professional_id=a.professional.id,
                professional_name=a.professional.full_name,
                site_name=a.professional.site.name,
                held_by_me=a.held_by_me,
            )
            for a in result.slots
        ],
    )
