"""Shared application state.

Network clients and the input task write here; the UI only reads. Every write
goes through :meth:`AppState.update` (or :meth:`AppState.touch`), which bumps a
version number and wakes the render loop, so nothing is drawn unless something
changed. One exception: asking :class:`ImageCache` for a cover that is not
there yet queues it for the API task to fetch (the UI asks for what it shows),
and :class:`~spinzero.favorites.FavoriteBook` does the same for favorites.

Two sources feed it: Sendspin (this device as a speaker: audio, now playing,
its own volume) and the Music Assistant API (every player; library, queues and
sound settings). The *active player* decides which one Now Playing and the
transport keys follow.
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from .favorites import FavoriteBook
from .queue import QueueList
from .sound import SoundView

if TYPE_CHECKING:
    from PIL import Image

    from .library import ListPage

View = Literal["now", "queue", "sound", "players", "library"]
MAStatus = Literal["starting", "waiting", "connected", "pairing", "offline", "error"]
APIStatus = Literal["off", "connecting", "login", "connected", "offline", "error"]
Playback = Literal["playing", "paused", "stopped"]
Repeat = Literal["off", "one", "all"]

# Carousel order (wraps): Now Playing is the start screen; Library sits left of it, Queue right.
VIEWS: tuple[View, ...] = ("now", "queue", "sound", "players", "library")
TAB_LABELS: dict[str, str] = {"players": "PLR", "library": "LIB", "now": "NOW", "queue": "QUE", "sound": "SND"}
VIEW_TITLES: dict[str, str] = {"players": "PLAYERS", "library": "LIBRARY", "now": "NOW PLAYING", "queue": "QUEUE", "sound": "SOUND"}
TOAST_S = 2.0
IMAGE_RETRY_S = 30
ART_PX = 120  # covers of other players, fetched from Music Assistant's image proxy
COVER_PX = 24  # Library row covers


def view_step(view: str, step: int) -> View:
    """The screen ``step`` places left (-1) or right (+1) of ``view``, wrapping."""
    i = VIEWS.index(view) if view in VIEWS else VIEWS.index("now")
    return VIEWS[(i + step) % len(VIEWS)]


@dataclass
class Player:
    """One Music Assistant player or group, as Now Playing, routing and the Players screen need it."""

    player_id: str
    name: str
    is_group_player: bool = False  # a dedicated group player (MA "group" type)
    available: bool = True
    powered: bool | None = None  # False = switched off (dimmed on Players)
    playback: Playback = "stopped"
    volume: int | None = None
    muted: bool = False
    group_volume: int | None = None
    group_muted: bool = False
    members: list[str] = field(default_factory=list)  # group members, or players synced to this leader
    protocol_ids: frozenset[str] = frozenset()  # protocol players it wraps (MA's universal player around a Sendspin client)
    synced_to: str | None = None  # the leader this player follows
    queue_id: str | None = None
    queue_index: int | None = None  # the queue's current track (None: nothing loaded)
    queue_size: int = 0  # tracks in the queue
    title: str | None = None
    artist: str | None = None
    image_url: str | None = None
    duration_ms: int = 0
    elapsed_ms: int = 0
    elapsed_at: float = 0.0  # time.monotonic() when elapsed_ms was valid
    shuffle: bool = False
    repeat: Repeat = "off"
    provider: str = ""  # the Music Assistant provider domain the current track plays from
    uri: str = ""  # the current track's Music Assistant uri

    @property
    def queue_key(self) -> str:
        """The id of this player's queue (Music Assistant uses the player id when it names none)."""
        return self.queue_id or self.player_id

    @property
    def is_group(self) -> bool:
        return self.is_group_player or any(m != self.player_id for m in self.members)

    @property
    def uses_group_volume(self) -> bool:
        return self.is_group and self.group_volume is not None

    @property
    def effective_volume(self) -> int:
        return (self.group_volume if self.uses_group_volume else self.volume) or 0

    @property
    def effective_muted(self) -> bool:
        return self.group_muted if self.uses_group_volume else self.muted

    def position_ms(self, now: float | None = None) -> int:
        now = time.monotonic() if now is None else now
        pos = self.elapsed_ms
        if self.playback == "playing":
            pos += int((now - self.elapsed_at) * 1000)
        if self.duration_ms > 0:
            pos = min(pos, self.duration_ms)
        return max(0, pos)

    def set_elapsed(self, ms: int) -> None:
        """Move the play position: ``elapsed_ms`` and ``elapsed_at`` always change together."""
        self.elapsed_ms, self.elapsed_at = ms, time.monotonic()


