"""Load and validate ``config.yaml``.

The config lives at ``~/.config/SpinZero/config.yaml`` (the CardputerZero app
guideline location). On first run it is created from the bundled example with
mode 0600, because it holds the Home Assistant token.
"""

from __future__ import annotations

import logging
import os
import shutil
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

from .state import entity_domain

logger = logging.getLogger(__name__)

APP_DIR_NAME = "SpinZero"
DEFAULT_CONFIG_PATH = Path.home() / ".config" / APP_DIR_NAME / "config.yaml"
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / APP_DIR_NAME
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / APP_DIR_NAME
EXAMPLE_CONFIG = Path(__file__).parent / "config.example.yaml"

HA_ACTIONS = {"toggle", "turn_on", "turn_off", "press", "run", "media_play_pause"}
HA_ICONS = {"bulb", "fan", "power", "scene", "script", "button", "tv"}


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
class HAEntityConfig:
    entity_id: str
    name: str | None = None
    action: str | None = None
    icon: str | None = None

    @property
    def domain(self) -> str:
        return entity_domain(self.entity_id)


@dataclass(frozen=True)
class HomeAssistantConfig:
    url: str = ""
    token: str = ""
    verify_ssl: bool = True
    entities: tuple[HAEntityConfig, ...] = ()

    @property
    def enabled(self) -> bool:
        return bool(self.url and self.token)


@dataclass(frozen=True)
class UIConfig:
    fps_active: int = 20
    fps_idle: int = 2
    dim_after_s: int = 30
    dim_level: int = 15
    seek_step_s: int = 10
    volume_step: int = 5


@dataclass(frozen=True)
class LoggingConfig:
    level: str = "INFO"
    file: str | None = str(STATE_DIR / "spinzero.log")


@dataclass(frozen=True)
class Config:
    sendspin: SendspinConfig = field(default_factory=SendspinConfig)
    home_assistant: HomeAssistantConfig = field(default_factory=HomeAssistantConfig)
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


def _parse_entities(raw: Any) -> tuple[HAEntityConfig, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ConfigError("home_assistant.entities", "MUST BE A LIST")
    out: list[HAEntityConfig] = []
    for i, item in enumerate(raw):
        where = f"home_assistant.entities[{i}]"
        if isinstance(item, str):
            item = {"entity_id": item}
        if not isinstance(item, dict):
            raise ConfigError(where, "MUST BE AN ENTITY ID OR A SECTION")
        entity_id = str(item.get("entity_id", "")).strip()
        if "." not in entity_id:
            raise ConfigError(f"{where}.entity_id", "LIKE light.kitchen")
        action = item.get("action")
        if action is not None and action not in HA_ACTIONS:
            raise ConfigError(f"{where}.action", "UNKNOWN ACTION")
        icon = item.get("icon")
        if icon is not None and icon not in HA_ICONS:
            raise ConfigError(f"{where}.icon", "UNKNOWN ICON")
        name = item.get("name")
        out.append(
            HAEntityConfig(
                entity_id=entity_id,
                name=str(name) if name is not None else None,
                action=action,
                icon=icon,
            )
        )
    return tuple(out)


def _parse_ha(d: dict[str, Any]) -> HomeAssistantConfig:
    w = "home_assistant"
    url = (_str(d, "url", w, "") or "").strip().rstrip("/")
    token = os.environ.get("SPINZERO_HA_TOKEN") or (_str(d, "token", w, "") or "").strip()
    if url and urlparse(url).scheme not in ("http", "https"):
        raise ConfigError(f"{w}.url", "NEEDS http:// OR https://")
    return HomeAssistantConfig(
        url=url,
        token=token,
        verify_ssl=_bool(d, "verify_ssl", w, True),
        entities=_parse_entities(d.get("entities")),
    )


def _parse_ui(d: dict[str, Any]) -> UIConfig:
    w = "ui"
    return UIConfig(
        fps_active=_int(d, "fps_active", w, 20, 1, 30),
        fps_idle=_int(d, "fps_idle", w, 2, 1, 30),
        dim_after_s=_int(d, "dim_after_s", w, 30, 0, 86400),
        dim_level=_int(d, "dim_level", w, 15, 0, 100),
        seek_step_s=_int(d, "seek_step_s", w, 10, 1, 600),
        volume_step=_int(d, "volume_step", w, 5, 1, 50),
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
    return Config(
        sendspin=_parse_sendspin(_section(raw, "sendspin")),
        home_assistant=_parse_ha(_section(raw, "home_assistant")),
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
