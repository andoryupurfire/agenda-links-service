"""Captura respuestas reales de la API para docs/API_CONTRACT.md.

Recorre POST /v1/booking-links y los endpoints públicos con cada código posible y guarda, por
caso, el request (token y API key redactados) y la respuesta (status, headers relevantes,
body). Para provocar links vencidos o revocados escribe directo en la base, y al final borra
las sesiones y reservas que creó.

Variables de entorno:
    API_BASE_URL              URL de la API (por defecto http://localhost:8000)
    INTERNAL_API_KEY          API key de la API (obligatoria)
    CAPTURE_DATABASE_URL      Base de esa API (por defecto DATABASE_URL). Se acepta
                              postgresql:// o postgresql+asyncpg://
    CAPTURE_ALLOW_REMOTE=true Permite una base que no sea localhost (¡escribe y borra datos!)

Uso (servidor corriendo con los datos semilla):
    uv run python -m scripts.capture_contract
    uv run python -m scripts.capture_contract --check-doc docs/API_CONTRACT.md

Necesita httpx (dependencia de desarrollo).
"""

import argparse
import asyncio
import json
import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.engine import make_url

TZ = ZoneInfo("America/Bogota")
DEFAULT_BASE_URL = "http://localhost:8000"
DEFAULT_OUT = "api_capture.json"
HEADERS_KEPT = {"content-type", "cache-control", "www-authenticate", "allow"}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
IDEMPOTENCY_KEY = "4f1c2a9e-7b3d-4e8a-9c21-1a2b3c4d5e6f"


class CaptureError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    base_url: str
    api_key: str
    database_url: str  # postgresql://... (asyncpg directo)


def load_config(environ: Mapping[str, str]) -> Config:
    api_key = environ.get("INTERNAL_API_KEY", "").strip()
    if not api_key:
        raise CaptureError("Falta INTERNAL_API_KEY en el entorno.")
    base_url = environ.get("API_BASE_URL", DEFAULT_BASE_URL).rstrip("/")
    if not base_url.startswith(("http://", "https://")):
        raise CaptureError(f"API_BASE_URL debe empezar por http:// o https:// ({base_url!r})")
    raw_db = environ.get("CAPTURE_DATABASE_URL") or environ.get("DATABASE_URL")
    if not raw_db:
        raise CaptureError("Falta CAPTURE_DATABASE_URL (o DATABASE_URL) en el entorno.")
    db = make_url(raw_db).set(drivername="postgresql")
    allow_remote = environ.get("CAPTURE_ALLOW_REMOTE", "").lower() in {"1", "true", "yes"}
    if db.host not in LOCAL_HOSTS and not allow_remote:
        raise CaptureError(
            f"La base {db.host!r} no es local y este script escribe y borra datos. "
            "Si de verdad quieres usarla, define CAPTURE_ALLOW_REMOTE=true."
        )
    return Config(base_url, api_key, db.render_as_string(hide_password=False))


@dataclass
class Recorder:
    cfg: Config
    tokens: list[str] = field(default_factory=list)
    session_ids: list[str] = field(default_factory=list)
    results: list[dict[str, Any]] = field(default_factory=list)

    def redact(self, text: str) -> str:
        return redact(text, self.tokens, self.cfg.api_key)


def redact(text: str, tokens: list[str], api_key: str) -> str:
    for token in tokens:
        text = text.replace(token, "<token>")
    return text.replace(api_key, "<INTERNAL_API_KEY>")


# Cambian en cada captura: al comparar el doc se exige la clave, no su valor.
VOLATILE_KEYS = frozenset(
    {
        "sessionId",
        "appointmentId",
        "expiresAt",
        "holdExpiresAt",
        "remainingSeconds",
        "holdRemainingSeconds",
    }
)


def _stable(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: "<volátil>" if k in VOLATILE_KEYS else _stable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_stable(v) for v in value]
    return value


