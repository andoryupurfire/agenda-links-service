import uuid
from datetime import datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel


class CamelModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class CreateBookingLinkRequest(CamelModel):
    cups_code: str = Field(min_length=1, max_length=20, description="Código CUPS del servicio")
    external_ref: str | None = Field(
        default=None, max_length=200, description="Referencia opaca de Kapso; nunca la cédula"
    )
    ttl_minutes: int | None = Field(
        default=None,
        gt=0,
        le=24 * 60,
        description="Vigencia del link: uno de ALLOWED_TTL_MINUTES; por defecto LINK_TTL_MINUTES",
    )


class BookingLinkCreated(CamelModel):
    url: str
    expires_at: datetime
    session_id: uuid.UUID


class PublicService(CamelModel):
    name: str
    duration_minutes: int


class PublicSite(CamelModel):
    name: str
    address: str | None


class PublicSlot(CamelModel):
    start: datetime
    end: datetime
    professional_id: int
    professional_name: str
    site_name: str
    held_by_me: bool = Field(description="El cupo lo tiene apartado esta misma sesión")


class PublicSlots(CamelModel):
    timezone: str
    duration_minutes: int
    slots: list[PublicSlot]


class HoldRequest(CamelModel):
    professional_id: int
    start: AwareDatetime = Field(description="Inicio del cupo, con zona horaria")


class HoldResponse(CamelModel):
    professional_id: int
    start: datetime
    end: datetime
    hold_expires_at: datetime
    hold_remaining_seconds: int = Field(
        description="Segundos que le quedan al hold según el reloj de la BD (cuenta regresiva)"
    )


class PublicHold(CamelModel):
    """Cupo que esta sesión tiene apartado ahora (null si no hay hold vigente)."""

    professional_id: int
    professional_name: str
    site_name: str
    start: datetime
    end: datetime
    hold_expires_at: datetime
    hold_remaining_seconds: int


class ConfirmResponse(CamelModel):
    appointment_id: uuid.UUID
    status: str
    start: datetime
    end: datetime
    professional_name: str
    site_name: str
    service_name: str


class PublicBooking(CamelModel):
    """Lo mínimo para el frontend (Ley 1581): sin ids internos ni datos del paciente."""

    status: Literal["ACTIVE"]
    service: PublicService
    sites: list[PublicSite]
    expires_at: datetime
    remaining_seconds: int
    hold: PublicHold | None
