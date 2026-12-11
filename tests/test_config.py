import os
import stat
from pathlib import Path

import pytest
import yaml

from spinzero.config import EXAMPLE_CONFIG, ConfigError, load_config, parse_config


def test_example_config_parses():
    cfg = parse_config(yaml.safe_load(EXAMPLE_CONFIG.read_text()))
    assert cfg.sendspin.player_name == "SpinZero"
    assert cfg.sendspin.mode == "listen"


def test_empty_config_uses_defaults():
    cfg = parse_config(None)
    assert cfg.ui.volume_step == 5


def test_old_home_assistant_section_is_ignored():
    cfg = parse_config({"home_assistant": {"url": "http://ha:8123", "entities": ["light.a"]}})
    assert not hasattr(cfg, "home_assistant")


def test_bad_number_out_of_range():
    with pytest.raises(ConfigError) as err:
        parse_config({"ui": {"dim_level": 500}})
    assert err.value.field.startswith("ui.dim_level")


def test_first_run_creates_private_copy(tmp_path: Path):
    path = tmp_path / "SpinZero" / "config.yaml"
    load_config(path)
    assert path.exists()
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_yaml_syntax_error_reports_line(tmp_path: Path):
    path = tmp_path / "config.yaml"
    path.write_text("ui:\n  fps_idle: [1,\n")
    with pytest.raises(ConfigError) as err:
        load_config(path, create=False)
    assert err.value.message == "YAML SYNTAX ERROR"
