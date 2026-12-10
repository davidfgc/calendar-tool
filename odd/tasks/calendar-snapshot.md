# calendar-snapshot: instantánea publicada, salud de canales y avisos confiables

`calendar-watch` publica en cada ciclo un `snapshot.json` versionado (contrato v1) con las reuniones ya filtradas, el estado de las cuentas y la salud de los canales de aviso. Además, el aviso de 1 minuto deja de perderse (arreglo B) y los recordatorios pasan a 5 y 1 min.
Origen: [AD-04](/Users/dfg/dev/3_pruna/agents/betty/docs/arquitectura/04-integracion-calendar-tool.md) (secciones 5, 6, 6.1, 6.2, 6.3, 7 y 8). Registro de Betty: [iteracion-0](/Users/dfg/dev/3_pruna/agents/betty/odd/tasks/iteracion-0.md). Rama: `feat/calendar-snapshot`, PR #4 (aprobado y mergeado a `main`; ver L6).

## Valor

**Tipo:** enabler. Este registro es útil aunque Betty no exista (D31): calendar-tool no sabe quién lee el archivo.

**Razón** (por qué vale la pena sin Betty):

- **Ninguna alarma se pierde en silencio.** Hoy `run_cycle` marca el aviso como enviado aunque fallen todos los canales (`watch.py:58`), y el planificador no lo vuelve a devolver (`alerts.py:67`): la alarma de 1 min se pierde. Con un solo canal caído, el aviso del celular también se pierde.
- **La salud es visible.** Hoy no hay latido ni estado de canales: si `calendar-watch` se cuelga o ntfy falla, nadie se entera. La frescura de `generated_at` es el latido y `channels` dice qué canal falla y desde cuándo.
- **Un contrato estable para cualquier lector.** Una pantalla, un panel o un script leen un archivo con formato documentado, versionado y probado, sin conocer SQLite ni las reglas de filtro y deduplicación.

**Aceptación** (verificable al cerrar; detalle en Specs):

- [x] `calendar-watch --once` produce un `snapshot.json` válido contra el esquema, con permisos `600`, junto a `--db`.
- [x] La salida real y los fixtures válidos pasan el esquema; los inválidos fallan. El conjunto exacto de claves está probado.
- [x] Un canal que falla se reintenta mientras el aviso siga vigente; el que funcionó no repite; el de 5 min se convierte en el de 1 min.
- [x] `channels` refleja `unknown`/`ok`/`error` y `error_since`.
- [x] Los recordatorios por defecto son 5 y 1 en código, README, plantilla y test.
- [x] Con `[export] snapshot = false`, `calendar-watch` se comporta como antes.
- [x] README documenta el contrato; `uv run pytest`, `uv run ruff check` y `uv run ruff format --check` pasan.

## Specs

Citas de AD-04 y de la petición del usuario (L1). Cada criterio termina en `Prueba:`; "pytest" implica `now` inyectado, notificadores falsos y `tmp_path`.

### S1 — Publicar la instantánea

> AD-04 §6, punto 1: "**Publicar la instantánea** en cada ciclo de `calendar-watch`: escritura atómica, permisos `600` y ruta configurable."
> L1: "`calendar-watch` publica en cada ciclo, de forma atómica, `snapshot.json` con el contrato v1: reuniones ya filtradas y sin duplicados, estado de cuentas, `channels` y `reminders_minutes`."

**Escritura**

- **S1.1** El archivo se escribe de forma atómica: temporal en el mismo directorio, `fsync` y `os.replace`; el resultado tiene permisos `600`. Prueba: pytest; el destino nunca contiene JSON parcial (un fallo simulado antes de `os.replace` deja el archivo anterior intacto y sin temporales), y `stat` da `0o600`.
- **S1.2** Por defecto la ruta es `snapshot.json` en el mismo directorio que `--db` (`~/.local/share/calendar-tool/snapshot.json` con el `--db` por defecto). Prueba: pytest con `--db` en `tmp_path`.
- **S1.3** `[export] snapshot = "<ruta>"` cambia la ruta (se expande `~`); `snapshot = false` desactiva la publicación. Valores de otro tipo → `ConfigError`. Prueba: pytest en `test_config.py`.
- **S1.4** Se escribe al final de cada ciclo exitoso, después de enviar los avisos (así `channels` está al día), también con `--once`. Prueba: pytest; el archivo refleja el resultado de envío del mismo ciclo.
- **S1.5** Si el ciclo falla, no se escribe y el archivo anterior se conserva. Prueba: pytest con una excepción en el ciclo.
- **S1.6** Si la escritura falla, los avisos siguen (avisar tiene prioridad) y el log se emite solo al cambiar de estado (ok→error y error→ok), no en cada ciclo. Prueba: pytest con destino no escribible durante varios ciclos; un único log de error y un único log de recuperación.

