"""Crea un link de agendamiento (POST /v1/booking-links) e imprime la URL.

Hace lo mismo que Kapso, para probar o hacer demos sin pasar por WhatsApp.

Uso:
    uv run python scripts/crear_link.py
    uv run python scripts/crear_link.py --ttl 2 --ref demo-cliente     # 2 min: solo ENV=demo
    uv run python scripts/crear_link.py --base-url https://api-demo.example.com

La API key sale, en este orden, de --api-key, de la variable INTERNAL_API_KEY o del archivo
.env del proyecto. Mejor no usar --api-key: queda en el historial de la terminal.
La URL va sola a stdout (sirve para `| clip` o `$(...)`); vencimiento y errores, a stderr.

Solo usa la librería estándar: así corre también fuera del entorno del proyecto.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

DEFAULT_BASE_URL = "http://localhost:8000"
DEFAULT_CUPS = "890201"  # consulta de primera vez por medicina general (datos semilla)
ENV_FILE = Path(__file__).resolve().parent.parent / ".env"

Opener = Callable[..., Any]


class CrearLinkError(Exception):
    pass


def read_env_file(path: Path) -> dict[str, str]:
    """Lector mínimo de .env (CLAVE=valor, # comentarios, comillas opcionales)."""
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip("\"'")
    return values


def resolve_api_key(cli_value: str | None, environ: Mapping[str, str], env_file: Path) -> str:
    key = (
        cli_value
        or environ.get("INTERNAL_API_KEY")
        or read_env_file(env_file).get("INTERNAL_API_KEY")
    )
    if not key:
        raise CrearLinkError(
            "Falta la API key: usa la variable INTERNAL_API_KEY, el archivo .env o --api-key."
        )
    return key


def crear_link(
    base_url: str,
    api_key: str,
    *,
    cups_code: str,
    ttl_minutes: int | None = None,
    external_ref: str | None = None,
    opener: Opener = urllib.request.urlopen,
    timeout: float = 10,
) -> dict[str, Any]:
    if not base_url.startswith(("http://", "https://")):
        raise CrearLinkError(
            f"La URL base debe empezar por http:// o https:// (llegó {base_url!r})"
        )
    body: dict[str, Any] = {"cupsCode": cups_code}
    if ttl_minutes is not None:
        body["ttlMinutes"] = ttl_minutes
    if external_ref:
        body["externalRef"] = external_ref
    req = urllib.request.Request(  # noqa: S310 - esquema validado arriba (solo http/https)
        base_url.rstrip("/") + "/v1/booking-links",
        data=json.dumps(body).encode(),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-API-Key": api_key,
        },
    )
    try:
        with opener(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        raise CrearLinkError(_describe_http_error(exc)) from None
    except urllib.error.URLError as exc:
        raise CrearLinkError(
            f"No se pudo conectar a {base_url} ({exc.reason}). "
            "¿Está corriendo el servidor? uv run uvicorn app.main:app"
        ) from None


def _describe_http_error(exc: urllib.error.HTTPError) -> str:
    try:
        data = json.loads(exc.read())
    except (ValueError, OSError):
        data = None
    if isinstance(data, dict) and "reasonCode" in data:
        text = f"{exc.code} {data['reasonCode']}: {data.get('message', '')}".strip()
        errors = (data.get("data") or {}).get("errors") or []
        if errors:  # VALIDATION_ERROR: qué campos fallaron
            text += " (" + "; ".join(f"{e['field']}: {e['message']}" for e in errors) + ")"
        return text
    return f"HTTP {exc.code}"


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    opener: Opener = urllib.request.urlopen,
    env_file: Path = ENV_FILE,
) -> int:
    environ = os.environ if environ is None else environ
    parser = argparse.ArgumentParser(description="Crea un link de agendamiento e imprime la URL.")
    parser.add_argument(
        "--base-url",
        default=environ.get("API_BASE_URL", DEFAULT_BASE_URL),
        help=f"URL de la API (por defecto API_BASE_URL o {DEFAULT_BASE_URL})",
    )
    parser.add_argument(
        "--cups", default=DEFAULT_CUPS, help=f"Código CUPS (por defecto {DEFAULT_CUPS})"
    )
    parser.add_argument(
        "--ttl", type=int, help="Vigencia en minutos; debe estar en ALLOWED_TTL_MINUTES"
    )
    parser.add_argument("--ref", help="externalRef opaco (nunca la cédula)")
    parser.add_argument("--api-key", help="API key (mejor por INTERNAL_API_KEY o .env)")
    args = parser.parse_args(argv)

    try:
        api_key = resolve_api_key(args.api_key, environ, env_file)
        data = crear_link(
            args.base_url,
            api_key,
            cups_code=args.cups,
            ttl_minutes=args.ttl,
            external_ref=args.ref,
            opener=opener,
        )
    except CrearLinkError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(data["url"])
    print(f"Vence: {data['expiresAt']} · sesión {data['sessionId']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
