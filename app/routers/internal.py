"""Endpoints para Kapso (autenticados con X-API-Key)."""

from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.db import get_session
from app.errors import ApiError
from app.schemas import BookingLinkCreated, CreateBookingLinkRequest
from app.security import require_api_key
from app.services import booking

router = APIRouter(
    prefix="/v1/booking-links", tags=["internal"], dependencies=[Depends(require_api_key)]
)


@router.post("", status_code=status.HTTP_201_CREATED, response_model=BookingLinkCreated)
async def create_booking_link(
    body: CreateBookingLinkRequest,
    db: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> BookingLinkCreated:
    ttl = body.ttl_minutes or settings.LINK_TTL_MINUTES
    if ttl not in settings.ALLOWED_TTL_MINUTES:
        *rest, last = [str(m) for m in settings.ALLOWED_TTL_MINUTES]
        allowed = f"{', '.join(rest)} o {last}" if rest else last
        raise ApiError(
            422, "TTL_NOT_ALLOWED", f"La vigencia del enlace debe ser de {allowed} minutos."
        )
    created = await booking.create_session(
        db, cups_code=body.cups_code, external_ref=body.external_ref, ttl_minutes=ttl
    )
    base = str(settings.FRONTEND_BASE_URL).rstrip("/")
    return BookingLinkCreated(
        url=f"{base}/agendar/{created.token}",
        expires_at=created.expires_at,
        session_id=created.session_id,
    )
