# calendar-tool

Herramienta de línea de comandos que se conecta **en modo solo lectura** a uno o
varios calendarios de Google —de distintas cuentas (personal, trabajo, cliente) y
de varios calendarios dentro de cada una— y vuelca los eventos, combinados y
ordenados por hora, a un archivo (JSON o CSV). Por defecto muestra los **eventos de
hoy que aún no han terminado**; con `--range month` muestra **todos los eventos del
mes actual**. En ambos modos se omiten los eventos de todo el día.

> Solo lectura por diseño: usa el scope `calendar.readonly`. La herramienta nunca
> crea, modifica ni elimina eventos.

## Requisitos

- Python 3.12+
- [uv](https://docs.astral.sh/uv/)

## Instalación

```bash
uv sync
```

## Configuración de OAuth (Google Cloud Console)

Para cada cuenta a la que quieras acceder:

1. En [Google Cloud Console](https://console.cloud.google.com/), crea (o reutiliza)
   un proyecto y habilita la **Google Calendar API**.
2. Crea credenciales **OAuth client ID** de tipo **Desktop app** y descarga el JSON.
3. Guarda ese JSON donde apunte `credentials_file` en tu configuración (ver abajo).
4. La primera ejecución abrirá el navegador para que **consientas el acceso de
   solo lectura**; el token resultante se cachea en `token_file` para reusarlo.

> Cuentas de **trabajo / cliente**: pueden tener restricciones de la organización
> (apps no verificadas, consentimiento de admin, bloqueo de OAuth de terceros). Por
> eso cada cuenta puede usar su propio `credentials_file`, o una cuenta de servicio
> con delegación de dominio (`service_account_file` + `subject`).

## Configuración multi-cuenta

Copia la plantilla y edítala:

```bash
cp accounts.example.toml accounts.toml
```

(`accounts.toml` y los tokens/credenciales están en `.gitignore`.)

## Uso

Leer todas las cuentas de la config y volcar los pendientes de hoy:

```bash
uv run calendar-tool --config accounts.toml
```

Opciones útiles:

```bash
# Ver todos los eventos del mes actual (salida por defecto: events-AAAA-MM.json)
uv run calendar-tool --range month

# Limitar a cuentas/calendarios concretos
uv run calendar-tool --account trabajo --calendar primary

# Elegir formato y ruta de salida
uv run calendar-tool --format csv --output hoy.csv

# Modo simple, sin config (una sola cuenta ad-hoc)
uv run calendar-tool --credentials creds.json --token tok.json

# Incluir las entradas de "Ubicación de trabajo" (Home/Office), excluidas por defecto
uv run calendar-tool --include-working-location
```

Los **eventos de todo el día** no se incluyen en la salida (en ninguno de los dos
modos). Las entradas de **Ubicación de trabajo** ("Home"/"Office",
`eventType: workingLocation`) son un caso aparte: aunque también son de todo el día,
se **excluyen por defecto** porque no son eventos a los que se asista, pero puedes
incluirlas con `--include-working-location`. Cada evento del archivo incluye su
`event_type` para que puedas distinguirlos.

El modo se refleja en el resumen por pantalla, que indica el modo («día actual» o
«mes actual») y la ventana exacta consultada. El archivo de salida por defecto es
`events-AAAA-MM-DD.{json,csv}` en modo día y `events-AAAA-MM.{json,csv}` en modo mes.

Si una cuenta falla (token caducado/revocado, restricción de la org, red), las
demás se entregan igualmente y el error se reporta por separado.

## Sincronizar a SQLite (`calendar-tool sync`)

Guarda los eventos de las próximas 48 h de todas las cuentas en una base SQLite
compartida (por defecto `~/.local/share/calendar-tool/calendar.db`). Nunca abre el
navegador, así que puede ejecutarse desde `launchd`:

```bash
uv run calendar-tool sync --config "$PWD/accounts.toml"
uv run calendar-tool sync --config "$PWD/accounts.toml" --hours 24 --db /ruta/calendar.db
```

- Cada ejecución sustituye los eventos de cada cuenta leída con éxito.
- Si una cuenta falla, conserva sus últimos eventos y registra el error y la hora del
  último éxito (tabla `account_sync`); `calendar-watch` avisa si lleva demasiado tiempo
  sin actualizarse.
- Las cuentas que se quitan de la config se olvidan.
- Código de salida: `0` todo bien, `1` alguna cuenta falló, `2` configuración inválida
  (en ese caso no se toca la base).

## Avisos (`calendar-watch`)

Comando aparte que lee la base SQLite (la llena `calendar-tool sync`) y avisa con una
notificación de macOS con sonido:

- **Recordatorios** 5 y 1 minuto antes de cada reunión, con el enlace (Meet/Zoom/Teams)
  cuando existe; al pulsar la notificación se abre (requiere `terminal-notifier`; sin él
  se usa `osascript`).
- **Conflictos** entre reuniones que se solapan, una sola vez por conflicto.
- **Cuenta sin actualizar** si lleva más de 15 min sin sincronizar con éxito.
- Se ignoran: reuniones rechazadas, marcadas como disponibles, de todo el día,
  ubicación de trabajo y fuera de la oficina.

```bash
uv run calendar-watch --config accounts.toml          # bucle (cada 15 s)
uv run calendar-watch --config accounts.toml --once   # un solo ciclo
```

Opciones: `--db`, `--interval SEGUNDOS`, `--once`, `--test` (envía un aviso de prueba por
cada canal y termina). Ajustes opcionales en `accounts.toml`:

```toml
[watch]
reminders = [5, 1]         # minutos antes
stale_after_minutes = 15
```

### Instantánea (`snapshot.json`)

En cada ciclo exitoso (también con `--once`), después de enviar los avisos, `calendar-watch`
escribe un archivo JSON con el estado actual. Sirve para que otro programa (una pantalla,
un panel, un script) lea las próximas reuniones y la salud de los avisos sin conocer SQLite
ni las reglas de filtro y deduplicación.

- **Ruta:** `snapshot.json` en el mismo directorio que `--db` (con el valor por defecto,
  `~/.local/share/calendar-tool/snapshot.json`). Se escribe de forma atómica (archivo
  temporal, `fsync` y renombrado) y con permisos `600`: contiene títulos de reuniones.
- **`[export]` en `accounts.toml`:** `snapshot = "<ruta>"` cambia la ruta (se expande `~`);
  `snapshot = false` desactiva la publicación y `calendar-watch` se comporta como antes.
- Si el ciclo falla no se escribe nada y se conserva el archivo anterior. Si la escritura
  falla, los avisos siguen y el log lo indica solo al fallar y al recuperarse.
- La frescura de `generated_at` indica que `calendar-watch` sigue vivo.

| Campo | Contenido |
|---|---|
| `schema`, `version` | Constantes `"calendar-tool.snapshot"` y `1` |
| `generated_at` | Cuándo se escribió (UTC, termina en `Z`) |
| `refresh_seconds`, `timezone` | `--interval`; zona IANA configurada o `null` |
| `reminders_minutes` | Opcional: minutos de aviso, de mayor a menor |
| `accounts[]` | `name`, `status` (`ok`/`stale`/`error`), `last_success`, `last_error`; ordenadas por nombre |
| `meetings[]` | Próximas 48 h, sin duplicados: `id`, `title`, `start`, `end`, `accounts`, `join_url` (`https://` o `null`), `busy` |
| `channels[]` | `name` (`macos`, `ntfy`), `status` (`ok`/`error`/`unknown`), `last_ok`, `last_error`, `error_since` |

`status` de una cuenta es `ok` si su último éxito tiene como máximo `stale_after_minutes`;
si no, `error` cuando hay un error registrado y `stale` en otro caso. El estado de los
canales vive en memoria: tras reiniciar `calendar-watch`, vuelve a `unknown`.

Para revisar el estado a mano, `uv run calendar-tool snapshot --config accounts.toml [--db RUTA]`
imprime el mismo JSON en la terminal con la misma función de construcción, sin escribir
ningún archivo ni usar la red. Los canales salen en `unknown` (ese proceso no ha enviado
avisos) y `refresh_seconds` es el valor por defecto de `calendar-watch` (15).

**Versionado.** Agregar campos opcionales no cambia la versión; quitar un campo o cambiar su
significado pasa a `version: 2`. Quien consume ignora los campos desconocidos. El esquema
(JSON Schema draft 2020-12) está en `src/calendar_tool/schemas/snapshot-v1.schema.json`.

Ejemplo mínimo:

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
    {"name": "macos", "status": "unknown", "last_ok": null, "last_error": null, "error_since": null}
  ]
}
```

### Avisos en Android (ntfy)

Instala la app **ntfy** en Android, suscríbete a un canal con un nombre largo y aleatorio
y añádelo a `accounts.toml` (ignorado por git):

```toml
[notify.ntfy]
topic = "cal-xxxxxxxxxxxxxxxxxxxx"   # mínimo 20 caracteres [A-Za-z0-9_-]
# server = "https://ntfy.sh"         # o tu servidor propio
```

```bash
python3 -c "import secrets; print('cal-' + secrets.token_urlsafe(18))"  # generar un nombre
uv run calendar-watch --config accounts.toml --test                     # comprobar
```

> En `ntfy.sh` público, cualquiera que conozca el nombre del canal puede leer los avisos,
> que incluyen el título de cada reunión. Por eso el nombre debe ser largo y secreto.

El aviso de 1 min llega con prioridad urgente y un botón **Unirme** con el enlace. Si
la app de tus gafas replica las notificaciones del teléfono, también los recibirá.

### Arranque automático con launchd

`sync` cada 2 min y `watch` siempre encendido. Genera los plists (no instala nada):

```bash
uv run calendar-watch launchd --config accounts.toml   # escribe launchd/*.plist
cp launchd/*.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.calendar-tool.sync.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.calendar-tool.watch.plist
```

Para detenerlos: `launchctl bootout gui/$(id -u)/com.calendar-tool.watch` (y `.sync`).
Los logs quedan en `~/Library/Logs/calendar-tool/`.

## Privacidad y términos

- [Política de privacidad](PRIVACY.md)
- [Términos de servicio](TERMS.md)

## Desarrollo

```bash
uv run ruff format . && uv run ruff check --fix .
uv run pytest
```
