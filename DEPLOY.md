# Despliegue en Render (plan gratis)

`render.yaml` (Blueprint) crea dos recursos en la región **Virginia**:

| Recurso | Tipo | Plan |
|---|---|---|
| `agenda-links-service` | Web service Python 3.12 (uv) | free |
| `agenda-db` | PostgreSQL 16 | free |

Al arrancar, el servicio ejecuta `python -m scripts.start`:
1. `alembic upgrade head` (si falla, el deploy falla y Render mantiene la versión anterior);
2. el seed de la demo, solo si `SEED_DEMO=true` (idempotente);
3. uvicorn en `0.0.0.0:$PORT`.

El Blueprint queda en **modo demo** (`ENV=demo`, `/docs` visible, links de 2, 15 o 30 min,
`SEED_DEMO=true`). Para pasarlo a producción, ver el paso 8.

> **Antes de empezar, ten en cuenta los límites del plan gratis** (documentación de Render):
> - El web service **se duerme tras 15 min sin tráfico** y tarda **~1 min** en despertar.
> - La Postgres gratis tiene 1 GB, **sin backups**, y **vence a los 30 días** de creada
>   (luego hay 14 días de gracia y se borra). Solo se puede tener **una** base gratis por workspace.

---

## 0. Requisito: el repo en GitHub (o GitLab/Bitbucket)

El repo local todavía **no tiene remoto**. Render despliega desde un repositorio Git:

1. Crea un repositorio vacío en GitHub (privado está bien), sin README ni .gitignore.
2. Desde la carpeta del proyecto:
   ```powershell
   git remote add origin https://github.com/<tu-usuario>/agenda-links-service.git
   ```
   ```powershell
   git push -u origin main
   ```

`.env` está en `.gitignore`: tu archivo local no se sube. Ningún secreto está en el repo.

## 1. Crear el Blueprint

1. Entra a <https://dashboard.render.com> e inicia sesión.
2. Arriba: **New** → **Blueprint**.
3. Conecta tu cuenta de GitHub si te lo pide y elige el repo `agenda-links-service`, rama `main`.
4. Render lee `render.yaml` y muestra lo que va a crear: `agenda-links-service` y `agenda-db`.
   Ponle un nombre al Blueprint (por ejemplo `agenda-links`).

## 2. Llenar las variables que pide

Render pide en pantalla las dos variables marcadas `sync: false`:

| Variable | Qué poner | Ejemplo |
|---|---|---|
| `FRONTEND_BASE_URL` | URL del frontend en Netlify, **sin `/` al final**. Los links serán `<esto>/agendar/<token>`. | `https://agenda-demo.netlify.app` |
| `CORS_ORIGINS` | Origen(es) que pueden llamar a la API, separados por coma, sin `/` final. | `https://agenda-demo.netlify.app` |

Las demás ya vienen en `render.yaml` (`ENV=demo`, `ALLOWED_TTL_MINUTES=2,15,30`,
`HOLD_TTL_MINUTES=5`, `SEED_DEMO=true`, pool de 3 + 2). `INTERNAL_API_KEY` la genera Render y
`DATABASE_URL` la conecta Render desde `agenda-db`: **no las escribas**.

Luego pulsa **Apply** (o **Deploy Blueprint**).

## 3. Esperar el primer deploy

1. Se crea primero `agenda-db` y después se construye el servicio (`uv sync --frozen --no-dev`).
   Puede tardar varios minutos.
2. En **agenda-links-service → Logs** debes ver, en orden:
   ```
   Aplicando migraciones (alembic upgrade head)...
   Running upgrade  -> 0001, Esquema inicial ...
   SEED_DEMO=true: cargando datos semilla de la demo...
   Datos semilla cargados: horarios +28 ~0 -0.
   Arrancando uvicorn en 0.0.0.0:10000 (ENV=demo)
   ```
3. El estado del servicio pasa a **Live** cuando `/health` responde 200.

