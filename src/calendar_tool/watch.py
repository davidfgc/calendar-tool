"""`calendar-watch`: avisos de reuniones, conflictos y cuentas sin actualizar.

Lee la base SQLite que llena `calendar-tool sync` y notifica en macOS. También genera
los plists de launchd para el arranque automático (no los instala).
"""

from __future__ import annotations

import argparse
import os
import plistlib
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta, tzinfo
from functools import partial
from pathlib import Path
from zoneinfo import ZoneInfo

from .alerts import Alert, plan_alerts
from .config import ConfigError, WatchConfig, load_config
from .consolidate import dedupe
from .snapshot import LOOKAHEAD, snapshot_from_store, write_snapshot
from .store import DEFAULT_DB, Store

DEFAULT_INTERVAL = 15
SENT_RETENTION = timedelta(days=3)
SYNC_LABEL = "com.calendar-tool.sync"
WATCH_LABEL = "com.calendar-tool.watch"


class ChannelState:
    """Estado en memoria de un canal de aviso (fechas en UTC)."""

    def __init__(self) -> None:
        self.status = "unknown"  # unknown | ok | error
        self.last_ok: datetime | None = None
        self.last_error: str | None = None  # se conserva tras recuperarse
        self.error_since: datetime | None = None  # solo mientras status == "error"


class ChannelHealth:
    """Estado por canal entre ciclos (en memoria; lo crea `main` y vive todo el proceso)."""

    def __init__(self, names: Iterable[str] = ()) -> None:
        self.channels: dict[str, ChannelState] = {}
        for name in names:
            self._state(name)

    @classmethod
    def for_notifiers(cls, notifiers: list) -> ChannelHealth:
        return cls(_channel_name(n) for n in notifiers)

    def _state(self, name: str) -> ChannelState:
        return self.channels.setdefault(name, ChannelState())

    def record_ok(self, name: str, now: datetime) -> bool:
        """Registra un envío correcto. Devuelve True si el canal se recuperó (error → ok)."""
        state = self._state(name)
        recovered = state.status == "error"
        state.status = "ok"
        state.last_ok = now.astimezone(UTC)
        state.error_since = None
        return recovered

    def record_error(self, name: str, error: object, now: datetime) -> bool:
        """Registra un fallo. Devuelve True si es una transición (primer error u ok → error)."""
        state = self._state(name)
        changed = state.status != "error"
        state.status = "error"
        state.last_error = str(error)
        if changed:
            state.error_since = now.astimezone(UTC)
        return changed

    def as_list(self) -> list[dict]:
        """Canales en el orden configurado, con name, status, last_ok, last_error, error_since."""
        return [
            {
                "name": name,
                "status": st.status,
                "last_ok": st.last_ok,
                "last_error": st.last_error,
                "error_since": st.error_since,
            }
            for name, st in self.channels.items()
        ]


class SnapshotPublisher:
    """Escribe la instantánea y registra solo las transiciones ok↔error de la publicación."""

    def __init__(self, path: str | Path, log: Callable[[str], None] = print) -> None:
        self.path = Path(path)
        self._log = log
        self._failed = False

    def publish(self, build: Callable[[], dict]) -> None:
        try:
            write_snapshot(self.path, build())
        except Exception as exc:  # avisar tiene prioridad: nunca propaga
            if not self._failed:
                self._log(f"⚠ snapshot: no se pudo escribir {self.path}: {exc}")
            self._failed = True
            return
        if self._failed:
            self._log(f"✓ snapshot: escritura recuperada ({self.path})")
        self._failed = False


def _channel_name(notifier) -> str:
    return getattr(notifier, "name", type(notifier).__name__)


