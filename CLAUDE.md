# agenda-links-service

Servicio FastAPI que genera **links temporales y seguros (15 o 30 min)** para que un paciente
elija y reserve un horario de cita médica. Implementa la regla RN-11 del proyecto
"Agendamiento de citas" (Brayan · Lorena · Andres).

Contexto del sistema completo: un agente de WhatsApp orquestado en **Kapso** valida al paciente
(consentimiento, cédula, afiliación ADRES, convenio EPS–IPS, CUPS, orden médica con OCR). Cuando
todo pasa, Kapso llama a este servicio para pedir un link de agendamiento y se lo envía al usuario.
El frontend (React + Vite + Tailwind, en Netlify) consume la API pública de este servicio.

## Flujo
1. Kapso → `POST /v1/booking-links` (header `X-API-Key`) → se crea una `booking_session`
   con token aleatorio y `expires_at = now() + LINK_TTL`. Respuesta: `{ url, expiresAt, sessionId }`.
2. Usuario abre `https://<frontend>/agendar/<token>`. El frontend envía el token como
   `Authorization: Bearer <token>` a los endpoints `/v1/public/booking/*`.
3. Elegir horario → `POST /hold` aparta el cupo (hold) por `HOLD_TTL` minutos (nunca más allá del link).
4. `POST /confirm` convierte el hold en cita `CONFIRMED` y marca la sesión `USED` (link de un solo uso).
5. Si vence: la sesión pasa a `EXPIRED`, el hold se libera y la API responde **410 Gone**.

## Endpoints
| Método | Ruta | Auth | Respuestas |
|---|---|---|---|
| POST | /v1/booking-links | X-API-Key | 201 |
| POST | /v1/booking-links/{session_id}/revoke | X-API-Key | 204 |
| GET | /v1/booking-links/{session_id} | X-API-Key | 200 (estado, para Kapso) |
| GET | /v1/public/booking | Bearer token | 200 / 404 / 410 |
| GET | /v1/public/booking/slots?from=&to= | Bearer token | 200 / 410 |
| POST | /v1/public/booking/hold | Bearer token | 201 / 409 (cupo tomado) / 410 |
| DELETE | /v1/public/booking/hold | Bearer token | 204 / 410 |
| POST | /v1/public/booking/confirm | Bearer token + Idempotency-Key | 200 / 409 / 410 |
| GET | /health | — | 200 |

## Reglas que NUNCA se rompen (invariantes)
- **Token opaco**, no JWT: `secrets.token_urlsafe(32)`. En BD solo se guarda `sha256(token)`.
  El token jamás se escribe en logs, errores ni respuestas (salvo dentro de `url` al crearlo).
- **El reloj es la BD**: toda comparación de vencimiento usa `now()` de PostgreSQL, no la hora del servidor.
- **La expiración se verifica en cada request** (`status='ACTIVE' AND expires_at > now()`).
  El job de barrido solo limpia y notifica; la seguridad no depende de él.
- **Anti doble reserva en la BD**, no en Python: tabla `reservations` con
  `EXCLUDE USING gist (professional_id WITH =, period WITH &&) WHERE (status IN ('HELD','CONFIRMED'))`
  (requiere `CREATE EXTENSION btree_gist`). Un `ExclusionViolation` se traduce a **409**.
- Antes de insertar un hold, en la MISMA transacción: (1) marcar `EXPIRED` los holds vencidos que
  se solapen con el cupo, (2) liberar (`RELEASED`) el hold previo de la misma sesión, (3) insertar.
  La sesión se bloquea con `SELECT ... FOR UPDATE`.
- `hold_expires_at = LEAST(now() + HOLD_TTL, session.expires_at)`.
- Una sesión tiene como máximo un hold activo y produce como máximo una cita.
- `confirm` es idempotente (`Idempotency-Key`): repetir la misma petición devuelve la misma cita.
- Google Calendar **no** es la fuente de verdad: se sincroniza después de confirmar (patrón outbox,
  con reintentos). Si Google falla, la cita sigue confirmada en nuestra BD.
- Toda integración de agenda pasa por la interfaz `AgendaProvider` (hoy Google Calendar; mañana la
  plataforma de la IPS).
- Fechas en BD como `timestamptz` (UTC). Se muestran en `America/Bogota`.
- Datos de salud = datos sensibles (Ley 1581 de 2012). La API pública devuelve lo mínimo:
  servicio, duración, sede y tiempo restante. Nunca cédula completa ni diagnóstico.

