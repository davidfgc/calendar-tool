"""Tests de calendar-watch: ciclo, notificador macOS, config [watch] y plists de launchd."""

from __future__ import annotations

import plistlib
from datetime import UTC, datetime, timedelta

import pytest

from calendar_tool import watch
from calendar_tool.alerts import Alert
from calendar_tool.config import ConfigError, WatchConfig, load_config
from calendar_tool.models import CalendarEvent
from calendar_tool.store import Store
from conftest import TZ

NOW = datetime(2026, 6, 29, 12, 50, tzinfo=TZ)


class FakeNotifier:
    """Canal falso: `fail` (siempre, mutable) o `fail_first` (los N primeros intentos)."""

    def __init__(self, name="fake", fail=False, fail_first=0):
        self.name = name
        self.sent: list[Alert] = []
        self.fail = fail
        self.fail_first = fail_first
        self.attempts = 0

    def send(self, alert):
        self.attempts += 1
        if self.fail or self.attempts <= self.fail_first:
            raise RuntimeError("sin red")
        self.sent.append(alert)


def _event(account, event_id, start, uid="u1"):
    return CalendarEvent(
        account=account,
        calendar_id="primary",
        event_id=event_id,
        title="Kickoff",
        start=start,
        end=start + timedelta(hours=1),
        ical_uid=uid,
    )


def _store(tmp_path, events_by_account):
    store = Store(tmp_path / "c.db")
    for account, events in events_by_account.items():
        store.replace_account_events(account, events, synced_at=NOW)
    return store


def test_ciclo_misma_reunion_en_dos_cuentas_avisa_una_vez_y_no_es_conflicto(tmp_path):
    start = NOW + timedelta(minutes=10)
    store = _store(
        tmp_path,
        {"trabajo": [_event("trabajo", "a", start)], "cliente": [_event("cliente", "b", start)]},
    )
    notifier = FakeNotifier()
    logs = []

    cfg = WatchConfig(reminders=(10, 1))
    alerts = watch.run_cycle(store, cfg, [notifier], NOW, TZ, log=logs.append)

    assert [a.title for a in alerts] == ["Reunión en 10 min"]
    assert notifier.sent[0].message == "Kickoff · 13:00 · cliente, trabajo"
    assert logs == [
        "2026-06-29 12:50:00 [reminder] Reunión en 10 min — Kickoff · 13:00 · cliente, trabajo"
    ]
    # El siguiente ciclo no repite.
    assert (
        watch.run_cycle(store, cfg, [notifier], NOW + timedelta(seconds=15), TZ, log=logs.append)
        == []
    )
    assert len(notifier.sent) == 1


def test_un_notificador_que_falla_no_bloquea_a_los_demas(tmp_path):
    store = _store(tmp_path, {"trabajo": [_event("trabajo", "a", NOW + timedelta(minutes=1))]})
    roto, bueno = FakeNotifier("roto", fail=True), FakeNotifier("bueno")
    logs = []
    watch.run_cycle(store, WatchConfig(), [roto, bueno], NOW, TZ, log=logs.append)
    assert [a.title for a in bueno.sent] == ["Reunión en 1 min"]
    assert "⚠ roto: sin red" in logs
    assert watch.run_cycle(store, WatchConfig(), [bueno], NOW, TZ, log=logs.append) == []


def test_ciclo_respeta_los_recordatorios_configurados(tmp_path):
    store = _store(tmp_path, {"trabajo": [_event("trabajo", "a", NOW + timedelta(minutes=10))]})
    cfg = WatchConfig(reminders=(5,))
    assert watch.run_cycle(store, cfg, [FakeNotifier()], NOW, TZ, log=lambda _: None) == []


# --- arreglo B: entrega por canal (S4, S7.4) ---------------------------------------


def _one(tmp_path, minutes=1, uid="u1"):
    return _store(tmp_path, {"p": [_event("p", uid, NOW + timedelta(minutes=minutes), uid=uid)]})


def _cycle(store, notifiers, now=NOW, log=None, health=None):
    kwargs = {"health": health} if health is not None else {}
    return watch.run_cycle(
        store,
        WatchConfig(),
        notifiers,
        now,
        TZ,
        log=(log if log is not None else []).append,
        **kwargs,
    )


def _base(uid, start, offset):
    return f"reminder:{uid}@{int(start.timestamp())}:{offset}"


