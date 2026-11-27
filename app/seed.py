"""Datos semilla para desarrollo: 1 sede, 2 profesionales, 1 servicio de 20 min y horarios
de lunes a viernes. Idempotente: se puede correr varias veces.

Uso: uv run python -m app.seed
"""

import asyncio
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
WEEKDAYS = range(1, 6)  # ISO: 1=lunes … 5=viernes
BLOCKS = [(time(8, 0), time(12, 0)), (time(14, 0), time(18, 0))]  # hora local America/Bogota


async def seed(db: AsyncSession) -> None:
    site = await db.scalar(select(Site).where(Site.name == SITE_NAME))
    if site is None:
        site = Site(name=SITE_NAME)
        db.add(site)

    service = await db.scalar(select(Service).where(Service.cups_code == SERVICE["cups_code"]))
    if service is None:
        service = Service(**SERVICE)
        db.add(service)
    await db.flush()

    for name in PROFESSIONALS:
        prof = await db.scalar(select(Professional).where(Professional.full_name == name))
        if prof is None:
            prof = Professional(full_name=name, site_id=site.id)
            db.add(prof)
            await db.flush()

        if await db.get(ProfessionalService, (prof.id, service.id)) is None:
            db.add(ProfessionalService(professional_id=prof.id, service_id=service.id))

        existing = set(
            (
                await db.execute(
                    select(WorkSchedule.weekday, WorkSchedule.start_time).where(
                        WorkSchedule.professional_id == prof.id
                    )
                )
            ).all()
        )
        for weekday in WEEKDAYS:
            for start, end in BLOCKS:
                if (weekday, start) not in existing:
                    db.add(
                        WorkSchedule(
                            professional_id=prof.id,
                            weekday=weekday,
                            start_time=start,
                            end_time=end,
                        )
                    )

    await db.commit()


async def main() -> None:
    from app.db import SessionLocal, engine

    async with SessionLocal() as db:
        await seed(db)
    await engine.dispose()
    print("Datos semilla cargados.")


if __name__ == "__main__":
    asyncio.run(main())
