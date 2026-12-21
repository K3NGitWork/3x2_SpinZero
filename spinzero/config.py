"""Load and validate ``config.yaml``.

The config lives at ``~/.config/SpinZero/config.yaml`` (the CardputerZero app
guideline location). On first run it is created from the bundled example with
mode 0600, because it can hold the Music Assistant login.
"""

from __future__ import annotations

import logging
import os
import shutil
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

import yaml

logger = logging.getLogger(__name__)

APP_DIR_NAME = "SpinZero"
DEFAULT_CONFIG_PATH = Path.home() / ".config" / APP_DIR_NAME / "config.yaml"
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / APP_DIR_NAME
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / APP_DIR_NAME
EXAMPLE_CONFIG = Path(__file__).parent / "config.example.yaml"



class ConfigError(Exception):
    """A config problem the UI can show: which field, and what is wrong."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(f"{field}: {message}")
        self.field = field
        self.message = message


@dataclass(frozen=True)
class SendspinConfig:
    player_name: str = "SpinZero"
    mode: str = "listen"  # listen: Music Assistant connects to us via mDNS; connect: we dial server_url
    server_url: str | None = None
    listen_port: int = 8928
    audio_device: str = "default"
    output_delay_ms: float = 0.0
    initial_volume: int = 60


@dataclass(frozen=True)
class MusicAssistantConfig:
    """How to reach the Music Assistant API (players, library, queue, sound).

    Every field is optional: the server is found through the Sendspin
    connection and the login can be typed on the device. Values here win.
    """

    url: str = ""  # http://192.168.1.10:8095
    token: str = ""  # long-lived token from Music Assistant > profile
    username: str = ""
    password: str = ""
    verify_ssl: bool = True

    @property
    def has_login(self) -> bool:
        return bool(self.token or (self.username and self.password))


@dataclass(frozen=True)
class UIConfig:
    fps_active: int = 20
    fps_idle: int = 2
    dim_after_s: int = 30
    dim_level: int = 15
    seek_step_s: int = 10
    volume_step: int = 5
    hold_ms: int = 500  # long press of key 5 on list screens


@dataclass(frozen=True)
class LoggingConfig:
    level: str = "INFO"
    file: str | None = str(STATE_DIR / "spinzero.log")


@dataclass(frozen=True)
class Config:
    sendspin: SendspinConfig = field(default_factory=SendspinConfig)
    music_assistant: MusicAssistantConfig = field(default_factory=MusicAssistantConfig)
    ui: UIConfig = field(default_factory=UIConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    path: Path | None = None


# ---------------------------------------------------------------------------
# helpers


def _section(raw: dict[str, Any], name: str) -> dict[str, Any]:
    value = raw.get(name) or {}
    if not isinstance(value, dict):
        raise ConfigError(name, "MUST BE A SECTION")
    return value


def _str(d: dict[str, Any], key: str, where: str, default: str | None) -> str | None:
    value = d.get(key, default)
    if value is None:
        return None
    if not isinstance(value, (str, int, float)):
        raise ConfigError(f"{where}.{key}", "MUST BE TEXT")
    return str(value)


def _int(d: dict[str, Any], key: str, where: str, default: int, lo: int, hi: int) -> int:
    value = d.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{where}.{key}", "MUST BE A NUMBER")
    if not lo <= value <= hi:
        raise ConfigError(f"{where}.{key}", f"MUST BE {lo} TO {hi}")
    return int(value)


def _bool(d: dict[str, Any], key: str, where: str, default: bool) -> bool:
    value = d.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(f"{where}.{key}", "MUST BE true OR false")
    return value


def _parse_sendspin(d: dict[str, Any]) -> SendspinConfig:
    w = "sendspin"
    mode = _str(d, "mode", w, "listen") or "listen"
    if mode not in ("listen", "connect"):
        raise ConfigError(f"{w}.mode", "MUST BE listen OR connect")
    server_url = _str(d, "server_url", w, None) or None
    if mode == "connect":
        if not server_url:
            raise ConfigError(f"{w}.server_url", "NEEDED WHEN mode IS connect")
        if urlparse(server_url).scheme not in ("ws", "wss"):
            raise ConfigError(f"{w}.server_url", "NEEDS ws:// OR wss://")
    name = (_str(d, "player_name", w, "SpinZero") or "").strip()
    if not name:
        raise ConfigError(f"{w}.player_name", "MUST NOT BE EMPTY")
    delay = d.get("output_delay_ms", 0)
    if isinstance(delay, bool) or not isinstance(delay, (int, float)) or not 0 <= delay <= 5000:
        raise ConfigError(f"{w}.output_delay_ms", "MUST BE 0 TO 5000")
    return SendspinConfig(
        player_name=name,
        mode=mode,
        server_url=server_url,
        listen_port=_int(d, "listen_port", w, 8928, 1, 65535),
        audio_device=_str(d, "audio_device", w, "default") or "default",
        output_delay_ms=float(delay),
        initial_volume=_int(d, "initial_volume", w, 60, 0, 100),
    )


MA_DEFAULT_PORT = 8095


def bracket_ipv6(host: str) -> str:
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def normalize_ma_url(text: str) -> str:
    """``192.168.1.10`` -> ``http://192.168.1.10:8095``. Plain http without a port gets 8095.

    Raises ValueError for an address that cannot be a URL (bad port).
    """
    text = text.strip().rstrip("/")
    if not text:
        return ""
    if "://" not in text:
        if text.count(":") > 1:
            text = bracket_ipv6(text)  # a bare IPv6 address
        text = "http://" + text
    parts = urlparse(text)
    port = parts.port  # raises ValueError for a bad port
    if not parts.hostname:
        raise ValueError("no host")
    if port is None and parts.scheme == "http":
        text = urlunparse(parts._replace(netloc=f"{bracket_ipv6(parts.hostname)}:{MA_DEFAULT_PORT}"))
    return text


def _parse_ma(d: dict[str, Any]) -> MusicAssistantConfig:
    w = "music_assistant"
    url = (_str(d, "url", w, "") or "").strip()
    if url and urlparse(url).scheme not in ("http", "https"):
        raise ConfigError(f"{w}.url", "NEEDS http:// OR https://")
    try:
        url = normalize_ma_url(url)
    except ValueError as exc:
        raise ConfigError(f"{w}.url", "NOT A VALID ADDRESS") from exc
    # A value in the file wins over the environment.
    token = (_str(d, "token", w, "") or "").strip() or os.environ.get("SPINZERO_MA_TOKEN", "").strip()
    username = (_str(d, "username", w, "") or "").strip()
    password = _str(d, "password", w, "") or ""
    if bool(username) != bool(password) and not token:
        raise ConfigError(f"{w}.{'password' if username else 'username'}", "SET BOTH USERNAME AND PASSWORD")
    return MusicAssistantConfig(url=url, token=token, username=username, password=password, verify_ssl=_bool(d, "verify_ssl", w, True))


def _parse_ui(d: dict[str, Any]) -> UIConfig:
    w = "ui"
    return UIConfig(
        fps_active=_int(d, "fps_active", w, 20, 1, 30),
        fps_idle=_int(d, "fps_idle", w, 2, 1, 30),
        dim_after_s=_int(d, "dim_after_s", w, 30, 0, 86400),
        dim_level=_int(d, "dim_level", w, 15, 0, 100),
        seek_step_s=_int(d, "seek_step_s", w, 10, 1, 600),
        volume_step=_int(d, "volume_step", w, 5, 1, 50),
        hold_ms=_int(d, "hold_ms", w, 500, 200, 2000),
    )


def _parse_logging(d: dict[str, Any]) -> LoggingConfig:
    w = "logging"
    level = (_str(d, "level", w, "INFO") or "INFO").upper()
    if level not in ("DEBUG", "INFO", "WARNING", "ERROR"):
        raise ConfigError(f"{w}.level", "DEBUG, INFO, WARNING OR ERROR")
    file = d.get("file", LoggingConfig.file)
    return LoggingConfig(level=level, file=os.path.expanduser(str(file)) if file else None)


def parse_config(raw: Any, path: Path | None = None) -> Config:
    """Turn the YAML document into a validated :class:`Config`."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ConfigError("config.yaml", "MUST BE A YAML MAPPING")
    if "home_assistant" in raw:
        logger.warning("Ignoring the home_assistant section: SpinZero 2 has no Home Assistant screen")
    return Config(
        sendspin=_parse_sendspin(_section(raw, "sendspin")),
        music_assistant=_parse_ma(_section(raw, "music_assistant")),
        ui=_parse_ui(_section(raw, "ui")),
        logging=_parse_logging(_section(raw, "logging")),
        path=path,
    )


def ensure_config_file(path: Path) -> bool:
    """Create the config from the example if it is missing. Returns True if created."""
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(EXAMPLE_CONFIG, path)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    logger.info("Created %s from the example config", path)
    return True


def load_config(path: Path = DEFAULT_CONFIG_PATH, *, create: bool = True) -> Config:
    """Read and validate the config, creating it from the example on first run."""
    if create:
        ensure_config_file(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError("config.yaml", "FILE NOT FOUND") from exc
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        line = getattr(getattr(exc, "problem_mark", None), "line", None)
        where = f"line {line + 1}" if line is not None else "config.yaml"
        raise ConfigError(where, "YAML SYNTAX ERROR") from exc
    return parse_config(raw, path)