**Cuentas**

- **S1.7** `accounts` tiene una entrada por cuenta de la configuración, ordenada por `name`. Prueba: pytest.
- **S1.8** `status` es `ok` si `last_success` no es null y `ahora − last_success ≤ stale_after_minutes`; si no, `error` si `last_error` no es null; si no, `stale`. Una cuenta configurada sin registro en la base es `stale` con `last_success` y `last_error` null. Prueba: pytest con `now` inyectado en los límites (justo en el umbral y un segundo después).
- **S1.9** `last_error` se recorta con el mismo criterio que las alertas de cuenta (`_MAX_ERROR`, 160). Prueba: pytest con un error largo.

**Reuniones**

- **S1.10** `meetings` cubre las próximas 48 h (`LOOKAHEAD`), filtradas con `_is_meeting` (sin todo el día, sin `workingLocation`/`outOfOffice`, sin rechazadas) y sin duplicados (iCalUID + inicio, como `dedupe`). Prueba: pytest con un evento de cada tipo excluido y un duplicado entre dos cuentas.
- **S1.11** Orden por `(start, end, título casefold)`, igual que `dedupe`. Prueba: pytest.
- **S1.12** Incluye reuniones en curso (`end > ahora`) y las marcadas "disponible" (`busy: false`). Prueba: pytest.
- **S1.13** `id` es `_meeting_key`; `accounts` por reunión va ordenado, sin repetidos y con al menos una. Prueba: pytest.
- **S1.14** `join_url` es null si el enlace está vacío o no empieza por `https://`. Prueba: pytest con `http://`, `javascript:` y vacío.
- **S1.15** Fechas en UTC, ISO 8601 terminadas en `Z`; `refresh_seconds` = `--interval`; `timezone` = la configurada o null; `reminders_minutes` = recordatorios configurados, en orden descendente. Prueba: pytest.

### S2 — Contrato documentado (README + JSON Schema validado por los tests)

> AD-04 §6, punto 2: "**Documentar el contrato**: una sección en el README y un esquema JSON en el repo, más tests que validan la salida contra ese esquema."

- **S2.1** El esquema vive en `src/calendar_tool/schemas/snapshot-v1.schema.json`, es el de "Contrato v1" y es un esquema draft 2020-12 válido. Prueba: pytest con `Draft202012Validator.check_schema`.
- **S2.2** Los ejemplos válidos pasan y cada inválido falla, como fixtures. Prueba: pytest parametrizado.
- **S2.3** La salida real de la construcción valida contra el esquema y su conjunto exacto de claves (raíz, cuenta, reunión, canal) es el del contrato. Prueba: pytest.
- **S2.4** El README tiene una sección del contrato: campos, reglas de versión, ruta, `[export]`, ejemplo mínimo y "quien consume ignora los campos desconocidos". Prueba: manual (revisión del README).

### S3 — Salud de los canales

> AD-04 §6.1: "`calendar-watch` guarda en memoria, por cada canal (`macos`, `ntfy`), el resultado del último intento de envío: cuándo funcionó por última vez, el último error y desde cuándo falla. Lo publica en `channels`." — "el estado es `unknown` hasta el primer aviso después de arrancar."

- **S3.1** `channels` tiene una entrada por canal configurado: `macos` siempre; `ntfy` si está configurado. Prueba: pytest con y sin `[notify.ntfy]`.
- **S3.2** Sin intentos desde que arrancó: `status: "unknown"`, `last_ok`, `last_error` y `error_since` null. Prueba: pytest.
- **S3.3** Un envío correcto → `ok`, `last_ok = now`, `error_since` null. Prueba: pytest.
- **S3.4** Un envío fallido → `error`, `last_error` con el mensaje, `error_since` se fija al pasar a error y no cambia mientras siga fallando. Prueba: pytest con varios ciclos fallidos.
- **S3.5** Al recuperarse: `ok`, `error_since` null y `last_error` se conserva. Prueba: pytest.
- **S3.6** La salud vive en memoria: tras reiniciar, vuelve a `unknown`. Prueba: pytest con un estado nuevo.

