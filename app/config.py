from functools import lru_cache
from typing import Annotated

from pydantic import AnyHttpUrl, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

ALLOWED_LINK_TTL_MINUTES = (15, 30)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # RN-11: el link dura 15 o 30 minutos, nada más. (int + validador, no Literal: Literal no
    # convierte el "15" que llega como texto desde el entorno.)
    LINK_TTL_MINUTES: int = 15
    # Nunca se extiende más allá del link: hold_expires_at = LEAST(now() + HOLD_TTL, expires_at).
    HOLD_TTL_MINUTES: int = Field(default=5, gt=0)
    FRONTEND_BASE_URL: AnyHttpUrl
    INTERNAL_API_KEY: SecretStr
    DATABASE_URL: str
    # Lista separada por comas: "https://x.netlify.app,http://localhost:5173"
    CORS_ORIGINS: Annotated[list[str], NoDecode] = []

    @field_validator("LINK_TTL_MINUTES")
    @classmethod
    def _ttl_permitido(cls, value: int) -> int:
        if value not in ALLOWED_LINK_TTL_MINUTES:
            raise ValueError("LINK_TTL_MINUTES debe ser 15 o 30")
        return value

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [o.strip() for o in value.split(",") if o.strip()]
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # los valores vienen del entorno / .env
