"""Endpoints para el frontend (autenticados con el token del link como Bearer)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.schemas import PublicBooking, PublicService, PublicSite
from app.security import bearer_token_hash
from app.services import booking

router = APIRouter(prefix="/v1/public/booking", tags=["public"])


@router.get(
    "",
    response_model=PublicBooking,
    responses={401: {}, 404: {}, 410: {"description": "Link vencido, usado o revocado"}},
)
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
