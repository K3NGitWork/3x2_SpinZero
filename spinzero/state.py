"""Shared application state.

Network clients and the input task write here; the UI only reads. Every write
goes through :meth:`AppState.update` (or :meth:`AppState.touch`), which bumps a
version number and wakes the render loop, so nothing is drawn unless something
changed.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from PIL import Image

View = Literal["now", "ha"]
MAStatus = Literal["starting", "waiting", "connected", "pairing", "offline", "error"]
HAStatus = Literal["disabled", "connecting", "connected", "auth_failed", "offline"]
Playback = Literal["playing", "paused", "stopped"]
Repeat = Literal["off", "one", "all"]

VIEWS: tuple[View, ...] = ("now", "ha")
HA_COLUMNS = 3
HA_PAGE_SIZE = HA_COLUMNS * 3

# Domains whose entities have no on/off state: running them is a one-shot action.
MOMENTARY_DOMAINS = frozenset({"scene", "script", "button", "input_button"})


def entity_domain(entity_id: str) -> str:
    """``light.kitchen`` -> ``light``."""
    return entity_id.split(".", 1)[0]


def entity_slug(entity_id: str) -> str:
    """``light.kitchen_main`` -> ``kitchen main`` (fallback display name)."""
    return entity_id.split(".", 1)[-1].replace("_", " ")


@dataclass
class HAEntity:
    """One configured Home Assistant entity, as the UI shows it."""

    entity_id: str
    name: str
    icon: str
    action: str
    state: str = "unknown"
    attributes: dict[str, Any] = field(default_factory=dict)

    @property
    def domain(self) -> str:
        return entity_domain(self.entity_id)

    @property
    def available(self) -> bool:
        return self.state not in ("unavailable", "unknown")

    @property
    def is_on(self) -> bool:
        return self.state in ("on", "open", "playing", "home", "unlocked")

    @property
    def label(self) -> str:
        """Short status text for the grid cell."""
        if not self.available:
            return "UNAVAILABLE"
        domain = self.domain
        if domain == "scene":
            return "SCENE"
        if domain == "script":
            return "RUNNING" if self.state == "on" else "SCRIPT"
        if domain in ("button", "input_button"):
            return "BUTTON"
        if domain == "light" and self.state == "on":
            brightness = self.attributes.get("brightness")
            if isinstance(brightness, (int, float)):
                return f"ON · {round(brightness / 255 * 100)}%"
        if domain == "fan" and self.state == "on":
            pct = self.attributes.get("percentage")
            if isinstance(pct, (int, float)) and pct:
                return f"ON · {round(pct)}%"
        return self.state.replace("_", " ").upper()

    @property
    def lit(self) -> bool:
        """Whether the cell draws bright (active) or dim."""
        if not self.available:
            return False
        if self.domain in MOMENTARY_DOMAINS:
            return True
        return self.is_on


@dataclass
class AppState:
    # navigation
    view: View = "now"
    help_open: bool = False
    dimmed: bool = False

    # Music Assistant / Sendspin
    player_name: str = "SpinZero"
    ma_status: MAStatus = "starting"
    ma_error: str | None = None
    pairing_code: str | None = None
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    artwork: Image.Image | None = None
    artwork_version: int = 0
    playback: Playback = "stopped"
    progress_ms: int = 0
    duration_ms: int = 0
    playback_speed: float = 0.0  # 1.0 = normal; 0 = not advancing
    progress_at: float = 0.0  # time.monotonic() when progress_ms was valid
    volume: int = 0
    muted: bool = False
    shuffle: bool = False
    repeat: Repeat = "off"
    group_name: str | None = None
    last_track: str | None = None  # "Title · Artist" of the last track, for the idle screen
    has_controller_state: bool = False

    # Home Assistant
    ha_status: HAStatus = "disabled"
    ha_entities: list[HAEntity] = field(default_factory=list)
    ha_selected: int = 0
    ha_pending: dict[str, float] = field(default_factory=dict)  # entity_id -> monotonic send time

    # device
    wifi: bool | None = None  # None = unknown, False = no network link
    headphones: bool = False
    battery_pct: int | None = None
    charging: bool = False

    # change tracking (not drawn)
    version: int = 0
    _event: asyncio.Event | None = field(default=None, repr=False)

    # -- change notification ------------------------------------------------

    def bind_loop(self) -> None:
        """Create the change event on the running loop."""
        self._event = asyncio.Event()

    def update(self, **changes: Any) -> bool:
        """Set fields; wake the UI only if a value actually changed."""
        changed = False
        for key, value in changes.items():
            if not hasattr(self, key) or key.startswith("_"):
                raise AttributeError(key)
            if getattr(self, key) != value:
                setattr(self, key, value)
                changed = True
        if changed:
            self.touch()
        return changed

    def touch(self) -> None:
        """Mark state as changed (for in-place mutations of lists and dicts)."""
        self.version += 1
        if self._event is not None:
            self._event.set()

    async def wait_changed(self, timeout: float | None) -> None:
        """Wait until something changes, or the timeout runs out."""
        assert self._event is not None
        try:
            await asyncio.wait_for(self._event.wait(), timeout)
        except TimeoutError:
            pass
        self._event.clear()

    # -- derived values ----------------------------------------------------

    def position_ms(self, now: float | None = None) -> int:
        """Track position extrapolated from the last progress update."""
        now = time.monotonic() if now is None else now
        pos = self.progress_ms
        if self.playback == "playing" and self.playback_speed > 0:
            pos += int((now - self.progress_at) * 1000 * self.playback_speed)
        if self.duration_ms > 0:
            pos = min(pos, self.duration_ms)
        return max(0, pos)

    @property
    def has_track(self) -> bool:
        return bool(self.title)

    @property
    def ha_pages(self) -> int:
        return max(1, -(-len(self.ha_entities) // HA_PAGE_SIZE))

    @property
    def ha_page(self) -> int:
        return self.ha_selected // HA_PAGE_SIZE

    def selected_entity(self) -> HAEntity | None:
        if 0 <= self.ha_selected < len(self.ha_entities):
            return self.ha_entities[self.ha_selected]
        return None


def format_time(ms: int) -> str:
    """1:42, or 1:02:03 past an hour."""
    total = max(0, ms // 1000)
    hours, rest = divmod(total, 3600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"