def test_s4_1_notificadores_exponen_nombre_y_test_lo_imprime(capsys):
    from calendar_tool.ntfy import NtfyNotifier

    assert watch.MacNotifier().name == "macos"
    assert NtfyNotifier("cal-7f3k9q2m8x1v4b6n0zt").name == "ntfy"
    assert watch.send_test([FakeNotifier("canal-x"), FakeNotifier("otro", fail=True)]) == 1
    captured = capsys.readouterr()
    assert captured.out == "✓ canal-x\n"
    assert captured.err == "✗ otro: sin red\n"


def test_s4_2_marca_por_canal_y_el_que_funciono_no_repite(tmp_path):
    store = _one(tmp_path)
    ok, roto = FakeNotifier("ok"), FakeNotifier("roto", fail=True)
    _cycle(store, [ok, roto])
    start = NOW + timedelta(minutes=1)
    mark = _base("u1", start, 1) + "#ok"
    assert store.was_sent(mark)
    assert not store.was_sent(_base("u1", start, 1) + "#roto")
    _cycle(store, [ok, roto], NOW + timedelta(seconds=15))
    assert len(ok.sent) == 1
    assert roto.attempts == 2


def test_s4_3_marcas_base_solo_cuando_todos_entregaron(tmp_path):
    store = _one(tmp_path)
    start = NOW + timedelta(minutes=1)
    ok, flaky = FakeNotifier("ok"), FakeNotifier("flaky", fail_first=2)
    for i in range(2):
        alerts = _cycle(store, [ok, flaky], NOW + timedelta(seconds=15 * i))
        assert not store.was_sent(_base("u1", start, 1))
        assert not store.was_sent(_base("u1", start, 5))
        assert len(alerts) == (1 if i == 0 else 0)
    alerts = _cycle(store, [ok, flaky], NOW + timedelta(seconds=30))
    assert [a.title for a in alerts] == ["Reunión en 1 min"]
    assert store.was_sent(_base("u1", start, 1)) and store.was_sent(_base("u1", start, 5))
    assert _cycle(store, [ok, flaky], NOW + timedelta(seconds=45)) == []
    assert (len(ok.sent), len(flaky.sent), flaky.attempts) == (1, 1, 3)


def test_s4_4_si_fallan_todos_se_reintenta_en_el_ciclo_siguiente(tmp_path):
    store = _one(tmp_path)
    a, b = FakeNotifier("a", fail_first=1), FakeNotifier("b", fail_first=1)
    logs = []
    assert _cycle(store, [a, b], log=logs) == []
    assert not any("[reminder]" in line for line in logs)
    assert not store.was_sent(_base("u1", NOW + timedelta(minutes=1), 1))
    alerts = _cycle(store, [a, b], NOW + timedelta(seconds=15), log=logs)
    assert [x.title for x in alerts] == ["Reunión en 1 min"]
    assert (len(a.sent), len(b.sent)) == (1, 1)


def test_s4_5_el_pendiente_de_5_pasa_a_ser_el_de_1_y_el_reintento_termina(tmp_path):
    store = _one(tmp_path, minutes=5)
    start = NOW + timedelta(minutes=5)
    ok, roto = FakeNotifier("ok"), FakeNotifier("roto", fail=True)
    alerts = _cycle(store, [ok, roto])
    assert [a.title for a in alerts] == ["Reunión en 5 min"]
    assert store.was_sent(_base("u1", start, 5) + "#ok")
    # Minuto 1: el de 5 se sustituye por el de 1; la marca por canal del de 5 no lo bloquea.
    alerts = _cycle(store, [ok, roto], NOW + timedelta(minutes=4))
    assert [a.title for a in alerts] == ["Reunión en 1 min"]
    assert [a.title for a in ok.sent] == ["Reunión en 5 min", "Reunión en 1 min"]
    # Al empezar la reunión deja de planificarse: no hay más intentos.
    attempts = roto.attempts
    assert _cycle(store, [ok, roto], start) == []
    assert _cycle(store, [ok, roto], start + timedelta(minutes=5)) == []
    assert roto.attempts == attempts


def test_s4_6_un_canal_caido_se_intenta_una_vez_por_ciclo(tmp_path):
    store = _store(
        tmp_path,
        {"p": [_event("p", f"e{i}", NOW + timedelta(minutes=1), uid=f"u{i}") for i in range(3)]},
    )
    ok, roto = FakeNotifier("ok"), FakeNotifier("roto", fail=True)
    _cycle(store, [ok, roto])
    assert (len(ok.sent), roto.attempts) == (6, 1)  # 3 recordatorios + 3 conflictos
    _cycle(store, [ok, roto], NOW + timedelta(seconds=15))
    assert (len(ok.sent), roto.attempts) == (6, 2)