@dataclass(frozen=True)
class NowPlaying:
    """What Now Playing shows, from Sendspin (this device) or the API (another player)."""

    title: str | None
    artist: str | None
    playback: Playback
    position_ms: int
    duration_ms: int
    volume: int
    muted: bool
    shuffle: bool
    repeat: Repeat
    player: str  # active player label, e.g. "Living room + 2"
    player_icon: str  # speaker | cast | group
    art: Image.Image | None
    art_key: tuple  # changes when the art changes (render caches)
    remote: bool  # another player, controlled over the API
    provider: str = ""  # where the track plays from (filesystem_local, spotify…), "" when unknown
    uri: str = ""  # the track's Music Assistant uri, "" when unknown
    favorite: bool = False


class ImageCache:
    """Small LRU of covers fetched from Music Assistant, keyed by (url, size).

    The UI asks with :meth:`get`; a miss is queued in ``wanted`` and the API
    task fetches it, then calls :meth:`put`.
    """

    def __init__(self, capacity: int = 64) -> None:
        self._images: OrderedDict[tuple[str, int], Image.Image | None] = OrderedDict()
        self.wanted: OrderedDict[tuple[str, int], None] = OrderedDict()
        self._failed: dict[tuple[str, int], float] = {}  # key -> monotonic time of the last failed fetch
        self.capacity = capacity
        self.event = asyncio.Event()

    def get(self, url: str | None, size: int) -> Image.Image | None:
        if not url:
            return None
        key = (url, size)
        if key in self._images:
            self._images.move_to_end(key)
            return self._images[key]
        failed_at = self._failed.get(key)
        if failed_at is not None and time.monotonic() - failed_at < IMAGE_RETRY_S:
            return None
        if key not in self.wanted:
            self.wanted[key] = None
            while len(self.wanted) > 12:
                self.wanted.popitem(last=False)
            self.event.set()
        return None

    def fail(self, url: str, size: int) -> None:
        """A fetch failed: try again after IMAGE_RETRY_S, when the UI asks again."""
        self.wanted.pop((url, size), None)
        self._failed[(url, size)] = time.monotonic()
        if len(self._failed) > 64:
            self._failed.clear()

    def put(self, url: str, size: int, image: Image.Image | None) -> None:
        self._failed.pop((url, size), None)
        self._images[(url, size)] = image
        self._images.move_to_end((url, size))
        self.wanted.pop((url, size), None)
        while len(self._images) > self.capacity:
            self._images.popitem(last=False)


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


def progress(position_ms: int, speed: float | None = None) -> dict[str, Any]:
    """AppState changes for a new track position: ``progress_ms`` and ``progress_at`` always move
    together (and ``playback_speed`` when given), so :meth:`AppState.position_ms` extrapolates
    from the right moment. Use as ``state.update(**progress(pos), ...)``."""
    changes: dict[str, Any] = {"progress_ms": position_ms, "progress_at": time.monotonic()}
    if speed is not None:
        changes["playback_speed"] = speed
    return changes


def clamp_volume(volume: float) -> int:
    """A volume inside 0 to 100."""
    return int(max(0, min(100, volume)))


