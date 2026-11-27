"""Arranque del servicio (Render): migraciones → seed si SEED_DEMO=true → uvicorn.

Uso: python -m scripts.start      (en Render: .venv/bin/python -m scripts.start)

Si la migración falla, el proceso termina con error y no arranca: Render marca el deploy como
fallido y mantiene la versión anterior.
"""

import asyncio
import os
from collections.abc import Callable, Mapping
from pathlib import Path

from app.config import Settings, get_settings

ROOT = Path(__file__).resolve().parent.parent
HOST = "0.0.0.0"  # noqa: S104 - Render exige escuchar en todas las interfaces
DEFAULT_PORT = 8000


def run_migrations() -> None:
    from alembic import command
    from alembic.config import Config

    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")


def run_seed() -> None:
    from app.seed import main as seed_main

    asyncio.run(seed_main())


def run_server(host: str, port: int) -> None:
    import uvicorn

    # Render termina TLS en su proxy: confiar en X-Forwarded-* para ver el esquema real.
    uvicorn.run("app.main:app", host=host, port=port, proxy_headers=True, forwarded_allow_ips="*")


def main(
    *,
    settings: Settings | None = None,
    environ: Mapping[str, str] | None = None,
    migrate: Callable[[], None] = run_migrations,
    seed: Callable[[], None] = run_seed,
    serve: Callable[[str, int], None] = run_server,
) -> None:
    settings = settings or get_settings()
    environ = os.environ if environ is None else environ
    raw_port = environ.get("PORT", str(DEFAULT_PORT))
    if not raw_port.isdigit():
        raise SystemExit(f"PORT debe ser un número (llegó {raw_port!r})")

    print("Aplicando migraciones (alembic upgrade head)...", flush=True)
    migrate()
    if settings.SEED_DEMO:
        print("SEED_DEMO=true: cargando datos semilla de la demo...", flush=True)
        seed()
    else:
        print("SEED_DEMO no está activo: no se cargan datos semilla.", flush=True)
    print(f"Arrancando uvicorn en {HOST}:{raw_port} (ENV={settings.ENV})", flush=True)
    serve(HOST, int(raw_port))


if __name__ == "__main__":
    main()
