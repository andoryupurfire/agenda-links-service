# Contrato de la API — agenda-links-service

Contrato de los endpoints que usan el **frontend** (`/v1/public/booking/*`) y **Kapso**
(`POST /v1/booking-links`).

> **Origen de los ejemplos.** Todas las respuestas de este documento son **llamadas reales**
> hechas el 2026-11-27 contra el servidor local (`ENV=prod`, base de desarrollo con los datos
> semilla). Solo se reemplazaron el token del link (`<token>`) y la API key
> (`<INTERNAL_API_KEY>`). Los `reasonCode` y mensajes coinciden con los que fijan los tests
> (`tests/test_booking_links.py`, `tests/test_hold_confirm.py`, `tests/test_availability.py`).
> Las listas de cupos se recortan a los primeros elementos; se indica cuántos había.

---

## Convenciones

**Base URL.** Local: `http://localhost:8000`. Render: `https://<servicio>.onrender.com`.

**Autenticación.**

| Quién | Header | Endpoints |
|---|---|---|
| Kapso | `X-API-Key: <INTERNAL_API_KEY>` | `POST /v1/booking-links` |
| Frontend | `Authorization: Bearer <token>` | `/v1/public/booking/*` |

El `<token>` es lo que va después de `/agendar/` en la `url` del link. El frontend lo lee de la
ruta y lo envía en **cada** request; la API valida el link en cada llamada.

**Fechas.** ISO 8601 **siempre con offset**. La API devuelve:
- vencimientos (`expiresAt`, `holdExpiresAt`) en UTC con `Z`;
- inicio/fin de cupos y citas (`start`, `end`) en hora de Bogotá con `-05:00`.

Parsearlas con el offset (`new Date(iso)`); para mostrarlas, formatear en `America/Bogota`.
En los requests, `start` **debe** llevar offset (sin offset → 422).

**Nombres de campos.** JSON en camelCase.

**Caché.** Las respuestas de la API pública llevan `Cache-Control: no-store`.

### Formato de error

Los errores de negocio tienen siempre esta forma:

```json
{ "reasonCode": "LINK_EXPIRED", "message": "El enlace venció. Pide uno nuevo por WhatsApp." }
```

- `reasonCode`: estable, en MAYÚSCULAS; **el frontend decide con este campo**.
- `message`: texto en español, apto para mostrar al usuario.

**Excepción — errores de validación de FastAPI (422 sin `reasonCode`).** Cuando el body o los
query params no tienen el tipo esperado (campo faltante, número no numérico, fecha mal escrita,
fecha sin zona horaria), la respuesta es la estándar de FastAPI, con `detail` y **sin**
`reasonCode` ni `Cache-Control`:

```json
{
  "detail": [
    { "type": "missing", "loc": ["body", "professionalId"], "msg": "Field required", "input": { "start": "2026-11-30T08:00:00" } }
  ]
}
```

El frontend debe tratar un 422 **sin** `reasonCode` como «solicitud mal formada» (bug del
cliente), no como un caso de negocio.

### Tabla de `reasonCode`