def test_s4_7_logs_solo_en_transiciones_por_canal(tmp_path):
    store = _one(tmp_path, minutes=30)
    cfg = WatchConfig(reminders=(30,))
    flaky = FakeNotifier("flaky", fail=True)
    logs = []

    def cycle(t):
        watch.run_cycle(
            store,
            cfg,
            [flaky, FakeNotifier("ok")],
            NOW + timedelta(seconds=t),
            TZ,
            log=logs.append,
            health=health,
        )

    health = watch.ChannelHealth()
    for t in (0, 15, 30):  # primer error y repeticiones
        cycle(t)
    assert [line for line in logs if "flaky" in line] == ["⚠ flaky: sin red"]
    flaky.fail = False
    cycle(45)  # error → ok
    assert [line for line in logs if "flaky" in line] == ["⚠ flaky: sin red", "✓ flaky: recuperado"]
    assert not any("ok" in line.split(":")[0] for line in logs if line.startswith(("⚠", "✓")))


def test_s4_7_error_ok_error_vuelve_a_registrar(tmp_path):
    health = watch.ChannelHealth()
    logs = []
    n = FakeNotifier("c")
    for i, fail in enumerate([True, False, True, True]):
        store = _one(tmp_path / f"d{i}", uid=f"u{i}")
        n.fail = fail
        watch.run_cycle(store, WatchConfig(), [n], NOW, TZ, log=logs.append, health=health)
    assert [line for line in logs if line[0] in "⚠✓"] == [
        "⚠ c: sin red",
        "✓ c: recuperado",
        "⚠ c: sin red",
    ]


def test_s7_4_marcas_base_antiguas_siguen_siendo_validas(tmp_path):
    store = _one(tmp_path)
    start = NOW + timedelta(minutes=1)
    store.mark_sent(_base("u1", start, 1), sent_at=NOW)  # marca de antes de CT2, sin '#canal'
    n = FakeNotifier("ok")
    assert _cycle(store, [n]) == []
    assert n.attempts == 0


def test_s7_4_marca_base_antigua_del_de_5_no_bloquea_el_de_1(tmp_path):
    store = _one(tmp_path, minutes=5)
    start = NOW + timedelta(minutes=5)
    store.mark_sent(_base("u1", start, 5), sent_at=NOW)
    n = FakeNotifier("ok")
    assert _cycle(store, [n]) == []
    alerts = _cycle(store, [n], NOW + timedelta(minutes=4))
    assert [a.title for a in alerts] == ["Reunión en 1 min"]


# --- notificador macOS ---------------------------------------------------------


def _alert(**kw):
    base = dict(kind="reminder", title='Reunión "X"', message="Daily · 13:00", marks=("k",))
    base.update(kw)
    return Alert(**base)


def test_mac_usa_terminal_notifier_con_enlace():
    calls = []
    notifier = watch.MacNotifier(run=lambda cmd, **kw: calls.append(cmd), which=lambda _: "/bin/tn")
    notifier.send(_alert(link="https://meet.google.com/x"))
    assert calls == [
        [
            "/bin/tn",
            "-title",
            'Reunión "X"',
            "-message",
            "Daily · 13:00",
            "-sound",
            "Glass",
            "-open",
            "https://meet.google.com/x",
        ]
    ]


def test_mac_sin_terminal_notifier_usa_osascript_sin_interpolar_texto():
    calls = []
    notifier = watch.MacNotifier(run=lambda cmd, **kw: calls.append(cmd), which=lambda _: None)
    notifier.send(_alert())
    (cmd,) = calls
    assert cmd[0] == "osascript"
    # El texto va como argumentos, nunca dentro del script AppleScript.
    assert cmd[-2:] == ['Reunión "X"', "Daily · 13:00"]
    assert all('Reunión "X"' not in part for part in cmd[:-2])


# --- configuración [watch] -------------------------------------------------------

ACCOUNT = '[accounts.p]\ncredentials_file = "c.json"\n'


def _load(tmp_path, extra=""):
    path = tmp_path / "accounts.toml"
    path.write_text(ACCOUNT + extra, encoding="utf-8")
    return load_config(path)


def test_watch_por_defecto(tmp_path):
    assert _load(tmp_path).watch == WatchConfig(reminders=(5, 1), stale_after_minutes=15)


def test_watch_reminders_anteriores_siguen_configurables(tmp_path):
    cfg = _load(tmp_path, "[watch]\nreminders = [10, 1]\n")
    assert cfg.watch.reminders == (10, 1)