## Estados
- `booking_sessions.status`: ACTIVE → USED | EXPIRED | REVOKED
- `reservations.status`: HELD → CONFIRMED | RELEASED | EXPIRED ; CONFIRMED → CANCELLED

## Stack
Python 3.12+, FastAPI, Pydantic v2, pydantic-settings, SQLAlchemy 2.0 async + asyncpg, Alembic,
PostgreSQL 16, httpx, google-api-python-client + google-auth (cuenta de servicio),
pytest + pytest-asyncio + httpx.AsyncClient, ruff. Docker Compose para desarrollo local.

## Estructura
```
app/
  main.py            # crea la app, CORS, routers, lifespan (arranca el barrido)
  config.py          # Settings (ENV, ALLOWED_TTL_MINUTES, LINK_TTL_MINUTES, HOLD_TTL_MINUTES, FRONTEND_BASE_URL, INTERNAL_API_KEY, DATABASE_URL, CORS_ORIGINS, SEED_DEMO, DB_POOL_SIZE, DB_MAX_OVERFLOW)
  db.py              # engine y sesión async
  models.py          # SQLAlchemy
  schemas.py         # Pydantic (entrada/salida)
  security.py        # generar/hashear token, dependencias de auth (API key y Bearer)
  routers/internal.py  # /v1/booking-links (Kapso)
  routers/public.py    # /v1/public/booking (frontend)
  services/booking.py  # lógica de sesión, hold, confirm
  services/availability.py  # genera slots desde horarios − reservas activas − ocupado externo
  agenda/base.py     # AgendaProvider (Protocol)
  agenda/google.py   # implementación Google Calendar (freeBusy, events.insert)
  jobs/sweeper.py    # marca vencidos y encola notificaciones
migrations/          # Alembic
scripts/crear_link.py  # crea un link como lo haría Kapso e imprime la URL (solo stdlib)
scripts/seed.py      # python -m scripts.seed
scripts/start.py     # arranque en Render: migraciones → seed si SEED_DEMO → uvicorn 0.0.0.0:$PORT
scripts/capture_contract.py  # captura respuestas reales para docs/API_CONTRACT.md (--check-doc)
render.yaml          # Blueprint de Render (web + Postgres 16 gratis, Virginia); pasos en DEPLOY.md
tests/
```

## Entornos (ENV)
- `ENV=prod` (por defecto): `ALLOWED_TTL_MINUTES` = `[15, 30]` (RN-11); la config rechaza al
  arrancar cualquier otro valor. `/docs`, `/redoc` y `/openapi.json` apagados.
- `ENV=demo`: `[2, 15, 30]` (el link de 2 min sirve para mostrar el 410 en vivo) y `/docs` visible.
- `ttlMinutes` fuera de la lista → 422 `TTL_NOT_ALLOWED`.
- `DATABASE_URL` se normaliza a `postgresql+asyncpg://`; `sslmode` se traduce a `ssl` de asyncpg
  y los hosts `*.render.com` usan `ssl=require`.
- `/health` hace `SELECT 1`: 200 si la base responde, 503 si no.

## Comandos
- Levantar BD: `docker compose up -d db`
- Migraciones: `alembic upgrade head`
- Servidor: `uvicorn app.main:app --reload`
- Tests: `pytest -q`
- Lint/format: `ruff check . --fix && ruff format .`
- Datos semilla de la demo (idempotente): `uv run python -m scripts.seed`
- Crear un link de prueba: `uv run python scripts/crear_link.py [--ttl 2] [--ref demo]`
- Arranque como en Render: `uv run python -m scripts.start` (usa `PORT`, por defecto 8000)

## Cómo trabajar en este repo
- Antes de cambiar lógica de reservas, escribe o actualiza el test primero.
- Todo cambio de esquema va en una migración de Alembic; nunca `create_all` en producción.
- Mantén los tests de concurrencia (`tests/test_concurrency.py`): N sesiones pidiendo el mismo
  cupo a la vez → exactamente 1 recibe 201.
- No agregues dependencias nuevas sin decir por qué.
- Mensajes de error al usuario en español; códigos (`reasonCode`) en MAYÚSCULAS_CON_GUION_BAJO.
- Todo error usa el sobre `{status, reasonCode, message, data}` + `Cache-Control: no-store`
  (`app/errors.py`): lanza `ApiError`; los 422 de validación salen como `VALIDATION_ERROR`.
- Si cambias respuestas de la API, actualiza `docs/API_CONTRACT.md` y verifica con
  `uv run python -m scripts.capture_contract --check-doc docs/API_CONTRACT.md` (ver README).