| HTTP | reasonCode | Dónde | Qué hacer en el frontend |
|---|---|---|---|
| 401 | `MISSING_TOKEN` | público | Falta `Authorization: Bearer`. Bug del cliente. |
| 401 | `INVALID_API_KEY` | `POST /v1/booking-links` | (Kapso) API key ausente o incorrecta. |
| 404 | `LINK_NOT_FOUND` | público | Link inexistente o mal copiado: pantalla «enlace no válido». |
| 410 | `LINK_EXPIRED` | público | Venció: pantalla «pide un enlace nuevo por WhatsApp». |
| 410 | `LINK_USED` | público | Ya se agendó con este link: pantalla «este enlace ya se usó». |
| 410 | `LINK_REVOKED` | público | Anulado: pantalla «pide un enlace nuevo». |
| 409 | `SLOT_TAKEN` | `POST /hold` | Otro paciente lo tomó: recargar `/slots` y elegir otro. |
| 409 | `NO_ACTIVE_HOLD` | `POST /confirm` | No hay cupo apartado o el apartado venció: volver a elegir. |
| 422 | `SLOT_NOT_IN_SCHEDULE` | `POST /hold` | El cupo no existe en el horario: recargar `/slots`. |
| 422 | `SLOT_IN_PAST` | `POST /hold` | El cupo ya pasó: recargar `/slots`. |
| 422 | `INVALID_RANGE` | `GET /slots` | `to` anterior a `from`. |
| 422 | `RANGE_TOO_LARGE` | `GET /slots` | Más de 14 días por consulta. |
| 422 | `MISSING_IDEMPOTENCY_KEY` | `POST /confirm` | Falta el header. Bug del cliente. |
| 422 | `IDEMPOTENCY_KEY_REUSED` | `POST /confirm` | La key ya la usó otra sesión: generar una nueva. |
| 422 | `SERVICE_NOT_FOUND` | `POST /v1/booking-links` | (Kapso) CUPS inexistente o inactivo. |
| 422 | `TTL_NOT_ALLOWED` | `POST /v1/booking-links` | (Kapso) `ttlMinutes` no permitido en este entorno. |

**Precedencia de errores en la API pública** (medida con requests que fallan en varias cosas a
la vez):

1. `401 MISSING_TOKEN` — falta el header `Authorization: Bearer`;
2. `422` de validación de FastAPI (sin `reasonCode`) — body o query mal formados;
3. `404 LINK_NOT_FOUND` — token desconocido;
4. `410` — link vencido, usado o revocado;
5. errores de negocio del endpoint (`409` y `422` con `reasonCode`).

Ejemplo: `POST /hold` sin token y con body inválido → 401; con un token inventado y body
inválido → 422 de validación (no 404).

---

## Cuenta regresiva (link y hold)

| Qué | Campo | Dónde viene |
|---|---|---|
| Link | `remainingSeconds` | `GET /v1/public/booking` |
| Hold | `holdRemainingSeconds` | `POST /hold` (201) y `GET /v1/public/booking` → `hold` |

Los dos son **enteros**: los segundos que quedan según el reloj de la **base**, calculados en el
momento de responder (redondeados hacia abajo). Úsalos en vez de comparar `expiresAt` o
`holdExpiresAt` con el reloj del navegador, que puede estar corrido. Los instantes absolutos
(`expiresAt`, `holdExpiresAt`) sirven para mostrar la hora («vence a las 3:31 p. m.»).

```js
// Convertir "segundos restantes" en una fecha límite del reloj local, justo al recibir la respuesta.
const deadline = (seconds) => Date.now() + seconds * 1000;
const left = (d) => Math.max(0, Math.ceil((d - Date.now()) / 1000));   // para pintar cada segundo

const booking = await (await fetch(`${API}/v1/public/booking`, { headers: auth })).json();
let linkDeadline = deadline(booking.remainingSeconds);
let holdDeadline = booking.hold ? deadline(booking.hold.holdRemainingSeconds) : null; // recarga

// Al apartar un cupo:
const hold = await (await fetch(`${API}/v1/public/booking/hold`, { method: "POST", headers: { ...auth, "Content-Type": "application/json" }, body })).json();
holdDeadline = deadline(hold.holdRemainingSeconds);
```

- **Al recargar la página**, `GET /v1/public/booking` devuelve el hold vigente en `hold` (o
  `null`), así que no hace falta guardar nada en el navegador.
- El hold **nunca** dura más que el link: el servidor usa `LEAST(now() + HOLD_TTL, expires_at)`,
  así que `holdRemainingSeconds <= remainingSeconds`.
- Volver a llamar `GET /v1/public/booking` al recuperar el foco de la pestaña para resincronizar
  ambos conteos.
- Link en 0 → cualquier llamada responde `410 LINK_EXPIRED`.
- Hold en 0 → `POST /confirm` responde `409 NO_ACTIVE_HOLD` y `hold` pasa a `null`: hay que
  volver a elegir cupo.