def check_doc(doc_text: str, captures: list[dict[str, Any]]) -> list[str]:
    """Bloques ```json del doc que no coinciden con algo capturado (cuerpo completo, la lista
    de cupos recortada a 2, un cupo suelto o el body de un request). Los valores de
    VOLATILE_KEYS (ids, vencimientos, segundos restantes) no se comparan; las claves sí."""
    known: list[Any] = []
    for case in captures:
        body = case["body"]
        if body is not None:
            known.append(body)
            if isinstance(body, dict) and isinstance(body.get("slots"), list):
                known.append({**body, "slots": body["slots"][:2]})
                known.extend(body["slots"])
        if case["request"].get("json") is not None:
            known.append(case["request"]["json"])
    stable_known = [_stable(k) for k in known]
    blocks = re.findall(r"```json\n(.*?)```", doc_text, re.S)
    return [b.strip() for b in blocks if _stable(json.loads(b)) not in stable_known]


# ---------- captura ----------


def _call(rec: Recorder, case: str, method: str, path: str, **kw: Any) -> Any:
    import httpx

    r = httpx.request(method, rec.cfg.base_url + path, timeout=30, **kw)
    if case.startswith("links_201"):  # el token solo se conoce después de crearlo
        rec.tokens.append(r.json()["url"].rsplit("/agendar/", 1)[1])
        rec.session_ids.append(r.json()["sessionId"])
    try:
        body = json.loads(rec.redact(r.text)) if r.text else None
    except ValueError:
        body = rec.redact(r.text)
    rec.results.append(
        {
            "case": case,
            "request": {
                "method": method,
                "path": path,
                "headers": {k: rec.redact(v) for k, v in (kw.get("headers") or {}).items()},
                "params": kw.get("params"),
                "json": kw.get("json"),
            },
            "status": r.status_code,
            "headers": {k: v for k, v in r.headers.items() if k.lower() in HEADERS_KEPT},
            "body": body,
        }
    )
    return r


def _new_link(rec: Recorder, ref: str) -> tuple[str, str]:
    import httpx

    r = httpx.post(
        rec.cfg.base_url + "/v1/booking-links",
        headers={"X-API-Key": rec.cfg.api_key},
        json={"cupsCode": "890201", "externalRef": ref},
        timeout=30,
    )
    r.raise_for_status()
    token = r.json()["url"].rsplit("/agendar/", 1)[1]
    rec.tokens.append(token)
    rec.session_ids.append(r.json()["sessionId"])
    return token, r.json()["sessionId"]


def _hold(rec: Recorder, token: str, prof: int, start: datetime) -> None:
    import httpx

    httpx.post(
        rec.cfg.base_url + "/v1/public/booking/hold",
        headers=_bearer(token),
        json={"professionalId": prof, "start": start.isoformat()},
        timeout=30,
    ).raise_for_status()


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _sql(cfg: Config, query: str, *args: Any) -> None:
    import asyncpg

    async def run() -> None:
        conn = await asyncpg.connect(cfg.database_url)
        try:
            await conn.execute(query, *args)
        finally:
            await conn.close()

    asyncio.run(run())


