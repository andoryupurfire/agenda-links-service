"""Tokens opacos y dependencias de autenticación. El token en claro nunca se loguea ni se
guarda: solo viaja dentro de la `url` al crearlo y en el header Authorization."""

import hashlib
import secrets
from typing import Annotated

from fastapi import Depends
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from app.config import Settings, get_settings
from app.errors import ApiError

_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)
API_KEY_CHALLENGE = {"WWW-Authenticate": 'ApiKey header="X-API-Key"'}
_bearer = HTTPBearer(auto_error=False)


def generate_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


async def require_api_key(
    api_key: Annotated[str | None, Depends(_api_key_header)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    expected = settings.INTERNAL_API_KEY.get_secret_value().encode()
    if api_key is None or not secrets.compare_digest(api_key.encode(), expected):
        # RFC 9110: todo 401 lleva WWW-Authenticate. Aquí no es Bearer: es una API key en header.
        raise ApiError(
            401, "INVALID_API_KEY", "API key inválida o ausente.", headers=API_KEY_CHALLENGE
        )


async def bearer_token_hash(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> bytes:
    """Devuelve sha256(token) del header `Authorization: Bearer <token>`."""
    if credentials is None or not credentials.credentials:
        raise ApiError(
            401,
            "MISSING_TOKEN",
            "Falta el token del enlace de agendamiento.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return hash_token(credentials.credentials)