- Precisión: ±1 s más la latencia de red.

---

## `POST /v1/booking-links` (Kapso)

Crea un link de agendamiento.

| | |
|---|---|
| Método | `POST` |
| Ruta | `/v1/booking-links` |
| Headers | `X-API-Key: <INTERNAL_API_KEY>` (obligatorio) · `Content-Type: application/json` |

**Body**

| Campo | Tipo | Obligatorio | Descripción |
|---|---|---|---|
| `cupsCode` | string (1–20) | sí | Código CUPS del servicio (datos semilla: `890201`). |
| `externalRef` | string (≤ 200) \| null | no | Referencia opaca de Kapso (conversación). **Nunca la cédula.** |
| `ttlMinutes` | entero > 0 \| null | no | Vigencia del link. Debe estar en `ALLOWED_TTL_MINUTES`: `15` o `30` en `ENV=prod`; `2`, `15` o `30` en `ENV=demo`. Si se omite, `LINK_TTL_MINUTES` (15). |

```json
{ "cupsCode": "890201", "externalRef": "kapso-conv-123" }
```

### 201 Created

`url` es lo que Kapso le envía al paciente; es la **única** respuesta que contiene el token.

```json
{
  "url": "http://localhost:5173/agendar/<token>",
  "expiresAt": "2026-11-27T20:31:40.958028Z",
  "sessionId": "2d2d8cf4-cdcb-4938-8fa3-6569ec1cafac"
}
```

Con `"ttlMinutes": 30` (misma forma; `expiresAt` 30 min después):

```json
{
  "url": "http://localhost:5173/agendar/<token>",
  "expiresAt": "2026-11-27T20:46:41.046791Z",
  "sessionId": "383ae28b-3d89-44b1-a93a-e444ff3624db"
}
```

### 401 Unauthorized — `INVALID_API_KEY`

Sin header `X-API-Key` o con un valor incorrecto (misma respuesta en ambos casos). Headers:
`Cache-Control: no-store`, `WWW-Authenticate: Bearer`.

```json
{ "reasonCode": "INVALID_API_KEY", "message": "API key inválida o ausente." }
```

### 422 Unprocessable Entity

`SERVICE_NOT_FOUND` — `{"cupsCode": "000000"}`:

```json
{ "reasonCode": "SERVICE_NOT_FOUND", "message": "El servicio solicitado no existe o no está activo." }
```

`TTL_NOT_ALLOWED` — `{"cupsCode": "890201", "ttlMinutes": 20}` con `ENV=prod`:

```json
{ "reasonCode": "TTL_NOT_ALLOWED", "message": "La vigencia del enlace debe ser de 15 o 30 minutos." }
```

Con `ENV=demo` el mensaje es `"La vigencia del enlace debe ser de 2, 15 o 30 minutos."`
(tomado de la aserción de `tests/test_booking_links.py`).

Validación (sin `reasonCode`) — `{"ttlMinutes": "quince"}`:

```json
{
  "detail": [
    { "type": "missing", "loc": ["body", "cupsCode"], "msg": "Field required", "input": { "ttlMinutes": "quince" } },
    { "type": "int_parsing", "loc": ["body", "ttlMinutes"], "msg": "Input should be a valid integer, unable to parse string as an integer", "input": "quince" }
  ]
}
```

No aplica: 204, 404, 409, 410.

---

## `GET /v1/public/booking`

Estado del link y datos mínimos para la pantalla inicial.

| | |
|---|---|
| Método | `GET` |
| Ruta | `/v1/public/booking` |
| Headers | `Authorization: Bearer <token>` |
| Body | — |

### 200 OK

Sin cupo apartado:

```json
{
  "status": "ACTIVE",
  "service": { "name": "Consulta de primera vez por medicina general", "durationMinutes": 20 },
  "sites": [ { "name": "Sede Principal", "address": null } ],
  "expiresAt": "2026-11-27T20:31:40.958028Z",
  "remainingSeconds": 899,
  "hold": null
}
```

