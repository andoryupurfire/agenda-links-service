"""Endpoints para el frontend (autenticados con el token del link como Bearer)."""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.agenda.base import AgendaProvider, get_agenda_provider
from app.db import get_session
from app.schemas import PublicBooking, PublicService, PublicSite, PublicSlot, PublicSlots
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