def capture(rec: Recorder) -> None:
    cfg, call = rec.cfg, rec
    key = {"X-API-Key": cfg.api_key}
    today = datetime.now(TZ).date()
    monday: date = today + timedelta(days=7 - today.weekday())
    start = datetime.combine(monday, time(8, 0), TZ)
    hold_body = {"professionalId": 1, "start": start.isoformat()}

    def c(case: str, method: str, path: str, **kw: Any) -> Any:
        return _call(call, case, method, path, **kw)

    # POST /v1/booking-links
    r = c(
        "links_201",
        "POST",
        "/v1/booking-links",
        headers={**key, "Content-Type": "application/json"},
        json={"cupsCode": "890201", "externalRef": "kapso-conv-123"},
    )
    a_token = r.json()["url"].rsplit("/agendar/", 1)[1]
    c(
        "links_201_ttl30",
        "POST",
        "/v1/booking-links",
        headers=key,
        json={"cupsCode": "890201", "ttlMinutes": 30},
    )
    # Re-redactar lo ya guardado: los tokens se conocieron después de cada llamada.
    for res in rec.results:
        res["body"] = json.loads(rec.redact(json.dumps(res["body"])))
    c("links_401_sin_key", "POST", "/v1/booking-links", json={"cupsCode": "890201"})
    c(
        "links_401_key_mala",
        "POST",
        "/v1/booking-links",
        headers={"X-API-Key": "otra"},
        json={"cupsCode": "890201"},
    )
    c("links_422_service", "POST", "/v1/booking-links", headers=key, json={"cupsCode": "000000"})
    c(
        "links_422_ttl",
        "POST",
        "/v1/booking-links",
        headers=key,
        json={"cupsCode": "890201", "ttlMinutes": 20},
    )
    c(
        "links_422_validacion",
        "POST",
        "/v1/booking-links",
        headers=key,
        json={"ttlMinutes": "quince"},
    )

    # GET /v1/public/booking
    c("booking_200", "GET", "/v1/public/booking", headers=_bearer(a_token))
    c("booking_401", "GET", "/v1/public/booking")
    c("booking_404", "GET", "/v1/public/booking", headers=_bearer("token-inventado"))
    exp_token, exp_sid = _new_link(rec, "expirado")
    _sql(
        cfg,
        "UPDATE booking_sessions SET created_at = now() - interval '20 minutes',"
        " expires_at = now() - interval '1 second' WHERE id = $1::uuid",
        exp_sid,
    )
    c("booking_410_expired", "GET", "/v1/public/booking", headers=_bearer(exp_token))
    rev_token, rev_sid = _new_link(rec, "revocado")
    _sql(cfg, "UPDATE booking_sessions SET status = 'REVOKED' WHERE id = $1::uuid", rev_sid)
    c("booking_410_revoked", "GET", "/v1/public/booking", headers=_bearer(rev_token))

    # GET /slots
    day = {"from": monday.isoformat(), "to": monday.isoformat()}
    slots = "/v1/public/booking/slots"
    c("slots_200", "GET", slots, headers=_bearer(a_token), params=day)
    c("slots_401", "GET", slots, params=day)
    c("slots_404", "GET", slots, headers=_bearer("token-inventado"), params=day)
    c("slots_410", "GET", slots, headers=_bearer(exp_token), params=day)
    c(
        "slots_422_invalid_range",
        "GET",
        slots,
        headers=_bearer(a_token),
        params={"from": monday.isoformat(), "to": (monday - timedelta(days=1)).isoformat()},
    )
    c(
        "slots_422_too_large",
        "GET",
        slots,
        headers=_bearer(a_token),
        params={"from": monday.isoformat(), "to": (monday + timedelta(days=14)).isoformat()},
    )
    c("slots_422_fecha_mala", "GET", slots, headers=_bearer(a_token), params={"from": "2026-13-01"})

    # POST /hold
    hold = "/v1/public/booking/hold"
    c("hold_201", "POST", hold, headers=_bearer(a_token), json=hold_body)
    c("booking_200_con_hold", "GET", "/v1/public/booking", headers=_bearer(a_token))
    c("slots_200_held_by_me", "GET", slots, headers=_bearer(a_token), params=day)
    c("hold_401", "POST", hold, json=hold_body)
    c("hold_404", "POST", hold, headers=_bearer("token-inventado"), json=hold_body)
    c("hold_410", "POST", hold, headers=_bearer(exp_token), json=hold_body)
    b_token, _ = _new_link(rec, "otro-paciente")
    c("hold_409", "POST", hold, headers=_bearer(b_token), json=hold_body)
    c(
        "hold_422_not_in_schedule",
        "POST",
        hold,
        headers=_bearer(b_token),
        json={"professionalId": 1, "start": (start + timedelta(minutes=10)).isoformat()},
    )
    c(
        "hold_422_in_past",
        "POST",
        hold,
        headers=_bearer(b_token),
        json={"professionalId": 1, "start": (start - timedelta(days=7)).isoformat()},
    )
    c(
        "hold_422_validacion",
        "POST",
        hold,
        headers=_bearer(b_token),
        json={"start": start.replace(tzinfo=None).isoformat()},
    )

    # DELETE /hold
    d_token, _ = _new_link(rec, "suelta-hold")
    _hold(rec, d_token, 2, start)
    c("hold_delete_204", "DELETE", hold, headers=_bearer(d_token))
    c("hold_delete_401", "DELETE", hold)
    c("hold_delete_404", "DELETE", hold, headers=_bearer("token-inventado"))
    c("hold_delete_410", "DELETE", hold, headers=_bearer(exp_token))

    # POST /confirm
    confirm = "/v1/public/booking/confirm"
    c(
        "confirm_409_no_hold",
        "POST",
        confirm,
        headers={**_bearer(b_token), "Idempotency-Key": "4f1c2a9e-0001"},
    )
    c("confirm_422_missing_key", "POST", confirm, headers=_bearer(a_token))
    c(
        "confirm_200",
        "POST",
        confirm,
        headers={**_bearer(a_token), "Idempotency-Key": IDEMPOTENCY_KEY},
    )
    c(
        "confirm_200_repetido",
        "POST",
        confirm,
        headers={**_bearer(a_token), "Idempotency-Key": IDEMPOTENCY_KEY},
    )
    c(
        "confirm_410_used",
        "POST",
        confirm,
        headers={**_bearer(a_token), "Idempotency-Key": "otra-key"},
    )
    c("booking_410_used", "GET", "/v1/public/booking", headers=_bearer(a_token))
    e_token, _ = _new_link(rec, "reusa-key")
    _hold(rec, e_token, 2, start + timedelta(minutes=20))
    c(
        "confirm_422_key_reused",
        "POST",
        confirm,
        headers={**_bearer(e_token), "Idempotency-Key": IDEMPOTENCY_KEY},
    )
    c("confirm_401", "POST", confirm, headers={"Idempotency-Key": "x"})
    c(
        "confirm_404",
        "POST",
        confirm,
        headers={**_bearer("token-inventado"), "Idempotency-Key": "x"},
    )
    c(
        "confirm_410_expired",
        "POST",
        confirm,
        headers={**_bearer(exp_token), "Idempotency-Key": "x"},
    )

    # Errores del framework (mismo sobre)
    c("framework_404", "GET", "/v1/no-existe")
    c("framework_405", "PUT", hold, headers=_bearer(a_token))