Con un cupo apartado (después de `POST /hold`), `hold` trae el cupo y su cuenta regresiva:

```json
{
  "status": "ACTIVE",
  "service": { "name": "Consulta de primera vez por medicina general", "durationMinutes": 20 },
  "sites": [ { "name": "Sede Principal", "address": null } ],
  "expiresAt": "2026-11-27T20:31:40.958028Z",
  "remainingSeconds": 898,
  "hold": {
    "professionalId": 1,
    "professionalName": "Dra. Ana Gómez",
    "siteName": "Sede Principal",
    "start": "2026-11-30T08:00:00-05:00",
    "end": "2026-11-30T08:20:00-05:00",
    "holdExpiresAt": "2026-11-27T20:21:42.661594Z",
    "holdRemainingSeconds": 299
  }
}
```

- `status` siempre es `"ACTIVE"` en un 200 (cualquier otro estado responde 410).
- `remainingSeconds` → **cuenta regresiva del link**.
- `hold` → el cupo apartado **vigente** de esta sesión, o `null` si no hay (nunca apartó, lo
  soltó, eligió otro, o el apartado venció). `hold.holdRemainingSeconds` → **cuenta regresiva
  del hold**. Con esto el frontend recupera el estado al recargar la página.
- `sites`: sedes donde algún profesional activo presta el servicio (lista; hoy una).
- Por Ley 1581 no incluye datos del paciente ni ids internos de la cita.

### 401 Unauthorized — `MISSING_TOKEN`

Sin header `Authorization` (o no es `Bearer`). Headers: `Cache-Control: no-store`,
`WWW-Authenticate: Bearer`.

```json
{ "reasonCode": "MISSING_TOKEN", "message": "Falta el token del enlace de agendamiento." }
```

### 404 Not Found — `LINK_NOT_FOUND`

```json
{ "reasonCode": "LINK_NOT_FOUND", "message": "El enlace de agendamiento no existe." }
```

### 410 Gone

`LINK_EXPIRED` (venció; si estaba `ACTIVE`, la API la marca `EXPIRED` y libera su hold en ese momento):

```json
{ "reasonCode": "LINK_EXPIRED", "message": "El enlace venció. Pide uno nuevo por WhatsApp." }
```

`LINK_USED` (ya se confirmó una cita con este link):

```json
{ "reasonCode": "LINK_USED", "message": "Este enlace ya se usó para agendar una cita." }
```

`LINK_REVOKED` (anulado). *El endpoint de revocación aún no está implementado; este ejemplo se
obtuvo marcando la sesión `REVOKED` directamente en la base.*

```json
{ "reasonCode": "LINK_REVOKED", "message": "Este enlace fue anulado. Pide uno nuevo por WhatsApp." }
```

No aplica: 201, 204, 409, 422.

---

## `GET /v1/public/booking/slots`

Cupos disponibles para el servicio del link.

| | |
|---|---|
| Método | `GET` |
| Ruta | `/v1/public/booking/slots?from=YYYY-MM-DD&to=YYYY-MM-DD` |
| Headers | `Authorization: Bearer <token>` |
| Body | — |

**Query params**

| Param | Tipo | Obligatorio | Descripción |
|---|---|---|---|
| `from` | fecha `YYYY-MM-DD` (Bogotá) | no | Por defecto, hoy. |
| `to` | fecha `YYYY-MM-DD` (Bogotá), inclusive | no | Por defecto, `from` + 6 días. Máximo 14 días por consulta. |

Solo devuelve cupos que aún no empezaron. Excluye citas confirmadas y holds vigentes **de otras
sesiones**. El cupo apartado por esta misma sesión sí aparece, con `heldByMe: true`.
Orden: por `start` y luego por `professionalName`.

### 200 OK

`?from=2026-11-30&to=2026-11-30` (lunes; 66 cupos, se muestran 2):

