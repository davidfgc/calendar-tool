# AGENTS.md

CLI de solo lectura sobre varios calendarios de Google: eventos de hoy aún no terminados → JSON/CSV, sync a SQLite y avisos (`calendar-watch`) que publican `snapshot.json`.

```bash
uv run calendar-tool --config accounts.toml
uv run calendar-tool sync --config accounts.toml
uv run calendar-tool snapshot --config accounts.toml
uv run calendar-watch --config accounts.toml --once
uv run ruff format . && uv run ruff check --fix .
uv run pytest
```

Nueva cuenta: README (OAuth + multi-cuenta) y `accounts.example.toml`.

## Instantánea (`snapshot.json`)

Contrato v1 versionado: esquema en `src/calendar_tool/schemas/snapshot-v1.schema.json`, documentado en el README. Agregar campos opcionales no cambia la versión; quitar o cambiar el significado de un campo pasa a `version: 2`. Los tests validan la salida real y los fixtures de `tests/fixtures/snapshot/` contra el esquema.

## Despliegue

El LaunchAgent `com.calendar-tool.watch` ejecuta `uv run --directory` sobre esta copia de trabajo: al reiniciarse usa el código de la rama activa. Mantener `main` activa salvo que se quiera probar otra rama en vivo.

## Reauth OAuth

Si una cuenta falla con `invalid_grant` / `ReauthRequired`, **borrar su `token_file`** (ruta en `accounts.toml`) y relanzar **sin** `--no-interactive`.

En `src/calendar_tool/auth.py`, un refresh fallido **no** cae al flujo del navegador: lanza `ReauthRequired`. Con el token en disco, relanzar no abre OAuth.
