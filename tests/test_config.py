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


def test_music_assistant_defaults_to_no_login():
    ma = parse_config(None).music_assistant
    assert ma.url == "" and ma.token == "" and not ma.has_login


def test_music_assistant_url_needs_a_scheme():
    with pytest.raises(ConfigError) as err:
        parse_config({"music_assistant": {"url": "192.168.1.10:8095"}})
    assert err.value.field == "music_assistant.url"


def test_music_assistant_needs_both_username_and_password():
    with pytest.raises(ConfigError) as err:
        parse_config({"music_assistant": {"username": "seb"}})
    assert err.value.field == "music_assistant.password"
    ma = parse_config({"music_assistant": {"username": "seb", "password": "pw"}}).music_assistant
    assert ma.has_login


def test_music_assistant_token_env_fills_in_and_file_wins(monkeypatch):
    monkeypatch.setenv("SPINZERO_MA_TOKEN", "env-token")
    assert parse_config(None).music_assistant.token == "env-token"
    assert parse_config({"music_assistant": {"token": "file-token"}}).music_assistant.token == "file-token"


def test_music_assistant_url_gets_the_default_port():
    ma = parse_config({"music_assistant": {"url": "http://192.168.1.10/"}}).music_assistant
    assert ma.url == "http://192.168.1.10:8095"
    assert parse_config({"music_assistant": {"url": "https://ma.example.com"}}).music_assistant.url == "https://ma.example.com"
    with pytest.raises(ConfigError):
        parse_config({"music_assistant": {"url": "http://host:99999"}})


def test_audio_device_index_is_passed_as_text():
    # sendspin's resolve_audio_device takes a numeric string as a PortAudio index
    assert parse_config({"sendspin": {"audio_device": 2}}).sendspin.audio_device == "2"
    assert parse_config({"sendspin": {"audio_device": "plughw:CARD=ES8389Audio"}}).sendspin.audio_device == "plughw:CARD=ES8389Audio"
