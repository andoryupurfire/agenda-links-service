from datetime import time

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Professional, ProfessionalService, Service, Site, WorkSchedule
from app.seed import seed


async def count(db: AsyncSession, model: type) -> int:
    return await db.scalar(select(func.count()).select_from(model))


async def test_seed_crea_datos_y_es_idempotente(db: AsyncSession) -> None:
    await seed(db)
    await seed(db)  # correrlo dos veces no duplica nada

    assert await count(db, Site) == 1
    assert await count(db, Professional) == 2
    assert await count(db, ProfessionalService) == 2

    service = (await db.scalars(select(Service))).one()
    assert service.duration_minutes == 20

    schedules = (await db.scalars(select(WorkSchedule))).all()
    assert {s.weekday for s in schedules} == {1, 2, 3, 4, 5}  # lunes a viernes
    per_prof = {p: [s for s in schedules if s.professional_id == p] for p in (1, 2)}
    assert all(len(rows) == 10 for rows in per_prof.values())  # 2 bloques x 5 días
    assert {(s.start_time, s.end_time) for s in schedules} == {
        (time(8, 0), time(12, 0)),
        (time(14, 0), time(18, 0)),
    }