@dataclass
class AppState:
    # navigation
    view: View = "now"
    help_open: bool = False
    dimmed: bool = False
    toast: str | None = None
    toast_until: float = 0.0
    toast_seconds: float = 0.0  # how long it shows (the line along its bottom runs down)
    toast_problem: bool = False  # a red square instead of the orange one
    toast_key: tuple[str, str] | None = None  # a key that acts on the toast, e.g. ("U", "UNDO")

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
    self_player_id: str | None = None  # our Sendspin client id (MA's protocol player id for us)
    server_host: str | None = None  # Music Assistant host, learned from the Sendspin connection

    # Music Assistant API (the remote side)
    api_status: APIStatus = "off"
    api_error: str | None = None
    login: LoginForm = field(default_factory=LoginForm)
    players: dict[str, Player] = field(default_factory=dict)  # player_id -> Player, from the API
    active_player_id: str | None = None  # None = this device
    players_cursor: str | None = None  # Players screen: key of the selected row
    players_top: int = 0  # Players screen: first row on screen
    players_expanded: set[str] = field(default_factory=set)  # Players screen: groups shown with their members
    library_stack: list[ListPage] = field(default_factory=list)  # Library screen: the drill-down, top level first
    search_text: str = ""
    search_focus: bool = False  # keys type into the search field
    favorites: FavoriteBook = field(default_factory=FavoriteBook, repr=False)  # what Music Assistant says is a favorite
    self_track: tuple[str | None, str] = (None, "")  # this device's track: its title, and its uri from the API
    sound: SoundView = field(default_factory=SoundView)  # Sound screen: the speaker being edited
    queue: QueueList = field(default_factory=QueueList)  # Queue screen: the loaded part of the active player's queue
    images: ImageCache = field(default_factory=ImageCache, repr=False)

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

    def show_toast(self, text: str, seconds: float = TOAST_S, *, problem: bool = False, key: tuple[str, str] | None = None) -> None:
        """A one-line message: done (orange square) or a problem (red square), with an optional key that acts on it."""
        self.update(toast=text, toast_until=time.monotonic() + seconds, toast_seconds=seconds, toast_problem=problem, toast_key=key)

    def toast_text(self, now: float) -> str | None:
        return self.toast if self.toast and now < self.toast_until else None

    @property
    def api_ready(self) -> bool:
        return self.api_status == "connected"

    # -- the active player ---------------------------------------------------

    @property
    def pairing_open(self) -> bool:
        """Music Assistant is pairing and the code is on screen."""
        return self.ma_status == "pairing" and bool(self.pairing_code)

    @property
    def active_is_self(self) -> bool:
        """True when Now Playing and the keys follow this device (Sendspin).

        Another player is only followed while the API is connected and the player is
        known. While the API is down the choice is kept, so it comes back after a
        reconnect if the player is still there (a player that went offline is dropped).
        """
        pid = self.active_player_id
        if pid is None or pid == self.self_ma_player_id:
            return True
        return not self.api_ready or pid not in self.players

    @property
    def active_player(self) -> Player | None:
        """The active player's API data (this device's own entry when it is active and known)."""
        pid = self.active_id
        return self.players.get(pid) if pid else None

    @property
    def active_id(self) -> str | None:
        """The active player's player id: this device's Music Assistant id when it is active."""
        return self.self_ma_player_id if self.active_is_self else self.active_player_id

    def queue_player(self, player_id: str | None) -> Player | None:
        """The player whose queue plays in ``player_id``: its leader's, when it is synced."""
        player = self.players.get(player_id) if player_id else None
        if player is not None and player.synced_to in self.players:
            return self.players[player.synced_to]
        return player

    @property
    def self_ma_player_id(self) -> str | None:
        """This device's Music Assistant player id.

        MA wraps a Sendspin client in a "universal player" with its own id and
        lists the Sendspin client id among its protocols, so look it up there.
        """
        me = self.self_player_id
        if me is None:
            return None
        if me in self.players:
            return me
        return next((pid for pid, player in self.players.items() if me in player.protocol_ids), me)

    def player_label(self, player: Player) -> str:
        """``Kitchen``, or ``Living room + 2`` for a leader with two synced players."""
        others = [m for m in player.members if m != player.player_id and m in self.players]
        if not player.is_group_player and others:
            return f"{player.name} + {len(others)}"
        return player.name

    @property
    def active_label(self) -> str:
        player = self.active_player
        if self.active_is_self:
            if player is not None and player.synced_to in self.players:
                return self.player_label(self.players[player.synced_to])
            return self.player_name
        assert player is not None
        return self.player_label(player)

    @property
    def active_icon(self) -> str:
        player = self.active_player
        if player is not None and (player.is_group or (self.active_is_self and player.synced_to in self.players)):
            return "group"
        return "speaker" if self.active_is_self else "cast"

    def now_playing(self, now: float | None = None) -> NowPlaying:
        if self.active_is_self:
            uri = self.self_uri
            return NowPlaying(
                title=self.title,
                artist=self.artist,
                playback=self.playback,
                position_ms=self.position_ms(now),
                duration_ms=self.duration_ms,
                volume=self.volume,
                muted=self.muted,
                shuffle=self.shuffle,
                repeat=self.repeat,
                player=self.active_label,
                player_icon=self.active_icon,
                art=self.artwork,
                art_key=("self", self.artwork_version),
                remote=False,
                provider=self_player.provider if (self_player := self.players.get(self.self_ma_player_id or "")) and self.title else "",
                uri=uri,
                favorite=bool(self.favorites.get(uri)),
            )
        player = self.active_player
        assert player is not None
        art = self.images.get(player.image_url, ART_PX)
        return NowPlaying(
            title=player.title,
            artist=player.artist,
            playback=player.playback,
            position_ms=player.position_ms(now),
            duration_ms=player.duration_ms,
            volume=player.effective_volume,
            muted=player.effective_muted,
            shuffle=player.shuffle,
            repeat=player.repeat,
            player=self.active_label,
            player_icon=self.active_icon,
            art=art,
            art_key=("player", player.image_url, art is not None),
            remote=True,
            provider=player.provider,
            uri=player.uri,
            favorite=bool(self.favorites.get(player.uri)),
        )

    @property
    def self_uri(self) -> str:
        """The uri of the track playing here. While the API is down, the last one it named, if that still plays."""
        if not self.title:
            return ""
        me = self.players.get(self.self_ma_player_id or "")
        if me is not None:
            return me.uri
        title, uri = self.self_track
        return uri if title == self.title else ""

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