```json
{
  "timezone": "America/Bogota",
  "durationMinutes": 20,
  "slots": [
    { "start": "2026-11-30T07:00:00-05:00", "end": "2026-11-30T07:20:00-05:00", "professionalId": 2, "professionalName": "Dr. Carlos Ruiz", "siteName": "Sede Principal", "heldByMe": false },
    { "start": "2026-11-30T07:00:00-05:00", "end": "2026-11-30T07:20:00-05:00", "professionalId": 1, "professionalName": "Dra. Ana Gómez", "siteName": "Sede Principal", "heldByMe": false }
  ]
}
```

La misma consulta después de `POST /hold` de las 08:00 con la profesional 1 (sigue habiendo 66
cupos; el apartado aparece marcado):

```json
{ "start": "2026-11-30T08:00:00-05:00", "end": "2026-11-30T08:20:00-05:00", "professionalId": 1, "professionalName": "Dra. Ana Gómez", "siteName": "Sede Principal", "heldByMe": true }
```

`professionalId` + `start` de un cupo son exactamente lo que se envía a `POST /hold`.

### 401 Unauthorized — `MISSING_TOKEN`

```json
{ "reasonCode": "MISSING_TOKEN", "message": "Falta el token del enlace de agendamiento." }
```

### 404 Not Found — `LINK_NOT_FOUND`

```json
{ "reasonCode": "LINK_NOT_FOUND", "message": "El enlace de agendamiento no existe." }
```

### 410 Gone — `LINK_EXPIRED` / `LINK_USED` / `LINK_REVOKED`

Mismos cuerpos que en `GET /v1/public/booking`. Ejemplo capturado:

```json
{ "reasonCode": "LINK_EXPIRED", "message": "El enlace venció. Pide uno nuevo por WhatsApp." }
```

### 422 Unprocessable Entity

`INVALID_RANGE` — `?from=2026-11-30&to=2026-11-29`:

```json
{ "reasonCode": "INVALID_RANGE", "message": "La fecha final debe ser igual o posterior a la inicial." }
```

`RANGE_TOO_LARGE` — `?from=2026-11-30&to=2026-12-14` (15 días):

```json
{ "reasonCode": "RANGE_TOO_LARGE", "message": "Solo se pueden consultar hasta 14 días a la vez." }
```

Validación (sin `reasonCode`) — `?from=2026-13-01`:

```json
{
  "detail": [
    { "type": "date_from_datetime_parsing", "loc": ["query", "from"], "msg": "Input should be a valid date or datetime, month value is outside expected range of 1-12", "input": "2026-13-01", "ctx": { "error": "month value is outside expected range of 1-12" } }
  ]
}
```

No aplica: 201, 204, 409.

---

## `POST /v1/public/booking/hold`

Aparta un cupo por `HOLD_TTL_MINUTES` (5 min), nunca más allá del vencimiento del link. Si la
sesión ya tenía un hold, lo libera y aparta el nuevo en la misma operación; si el nuevo cupo
está tomado (409), **conserva el anterior**. Repetir el hold del mismo cupo funciona y renueva
`holdExpiresAt`.

| | |
|---|---|
| Método | `POST` |
| Ruta | `/v1/public/booking/hold` |
| Headers | `Authorization: Bearer <token>` · `Content-Type: application/json` |

**Body**

| Campo | Tipo | Obligatorio | Descripción |
|---|---|---|---|
| `professionalId` | entero | sí | El `professionalId` del cupo en `/slots`. |
| `start` | datetime ISO 8601 **con offset** | sí | El `start` del cupo en `/slots`, tal cual. |

```json
{ "professionalId": 1, "start": "2026-11-30T08:00:00-05:00" }
```

### 201 Created

```json
{
  "professionalId": 1,
  "start": "2026-11-30T08:00:00-05:00",
  "end": "2026-11-30T08:20:00-05:00",
  "holdExpiresAt": "2026-11-27T20:21:42.661594Z",
  "holdRemainingSeconds": 300
}
```

