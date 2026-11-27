"""Un solo sobre para todos los errores de la API:

    {"status": <código HTTP>, "reasonCode": "MAYÚSCULAS", "message": "en español", "data": ...}

- `data` es null en los errores de negocio y {"errors": [...]} en VALIDATION_ERROR.
- Siempre con `Cache-Control: no-store`.
"""

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

VALIDATION_MESSAGE = "Algunos datos de la solicitud no son válidos."

# Errores del framework (ruta o método inexistente, etc.) con el mismo sobre.
_HTTP_REASONS: dict[int, tuple[str, str]] = {
    404: ("NOT_FOUND", "El recurso solicitado no existe."),
    405: ("METHOD_NOT_ALLOWED", "Método no permitido para este recurso."),
}


class ApiError(Exception):
    """Error de negocio: `reason_code` en MAYÚSCULAS para máquinas, `message` en español."""

    def __init__(
        self,
        status_code: int,
        reason_code: str,
        message: str,
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self.reason_code = reason_code
        self.message = message
        self.headers = headers or {}


def error_response(
    status_code: int,
    reason_code: str,
    message: str,
    data: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "status": status_code,
            "reasonCode": reason_code,
            "message": message,
            "data": data,
        },
        headers={"Cache-Control": "no-store", **(headers or {})},
    )


async def api_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApiError)  # noqa: S101 - registrado solo para ApiError
    return error_response(exc.status_code, exc.reason_code, exc.message, headers=exc.headers)


async def validation_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """422 de FastAPI con el sobre del proyecto. No se devuelve `input`: no reflejar lo que
    mandó el cliente (podrían ser datos del paciente)."""
    assert isinstance(exc, RequestValidationError)  # noqa: S101
    errors = [
        {
            "field": ".".join(str(part) for part in err.get("loc", ())),
            "type": err.get("type", ""),
            "message": err.get("msg", ""),
        }
        for err in exc.errors()
    ]
    return error_response(422, "VALIDATION_ERROR", VALIDATION_MESSAGE, data={"errors": errors})


async def http_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)  # noqa: S101
    reason, message = _HTTP_REASONS.get(
        exc.status_code, (f"HTTP_{exc.status_code}", "No se pudo procesar la solicitud.")
    )
    return error_response(exc.status_code, reason, message, headers=dict(exc.headers or {}))


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, api_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_error_handler)