def test_watch_personalizado(tmp_path):
    cfg = _load(tmp_path, "[watch]\nreminders = [15, 5, 1]\nstale_after_minutes = 30\n")
    assert cfg.watch == WatchConfig(reminders=(15, 5, 1), stale_after_minutes=30)


@pytest.mark.parametrize(
    "extra",
    ["[watch]\nreminders = []\n", "[watch]\nreminders = [0]\n", "[watch]\nreminders = ['10']\n"],
)
def test_watch_reminders_invalidos(tmp_path, extra):
    with pytest.raises(
        ConfigError, match="watch.reminders debe ser una lista de minutos positivos"
    ):
        _load(tmp_path, extra)


def test_watch_stale_invalido(tmp_path):
    with pytest.raises(ConfigError, match="watch.stale_after_minutes debe ser un entero positivo"):
        _load(tmp_path, "[watch]\nstale_after_minutes = -1\n")


# --- main ------------------------------------------------------------------------


def test_main_once(tmp_path, monkeypatch, capsys):
    cfg = tmp_path / "accounts.toml"
    cfg.write_text(ACCOUNT, encoding="utf-8")
    db = tmp_path / "c.db"
    store = Store(db)
    start = datetime.now(UTC) + timedelta(seconds=30)
    store.replace_account_events("p", [_event("p", "a", start)], synced_at=datetime.now(UTC))
    store.close()
    notifier = FakeNotifier()
    monkeypatch.setattr(watch, "build_notifiers", lambda config: [notifier])

    code = watch.main(["--config", str(cfg), "--db", str(db), "--once"])

    assert code == 0
    assert [a.title for a in notifier.sent] == ["Reunión en 1 min"]
    assert "[reminder] Reunión en 1 min — Kickoff" in capsys.readouterr().out


def test_main_config_invalida(tmp_path, capsys):
    code = watch.main(
        ["--config", str(tmp_path / "no.toml"), "--db", str(tmp_path / "c.db"), "--once"]
    )
    assert code == 2
    assert (
        "Error de configuración: No se encontró el archivo de configuración"
        in capsys.readouterr().err
    )
    assert not (tmp_path / "c.db").exists()


# --- launchd ---------------------------------------------------------------------


def test_launchd_genera_los_dos_plists(tmp_path, monkeypatch, capsys):
    cfg = tmp_path / "accounts.toml"
    cfg.write_text(ACCOUNT, encoding="utf-8")
    monkeypatch.setattr(watch.shutil, "which", lambda name: f"/opt/bin/{name}")
    monkeypatch.setenv("PATH", "/opt/bin:/usr/bin")
    out = tmp_path / "plists"
    logs = tmp_path / "logs"

    code = watch.main(
        [
            "launchd",
            "--config",
            str(cfg),
            "--db",
            "/data/c.db",
            "--output-dir",
            str(out),
            "--project-dir",
            "/repo",
            "--log-dir",
            str(logs),
        ]
    )

    assert code == 0
    sync = plistlib.loads((out / "com.calendar-tool.sync.plist").read_bytes())
    assert sync["Label"] == "com.calendar-tool.sync"
    assert sync["ProgramArguments"] == [
        "/opt/bin/uv",
        "run",
        "--directory",
        "/repo",
        "calendar-tool",
        "sync",
        "--config",
        str(cfg),
        "--db",
        "/data/c.db",
    ]
    assert sync["StartInterval"] == 120
    assert sync["RunAtLoad"] is True
    assert sync["EnvironmentVariables"] == {"PATH": "/opt/bin:/usr/bin"}
    assert sync["StandardErrorPath"] == str(logs / "sync.log")

    watcher = plistlib.loads((out / "com.calendar-tool.watch.plist").read_bytes())
    assert watcher["ProgramArguments"] == [
        "/opt/bin/uv",
        "run",
        "--directory",
        "/repo",
        "calendar-watch",
        "--config",
        str(cfg),
        "--db",
        "/data/c.db",
    ]
    assert watcher["KeepAlive"] is True
    assert "StartInterval" not in watcher
    assert logs.is_dir()
    printed = capsys.readouterr().out
    assert (
        "launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.calendar-tool.watch.plist"
        in printed
    )


def test_launchd_sin_config_existente(tmp_path, capsys):
    code = watch.main(
        ["launchd", "--config", str(tmp_path / "no.toml"), "--output-dir", str(tmp_path / "o")]
    )
    assert code == 2
    assert "Error de configuración" in capsys.readouterr().err
    assert not (tmp_path / "o").exists()
