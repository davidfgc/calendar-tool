"""Tests de la instantánea (contrato v1): esquema, fixtures y construcción pura."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from importlib import resources
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from calendar_tool.config import WatchConfig
from calendar_tool.consolidate import dedupe
from calendar_tool.models import CalendarEvent
from calendar_tool.snapshot import build_snapshot
from calendar_tool.store import SyncStatus
from calendar_tool.watch import ChannelHealth

FIXTURES = Path(__file__).parent / "fixtures" / "snapshot"
NOW = datetime(2026, 12, 8, 14, 3, 15, tzinfo=UTC)
CFG = WatchConfig(reminders=(1, 5, 5), stale_after_minutes=15)

ROOT_KEYS = {
    "schema",
    "version",
    "generated_at",
    "refresh_seconds",
    "timezone",
    "reminders_minutes",
    "accounts",
    "meetings",
    "channels",
}
ACCOUNT_KEYS = {"name", "status", "last_success", "last_error"}
MEETING_KEYS = {"id", "title", "start", "end", "accounts", "join_url", "busy"}
CHANNEL_KEYS = {"name", "status", "last_ok", "last_error", "error_since"}


def _schema():
    text = resources.files("calendar_tool").joinpath("schemas/snapshot-v1.schema.json")
    return json.loads(text.read_text(encoding="utf-8"))


def _validator():
    return Draft202012Validator(_schema())


def _load(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _event(account="work", eid="e1", start=None, **kw):
    start = start or NOW + timedelta(hours=1)
    base = dict(
        account=account,
        calendar_id="primary",
        event_id=eid,
        title="Retro",
        start=start,
        end=start + timedelta(hours=1),
        ical_uid=f"uid-{eid}",
    )
    base.update(kw)
    return CalendarEvent(**base)


def _build(events=(), statuses=(), accounts=("work",), cfg=CFG, now=NOW, channels=None, **kw):
    if channels is None:
        channels = ChannelHealth(["macos"])
    args = dict(
        now=now,
        meetings=dedupe(list(events)),
        statuses=list(statuses),
        account_names=list(accounts),
        watch_cfg=cfg,
        refresh_seconds=15,
        timezone="America/Los_Angeles",
        channels=channels,
    )
    args.update(kw)
    return build_snapshot(**args)


# --- S2.1–S2.3: esquema, fixtures, salida real -------------------------------------


def test_s2_1_el_esquema_es_draft_2020_12_valido():
    Draft202012Validator.check_schema(_schema())


@pytest.mark.parametrize("name", ["valid-complete.json", "valid-minimal.json"])
def test_s2_2_fixtures_validos_pasan(name):
    assert list(_validator().iter_errors(_load(name))) == []


@pytest.mark.parametrize("path", sorted(FIXTURES.glob("invalid-I*.json")), ids=lambda p: p.stem)
def test_s2_2_fixtures_invalidos_fallan(path):
    assert list(_validator().iter_errors(json.loads(path.read_text(encoding="utf-8")))) != []


def test_s2_2_hay_siete_invalidos():
    assert len(list(FIXTURES.glob("invalid-I*.json"))) == 7


def test_s2_3_la_salida_real_valida_y_tiene_las_claves_exactas():
    events = [
        _event(),
        _event("zoox", "e2", NOW + timedelta(hours=3), conference_link="https://x.io"),
    ]
    snap = _build(events, accounts=("work", "zoox"))
    assert list(_validator().iter_errors(snap)) == []
    assert set(snap) == ROOT_KEYS
    assert all(set(a) == ACCOUNT_KEYS for a in snap["accounts"])
    assert all(set(m) == MEETING_KEYS for m in snap["meetings"])
    assert all(set(c) == CHANNEL_KEYS for c in snap["channels"])
    assert snap["schema"] == "calendar-tool.snapshot" and snap["version"] == 1


def test_s2_3_sin_recordatorios_la_clave_no_existe():
    snap = _build(cfg=WatchConfig(reminders=()))
    assert set(snap) == ROOT_KEYS - {"reminders_minutes"}
    assert list(_validator().iter_errors(snap)) == []


def test_s2_3_timezone_null_valida():
    snap = _build(timezone=None)
    assert snap["timezone"] is None
    assert list(_validator().iter_errors(snap)) == []


# --- S1.7–S1.9: cuentas -------------------------------------------------------------


def _status(account, success=None, error=None):
    return SyncStatus(account, success, success, error)


def test_s1_7_una_entrada_por_cuenta_configurada_ordenada_por_nombre():
    statuses = [_status("b", NOW), _status("a", NOW), _status("fuera", NOW)]
    snap = _build(statuses=statuses, accounts=("b", "c", "a"))
    assert [a["name"] for a in snap["accounts"]] == ["a", "b", "c"]


def test_s1_8_estado_en_los_limites_del_umbral():
    limit = NOW - timedelta(minutes=15)
    ok = _build(statuses=[_status("work", limit)])["accounts"][0]
    assert ok["status"] == "ok" and ok["last_success"] == "2026-12-08T13:48:15Z"
    late = _build(statuses=[_status("work", limit - timedelta(seconds=1), "boom")])
    assert late["accounts"][0]["status"] == "error"
    late = _build(statuses=[_status("work", limit - timedelta(seconds=1))])
    assert late["accounts"][0]["status"] == "stale"


def test_s1_8_ok_aunque_haya_error_si_el_exito_es_reciente():
    row = _build(statuses=[_status("work", NOW, "viejo")])["accounts"][0]
    assert (row["status"], row["last_error"]) == ("ok", "viejo")


def test_s1_8_nunca_sincronizada_con_error_y_sin_registro():
    err = SyncStatus("work", NOW, None, "invalid_grant")
    row = _build(statuses=[err])["accounts"][0]
    assert (row["status"], row["last_success"], row["last_error"]) == (
        "error",
        None,
        "invalid_grant",
    )
    row = _build(statuses=[])["accounts"][0]
    assert row == {"name": "work", "status": "stale", "last_success": None, "last_error": None}


def test_s1_9_last_error_se_recorta_como_las_alertas():
    from calendar_tool.alerts import _MAX_ERROR

    long = "x" * 500
    err = _build(statuses=[SyncStatus("work", NOW, None, long)])["accounts"][0]["last_error"]
    assert err == "x" * _MAX_ERROR + "…"
    exact = "y" * _MAX_ERROR
    got = _build(statuses=[SyncStatus("work", NOW, None, exact)])["accounts"][0]["last_error"]
    assert got == exact


# --- S1.10–S1.14: reuniones ---------------------------------------------------------


def test_s1_10_excluye_todo_el_dia_tipos_y_rechazadas_y_deduplica():
    events = [
        _event(eid="ok"),
        _event(eid="allday", all_day=True),
        _event(eid="wl", event_type="workingLocation"),
        _event(eid="ooo", event_type="outOfOffice"),
        _event(eid="dec", response_status="declined"),
        # misma reunión en dos cuentas → una sola
        _event("a", "d1", NOW + timedelta(hours=5), ical_uid="dup"),
        _event("b", "d2", NOW + timedelta(hours=5), ical_uid="dup"),
    ]
    snap = _build(events, accounts=("a", "b", "work"))
    assert [m["id"] for m in snap["meetings"]] == [
        f"uid-ok@{int((NOW + timedelta(hours=1)).timestamp())}",
        f"dup@{int((NOW + timedelta(hours=5)).timestamp())}",
    ]


def test_s1_10_cubre_solo_lo_que_se_le_pasa_y_excluye_lo_terminado():
    ended = _event(eid="past", start=NOW - timedelta(hours=2))  # termina hace 1 h
    ends_now = _event(eid="edge", start=NOW - timedelta(hours=1))  # end == now: fuera
    assert _build([ended, ends_now])["meetings"] == []


def test_s1_11_orden_por_inicio_fin_y_titulo_sin_mayusculas():
    t = NOW + timedelta(hours=2)
    events = [
        _event(eid="1", start=t + timedelta(hours=1), title="A"),
        _event(eid="2", start=t, title="b", end=t + timedelta(hours=2)),
        _event(eid="3", start=t, title="Z", end=t + timedelta(hours=1)),
        _event(eid="4", start=t, title="C", end=t + timedelta(hours=2)),
    ]
    snap = _build(events)
    assert [m["title"] for m in snap["meetings"]] == ["Z", "b", "C", "A"]


def test_s1_12_incluye_en_curso_y_disponible():
    running = _event(eid="run", start=NOW - timedelta(minutes=10))
    free = _event(eid="free", transparency="transparent")
    by_title = {m["id"]: m for m in _build([running, free])["meetings"]}
    assert {m["busy"] for m in by_title.values()} == {True, False}
    assert len(by_title) == 2


def test_s1_13_id_cuentas_ordenadas_sin_repetidos_y_al_menos_una():
    events = [_event(a, a, ical_uid="same") for a in ("zoox", "baires", "work", "work")]
    (meeting,) = _build(events, accounts=("baires", "work", "zoox"))["meetings"]
    assert meeting["accounts"] == ["baires", "work", "zoox"]
    assert meeting["id"] == f"same@{int((NOW + timedelta(hours=1)).timestamp())}"
    assert len(_build([_event()])["meetings"][0]["accounts"]) >= 1


@pytest.mark.parametrize(
    ("link", "expected"),
    [
        ("https://meet.google.com/abc", "https://meet.google.com/abc"),
        ("http://meet.google.com/abc", None),
        ("javascript:alert(1)", None),
        ("", None),
    ],
)
def test_s1_14_join_url_solo_https(link, expected):
    (meeting,) = _build([_event(conference_link=link)])["meetings"]
    assert meeting["join_url"] == expected


# --- S1.15: fechas, intervalo, zona y recordatorios ---------------------------------


def test_s1_15_fechas_utc_con_z_aunque_el_reloj_use_otra_zona():
    from zoneinfo import ZoneInfo

    la = ZoneInfo("America/Los_Angeles")
    now = datetime(2026, 12, 8, 6, 3, 15, 999999, tzinfo=la)  # = 14:03:15 UTC
    start = datetime(2026, 12, 8, 7, 0, tzinfo=la)
    snap = _build([_event(start=start)], now=now)
    assert snap["generated_at"] == "2026-12-08T14:03:15Z"
    assert (snap["meetings"][0]["start"], snap["meetings"][0]["end"]) == (
        "2026-12-08T15:00:00Z",
        "2026-12-08T16:00:00Z",
    )


def test_s1_15_refresh_timezone_y_recordatorios_descendentes_unicos():
    snap = _build(
        refresh_seconds=30, timezone="Europe/Madrid", cfg=WatchConfig(reminders=(1, 15, 5, 5))
    )
    assert snap["refresh_seconds"] == 30
    assert snap["timezone"] == "Europe/Madrid"
    assert snap["reminders_minutes"] == [15, 5, 1]


def test_s1_15_canales_desde_channel_health_serializados():
    health = ChannelHealth(["macos", "ntfy"])
    health.record_ok("macos", NOW)
    health.record_error("ntfy", RuntimeError("502"), NOW - timedelta(minutes=4))
    assert _build(channels=health)["channels"] == [
        {
            "name": "macos",
            "status": "ok",
            "last_ok": "2026-12-08T14:03:15Z",
            "last_error": None,
            "error_since": None,
        },
        {
            "name": "ntfy",
            "status": "error",
            "last_ok": None,
            "last_error": "502",
            "error_since": "2026-12-08T13:59:15Z",
        },
    ]


def test_helper_desde_el_store(tmp_path):
    from calendar_tool.snapshot import snapshot_from_store
    from calendar_tool.store import Store

    store = Store(tmp_path / "c.db")
    store.replace_account_events("work", [_event()], synced_at=NOW)
    snap = snapshot_from_store(
        store,
        now=NOW,
        account_names=["work"],
        watch_cfg=CFG,
        refresh_seconds=15,
        timezone=None,
        channels=ChannelHealth(["macos"]),
    )
    assert [m["title"] for m in snap["meetings"]] == ["Retro"]
    assert snap["accounts"][0]["status"] == "ok"
    assert list(_validator().iter_errors(snap)) == []


# --- escritura atómica (S1.1) y constante compartida --------------------------------


def test_lookahead_tiene_una_sola_definicion():
    from calendar_tool import snapshot, watch

    assert watch.LOOKAHEAD is snapshot.LOOKAHEAD == timedelta(hours=48)


def test_s1_1_escribe_json_con_permisos_600_y_sin_temporales(tmp_path):
    from calendar_tool.snapshot import write_snapshot

    target = tmp_path / "snapshot.json"
    write_snapshot(target, {"a": 1})
    assert json.loads(target.read_text(encoding="utf-8")) == {"a": 1}
    assert target.stat().st_mode & 0o777 == 0o600
    assert [p.name for p in tmp_path.iterdir()] == ["snapshot.json"]
    write_snapshot(target, {"a": 2})  # sustituye y mantiene permisos
    assert json.loads(target.read_text(encoding="utf-8")) == {"a": 2}
    assert target.stat().st_mode & 0o777 == 0o600


def test_s1_1_un_fallo_antes_de_replace_conserva_el_anterior_sin_temporales(tmp_path, monkeypatch):
    import os

    from calendar_tool.snapshot import write_snapshot

    target = tmp_path / "snapshot.json"
    write_snapshot(target, {"a": 1})
    before = target.read_bytes()

    def boom(src, dst):
        raise OSError("disco lleno")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="disco lleno"):
        write_snapshot(target, {"a": 2})
    assert target.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == ["snapshot.json"]


def test_s1_1_el_temporal_nace_con_permisos_600(tmp_path, monkeypatch):
    import os

    from calendar_tool.snapshot import write_snapshot

    seen = []
    real = os.replace

    def spy(src, dst):
        seen.append(os.stat(src).st_mode & 0o777)
        real(src, dst)

    monkeypatch.setattr(os, "replace", spy)
    write_snapshot(tmp_path / "s.json", {})
    assert seen == [0o600]


def test_s1_1_crea_el_directorio_si_falta(tmp_path):
    from calendar_tool.snapshot import write_snapshot

    write_snapshot(tmp_path / "a" / "b" / "s.json", {})
    assert (tmp_path / "a" / "b" / "s.json").is_file()
