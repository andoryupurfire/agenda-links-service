# agenda-links-service

API (FastAPI + PostgreSQL) que genera **links temporales de agendamiento** (15 o 30 min) para
que un paciente elija y reserve una cita médica. Kapso pide el link por WhatsApp; el frontend
(React, Netlify) usa la API pública con el token del link.

- Contrato de la API: [docs/API_CONTRACT.md](docs/API_CONTRACT.md)
- Despliegue en Render: [DEPLOY.md](DEPLOY.md)
- Reglas del dominio e invariantes: [CLAUDE.md](CLAUDE.md)

## Desarrollo local

Requisitos: [uv](https://docs.astral.sh/uv/) y Docker.

```powershell
uv sync
```
```powershell
docker compose up -d db
```
```powershell
Copy-Item .env.example .env
```
```powershell
uv run alembic upgrade head
```
```powershell
uv run python -m scripts.seed
```
```powershell
uv run uvicorn app.main:app --reload
```

`.env.example` documenta todas las variables (con `ENV=demo`: `/docs` visible y links de 2 min).

## Tests y lint

```powershell
uv run pytest -q
```
```powershell
uv run ruff check . --fix; uv run ruff format .
```

Los tests que necesitan base usan `agenda_test` (se crea sola) en el Postgres de Docker; si no
está corriendo, se saltan.

## Scripts

| Comando | Qué hace |
|---|---|
| `uv run python -m scripts.seed` | Datos semilla de la demo (idempotente). |
| `uv run python scripts/crear_link.py [--ttl 2] [--ref demo]` | Crea un link como Kapso e imprime la URL. |
| `uv run python -m scripts.start` | Arranque como en Render: migraciones → seed si `SEED_DEMO=true` → uvicorn en `0.0.0.0:$PORT`. |
| `uv run python -m scripts.capture_contract` | Captura respuestas reales de la API para el contrato (ver abajo). |

### Capturar el contrato de la API (`scripts/capture_contract.py`)

Los ejemplos de [docs/API_CONTRACT.md](docs/API_CONTRACT.md) no se escriben a mano: salen de
este script, que llama a la API real con cada caso (201, 401, 404, 409, 410, 422...) y guarda
request y respuesta en `api_capture.json` (ignorado por git), con el token del link y la API key
redactados.

> **Escribe en la base:** crea links, holds y una cita; marca sesiones como vencidas o
> revocadas para provocar los 410; y al final **borra** las sesiones y reservas que creó.
> Por eso se niega a usar una base que no sea `localhost`, salvo que pongas
> `CAPTURE_ALLOW_REMOTE=true`. Úsalo contra tu entorno local.

Variables de entorno:

| Variable | Obligatoria | Por defecto | Descripción |
|---|---|---|---|
| `INTERNAL_API_KEY` | sí | — | API key del servidor que vas a capturar. |
| `API_BASE_URL` | no | `http://localhost:8000` | URL de la API. |
| `CAPTURE_DATABASE_URL` | no* | `DATABASE_URL` | Base de esa API (`postgresql://` o `postgresql+asyncpg://`). *Una de las dos. |
| `CAPTURE_ALLOW_REMOTE` | no | — | `true` para permitir una base que no sea local. |

Pasos (con la base levantada, migrada y con los datos semilla):

1. Levanta la API en modo `prod` (así los mensajes de vigencia son los de producción):
   ```powershell
   $env:ENV = "prod"; uv run uvicorn app.main:app --port 8000
   ```
2. En otra terminal, toma la API key y la base de tu `.env`, captura y verifica el contrato:
   ```powershell
   $env:INTERNAL_API_KEY = (Select-String .env -Pattern '^INTERNAL_API_KEY=(.*)$').Matches[0].Groups[1].Value; $env:CAPTURE_DATABASE_URL = (Select-String .env -Pattern '^DATABASE_URL=(.*)$').Matches[0].Groups[1].Value; uv run python -m scripts.capture_contract --check-doc docs/API_CONTRACT.md
   ```
3. El script imprime cada caso con su código HTTP. Con `--check-doc` además comprueba que
   **cada bloque ```json del contrato coincida con algo capturado** y termina con error si
   alguno no coincide. Los ids, vencimientos y segundos restantes (`sessionId`,
   `appointmentId`, `expiresAt`, `holdExpiresAt`, `remainingSeconds`, `holdRemainingSeconds`)
   cambian en cada captura: de esos se exige que el campo exista, no su valor.
4. Si cambiaste la API, `--check-doc` te dice qué ejemplos quedaron desactualizados: reemplázalos
   en `docs/API_CONTRACT.md` por los cuerpos nuevos de `api_capture.json` y repite el paso 2
   hasta que pase.

Opciones: `--out <archivo>` (por defecto `api_capture.json`) y `--check-doc <markdown>`.