def cleanup(rec: Recorder) -> int:
    ids = sorted(set(rec.session_ids))
    if ids:
        _sql(rec.cfg, "DELETE FROM reservations WHERE session_id = ANY($1::uuid[])", ids)
        _sql(rec.cfg, "DELETE FROM booking_sessions WHERE id = ANY($1::uuid[])", ids)
    return len(ids)


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Captura respuestas reales de la API.")
    parser.add_argument(
        "--out", default=DEFAULT_OUT, help=f"JSON de salida (por defecto {DEFAULT_OUT})"
    )
    parser.add_argument("--check-doc", type=Path, help="Verifica los ```json de este Markdown")
    args = parser.parse_args(argv)

    try:
        cfg = load_config(os.environ if environ is None else environ)
    except CaptureError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    rec = Recorder(cfg)
    try:
        capture(rec)
    finally:
        removed = cleanup(rec)
    out = Path(args.out)
    text = json.dumps(rec.results, ensure_ascii=False, indent=2)
    leaked = [t for t in rec.tokens if t in text] + ([cfg.api_key] if cfg.api_key in text else [])
    if leaked:
        print("Error: quedaron secretos sin redactar; no se guarda la captura.", file=sys.stderr)
        return 1
    out.write_text(text, encoding="utf-8")
    print(f"{len(rec.results)} casos -> {out} · limpieza: {removed} sesiones de prueba borradas")
    for case in rec.results:
        print(f"  {case['status']}  {case['case']}")

    if args.check_doc:
        bad = check_doc(args.check_doc.read_text(encoding="utf-8"), rec.results)
        if bad:
            print(f"{len(bad)} bloques JSON de {args.check_doc} no coinciden:", file=sys.stderr)
            for block in bad:
                print("  " + block.replace("\n", " ")[:140], file=sys.stderr)
            return 1
        print(f"Todos los bloques JSON de {args.check_doc} coinciden con la captura.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