## 4. Comprobar que funciona

Con la URL del servicio (arriba en su página, del tipo `https://agenda-links-service-xxxx.onrender.com`):

- `https://<servicio>.onrender.com/health` → `{"status":"ok","database":"ok"}`
- `https://<servicio>.onrender.com/docs` → la documentación (solo en `ENV=demo`).

## 5. Obtener la API key para Kapso

1. **agenda-links-service → Environment**.
2. En `INTERNAL_API_KEY`, pulsa el ícono del ojo para ver el valor y cópialo.
3. Configúralo en Kapso como header `X-API-Key` para `POST https://<servicio>.onrender.com/v1/booking-links`.
   Compártelo solo por un canal seguro; nunca lo pegues en el repo ni en chats.

## 6. Crear un link de prueba desde tu computador

```powershell
$env:API_BASE_URL = "https://<servicio>.onrender.com"; $env:INTERNAL_API_KEY = "<la key del paso 5>"; uv run python scripts/crear_link.py --ttl 2 --ref demo
```

Imprime la URL del link. Si el servicio estaba dormido, el primer intento puede tardar ~1 min:
**antes de una demo con link de 2 min, abre `/health` para despertarlo.**

## 7. Conectarte a la base desde fuera de Render

1. **agenda-db → Connect → External** (o "External Database URL") y copia la URL.
2. Las conexiones externas exigen SSL. La config lo activa sola para hosts `*.render.com`; si
   usas otra herramienta, agrega `?sslmode=require`:
   ```powershell
   psql "<External Database URL>?sslmode=require"
   ```
   O para correr el seed desde tu computador:
   ```powershell
   $env:DATABASE_URL = "<External Database URL>"; uv run python -m scripts.seed
   ```
3. Recomendado: en **agenda-db → Networking / Access Control**, cambia "permitir desde
   cualquier IP" por **solo tu IP**. El servicio de Render sigue conectándose por la red interna
   aunque restrinjas el acceso externo.

## 8. Pasar a producción (cuando toque)

Cambia en `render.yaml` y haz `git push` (así el Blueprint y el dashboard no se contradicen):

| Variable | Producción |
|---|---|
| `ENV` | `prod` (apaga `/docs`, `/redoc` y `/openapi.json`) |
| `ALLOWED_TTL_MINUTES` | `15,30` (con `ENV=prod` la app **no arranca** si incluye otro valor, p. ej. 2) |
| `SEED_DEMO` | `false` |

Render aplica el cambio y redepliega. Para producción real conviene un plan pago de Postgres
(la gratis vence a los 30 días y no tiene backups).

## Variables de entorno (referencia)

| Variable | Origen en Render | Valor demo | Notas |
|---|---|---|---|
| `DATABASE_URL` | `fromDatabase` (agenda-db) | — | Llega `postgresql://`; la app la convierte a `postgresql+asyncpg://`. |
| `ENV` | render.yaml | `demo` | `prod` o `demo`. |
| `INTERNAL_API_KEY` | generada por Render | — | Header `X-API-Key` de Kapso. |
| `FRONTEND_BASE_URL` | dashboard | — | Base de los links. |
| `CORS_ORIGINS` | dashboard | — | Separados por coma. |
| `ALLOWED_TTL_MINUTES` | render.yaml | `2,15,30` | En `prod`: solo 15 y/o 30. |
| `HOLD_TTL_MINUTES` | render.yaml | `5` | Nunca pasa del vencimiento del link. |
| `SEED_DEMO` | render.yaml | `true` | Corre el seed en cada arranque (idempotente). |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | render.yaml | `3` / `2` | Máx. 5 conexiones por instancia. |

> Con `SEED_DEMO=true`, cada arranque vuelve a dejar el horario de los dos profesionales semilla
> como está en `app/seed.py`. Si editas su horario a mano en la base, ponlo en `false`.