### S4 — Arreglo B (por canal)

> AD-04 §6.2: "Cada canal lleva su propia marca de "entregado". El aviso se da por terminado cuando **todos** los canales lo entregaron; el canal que falló se reintenta en cada ciclo y el que funcionó no repite."
> L1: "marca de entrega por canal, reintento del canal que falló mientras el aviso siga vigente, sin acumular tiempos de espera y con logs solo en los cambios de estado."

- **S4.1** Cada notificador expone `name` (`"macos"`, `"ntfy"`); `--test` imprime ese nombre en lugar del nombre de la clase. Prueba: pytest con `capsys`.
- **S4.2** Marca por canal `<alert.marks[0]>#<canal>` en `sent_alerts`; si existe, ese canal se salta. Prueba: pytest; el canal que funcionó no repite en el ciclo siguiente.
- **S4.3** Las marcas base (`alert.marks`) se guardan solo cuando todos los canales entregaron el aviso (en este ciclo o antes). Mientras tanto el planificador lo sigue devolviendo y se reintenta el canal que falló. `alerts.py` no se modifica. Prueba: pytest con `FakeNotifier` que falla en un canal y luego se recupera; las marcas base aparecen solo tras la recuperación.
- **S4.4** Si fallan todos los canales, el aviso no se marca y se reintenta en el ciclo siguiente (caso que hoy se pierde). Prueba: pytest.
- **S4.5** El reintento termina solo: el aviso deja de planificarse al empezar la reunión; al llegar el minuto 1, el pendiente de 5 se convierte en el de 1 (`marks[0]` cambia) y las marcas por canal del de 5 no lo bloquean. Prueba: pytest avanzando `now`.
- **S4.6** Un canal que falla en un ciclo no se reintenta en ese mismo ciclo (no se suman sus 10 s de espera por aviso). Prueba: pytest; con varios avisos pendientes y un canal caído, hay un solo intento por ciclo.
- **S4.7** Logs solo en transiciones ok↔error por canal y en el primer error; los intentos repetidos fallidos no registran nada. Prueba: pytest con un `log` inyectado.
- **S4.8** Costo aceptado: con un canal caído, los conflictos y las cuentas sin actualizar se reintentan cada 15 s. Prueba: manual (revisión; no se mitiga).

### S5 — Recordatorios 5 y 1

> AD-04 §6.3: "Se cambia **el valor por defecto a `(5, 1)`**, para que la herramienta, su README y la plantilla `accounts.example.toml` digan lo mismo, y se ajusta el test que verifica ese valor por defecto."

- **S5.1** `WatchConfig.reminders` por defecto es `(5, 1)`. Prueba: pytest (`tests/test_watch.py`, test del default).
- **S5.2** README (lista de avisos y ejemplo `[watch]`) y `accounts.example.toml` dicen 5 y 1. Prueba: manual; `grep -n "10, 1\|10 y 1" README.md accounts.example.toml` sin resultados.
- **S5.3** `[watch] reminders` sigue pudiendo fijar otros minutos. Prueba: pytest (config con `reminders = [10, 1]`).
- **S5.4** `odd/tasks/calendar-watch.md` S3 no se edita: queda como historia; el cambio queda en el commit y en el Log de este registro. Prueba: manual (`git diff` no lo toca).

### S6 — (opcional) `calendar-tool snapshot`

> AD-04 §6, punto 3: "*(Opcional, mismo código)* `calendar-tool snapshot` para imprimir la instantánea en la terminal y revisar el estado a mano."

- **S6.1** `calendar-tool snapshot --config … [--db …]` imprime en stdout el mismo JSON que se publicaría (misma función de construcción), sin escribir archivo. Prueba: pytest con la base en `tmp_path`; la salida valida contra el esquema.
- **S6.2** Las claves de `channels` se calculan sin intentos: `unknown` (el proceso no ha enviado nada). Prueba: pytest.
- **S6.3** `calendar-tool` sin subcomando y `sync` no cambian. Prueba: pytest de los comandos existentes.

