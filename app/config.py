from functools import lru_cache
from typing import Annotated, Literal, Self

from pydantic import AnyHttpUrl, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

AppEnv = Literal["production", "demo"]

# RN-11: en producción el link dura 15 o 30 minutos. En demo se agrega 2 para mostrar el
# vencimiento (410) sin esperar un cuarto de hora.
RN11_TTL_MINUTES = frozenset({15, 30})
DEFAULT_ALLOWED_TTL_MINUTES: dict[str, list[int]] = {
    "production": [15, 30],
    "demo": [2, 15, 30],
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    APP_ENV: AppEnv = "production"
    # Vigencias que Kapso puede pedir en ttlMinutes. Vacío = el valor por defecto de APP_ENV.
    # Lista separada por comas: "2,15,30". En producción solo se admiten 15 y/o 30.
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
        allowed = sorted(set(self.ALLOWED_TTL_MINUTES or DEFAULT_ALLOWED_TTL_MINUTES[self.APP_ENV]))
        if any(m <= 0 for m in allowed):
            raise ValueError("ALLOWED_TTL_MINUTES solo admite minutos positivos")
        if self.APP_ENV == "production" and not set(allowed) <= RN11_TTL_MINUTES:
            raise ValueError(
                f"En producción ALLOWED_TTL_MINUTES solo puede contener 15 y/o 30 (RN-11); "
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
