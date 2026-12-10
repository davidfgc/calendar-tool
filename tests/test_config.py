"""Tests de la carga y validación de la configuración multi-cuenta."""

from __future__ import annotations

import pytest

from calendar_tool.config import ConfigError, load_config


def write_cfg(tmp_path, text: str):
    path = tmp_path / "accounts.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_carga_minima(tmp_path):
    cfg = write_cfg(
        tmp_path,
        """
[accounts.personal]
credentials_file = "creds.json"
token_file = "tok.json"
""",
    )
    config = load_config(cfg)
    assert len(config.accounts) == 1
    assert config.accounts[0].name == "personal"
    assert config.output_format == "json"


def test_token_por_defecto_si_falta(tmp_path):
    cfg = write_cfg(
        tmp_path,
        """
[accounts.personal]
credentials_file = "creds.json"
""",
    )
    config = load_config(cfg)
    assert config.accounts[0].token_file is not None
    assert "personal" in config.accounts[0].token_file


def test_archivo_inexistente(tmp_path):
    with pytest.raises(ConfigError):
        load_config(tmp_path / "nope.toml")


def test_cuenta_sin_credenciales(tmp_path):
    cfg = write_cfg(tmp_path, "[accounts.personal]\n")
    with pytest.raises(ConfigError):
        load_config(cfg)


def test_sin_cuentas(tmp_path):
    cfg = write_cfg(tmp_path, 'output_format = "json"\n')
    with pytest.raises(ConfigError):
        load_config(cfg)


def test_formato_invalido(tmp_path):
    cfg = write_cfg(
        tmp_path,
        """
output_format = "xml"
[accounts.personal]
credentials_file = "creds.json"
""",
    )
    with pytest.raises(ConfigError):
        load_config(cfg)


def test_service_account_valida(tmp_path):
    cfg = write_cfg(
        tmp_path,
        """
[accounts.cliente]
service_account_file = "sa.json"
subject = "me@cliente.com"
""",
    )
    config = load_config(cfg)
    assert config.accounts[0].service_account_file is not None
    assert config.accounts[0].subject == "me@cliente.com"


# --- [export] (S1.3) ---------------------------------------------------------------

_BASE = '[accounts.p]\ncredentials_file = "c.json"\n'


def test_s1_3_export_por_defecto(tmp_path):
    config = load_config(write_cfg(tmp_path, _BASE))
    assert (config.export.enabled, config.export.path) == (True, None)


def test_s1_3_export_ruta_con_tilde_expandida(tmp_path):
    from pathlib import Path

    config = load_config(write_cfg(tmp_path, _BASE + '[export]\nsnapshot = "~/out/s.json"\n'))
    assert config.export.enabled is True
    assert config.export.path == str(Path("~/out/s.json").expanduser())


def test_s1_3_export_false_desactiva(tmp_path):
    config = load_config(write_cfg(tmp_path, _BASE + "[export]\nsnapshot = false\n"))
    assert config.export.enabled is False


@pytest.mark.parametrize(
    "line", ["snapshot = true", "snapshot = 5", 'snapshot = ""', "snapshot = []"]
)
def test_s1_3_export_tipo_invalido(tmp_path, line):
    with pytest.raises(ConfigError, match="export.snapshot debe ser una ruta"):
        load_config(write_cfg(tmp_path, _BASE + f"[export]\n{line}\n"))


def test_s1_3_export_debe_ser_tabla(tmp_path):
    with pytest.raises(ConfigError, match=r"\[export\] debe ser una tabla"):
        load_config(write_cfg(tmp_path, 'export = "x"\n' + _BASE))
