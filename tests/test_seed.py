import asyncio
import os
import subprocess
import sys
from datetime import time, timedelta
from pathlib import Path

from httpx import AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Professional, ProfessionalService, Service, Site, WorkSchedule
from app.seed import seed
from tests.conftest import TEST_DATABASE_URL
from tests.test_availability import local, next_monday
from tests.test_booking_links import bearer, create_link

ROOT = Path(__file__).resolve().parent.parent
DEMO_BLOCKS = {(time(7, 0), time(12, 0)), (time(14, 0), time(20, 0))}
SLOTS_PER_PROF_PER_DAY = 15 + 18  # 07-12 y 14-20 en cupos de 20 min


async def count(db: AsyncSession, model: type) -> int:
    return await db.scalar(select(func.count()).select_from(model))


async def schedules_by_prof(db: AsyncSession) -> dict[int, set[tuple[int, time, time]]]:
    db.expire_all()
    rows = (await db.scalars(select(WorkSchedule))).all()
    out: dict[int, set[tuple[int, time, time]]] = {}
    for s in rows:
        out.setdefault(s.professional_id, set()).add((s.weekday, s.start_time, s.end_time))
    return out


def expected_week() -> set[tuple[int, time, time]]:
    return {(d, start, end) for d in range(1, 8) for start, end in DEMO_BLOCKS}


async def test_seed_crea_datos_y_es_idempotente(db: AsyncSession) -> None:
    await seed(db)
    await seed(db)  # correrlo dos veces no duplica nada

    assert await count(db, Site) == 1
    assert await count(db, Professional) == 2
    assert await count(db, ProfessionalService) == 2
    assert await count(db, WorkSchedule) == 2 * 7 * 2  # 2 profesionales x 7 días x 2 bloques

    service = (await db.scalars(select(Service))).one()
    assert service.duration_minutes == 20

    # Lunes a domingo, 07:00-12:00 y 14:00-20:00, para cada profesional.
    assert await schedules_by_prof(db) == {1: expected_week(), 2: expected_week()}


async def test_seed_reemplaza_horarios_viejos_sin_duplicar(db: AsyncSession) -> None:
    """Una BD cargada con el seed anterior (lunes a viernes 08-12 y 14-18) queda exactamente
    con el horario nuevo: sin bloques viejos que se solapen ni cupos repetidos."""
    await seed(db)
    await db.execute(text("DELETE FROM work_schedules"))
    for prof in (1, 2):
        for day in range(1, 6):
            for start, end in (("08:00", "12:00"), ("14:00", "18:00")):
                await db.execute(
                    text(
                        "INSERT INTO work_schedules (professional_id, weekday, start_time,"
                        " end_time) VALUES (:p, :d, :s, :e)"
                    ),
                    {
                        "p": prof,
                        "d": day,
                        "s": time.fromisoformat(start),
                        "e": time.fromisoformat(end),
                    },
                )
    await db.commit()

    await seed(db)
    assert await schedules_by_prof(db) == {1: expected_week(), 2: expected_week()}


async def test_seed_no_toca_profesionales_ajenos(db: AsyncSession) -> None:
    await seed(db)
    site_id = await db.scalar(select(Site.id))
    other = Professional(full_name="Dra. Externa", site_id=site_id)
    db.add(other)
    await db.flush()
    db.add(WorkSchedule(professional_id=other.id, weekday=3, start_time=time(9), end_time=time(10)))
    await db.commit()
    other_id = other.id  # antes de expire_all(): leerlo después haría I/O fuera de await

    await seed(db)
    assert (await schedules_by_prof(db))[other_id] == {(3, time(9), time(10))}


async def test_hay_cupos_un_sabado_y_un_domingo(api: AsyncClient, db: AsyncSession) -> None:
    await seed(db)
    token, _ = await create_link(api)
    saturday = next_monday() + timedelta(days=5)
    sunday = next_monday() + timedelta(days=6)

    for day in (saturday, sunday):
        resp = await api.get(
            "/v1/public/booking/slots",
            params={"from": day.isoformat(), "to": day.isoformat()},
            headers=bearer(token),
        )
        assert resp.status_code == 200
        slots = resp.json()["slots"]
        assert len(slots) == 2 * SLOTS_PER_PROF_PER_DAY, day
        assert {s["professionalId"] for s in slots} == {1, 2}
        assert slots[0]["start"] == local(day, 7).isoformat()
        assert slots[-1]["end"] == local(day, 20).isoformat()
        lunch = [
            s
            for s in slots
            if local(day, 12).isoformat() <= s["start"] < local(day, 14).isoformat()
        ]
        assert lunch == []


def run_seed_module() -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "DATABASE_URL": TEST_DATABASE_URL, "PYTHONIOENCODING": "utf-8"}
    return subprocess.run(  # noqa: S603 - comando fijo, sin entrada externa
        [sys.executable, "-m", "scripts.seed"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )


async def test_python_m_scripts_seed_dos_veces(db: AsyncSession) -> None:
    for _ in range(2):
        result = await asyncio.to_thread(run_seed_module)
        assert result.returncode == 0, result.stderr
        assert "Datos semilla" in result.stdout

    assert await count(db, Professional) == 2
    assert await count(db, WorkSchedule) == 28
