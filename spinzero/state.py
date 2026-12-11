"""Shared application state.

Network clients and the input task write here; the UI only reads. Every write
goes through :meth:`AppState.update` (or :meth:`AppState.touch`), which bumps a
version number and wakes the render loop, so nothing is drawn unless something
changed.

Two sources feed it: Sendspin (this device as a speaker: audio, now playing,
its own volume) and the Music Assistant API (login and connection state now;
rooms, library, queues and sound settings later).
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from PIL import Image

View = Literal["now"]
MAStatus = Literal["starting", "waiting", "connected", "pairing", "offline", "error"]
APIStatus = Literal["off", "connecting", "login", "connected", "offline", "error"]
Playback = Literal["playing", "paused", "stopped"]
Repeat = Literal["off", "one", "all"]

VIEWS: tuple[View, ...] = ("now",)


@dataclass
class LoginForm:
    """The Music Assistant login screen: three fields, typed on the keyboard."""

    server: str = ""
    username: str = ""
    password: str = ""
    focus: int = 1  # 0 server, 1 username, 2 password
    error: str | None = None
    busy: bool = False
    ask_server: bool = False  # show the server field (it could not be found by itself)
    dismissed: bool = False  # Esc: not now; Ctrl+R shows it again

    FIELDS = ("server", "username", "password")

    @property
    def first_field(self) -> int:
        return 0 if self.ask_server else 1

    LAST = 2  # the password field

    def move_focus(self, step: int) -> None:
        """Tab/Down (+1) and Up (-1), wrapping over the visible fields."""
        first = self.first_field
        self.focus = first + (self.focus - first + step) % (self.LAST + 1 - first)

    def first_empty(self) -> int | None:
        return next((i for i in range(self.first_field, self.LAST + 1) if not self.value(i).strip()), None)

    def hide_server(self) -> None:
        """The server is known again: drop the server row and keep focus on a visible field."""
        self.ask_server = False
        self.focus = max(self.focus, 1)

    def show_server(self) -> None:
        self.ask_server, self.focus = True, 0

    def value(self, index: int) -> str:
        return getattr(self, self.FIELDS[index])

    def set_value(self, index: int, text: str) -> None:
        setattr(self, self.FIELDS[index], text)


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
    self_player_id: str | None = None  # our Sendspin client id = our Music Assistant player id
    server_host: str | None = None  # Music Assistant host, learned from the Sendspin connection

    # Music Assistant API (the remote side)
    api_status: APIStatus = "off"
    api_error: str | None = None
    login: LoginForm = field(default_factory=LoginForm)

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
    def login_open(self) -> bool:
        """Whether the login screen covers the current screen."""
        return self.api_status == "login" and not self.login.dismissed


def format_time(ms: int) -> str:
    """1:42, or 1:02:03 past an hour."""
    total = max(0, ms // 1000)
    hours, rest = divmod(total, 3600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"