### S7 — Compatibilidad

- **S7.1** Con `[export] snapshot = false`, `calendar-watch` no escribe ningún archivo y su salida, marcas y avisos son los de antes (salvo S4 y S5). Prueba: pytest.
- **S7.2** Acceso a Google exclusivamente de solo lectura (sin cambios en scopes ni en `auth.py`). Prueba: manual (`git diff` no toca `auth.py`).
- **S7.3** calendar-tool no conoce a Betty: ninguna ruta, nombre ni API de Betty en `src/`, tests, README ni plantilla. Prueba: manual (`grep -ri betty src tests README.md accounts.example.toml` sin resultados).
- **S7.4** Las marcas antiguas de `sent_alerts` siguen siendo válidas (no hace falta migración). Prueba: pytest con una marca base preexistente.

## Contrato v1

**Cerrado.** Archivo: `snapshot.json` (S1.2). Las horas van en UTC. Nada de este contrato depende de Betty.

### Campos

| Objeto | Campo | Tipo | Regla |
|---|---|---|---|
| Raíz | `schema` | string | Constante `"calendar-tool.snapshot"` |
| Raíz | `version` | entero | Constante `1` |
| Raíz | `generated_at` | date-time UTC `Z` | Cuándo se escribió |
| Raíz | `refresh_seconds` | entero ≥ 1 | = `--interval` |
| Raíz | `timezone` | string o null | IANA no vacía; null = sin zona configurada (quien consume usa la suya) |
| Raíz | `reminders_minutes` | array de enteros ≥ 1 | **Opcional.** `minItems` 1, únicos, orden descendente |
| Raíz | `accounts` | array | Ordenado por `name`; una entrada por cuenta configurada |
| Cuenta | `name` | string no vacía | |
| Cuenta | `status` | `ok` \| `stale` \| `error` | Regla en S1.8 |
| Cuenta | `last_success` | date-time `Z` o null | |
| Cuenta | `last_error` | string o null | Recortada como `_MAX_ERROR` |
| Raíz | `meetings` | array | Próximas 48 h; orden `(start, end, título casefold)`; reglas en S1.10–S1.14 |
| Reunión | `id` | string no vacía | = `_meeting_key` |
| Reunión | `title` | string | Puede ser vacía |
| Reunión | `start`, `end` | date-time `Z` | `end ≥ start` (invariante que valida quien consume, no el esquema) |
| Reunión | `accounts` | array de strings no vacías | `minItems` 1, ordenado, únicos |
| Reunión | `join_url` | string o null | Pattern `^https://`; null si vacío o no https |
| Reunión | `busy` | boolean | `false` si está marcada "disponible" |
| Raíz | `channels` | array | Una entrada por canal configurado (`macos` siempre; `ntfy` si está configurado) |
| Canal | `name` | string no vacía | Conocidos: `macos`, `ntfy`; quien consume tolera otros |
| Canal | `status` | `ok` \| `error` \| `unknown` | `unknown` = sin intentos desde que arrancó |
| Canal | `last_ok` | date-time `Z` o null | |
| Canal | `last_error` | string o null | Se conserva tras recuperarse |
| Canal | `error_since` | date-time `Z` o null | Se fija al pasar a error; null en `ok` y `unknown` |

Todos los campos son requeridos salvo `reminders_minutes`. Lo que el esquema no puede expresar (orden de `accounts`, `meetings` y `reminders_minutes`; `end ≥ start`; `error_since` coherente con `status`) lo verifican los tests sobre la salida real.

### Versionado

- **Agregar campos opcionales no cambia la versión.** Quitar un campo o cambiar su significado sí, y pasa a `version: 2`.
- **`additionalProperties: true` en todos los objetos:** quien consume debe ignorar los campos desconocidos.
- El esquema se publica en `src/calendar_tool/schemas/snapshot-v1.schema.json` (tarea CT4) y los ejemplos son fixtures de tests.