`holdRemainingSeconds` → **cuenta regresiva del hold**. Recién creado vale `HOLD_TTL` × 60
(300), salvo que el link venza antes: entonces vale lo que le queda al link.

### 401 Unauthorized — `MISSING_TOKEN`

```json
{ "reasonCode": "MISSING_TOKEN", "message": "Falta el token del enlace de agendamiento." }
```

### 404 Not Found — `LINK_NOT_FOUND`

```json
{ "reasonCode": "LINK_NOT_FOUND", "message": "El enlace de agendamiento no existe." }
```

### 409 Conflict — `SLOT_TAKEN`

Otra sesión tiene ese cupo (cita confirmada o hold vigente), o la agenda externa del
profesional lo tiene ocupado. Ejemplo: un segundo paciente pidiendo el cupo del 201 anterior.

```json
{ "reasonCode": "SLOT_TAKEN", "message": "Ese horario acaba de ser tomado. Elige otro, por favor." }
```

### 410 Gone — `LINK_EXPIRED` / `LINK_USED` / `LINK_REVOKED`

```json
{ "reasonCode": "LINK_EXPIRED", "message": "El enlace venció. Pide uno nuevo por WhatsApp." }
```

### 422 Unprocessable Entity

`SLOT_NOT_IN_SCHEDULE` — `start` no coincide con un cupo del horario (aquí 08:10, fuera de la
grilla de 20 min). También aplica a profesional inexistente, inactivo o que no presta el servicio
del link, y a horas fuera del horario.

```json
{ "reasonCode": "SLOT_NOT_IN_SCHEDULE", "message": "Ese horario no existe en la agenda del profesional. Elige uno de la lista." }
```

`SLOT_IN_PAST` — `"start": "2026-11-23T08:00:00-05:00"` (lunes anterior):

```json
{ "reasonCode": "SLOT_IN_PAST", "message": "Ese horario ya pasó. Elige uno más adelante." }
```

Validación (sin `reasonCode`) — `{"start": "2026-11-30T08:00:00"}` (sin `professionalId` y sin offset):

```json
{
  "detail": [
    { "type": "missing", "loc": ["body", "professionalId"], "msg": "Field required", "input": { "start": "2026-11-30T08:00:00" } },
    { "type": "timezone_aware", "loc": ["body", "start"], "msg": "Input should have timezone info", "input": "2026-11-30T08:00:00" }
  ]
}
```

No aplica: 200, 204.

---

## `DELETE /v1/public/booking/hold`

Suelta el hold activo de la sesión. Idempotente: responde 204 aunque no haya hold.

| | |
|---|---|
| Método | `DELETE` |
| Ruta | `/v1/public/booking/hold` |
| Headers | `Authorization: Bearer <token>` |
| Body | — |

### 204 No Content

Sin cuerpo. Header: `Cache-Control: no-store`.

### 401 Unauthorized — `MISSING_TOKEN`

```json
{ "reasonCode": "MISSING_TOKEN", "message": "Falta el token del enlace de agendamiento." }
```

### 404 Not Found — `LINK_NOT_FOUND`

```json
{ "reasonCode": "LINK_NOT_FOUND", "message": "El enlace de agendamiento no existe." }
```

### 410 Gone — `LINK_EXPIRED` / `LINK_USED` / `LINK_REVOKED`

Con el link vencido, el hold ya quedó liberado (`EXPIRED`) por la propia expiración.

```json
{ "reasonCode": "LINK_EXPIRED", "message": "El enlace venció. Pide uno nuevo por WhatsApp." }
```

No aplica: 200, 201, 409, 422.

---

## `POST /v1/public/booking/confirm`

Convierte el hold en cita `CONFIRMED` y marca el link como usado (un solo uso).

| | |
|---|---|
| Método | `POST` |
| Ruta | `/v1/public/booking/confirm` |
| Headers | `Authorization: Bearer <token>` · `Idempotency-Key: <string ≤ 200>` (obligatorio) |
| Body | — (vacío) |

