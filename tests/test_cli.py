"""Tests del CLI `calendar-tool` (sin subcomando) a través de su interfaz pública."""

from __future__ import annotations

import json
from datetime import datetime, timedelta

from calendar_tool import cli, fetch
from fakes import FakeCalendarClient, raw_event


def _config(tmp_path):
    path = tmp_path / "accounts.toml"
    path.write_text(
        '[accounts.personal]\ncredentials_file = "c.json"\ntoken_file = "t.json"\n'
        'calendars = ["primary"]\n'
        '[accounts.cliente]\ncredentials_file = "c.json"\ntoken_file = "t2.json"\n'
        'calendars = ["primary"]\n',
        encoding="utf-8",
    )
    return path


def test_calendar_tool_sigue_volcando_solo_pendientes_de_hoy(tmp_path, monkeypatch, capsys):
    now = datetime.now().astimezone()
    fmt = "%Y-%m-%dT%H:%M:%S%z"
    past = raw_event(
        "p",
        "Pasado",
        (now - timedelta(hours=2)).strftime(fmt),
        (now - timedelta(hours=1)).strftime(fmt),
    )
    upcoming = raw_event(
        "f",
        "Futuro",
        (now + timedelta(minutes=1)).strftime(fmt),
        (now + timedelta(minutes=2)).strftime(fmt),
    )
    client = FakeCalendarClient("personal", raw_events={"primary": [past, upcoming]})

    def credentials(account, *, allow_interactive):
        assert allow_interactive is False
        if account.name == "cliente":
            raise RuntimeError("token revocado")
        return object()

    monkeypatch.setattr(fetch, "_default_credentials", credentials)
    monkeypatch.setattr(fetch, "_default_client", lambda creds, name: client)
    out = tmp_path / "out.json"

    code = cli.main(["--config", str(_config(tmp_path)), "--no-interactive", "-o", str(out)])

    assert code == 1  # una cuenta falló
    assert [e["title"] for e in json.loads(out.read_text(encoding="utf-8"))] == ["Futuro"]
    err = capsys.readouterr().err
    assert "Cuentas leídas: 1 | con error: 1" in err
    assert "⚠ cliente: token revocado" in err
    # La ventana consultada sigue siendo el día actual.
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    assert client.calls[0][1] == day_start.isoformat()


def test_ayuda_ajusta_la_descripcion_y_conserva_el_epilogo(monkeypatch):
    monkeypatch.setenv("COLUMNS", "80")
    help_text = cli.build_parser().format_help()
    assert max(len(line) for line in help_text.splitlines()) <= 80
    assert "--range month." in help_text
    assert "  calendar-tool sync   guarda en SQLite" in help_text


# --- subcomando `snapshot` (S6) -------------------------------------------------------


def _snapshot_setup(tmp_path, with_event=True):
    from calendar_tool.models import CalendarEvent
    from calendar_tool.store import Store

    cfg = _config(tmp_path)
    db = tmp_path / "data" / "c.db"
    store = Store(db)
    now = datetime.now().astimezone()
    if with_event:
        start = now + timedelta(hours=1)
        event = CalendarEvent(
            account="personal",
            calendar_id="primary",
            event_id="e1",
            title="Retro",
            start=start,
            end=start + timedelta(hours=1),
            ical_uid="u1",
            conference_link="https://meet.example/x",
        )
        store.replace_account_events("personal", [event], synced_at=now)
    store.close()
    return cfg, db


def _schema_validator():
    from importlib import resources

    from jsonschema import Draft202012Validator

    text = resources.files("calendar_tool").joinpath("schemas/snapshot-v1.schema.json")
    return Draft202012Validator(json.loads(text.read_text(encoding="utf-8")))


def test_s6_1_imprime_el_json_valido_y_no_escribe_archivos(tmp_path, capsys, monkeypatch):
    cfg, db = _snapshot_setup(tmp_path)
    before = sorted(p.name for p in tmp_path.rglob("*"))
    monkeypatch.chdir(tmp_path)
    assert cli.main(["snapshot", "--config", str(cfg), "--db", str(db)]) == 0
    out = capsys.readouterr()
    snap = json.loads(out.out)
    assert list(_schema_validator().iter_errors(snap)) == []
    assert [a["name"] for a in snap["accounts"]] == ["cliente", "personal"]
    assert [m["title"] for m in snap["meetings"]] == ["Retro"]
    assert snap["meetings"][0]["join_url"] == "https://meet.example/x"
    assert snap["refresh_seconds"] == 15
    assert out.err == ""
    after = sorted(p.name for p in tmp_path.rglob("*") if not p.name.startswith("c.db-"))
    assert after == [n for n in before if not n.startswith("c.db-")]
    assert not (db.parent / "snapshot.json").exists()


def test_s6_1_mismo_formato_que_el_archivo_publicado(tmp_path, capsys):
    from calendar_tool.snapshot import write_snapshot

    cfg, db = _snapshot_setup(tmp_path)
    cli.main(["snapshot", "--config", str(cfg), "--db", str(db)])
    printed = capsys.readouterr().out
    target = tmp_path / "out.json"
    write_snapshot(target, json.loads(printed))
    assert target.read_text(encoding="utf-8") == printed


def test_s6_2_canales_en_unknown_sin_intentos(tmp_path, capsys):
    cfg, db = _snapshot_setup(tmp_path)
    cfg.write_text(
        cfg.read_text(encoding="utf-8") + '[notify.ntfy]\ntopic = "cal-7f3k9q2m8x1v4b6n0zt"\n',
        encoding="utf-8",
    )
    cli.main(["snapshot", "--config", str(cfg), "--db", str(db)])
    snap = json.loads(capsys.readouterr().out)
    assert snap["channels"] == [
        {"name": n, "status": "unknown", "last_ok": None, "last_error": None, "error_since": None}
        for n in ("macos", "ntfy")
    ]


def test_s6_1_config_invalida_sale_con_2(tmp_path, capsys):
    code = cli.main(
        ["snapshot", "--config", str(tmp_path / "no.toml"), "--db", str(tmp_path / "c.db")]
    )
    out = capsys.readouterr()
    assert code == 2
    assert out.out == ""
    assert out.err.startswith("Error de configuración: No se encontró el archivo de configuración")
    assert not (tmp_path / "c.db").exists()


def test_s6_1_sin_base_imprime_instantanea_vacia_sin_crearla(tmp_path, capsys):
    cfg = _config(tmp_path)
    assert cli.main(["snapshot", "--config", str(cfg), "--db", str(tmp_path / "x" / "c.db")]) == 0
    snap = json.loads(capsys.readouterr().out)
    assert snap["meetings"] == []
    assert {a["status"] for a in snap["accounts"]} == {"stale"}
    assert not (tmp_path / "x").exists()


def test_s6_3_sync_y_sin_subcomando_siguen_despachandose_igual(monkeypatch):
    import calendar_tool.sync as sync_mod

    seen = []
    monkeypatch.setattr(sync_mod, "main", lambda argv: seen.append(argv) or 7)
    assert cli.main(["sync", "--config", "x.toml"]) == 7
    assert seen == [["--config", "x.toml"]]

    ran = []
    monkeypatch.setattr(cli, "run", lambda args: ran.append(args) or 0)
    assert cli.main(["--config", "x.toml", "--range", "month"]) == 0
    assert ran[0].range == "month" and ran[0].config == "x.toml"


def test_s6_ayuda_menciona_el_subcomando_snapshot():
    assert "calendar-tool snapshot" in cli.build_parser().format_help()