### JSON Schema (draft 2020-12)

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "urn:calendar-tool:snapshot:v1",
  "title": "calendar-tool snapshot v1",
  "type": "object",
  "additionalProperties": true,
  "required": [
    "schema",
    "version",
    "generated_at",
    "refresh_seconds",
    "timezone",
    "accounts",
    "meetings",
    "channels"
  ],
  "properties": {
    "schema": { "const": "calendar-tool.snapshot" },
    "version": { "const": 1 },
    "generated_at": { "$ref": "#/$defs/utc_datetime" },
    "refresh_seconds": { "type": "integer", "minimum": 1 },
    "timezone": { "type": ["string", "null"], "minLength": 1 },
    "reminders_minutes": {
      "type": "array",
      "minItems": 1,
      "uniqueItems": true,
      "items": { "type": "integer", "minimum": 1 }
    },
    "accounts": { "type": "array", "items": { "$ref": "#/$defs/account" } },
    "meetings": { "type": "array", "items": { "$ref": "#/$defs/meeting" } },
    "channels": { "type": "array", "items": { "$ref": "#/$defs/channel" } }
  },
  "$defs": {
    "utc_datetime": {
      "type": "string",
      "format": "date-time",
      "pattern": "^\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}(\\.\\d+)?Z$"
    },
    "utc_datetime_or_null": {
      "oneOf": [{ "$ref": "#/$defs/utc_datetime" }, { "type": "null" }]
    },
    "account": {
      "type": "object",
      "additionalProperties": true,
      "required": ["name", "status", "last_success", "last_error"],
      "properties": {
        "name": { "type": "string", "minLength": 1 },
        "status": { "enum": ["ok", "stale", "error"] },
        "last_success": { "$ref": "#/$defs/utc_datetime_or_null" },
        "last_error": { "type": ["string", "null"] }
      }
    },
    "meeting": {
      "type": "object",
      "additionalProperties": true,
      "required": ["id", "title", "start", "end", "accounts", "join_url", "busy"],
      "properties": {
        "id": { "type": "string", "minLength": 1 },
        "title": { "type": "string" },
        "start": { "$ref": "#/$defs/utc_datetime" },
        "end": { "$ref": "#/$defs/utc_datetime" },
        "accounts": {
          "type": "array",
          "minItems": 1,
          "uniqueItems": true,
          "items": { "type": "string", "minLength": 1 }
        },
        "join_url": {
          "oneOf": [{ "type": "string", "pattern": "^https://" }, { "type": "null" }]
        },
        "busy": { "type": "boolean" }
      }
    },
    "channel": {
      "type": "object",
      "additionalProperties": true,
      "required": ["name", "status", "last_ok", "last_error", "error_since"],
      "properties": {
        "name": { "type": "string", "minLength": 1 },
        "status": { "enum": ["ok", "error", "unknown"] },
        "last_ok": { "$ref": "#/$defs/utc_datetime_or_null" },
        "last_error": { "type": ["string", "null"] },
        "error_since": { "$ref": "#/$defs/utc_datetime_or_null" }
      }
    }
  }
}
```

### Ejemplo válido completo

```json
{
  "schema": "calendar-tool.snapshot",
  "version": 1,
  "generated_at": "2026-12-08T14:03:15Z",
  "refresh_seconds": 15,
  "timezone": "America/Los_Angeles",
  "reminders_minutes": [5, 1],
  "accounts": [
    {
      "name": "baires",
      "status": "stale",
      "last_success": null,
      "last_error": null
    },
    {
      "name": "work",
      "status": "ok",
      "last_success": "2026-12-08T14:02:01Z",
      "last_error": null
    },
    {
      "name": "zoox",
      "status": "error",
      "last_success": "2026-12-08T13:20:00Z",
      "last_error": "invalid_grant: Token has been expired or revoked."
    }
  ],
  "meetings": [
    {
      "id": "abc123@google.com@1765202400",
      "title": "Retro",
      "start": "2026-12-08T15:00:00Z",
      "end": "2026-12-08T15:30:00Z",
      "accounts": ["baires", "work", "zoox"],
      "join_url": "https://meet.google.com/abc-defg-hij",
      "busy": true
    },
    {
      "id": "def456@google.com@1765209600",
      "title": "Almuerzo",
      "start": "2026-12-08T17:00:00Z",
      "end": "2026-12-08T18:00:00Z",
      "accounts": ["work"],
      "join_url": null,
      "busy": false
    }
  ],
  "channels": [
    {
      "name": "macos",
      "status": "ok",
      "last_ok": "2026-12-08T14:01:00Z",
      "last_error": null,
      "error_since": null
    },
    {
      "name": "ntfy",
      "status": "error",
      "last_ok": "2026-12-08T13:50:06Z",
      "last_error": "HTTP Error 502: Bad Gateway",
      "error_since": "2026-12-08T13:59:11Z"
    }
  ]
}
```

### Ejemplo válido mínimo

Sin `reminders_minutes`, sin reuniones, `macos` en `unknown`, `timezone` null.

```json
{
  "schema": "calendar-tool.snapshot",
  "version": 1,
  "generated_at": "2026-12-08T14:03:15Z",
  "refresh_seconds": 15,
  "timezone": null,
  "accounts": [],
  "meetings": [],
  "channels": [
    {
      "name": "macos",
      "status": "unknown",
      "last_ok": null,
      "last_error": null,
      "error_since": null
    }
  ]
}
```

### Ejemplos inválidos

Cada uno parte del mínimo y cambia solo lo indicado; cada uno es un fixture que debe fallar.

| # | Cambio | Por qué falla |
|---|---|---|
| I1 | `"version": 2` | `version` es la constante 1: un formato de otra versión no se interpreta como v1 |
| I2 | Se quita `generated_at` | Campo requerido: sin él no se puede medir la frescura |
| I3 | `accounts: [{"name": "work", "status": "down", "last_success": null, "last_error": null}]` | `status` solo admite `ok`, `stale` o `error` |
| I4 | `meetings: [{…, "start": "mañana a las 3"}]` | `start` no es date-time UTC terminado en `Z` |
| I5 | `meetings: [{…, "join_url": "javascript:alert(1)"}]` | `join_url` debe empezar por `https://` o ser null |
| I6 | `"meetings": {}` | `meetings` debe ser un array |
| I7 | `"schema": "otra-herramienta.snapshot"` | `schema` es la constante `"calendar-tool.snapshot"` |

