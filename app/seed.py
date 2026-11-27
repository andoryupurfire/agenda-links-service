"""Datos semilla para la demo: 1 sede, 2 profesionales, 1 servicio de 20 min y horario de
lunes a domingo, 07:00-12:00 y 14:00-20:00 (hora de Bogotá).

Idempotente: se puede correr las veces que se quiera. Los horarios de los profesionales
semilla se *sincronizan* (quedan exactamente como aquí), así que correrlo sobre una BD con el
horario anterior no deja bloques viejos solapados. No toca a otros profesionales ni reservas.

Uso: uv run python -m scripts.seed
"""

from dataclasses import dataclass
from datetime import time

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Professional, ProfessionalService, Service, Site, WorkSchedule

SITE_NAME = "Sede Principal"
SERVICE = {
    "cups_code": "890201",
    "name": "Consulta de primera vez por medicina general",
    "duration_minutes": 20,
}
PROFESSIONALS = ["Dra. Ana Gómez", "Dr. Carlos Ruiz"]
WEEKDAYS = range(1, 8)  # ISO: 1=lunes … 7=domingo
BLOCKS = [(time(7, 0), time(12, 0)), (time(14, 0), time(20, 0))]  # hora local America/Bogota


@dataclass
class SeedReport:
    schedules_added: int = 0
    schedules_updated: int = 0
    schedules_removed: int = 0


async def seed(db: AsyncSession) -> SeedReport:
    report = SeedReport()
    site = await db.scalar(select(Site).where(Site.name == SITE_NAME))
    if site is None:
        site = Site(name=SITE_NAME)
        db.add(site)

    service = await db.scalar(select(Service).where(Service.cups_code == SERVICE["cups_code"]))
    if service is None:
        service = Service(**SERVICE)
        db.add(service)
    await db.flush()

    desired = {(day, start): end for day in WEEKDAYS for start, end in BLOCKS}
    for name in PROFESSIONALS:
        prof = await db.scalar(select(Professional).where(Professional.full_name == name))
        if prof is None:
            prof = Professional(full_name=name, site_id=site.id)
            db.add(prof)
            await db.flush()

        if await db.get(ProfessionalService, (prof.id, service.id)) is None:
            db.add(ProfessionalService(professional_id=prof.id, service_id=service.id))

        current = {
            (s.weekday, s.start_time): s
            for s in (
                await db.scalars(
                    select(WorkSchedule).where(WorkSchedule.professional_id == prof.id)
                )
            ).all()
        }
        for key, row in current.items():
            if key not in desired:
                await db.delete(row)
                report.schedules_removed += 1
            elif row.end_time != desired[key]:
                row.end_time = desired[key]
                report.schedules_updated += 1
        for (day, start), end in desired.items():
            if (day, start) not in current:
                db.add(
                    WorkSchedule(
                        professional_id=prof.id, weekday=day, start_time=start, end_time=end
                    )
                )
                report.schedules_added += 1

    await db.commit()
    return report


async def main() -> None:
    from app.db import SessionLocal, engine

    async with SessionLocal() as db:
        report = await seed(db)
    await engine.dispose()
    print(
        "Datos semilla cargados: horarios "
        f"+{report.schedules_added} ~{report.schedules_updated} -{report.schedules_removed}."
    )