**`Idempotency-Key`.** Generarla **una vez por intento de confirmar** (p. ej.
`crypto.randomUUID()` al pulsar «Confirmar») y **reutilizarla en los reintentos** (timeout,
doble clic, recarga). Con la misma key, la API devuelve la misma cita aunque el link ya esté
usado. Con otra key después de confirmar, responde `410 LINK_USED`.

### 200 OK

`Idempotency-Key: 4f1c2a9e-7b3d-4e8a-9c21-1a2b3c4d5e6f`:

```json
{
  "appointmentId": "86281543-d190-4972-925c-5fe3a4241e4c",
  "status": "CONFIRMED",
  "start": "2026-11-30T08:00:00-05:00",
  "end": "2026-11-30T08:20:00-05:00",
  "professionalName": "Dra. Ana Gómez",
  "siteName": "Sede Principal",
  "serviceName": "Consulta de primera vez por medicina general"
}
```

Repetida con la **misma** `Idempotency-Key`: 200 con **el mismo cuerpo, byte a byte** (mismo
`appointmentId`).

### 401 Unauthorized — `MISSING_TOKEN`

```json
{ "reasonCode": "MISSING_TOKEN", "message": "Falta el token del enlace de agendamiento." }
```

### 404 Not Found — `LINK_NOT_FOUND`

```json
{ "reasonCode": "LINK_NOT_FOUND", "message": "El enlace de agendamiento no existe." }
```

### 409 Conflict — `NO_ACTIVE_HOLD`

La sesión no tiene cupo apartado, o el apartado venció (en ese caso la API lo marca `EXPIRED`;
el link sigue activo y se puede hacer hold de nuevo).

```json
{ "reasonCode": "NO_ACTIVE_HOLD", "message": "No tienes un horario apartado o el apartado venció. Elige un horario de nuevo." }
```

### 410 Gone

`LINK_USED` — confirmar de nuevo con **otra** `Idempotency-Key` después de una confirmación:

```json
{ "reasonCode": "LINK_USED", "message": "Este enlace ya se usó para agendar una cita." }
```

`LINK_EXPIRED`:

```json
{ "reasonCode": "LINK_EXPIRED", "message": "El enlace venció. Pide uno nuevo por WhatsApp." }
```

(`LINK_REVOKED`: mismo cuerpo que en `GET /v1/public/booking`.)

### 422 Unprocessable Entity

`MISSING_IDEMPOTENCY_KEY` — sin el header:

```json
{ "reasonCode": "MISSING_IDEMPOTENCY_KEY", "message": "Falta el header Idempotency-Key para confirmar." }
```

`IDEMPOTENCY_KEY_REUSED` — otra sesión usa una key que ya usó una sesión anterior:

```json
{ "reasonCode": "IDEMPOTENCY_KEY_REUSED", "message": "Esa Idempotency-Key ya se usó en otra solicitud." }
```

No aplica: 201, 204.

---

## Flujo típico del frontend

1. Leer `<token>` de `/agendar/<token>`.
2. `GET /v1/public/booking` → 200: mostrar servicio, sede y **cuenta regresiva del link**
   (`remainingSeconds`). Si `hold` no es `null` (recarga), ir directo a la pantalla de
   confirmar con su cuenta regresiva (`hold.holdRemainingSeconds`). 404/410: pantalla de error
   según `reasonCode`.
3. `GET /v1/public/booking/slots?from=&to=` → mostrar cupos agrupados por día en Bogotá.
4. Al elegir: `POST /v1/public/booking/hold` con `professionalId` y `start` del cupo → 201:
   **cuenta regresiva del hold** (`holdRemainingSeconds`). 409/422: recargar `/slots`.
5. «Cambiar horario»: hacer `POST /hold` con el nuevo cupo (libera el anterior solo) o
   `DELETE /hold` para soltarlo sin elegir otro.
6. `POST /v1/public/booking/confirm` con `Idempotency-Key` → 200: pantalla de cita confirmada.
   409 `NO_ACTIVE_HOLD`: volver al paso 3.