## Tasks

Cada tarea es una unidad revisable (≤ ~400 líneas cambiadas) con sus tests y docs en el mismo commit. Dependencias: CT1 es independiente; CT2 → CT3 → CT4 → CT5 → CT6 → CT7. El push, el PR y el merge fueron decisiones del usuario (L6).

| ID | Specs | Qué | Depende de | Ruta | Commit |
|---|---|---|---|---|---|
| CT1 | S5 | Recordatorios por defecto `(5, 1)` en `config.py`, README, `accounts.example.toml` y test del default | — | inline | `feat(watch): recordatorios por defecto a 5 y 1 minutos` `0a8b008` |
| CT2 | S4 | Nombre por canal en los notificadores (`--test` lo imprime) y arreglo B en `run_cycle`: marcas por canal, marcas base al entregar todos, un intento por canal y ciclo, logs en transiciones. Commit propio porque cambia las marcas guardadas en `sent_alerts` | CT1 | inline | `fix(watch): entrega por canal para no perder avisos si un canal falla` `e5b656d` |
| CT3 | S3 | Salud de canales en memoria (`unknown`/`ok`/`error`, `last_ok`, `last_error`, `error_since`) alimentada por `run_cycle` | CT2 | inline | `feat(watch): salud de los canales de aviso en memoria` `d6b818d` |
| CT4 | S1.7–S1.15, S2.1–S2.3 | Esquema `snapshot-v1.schema.json`, construcción pura de la instantánea, `jsonschema` como dependencia de desarrollo (cambia `uv.lock`), fixtures válidos/inválidos y `tests/test_snapshot.py` | CT3 | inline | `feat(snapshot): esquema JSON v1 y construcción de la instantánea` `e1a63d8` |
| CT5 | S1.1–S1.6, S2.4, S7 | Escritura atómica al final del ciclo (también `--once`), tabla `[export]`, plantilla y sección del contrato en el README | CT4 | inline | `feat(watch): publicar snapshot.json de forma atómica en cada ciclo` `0f8e392` |
| CT6 | S6 | **Opcional.** Subcomando `calendar-tool snapshot` que imprime la instantánea | CT5 | inline | `feat(cli): subcomando snapshot para imprimir la instantánea` `05aea81` |
| CT7 | todas | Cierre: Log de este registro, verificación (`uv run pytest`, `uv run ruff check`, `uv run ruff format --check`, un `calendar-watch --once` real que produzca un archivo válido) y borrador de la descripción del PR (sin push) | CT6 (o CT5 si se omite CT6) | inline | `docs(odd): cerrar el registro calendar-snapshot` (este commit) |