def run_cycle(
    store: Store,
    watch_cfg: WatchConfig,
    notifiers: list,
    now: datetime,
    tz: tzinfo,
    log: Callable[[str], None] = print,
    health: ChannelHealth | None = None,
) -> list[Alert]:
    """Un ciclo: planifica los avisos pendientes y los envía canal por canal.

    Cada canal tiene su marca ``<marks[0]>#<canal>``. Las marcas base del aviso se guardan
    solo cuando todos los canales lo entregaron; mientras tanto el planificador lo sigue
    devolviendo y solo se reintenta el canal que falló. Un canal que falla no se vuelve a
    intentar en el mismo ciclo. Devuelve los avisos que algún canal entregó en este ciclo.
    """
    if health is None:
        health = ChannelHealth()
    meetings = dedupe(store.events_between(now, now + LOOKAHEAD))
    alerts = plan_alerts(
        meetings,
        store.sync_status(),
        now,
        reminders=watch_cfg.reminders,
        stale_after=timedelta(minutes=watch_cfg.stale_after_minutes),
        is_sent=store.was_sent,
        tz=tz,
    )
    failed: set[str] = set()  # canales que fallaron en este ciclo
    delivered_alerts: list[Alert] = []
    for alert in alerts:
        all_delivered = True
        sent_now = False
        for notifier in notifiers:
            name = _channel_name(notifier)
            channel_mark = f"{alert.marks[0]}#{name}"
            if store.was_sent(channel_mark):
                continue
            if name in failed:
                all_delivered = False
                continue
            try:
                notifier.send(alert)
            except Exception as exc:  # un canal roto no debe bloquear a los demás
                failed.add(name)
                all_delivered = False
                if health.record_error(name, exc, now):
                    log(f"⚠ {name}: {exc}")
                continue
            store.mark_sent(channel_mark, sent_at=now)
            sent_now = True
            if health.record_ok(name, now):
                log(f"✓ {name}: recuperado")
        if all_delivered:
            for key in alert.marks:
                store.mark_sent(key, sent_at=now)
        if sent_now:
            delivered_alerts.append(alert)
            log(
                f"{now.astimezone(tz):%Y-%m-%d %H:%M:%S} "
                f"[{alert.kind}] {alert.title} — {alert.message}"
            )
    store.prune_sent(before=now - SENT_RETENTION)
    return delivered_alerts


class MacNotifier:
    """Notificación de macOS con sonido (terminal-notifier si existe; si no, osascript)."""

    name = "macos"

    def __init__(self, run=subprocess.run, which=shutil.which) -> None:
        self._run = run
        self._which = which

    def send(self, alert: Alert) -> None:
        tn = self._which("terminal-notifier")
        if tn:
            cmd = [tn, "-title", alert.title, "-message", alert.message, "-sound", "Glass"]
            if alert.link:
                cmd += ["-open", alert.link]
        else:
            # El texto viaja como argumentos, nunca dentro del script AppleScript.
            cmd = [
                "osascript",
                "-e",
                "on run argv",
                "-e",
                "display notification (item 2 of argv) with title (item 1 of argv)"
                ' sound name "Glass"',
                "-e",
                "end run",
                alert.title,
                alert.message,
            ]
        self._run(cmd, check=True, capture_output=True, timeout=10)


def build_notifiers(config) -> list:
    notifiers: list = [MacNotifier()]
    if config.ntfy:
        from .ntfy import NtfyNotifier

        notifiers.append(NtfyNotifier(config.ntfy.topic, server=config.ntfy.server))
    return notifiers


def send_test(notifiers: list) -> int:
    """Envía un aviso de prueba por cada canal e informa cuál funciona."""
    alert = Alert(
        kind="reminder",
        title="Prueba de calendar-watch",
        message="Si ves esto, los avisos funcionan.",
        marks=(),
        priority=3,
    )
    failed = False
    for notifier in notifiers:
        name = _channel_name(notifier)
        try:
            notifier.send(alert)
            print(f"✓ {name}")
        except Exception as exc:
            failed = True
            print(f"✗ {name}: {exc}", file=sys.stderr)
    return 1 if failed else 0


def _positive_int(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("debe ser un entero positivo")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="calendar-watch",
        description="Avisa de reuniones, conflictos y cuentas sin actualizar (macOS).",
        epilog="Subcomando: 'calendar-watch launchd --help' genera los plists de launchd.",
    )
    parser.add_argument("--config", default="accounts.toml", help="Archivo de cuentas.")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="Base SQLite de calendar-tool.")
    parser.add_argument(
        "--interval",
        type=_positive_int,
        default=DEFAULT_INTERVAL,
        help=f"Segundos entre ciclos (por defecto {DEFAULT_INTERVAL}).",
    )
    parser.add_argument("--once", action="store_true", help="Ejecuta un solo ciclo y termina.")
    parser.add_argument(
        "--test",
        action="store_true",
        help="Envía un aviso de prueba por cada canal (macOS, ntfy) y termina.",
    )
    return parser


