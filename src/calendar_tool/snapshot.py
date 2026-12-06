"""Instantánea de calendar-watch (contrato v1, ver `schemas/snapshot-v1.schema.json`).

`build_snapshot` es pura: recibe reuniones ya consolidadas, el estado de sincronización,
la salud de los canales y el reloj, y devuelve el diccionario del contrato. No escribe
archivos. Las fechas van en UTC, ISO 8601 con precisión de segundos y terminadas en `Z`.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .alerts import _MAX_ERROR, _is_meeting, _meeting_key
from .config import WatchConfig
from .consolidate import Meeting, dedupe
from .store import Store, SyncStatus

SCHEMA = "calendar-tool.snapshot"
VERSION = 1
LOOKAHEAD = timedelta(hours=48)


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _truncate(error: str | None) -> str | None:
    if error is None or len(error) <= _MAX_ERROR:
        return error
    return error[:_MAX_ERROR] + "…"


def _account(name: str, status: SyncStatus | None, now: datetime, stale_after: timedelta) -> dict:
    last_success = status.last_success if status else None
    last_error = status.last_error if status else None
    if last_success is not None and now - last_success <= stale_after:
        state = "ok"
    elif last_error is not None:
        state = "error"
    else:
        state = "stale"
    return {
        "name": name,
        "status": state,
        "last_success": _iso(last_success),
        "last_error": _truncate(last_error),
    }


def _meeting(m: Meeting) -> dict:
    e = m.event
    link = e.conference_link
    return {
        "id": _meeting_key(m),
        "title": e.title,
        "start": _iso(e.start),
        "end": _iso(e.end),
        "accounts": sorted(set(m.accounts)),
        "join_url": link if link.startswith("https://") else None,
        "busy": e.transparency != "transparent",
    }


def build_snapshot(
    *,
    now: datetime,
    meetings: list[Meeting],
    statuses: list[SyncStatus],
    account_names: list[str],
    watch_cfg: WatchConfig,
    refresh_seconds: int,
    timezone: str | None,
    channels,
) -> dict:
    """Construye el diccionario del contrato v1 (`channels` es un `ChannelHealth`)."""
    by_name = {s.account: s for s in statuses}
    stale_after = timedelta(minutes=watch_cfg.stale_after_minutes)
    visible = sorted(
        (m for m in meetings if _is_meeting(m) and m.event.end > now),
        key=lambda m: (m.event.start, m.event.end, m.event.title.casefold()),
    )
    snapshot = {
        "schema": SCHEMA,
        "version": VERSION,
        "generated_at": _iso(now),
        "refresh_seconds": refresh_seconds,
        "timezone": timezone,
    }
    reminders = sorted(set(watch_cfg.reminders), reverse=True)
    if reminders:
        snapshot["reminders_minutes"] = reminders
    snapshot["accounts"] = [
        _account(name, by_name.get(name), now, stale_after) for name in sorted(set(account_names))
    ]
    snapshot["meetings"] = [_meeting(m) for m in visible]
    snapshot["channels"] = [
        {
            "name": c["name"],
            "status": c["status"],
            "last_ok": _iso(c["last_ok"]),
            "last_error": c["last_error"],
            "error_since": _iso(c["error_since"]),
        }
        for c in channels.as_list()
    ]
    return snapshot


def snapshot_from_store(
    store: Store,
    *,
    now: datetime,
    account_names: list[str],
    watch_cfg: WatchConfig,
    refresh_seconds: int,
    timezone: str | None,
    channels,
) -> dict:
    """Lee reuniones (próximas 48 h) y estado de cuentas de la base y construye la instantánea."""
    return build_snapshot(
        now=now,
        meetings=dedupe(store.events_between(now, now + LOOKAHEAD)),
        statuses=store.sync_status(),
        account_names=account_names,
        watch_cfg=watch_cfg,
        refresh_seconds=refresh_seconds,
        timezone=timezone,
        channels=channels,
    )


def dumps_snapshot(snapshot: dict) -> str:
    """Formato único del JSON publicado y del que imprime `calendar-tool snapshot`."""
    return json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n"


def write_snapshot(path: str | Path, snapshot: dict) -> None:
    """Escribe el JSON de forma atómica: temporal en el mismo directorio, fsync y replace.

    El temporal nace con permisos 600 (`mkstemp`). Si algo falla, el archivo anterior queda
    intacto y el temporal se elimina.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(dumps_snapshot(snapshot))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def main(argv: list[str]) -> int:
    """`calendar-tool snapshot`: imprime la instantánea sin escribir archivos ni usar la red."""
    import argparse
    import sys

    from .config import ConfigError, load_config
    from .store import DEFAULT_DB
    from .watch import DEFAULT_INTERVAL, ChannelHealth, build_notifiers

    parser = argparse.ArgumentParser(
        prog="calendar-tool snapshot",
        description="Imprime la instantánea (el JSON que publica calendar-watch) sin escribir "
        "ningún archivo. Los canales salen en 'unknown': este proceso no ha enviado avisos.",
    )
    parser.add_argument("--config", required=True, help="Archivo de cuentas.")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="Base SQLite de calendar-tool.")
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"Error de configuración: {exc}", file=sys.stderr)
        return 2

    now = datetime.now(UTC)
    common = dict(
        now=now,
        account_names=[a.name for a in config.accounts],
        watch_cfg=config.watch,
        # calendar-watch publica con su --interval; aquí se usa su valor por defecto.
        refresh_seconds=DEFAULT_INTERVAL,
        timezone=config.timezone,
        channels=ChannelHealth.for_notifiers(build_notifiers(config)),
    )
    db = Path(args.db).expanduser()
    if db.is_file():
        store = Store(db)
        try:
            snapshot = snapshot_from_store(store, **common)
        finally:
            store.close()
    else:  # sin base todavía: no se crea, se imprime vacía
        snapshot = build_snapshot(meetings=[], statuses=[], **common)
    sys.stdout.write(dumps_snapshot(snapshot))
    return 0
