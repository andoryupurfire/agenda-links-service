import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.db import engine, get_session
from app.errors import ApiError, api_error_handler
from app.routers import internal, public

logger = logging.getLogger(__name__)
HEALTH_DB_TIMEOUT_SECONDS = 3


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Aquí arrancará el barrido (jobs/sweeper.py) cuando exista.
    yield
    await engine.dispose()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    # En prod no se publica la documentación de la API (/docs, /redoc, /openapi.json).
    docs = (
        {} if settings.docs_enabled else {"docs_url": None, "redoc_url": None, "openapi_url": None}
    )
    app = FastAPI(title="agenda-links-service", version="0.1.0", lifespan=lifespan, **docs)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
    )
    app.add_exception_handler(ApiError, api_error_handler)
    app.include_router(internal.router)
    app.include_router(public.router)

    @app.get("/health", tags=["health"], responses={503: {"description": "La base no responde"}})
    async def health(db: Annotated[AsyncSession, Depends(get_session)]) -> JSONResponse:
        """Render lo usa como health check: 200 solo si PostgreSQL responde."""
        try:
            await asyncio.wait_for(db.execute(text("SELECT 1")), HEALTH_DB_TIMEOUT_SECONDS)
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            # Solo el tipo: el mensaje podría traer el host de la base.
            logger.warning("health: la base no responde (%s)", type(exc).__name__)
            return JSONResponse(
                status_code=503, content={"status": "error", "database": "unavailable"}
            )
        return JSONResponse(content={"status": "ok", "database": "ok"})

    return app


app = create_app()