## Pruebas

- **Herramientas:** `uv run pytest`, `uv run ruff check`, `uv run ruff format --check`.
- **Archivos:** `tests/test_watch.py` (default de recordatorios, arreglo B, salud de canales, escritura en el ciclo); `tests/test_config.py` (tabla `[export]`: ruta, `false`, tipos inválidos); nuevo `tests/test_snapshot.py` (construcción, esquema, fixtures); si se hace CT6, la prueba del subcomando.
- **Reloj falso:** `now` se inyecta en `run_cycle` y en la construcción; ninguna prueba depende de la hora real ni de `sleep`.
- **`FakeNotifier`:** con `name` y modo de fallo por canal (siempre, N veces, alternado) y contador de intentos, para comprobar reintentos, "un intento por canal y ciclo" y logs en transiciones.
- **Sistema de archivos:** todo en `tmp_path` (base, snapshot, `sent_alerts`); permisos con `stat`; el fallo de escritura se simula con un destino no escribible o parcheando `os.replace`.
- **Esquema:** fixtures válidos pasan y cada inválido (I1–I7) falla con `jsonschema`; la salida real de la construcción también valida. Los patrones del esquema evitan depender de un `FormatChecker`.
- **Conjunto exacto de claves:** la salida real tiene exactamente las claves del contrato en raíz, cuenta, reunión y canal; se prueba con `reminders_minutes` presente y con él ausente donde aplique.
- **Preservar:** `calendar-tool` sin subcomando, `sync` y `launchd` se prueban sin cambios.
- **Manual (CT7):** `calendar-watch --once` real y validación del archivo resultante contra el esquema.

## Riesgos

| # | Riesgo | Mitigación |
|---|---|---|
| R1 | El archivo expone títulos de reuniones | Mismo nivel que `calendar.db`: carpeta del usuario y permisos `600` |
| R2 | Un lector ve el archivo a medio escribir | Escritura atómica (temporal en el mismo directorio + `fsync` + `os.replace`) |
| R3 | El contrato cambia y rompe a un lector en silencio | `version`, esquema validado por tests, y el lector (Betty) muestra "formato no reconocido" si no valida |
| R4 | Un canal caído por horas se reintenta cada 15 s (conflictos y cuentas sin actualizar no vencen solas) | Costo aceptado: llamada barata; la falla se ve en `channels` |
| R5 | Cambia el formato de marcas en `sent_alerts` (`#<canal>`) | Las marcas antiguas siguen siendo válidas; retención de 3 días (`SENT_RETENTION`); commit propio (CT2) |
| R6 | ntfy no está configurado en el `accounts.toml` real hoy | `channels` solo lista `macos` hasta configurarlo; es un paso de operación en el registro de Betty |
| R7 | Un fallo de publicación pasa inadvertido | El log se emite en las transiciones ok↔error; los avisos no se detienen (S1.6) |

## Log

- **L1** (petición del usuario, calendar-tool): "**En calendar-tool** (su propio repo, rama y PR; debe ser útil aunque Betty no exista):
  - `calendar-watch` publica en cada ciclo, de forma atómica, `snapshot.json` con el contrato v1: reuniones ya filtradas y sin duplicados, estado de cuentas, `channels` y `reminders_minutes`.
  - Arreglo B: marca de entrega por canal, reintento del canal que falló mientras el aviso siga vigente, sin acumular tiempos de espera y con logs solo en los cambios de estado.
  - Recordatorios por defecto a 5 y 1 min (antes 10 y 1), con README, plantilla y tests al día.
  - Documentar el contrato (README + JSON Schema validado por los tests).
  - Opcional: `calendar-tool snapshot`."
- **L2** (2026-12-05, decisiones aceptadas por el usuario):
  - Rama `feat/calendar-snapshot`; commits convencionales en español; sin push; `AGENTS.md` no se toca.
  - `jsonschema` como dependencia de desarrollo (cambia `uv.lock`).
  - Contrato v1 cerrado como en este registro (ruta junto a `--db`, `[export] snapshot`, `false` desactiva, permisos `600`, escritura atómica, `additionalProperties: true`).
  - Si falla la publicación, los avisos siguen (avisar tiene prioridad).
  - `$id` del esquema: `urn:calendar-tool:snapshot:v1` (URI absoluta sin depender de un dominio publicado).
  - La medición de valor vive en Betty; ntfy se configura como paso de operación en el registro de Betty.
