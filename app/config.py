from functools import lru_cache
from typing import Annotated, Literal, Self

from pydantic import AnyHttpUrl, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy.engine import make_url

Env = Literal["prod", "demo"]

# RN-11: en prod el link dura 15 o 30 minutos. En demo se agrega 2 para mostrar el
# vencimiento (410) sin esperar un cuarto de hora.
RN11_TTL_MINUTES = frozenset({15, 30})
DEFAULT_ALLOWED_TTL_MINUTES: dict[str, list[int]] = {
    "prod": [15, 30],
    "demo": [2, 15, 30],
}

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def normalize_database_url(raw: str) -> str:
    """Deja DATABASE_URL lista para SQLAlchemy + asyncpg.

    - Render entrega `postgresql://...` (algunos proveedores, `postgres://`): se cambia el
      driver a `postgresql+asyncpg`.
    - asyncpg no entiende `sslmode` (es de libpq): se traduce a su parámetro `ssl`.
    - Sin SSL explícito, los hosts externos de Render (`*.render.com`) usan `ssl=require`:
      Render exige TLS desde fuera. Hosts internos (`dpg-...-a`) y locales no se tocan.
    """
    url = make_url(raw)
    driver = url.drivername
    if driver not in {"postgres", "postgresql"} and not driver.startswith("postgresql+"):
        raise ValueError(f"DATABASE_URL debe ser de PostgreSQL (llegó el driver {driver!r})")
    url = url.set(drivername="postgresql+asyncpg")

    query = dict(url.query)
    sslmode = query.pop("sslmode", None)
    if "ssl" not in query:
        if sslmode:
            query["ssl"] = sslmode
        elif url.host and url.host not in _LOCAL_HOSTS and url.host.endswith(".render.com"):
            query["ssl"] = "require"
    return url.set(query=query).render_as_string(hide_password=False)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # prod: links de 15/30 min y sin /docs. demo: además links de 2 min y /docs visible.
    ENV: Env = "prod"
    # Vigencias que Kapso puede pedir en ttlMinutes. Vacío = el valor por defecto de ENV.
    # Lista separada por comas: "2,15,30". En prod solo se admiten 15 y/o 30.
    ALLOWED_TTL_MINUTES: Annotated[list[int], NoDecode] = []
    # Vigencia cuando Kapso no manda ttlMinutes; debe estar en ALLOWED_TTL_MINUTES.
    # (int + validador, no Literal: Literal no convierte el "15" que llega como texto.)
    LINK_TTL_MINUTES: int = 15
    # Nunca se extiende más allá del link: hold_expires_at = LEAST(now() + HOLD_TTL, expires_at).
    HOLD_TTL_MINUTES: int = Field(default=5, gt=0)
    FRONTEND_BASE_URL: AnyHttpUrl
    INTERNAL_API_KEY: SecretStr
    DATABASE_URL: str
    # Lista separada por comas: "https://x.netlify.app,http://localhost:5173"
    CORS_ORIGINS: Annotated[list[str], NoDecode] = []
    # Si es true, el arranque (scripts/start.py) carga los datos semilla de la demo.
    SEED_DEMO: bool = False
    # Pool pequeño: la Postgres gratis de Render admite pocas conexiones.
    DB_POOL_SIZE: int = Field(default=3, ge=1)
    DB_MAX_OVERFLOW: int = Field(default=2, ge=0)
    DB_POOL_TIMEOUT_SECONDS: float = Field(default=10, gt=0)

    @property
    def docs_enabled(self) -> bool:
        return self.ENV == "demo"

    @field_validator("DATABASE_URL")
    @classmethod
    def _normalize_db_url(cls, value: str) -> str:
        return normalize_database_url(value)

    @field_validator("ALLOWED_TTL_MINUTES", mode="before")
    @classmethod
    def _split_ttls(cls, value: object) -> object:
        if isinstance(value, str):
            return [int(v) for v in value.split(",") if v.strip()]
        return value

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [o.strip() for o in value.split(",") if o.strip()]
        return value

    @model_validator(mode="after")
    def _check_ttls(self) -> Self:
        allowed = sorted(set(self.ALLOWED_TTL_MINUTES or DEFAULT_ALLOWED_TTL_MINUTES[self.ENV]))
        if any(m <= 0 for m in allowed):
            raise ValueError("ALLOWED_TTL_MINUTES solo admite minutos positivos")
        if self.ENV == "prod" and not set(allowed) <= RN11_TTL_MINUTES:
            raise ValueError(
                f"Con ENV=prod, ALLOWED_TTL_MINUTES solo puede contener 15 y/o 30 (RN-11); "
                f"llegó {allowed}"
            )
        if self.LINK_TTL_MINUTES not in allowed:
            raise ValueError(
                f"LINK_TTL_MINUTES={self.LINK_TTL_MINUTES} debe estar en ALLOWED_TTL_MINUTES "
                f"{allowed}"
            )
        self.ALLOWED_TTL_MINUTES = allowed
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # los valores vienen del entorno / .env
