"""Carga los datos semilla de la demo (idempotente; ver app/seed.py).

Uso, desde la raíz del proyecto:
    uv run python -m scripts.seed
"""

import asyncio

from app.seed import main

if __name__ == "__main__":
    asyncio.run(main())