- **L3** (aceptación de AD-04, repositorio de Betty): commits `c9ed9dd` ("docs(arquitectura): aceptar AD-04 y proponer el arreglo de la alarma perdida") y `56a08f9` ("docs: aprobar el arreglo por canal y pasar los recordatorios a 5 y 1 min").
- **L4** (2026-12-05, implementación): CT1 `0a8b008`, CT2 `e5b656d`, CT3 `d6b818d`, CT4 `e1a63d8`, CT5 `0f8e392`, CT6 `05aea81`. Cada tarea con test-first (RED observado antes de implementar) y su commit propio.
  - Verificación final: `uv run pytest -q` → 182 passed; `uv run ruff check .` y `uv run ruff format --check .` limpios; `grep -ri betty` sobre `src`, `tests`, README y plantilla sin resultados (S7.3).
  - `calendar-watch --once` se probó con `main(["--once", …])` sobre bases en `tmp_path` (archivo junto a `--db`, permisos `600`, `channels` del mismo ciclo). No se corrió contra la base real para no mandar avisos reales ni tocar `sent_alerts` del servicio en uso.
  - `calendar-tool snapshot` contra la base real (solo lectura): instantánea válida contra el esquema, `reminders_minutes` `[5, 1]`, `timezone` `America/Los_Angeles`, 4 cuentas en `ok`, un solo canal (`macos`, porque ntfy no está configurado).
  - **Ojo al desplegar:** el LaunchAgent `com.calendar-tool.watch` corre `uv run --directory` sobre esta copia de trabajo. El proceso actual (arrancado el 2026-11-24) sigue con el código anterior en memoria; al reiniciarse usará el de la rama que esté activa. Reiniciarlo con esta rama es la puesta en marcha de este cambio y la decide el usuario.
- **L5** (borrador de la descripción del PR; se abre solo con la aprobación del usuario):
  > **feat: instantánea publicada, entrega por canal y recordatorios a 5 y 1 min**
  >
  > - `calendar-watch` publica en cada ciclo `snapshot.json` (contrato v1, JSON Schema en `src/calendar_tool/schemas/`), de forma atómica y con permisos `600`. Ruta configurable con `[export] snapshot`; `false` lo desactiva.
  > - Arreglo de la alarma perdida: cada canal tiene su marca de entrega; el aviso se cierra cuando lo entregaron todos y el canal que falló se reintenta mientras el aviso siga vigente. Un canal caído no suma sus tiempos de espera y solo se registra al cambiar de estado.
  > - Salud de los canales (`unknown`/`ok`/`error`, desde cuándo falla) en la instantánea.
  > - Recordatorios por defecto a 5 y 1 min (antes 10 y 1).
  > - Nuevo `calendar-tool snapshot` para ver la instantánea en la terminal.
  > - `jsonschema` como dependencia de desarrollo. Tests: 182 passed; ruff limpio.
- **L6** (2026-12-09, entrega):
  - La rama se pusheó y se abrió el PR #4 (2026-12-07) con la descripción de L5.
  - Puesta en marcha: el LaunchAgent `com.calendar-tool.watch` se reinició el 2026-12-05 a las 21:03 con esta rama activa. El 2026-12-09, `~/.local/share/calendar-tool/snapshot.json` (permisos `600`) valida contra el esquema: 4 cuentas en `ok`, `reminders_minutes` `[5, 1]` y canal `macos` en `ok`. El aviso de despliegue de L4 queda resuelto.
  - Revisión: `uv run pytest` → 182 passed; `ruff check` y `ruff format --check` limpios; `grep -ri betty` sin resultados.
  - ntfy sigue sin configurar (R6): `channels` solo lista `macos`.
  - El usuario aprobó el merge del PR #4, que incluye este registro actualizado y `AGENTS.md` (antes sin trackear; L2 lo dejaba fuera de la rama) con el subcomando `snapshot`, `snapshot.json` y la dependencia del LaunchAgent con la copia de trabajo.