def build_launchd_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="calendar-watch launchd",
        description="Genera los plists de launchd (sync y watch). No instala nada.",
    )
    parser.add_argument("--config", required=True, help="Archivo de cuentas.")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="Base SQLite de calendar-tool.")
    parser.add_argument("--output-dir", default="launchd", help="Directorio de salida.")
    parser.add_argument(
        "--sync-interval",
        type=_positive_int,
        default=120,
        help="Segundos entre sincronizaciones (por defecto 120).",
    )
    parser.add_argument(
        "--project-dir",
        default=str(Path(__file__).resolve().parents[2]),
        help="Directorio del proyecto (por defecto, la raíz del repositorio).",
    )
    parser.add_argument(
        "--log-dir",
        default="~/Library/Logs/calendar-tool",
        help="Directorio de logs (por defecto ~/Library/Logs/calendar-tool).",
    )
    return parser


def _resolve_tz(timezone: str | None) -> tzinfo:
    if timezone:
        return ZoneInfo(timezone)
    return datetime.now().astimezone().tzinfo


def _launchd(argv: list[str]) -> int:
    args = build_launchd_parser().parse_args(argv)
    config_path = Path(args.config).expanduser().resolve()
    if not config_path.is_file():
        print(
            f"Error de configuración: No se encontró el archivo de configuración: {config_path}",
            file=sys.stderr,
        )
        return 2
    uv = shutil.which("uv")
    if not uv:
        print("Error: no se encontró 'uv' en el PATH.", file=sys.stderr)
        return 2

    # launchd no arranca en el directorio actual: todas las rutas deben ser absolutas.
    cfg = str(config_path)
    db = str(Path(args.db).expanduser().resolve())
    project = str(Path(args.project_dir).expanduser().resolve())
    log_dir = Path(args.log_dir).expanduser()
    output_dir = Path(args.output_dir).expanduser()
    log_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    base_args = [uv, "run", "--directory", project]
    env = {"PATH": os.environ["PATH"]}
    sync = {
        "Label": SYNC_LABEL,
        "ProgramArguments": [*base_args, "calendar-tool", "sync", "--config", cfg, "--db", db],
        "StartInterval": args.sync_interval,
        "RunAtLoad": True,
        "EnvironmentVariables": env,
        "StandardOutPath": str(log_dir / "sync.log"),
        "StandardErrorPath": str(log_dir / "sync.log"),
    }
    watcher = {
        "Label": WATCH_LABEL,
        "ProgramArguments": [*base_args, "calendar-watch", "--config", cfg, "--db", db],
        "KeepAlive": True,
        "RunAtLoad": True,
        "EnvironmentVariables": env,
        "StandardOutPath": str(log_dir / "watch.log"),
        "StandardErrorPath": str(log_dir / "watch.log"),
    }
    written = []
    for label, data in ((SYNC_LABEL, sync), (WATCH_LABEL, watcher)):
        path = output_dir / f"{label}.plist"
        path.write_bytes(plistlib.dumps(data))
        written.append(path)

    print("Plists generados:")
    for path in written:
        print(f"  {path}")
    print(
        f"""
Para instalarlos (decisión tuya; esta herramienta no ejecuta launchctl):

  cp {output_dir}/*.plist ~/Library/LaunchAgents/
  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/{SYNC_LABEL}.plist
  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/{WATCH_LABEL}.plist

Para detenerlos:

  launchctl bootout gui/$(id -u)/{WATCH_LABEL}
  launchctl bootout gui/$(id -u)/{SYNC_LABEL}

Logs en {log_dir}"""
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["launchd"]:
        return _launchd(argv[1:])
    args = build_parser().parse_args(argv)

    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"Error de configuración: {exc}", file=sys.stderr)
        return 2

    if args.test:
        return send_test(build_notifiers(config))

    store = Store(args.db)
    notifiers = build_notifiers(config)
    health = ChannelHealth.for_notifiers(notifiers)

    def log(line: str) -> None:
        print(line, flush=True)

    publisher = None
    if config.export.enabled:
        target = config.export.path or Path(args.db).expanduser().parent / "snapshot.json"
        publisher = SnapshotPublisher(target, log=log)
    try:
        while True:
            try:
                tz = _resolve_tz(config.timezone)
                now = datetime.now(tz)
                run_cycle(
                    store,
                    config.watch,
                    notifiers,
                    now,
                    tz,
                    log=log,
                    health=health,
                )
                if publisher:  # al final del ciclo exitoso, ya con el resultado de los envíos
                    publisher.publish(
                        partial(
                            snapshot_from_store,
                            store,
                            now=now,
                            account_names=[a.name for a in config.accounts],
                            watch_cfg=config.watch,
                            refresh_seconds=args.interval,
                            timezone=config.timezone,
                            channels=health,
                        )
                    )
            except Exception as exc:
                print(f"⚠ ciclo fallido: {exc}", file=sys.stderr, flush=True)
            if args.once:
                return 0
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 130
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main())
