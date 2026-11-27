"""Toda integración de agenda externa pasa por AgendaProvider (hoy Google Calendar; mañana la
plataforma de la IPS). La agenda externa NO es la fuente de verdad: solo aporta "ocupado"."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True)
class BusyInterval:
    start: datetime
    end: datetime


class AgendaProvider(Protocol):
    async def busy(
        self, calendar_ids: Sequence[str], start: datetime, end: datetime
    ) -> dict[str, list[BusyInterval]]:
        """Intervalos ocupados por calendario dentro de [start, end)."""
        ...


class NullAgendaProvider:
    """Sin agenda externa configurada: nadie está ocupado fuera de nuestra BD."""

    async def busy(
        self, calendar_ids: Sequence[str], start: datetime, end: datetime
    ) -> dict[str, list[BusyInterval]]:
        return {}


def get_agenda_provider() -> AgendaProvider:
    # Se reemplaza por la implementación de Google Calendar cuando exista agenda/google.py.
    return NullAgendaProvider()
