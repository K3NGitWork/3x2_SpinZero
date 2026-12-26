"""Stand-in for Music Assistant (``--mock``).

They drive :class:`AppState` exactly like the real clients do, so the whole UI
can be tried on the device or on a desktop without any server.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable

from PIL import Image, ImageDraw

from .control import REPEAT_CYCLE
from .favorites import FAVORITE_CHANGED
from .library import FILTERS, LibItem, album_actions, all_tracks_row
from .queue import QueueRow
from .sound import DSP_CHANGED, SoundSettings
from .state import ART_PX, COVER_PX, AppState, Player, clamp_volume, progress

logger = logging.getLogger(__name__)

MOCK_DELAY_S = 0.05  # how long a mock Music Assistant answer takes

TRACKS = (
    ("Harbour Lights", "Aino Vesala", "Low Tide", 214_000, ((255, 90, 0), (40, 20, 80))),
    ("Slow Motion", "Hollow Pines", "Paper Rooms", 362_000, ((91, 127, 255), (10, 30, 40))),
    ("Velvet", "Tessa Marlow", "Afterglow", 251_000, ((47, 212, 127), (20, 40, 30))),
)

def make_artwork(top: tuple[int, int, int], bottom: tuple[int, int, int], size: int = 128) -> Image.Image:
    """A simple two-tone cover with a ring, so the circle crop is visible."""
    img = Image.new("RGB", (size, size))
    draw = ImageDraw.Draw(img)
    for y in range(size):
        t = y / (size - 1)
        draw.line([(0, y), (size, y)], fill=tuple(round(a + (b - a) * t) for a, b in zip(top, bottom, strict=True)))
    draw.ellipse((size * 0.3, size * 0.3, size * 0.7, size * 0.7), outline=(237, 237, 237), width=max(2, size // 32))
    return img


class MockSendspin:
    """Pretends to be a Music Assistant player with a three-track queue."""

    def __init__(self, state: AppState, *, startup_delay_s: float = 1.5) -> None:
        self._state = state
        self._delay = startup_delay_s
        self._index = 0
        self._pre_mute_volume = 60

    async def run(self) -> None:
        self._state.update(player_name="SpinZero", ma_status="waiting", volume=60)
        await asyncio.sleep(self._delay)
        self._state.update(ma_status="connected", group_name="Living room", shuffle=False, repeat="off")
        self._load(0, playing=True)
        while True:
            await asyncio.sleep(0.5)
            s = self._state
            if s.playback == "playing" and s.duration_ms and s.position_ms() >= s.duration_ms:
                self._advance(1)

    def load_static(self, index: int = 0, *, playing: bool = True, position_ms: int = 62_000) -> None:
        """Set a track without running the loop (screenshots)."""
        self._state.update(ma_status="connected", group_name="Living room", volume=60)
        self._load(index, playing=playing, position_ms=position_ms)

    def _load(self, index: int, *, playing: bool, position_ms: int = 0) -> None:
        self._index = index % len(TRACKS)
        title, artist, album, duration, colors = TRACKS[self._index]
        s = self._state
        s.update(
            title=title,
            artist=artist,
            album=album,
            duration_ms=duration,
            **progress(position_ms, 1.0 if playing else 0.0),
            playback="playing" if playing else "paused",
            artwork=make_artwork(*colors),
            artwork_version=s.artwork_version + 1,
            last_track=f"{title} · {artist}",
        )
        me = s.players.get(MOCK_SELF_ID)
        if me is not None:
            me.uri = track_uri(title)

    def _advance(self, step: int) -> None:
        self._load(self._index + step, playing=self._state.playback == "playing")

    async def shutdown(self) -> None:
        pass

    async def cancel_pairing(self) -> None:
        self._state.update(pairing_code=None, ma_status="waiting")

    def reconnect_now(self) -> None:
        logger.info("mock: reconnect")

    async def play_pause(self) -> None:
        s = self._state
        pos = s.position_ms()
        playing = s.playback != "playing"
        s.update(
            playback="playing" if playing else "paused",
            **progress(pos, 1.0 if playing else 0.0),
        )

    async def next_track(self) -> None:
        self._advance(1)

    async def previous_track(self) -> None:
        if self._state.position_ms() > 3000:
            self._state.update(**progress(0))
        else:
            self._advance(-1)

    async def change_volume(self, delta: int) -> None:
        self._state.update(volume=clamp_volume(self._state.volume + delta), muted=False)

    async def toggle_mute(self) -> None:
        self._state.update(muted=not self._state.muted)

    async def toggle_shuffle(self) -> None:
        self._state.update(shuffle=not self._state.shuffle)

    async def cycle_repeat(self) -> None:
        self._state.update(repeat=REPEAT_CYCLE[self._state.repeat])

    async def seek_relative(self, offset_ms: int) -> None:
        s = self._state
        pos = max(0, min(s.duration_ms, s.position_ms() + offset_ms))
        s.update(**progress(pos))


MOCK_SELF_ID = "spinzero-mock"


def track_uri(title: str | None) -> str:
    return f"mock://track/{title}" if title else ""


MOCK_FAVORITES = (track_uri(TRACKS[0][0]), "mock://artist/Aino Vesala", "mock://album/Low Tide", "mock://playlist/sunday", "mock://radio/harbour")


def mock_players() -> dict[str, Player]:
    """Five players: this device, a playing kitchen, a synced pair, an idle and an offline player."""
    now = time.monotonic()
    title, artist, _album, duration, _colors = TRACKS[1]
    players = [
        Player(MOCK_SELF_ID, "SpinZero", volume=60, queue_id=MOCK_SELF_ID, queue_index=0, queue_size=len(TRACKS), provider="filesystem_local",
             uri=track_uri(TRACKS[0][0])),
        Player("kitchen", "Kitchen", playback="playing", volume=35, queue_id="kitchen", title=title, artist=artist,
             image_url="mock://1", duration_ms=duration, elapsed_ms=95_000, elapsed_at=now, shuffle=True,
             queue_index=KITCHEN_CURRENT, queue_size=KITCHEN_QUEUE_LEN, provider="plex", uri=track_uri(title)),
        Player("living", "Living room", playback="paused", volume=50, group_volume=45, members=["living", "dining"], queue_id="living",
             title=TRACKS[2][0], artist=TRACKS[2][1], image_url="mock://2", duration_ms=TRACKS[2][3], elapsed_ms=30_000, elapsed_at=now,
             provider="spotify", uri=track_uri(TRACKS[2][0])),
        Player("dining", "Dining room", playback="paused", volume=40, synced_to="living"),
        Player("bedroom", "Bedroom", volume=20, powered=False),
        Player("office", "Office", available=False),
    ]
    return {r.player_id: r for r in players}


# The kitchen's queue: 48 tracks, the 12th plays (TRACKS[1], what the kitchen shows on Now Playing).
QUEUE_TITLES = (
    ("Ferry at Six", "Aino Vesala", 252), (TRACKS[1][0], TRACKS[1][1], TRACKS[1][3] // 1000),
    ("Driftwood Hours (Reprise)", "The Marlow Set", 321), ("Low Sun Over Lagos", "Okoro Sunline", 362),
    ("Tidewater", "Tessa Marlow", 214), ("Glass Coast", "Aino Vesala", 237), ("Night Ferry", "Hollow Pines", 298),
    ("Kettle", "Tessa Marlow", 185),
)
KITCHEN_QUEUE_LEN = 48
MOCK_TRACK_S = 200  # a track put back by Undo (the mock does not know its length)
KITCHEN_CURRENT = 11


def mock_queue(player_id: str) -> list[QueueRow]:
    """A mock player's queue: the kitchen's long one, or this device's three tracks."""
    if player_id == MOCK_SELF_ID:
        return [QueueRow(f"self-{i}", t[0], t[1], t[3] // 1000, f"mock://track/{t[0]}", "filesystem_local") for i, t in enumerate(TRACKS)]
    if player_id != "kitchen":
        return []
    rows = []
    for i in range(KITCHEN_QUEUE_LEN):  # QUEUE_TITLES[1] lands on the current track
        title, artist, seconds = QUEUE_TITLES[(i - KITCHEN_CURRENT + 1) % len(QUEUE_TITLES)]
        rows.append(QueueRow(f"k{i}", title, artist, seconds, f"mock://track/{title}", MOCK_PROVIDERS[(i - KITCHEN_CURRENT) % 2 + 1]))
    return rows


def load_mock_covers(state: AppState) -> None:
    for i, (*_, colors) in enumerate(TRACKS):
        for px in (ART_PX, COVER_PX):
            state.images.put(f"mock://{i}", px, make_artwork(*colors, size=px))


ALBUMS = (
    ("Low Tide", "Aino Vesala", 0, ("Harbour Lights", "Undertow", "Glass Coast", "Salt")),
    ("Paper Rooms", "Hollow Pines", 1, ("Slow Motion", "Attic", "Paper Rooms")),
    ("Afterglow", "Tessa Marlow", 2, ("Velvet", "Neon Fern", "Afterglow", "Late Train", "Kettle")),
    ("Saltglass Harbour", "Aino Vesala", 0, ("Lantern", "North Pier")),
)


MOCK_PROVIDERS = ("filesystem_local", "plex", "spotify")  # by cover: where each mock album plays from


def mock_library() -> dict[str, list[LibItem]]:
    """A small library: four albums, their tracks, three artists, two playlists, two radio stations."""
    lib: dict[str, list[LibItem]] = {"album": [], "track": [], "artist": [], "playlist": [], "radio": []}
    for album, artist, cover, tracks in ALBUMS:
        uri = f"mock://album/{album}"
        provider = MOCK_PROVIDERS[cover]
        lib["album"].append(LibItem(album, f"{artist} · 2024", "media", "album", uri, image_url=f"mock://{cover}", icon="album",
                                    provider=provider))
        for n, title in enumerate(tracks, 1):
            lib["track"].append(LibItem(title, f"{artist} · {album}", "media", "track", f"mock://track/{title}", image_url=f"mock://{cover}",
                                        icon="track", duration_s=180 + 37 * n, number=n, provider=provider))
    for artist in sorted({a[1] for a in ALBUMS}):
        lib["artist"].append(LibItem(artist, "Artist", "media", "artist", f"mock://artist/{artist}", icon="artist"))
    lib["playlist"] += [LibItem("Sunday Morning", "Playlist", "media", "playlist", "mock://playlist/sunday", icon="playlist",
                                provider="spotify"),
                        LibItem("Night Drive", "Playlist", "media", "playlist", "mock://playlist/night", icon="playlist",
                                provider="filesystem_local")]
    lib["radio"] += [LibItem("Radio Harbour FM", "Radio", "media", "radio", "mock://radio/harbour", icon="radio", provider="radiobrowser"),
                     LibItem("Deep Focus", "Radio", "media", "radio", "mock://radio/focus", icon="radio", provider="tunein")]
    return lib


class MockMA:
    """Pretends to be the Music Assistant API: connects after a short delay, then serves five players."""

    def __init__(self, state: AppState, *, startup_delay_s: float = 1.0) -> None:
        self._state = state
        self._delay = startup_delay_s
        self._wake = asyncio.Event()
        self._queues = {pid: mock_queue(pid) for pid in (MOCK_SELF_ID, "kitchen")}
        self._next_id = 0
        self._sound: dict[str, SoundSettings] = {"kitchen": SoundSettings(bass=3, treble=-2, loudness=True)}
        self._favorites = set(MOCK_FAVORITES)
        self.on_update: Callable[[str | None], None] | None = None

    def _updated(self, queue_id: str | None = None) -> None:
        """Like Music Assistant's events: the players (None) or one queue's tracks changed."""
        self._state.touch()
        if self.on_update is not None:
            self.on_update(queue_id)

    async def run(self) -> None:
        s = self._state
        s.update(api_status="connecting", server_host="192.168.1.20", self_player_id=MOCK_SELF_ID)
        await asyncio.sleep(self._delay)
        load_mock_covers(s)
        s.players = mock_players()
        s.players[MOCK_SELF_ID].uri = track_uri(s.title)
        s.update(api_status="connected", api_error=None)
        self._updated()
        lookups = asyncio.create_task(self._look_up_favorites())
        try:
            await self._serve()
        finally:
            lookups.cancel()

    async def _serve(self) -> None:
        s = self._state
        while True:
            await self._wake.wait()
            self._wake.clear()
            s.update(api_status="connected", api_error=None)

    def submit_login(self, server: str, username: str, password: str) -> None:
        self._state.login.busy = False
        self._wake.set()

    def reconnect_now(self) -> None:
        self._wake.set()

    async def shutdown(self) -> None:
        return None

    # -- commands for other players (same signatures as MAService) --------------

    def _player(self, player_id: str) -> Player:
        return self._state.players[player_id]

    async def play_pause(self, player_id: str) -> None:
        player = self._player(player_id)
        player.set_elapsed(player.position_ms())
        player.playback = "paused" if player.playback == "playing" else "playing"
        self._state.touch()

    async def _skip(self, player_id: str, step: int) -> None:
        player = self._player(player_id)
        rows = self._queues.get(player_id)
        if rows and player.queue_index is not None:
            player.queue_index = max(0, min(len(rows) - 1, player.queue_index + step))
            self._set_current(player, rows[player.queue_index])
            return
        index = next((i for i, t in enumerate(TRACKS) if t[0] == player.title), -1)
        title, artist, _album, duration, _colors = TRACKS[(index + step) % len(TRACKS)]
        player.title, player.artist, player.duration_ms = title, artist, duration
        player.image_url = f"mock://{(index + step) % len(TRACKS)}"
        player.uri = track_uri(title)
        player.set_elapsed(0)
        self._state.touch()

    async def next_track(self, player_id: str) -> None:
        await self._skip(player_id, 1)

    async def previous_track(self, player_id: str) -> None:
        await self._skip(player_id, -1)

    async def set_volume(self, player_id: str, volume: int, *, group: bool | None = None) -> None:
        player = self._player(player_id)
        if group if group is not None else player.uses_group_volume:
            player.group_volume, player.group_muted = volume, False
        else:
            player.volume, player.muted = volume, False
        self._state.touch()

    async def set_mute(self, player_id: str, muted: bool, *, group: bool | None = None) -> None:
        player = self._player(player_id)
        if group if group is not None else player.uses_group_volume:
            player.group_muted = muted
        else:
            player.muted = muted
        self._state.touch()

    async def set_shuffle(self, player_id: str, enabled: bool) -> None:
        self._player(player_id).shuffle = enabled
        self._state.touch()

    async def set_repeat(self, player_id: str, mode: str) -> None:
        self._player(player_id).repeat = mode  # type: ignore[assignment]
        self._state.touch()

    async def transfer(self, source_player_id: str, target_player_id: str) -> bool:
        players = self._state.players
        def leader(pid: str) -> str:
            return players[pid].synced_to or pid

        if leader(source_player_id) == leader(target_player_id):
            self._state.show_toast("Already playing here")
            return False
        source, target = players[source_player_id], players[target_player_id]
        s = self._state
        if source_player_id == s.self_ma_player_id:  # this device plays what Sendspin says
            source.title, source.artist, source.duration_ms = s.title, s.artist, s.duration_ms
            source.uri = track_uri(s.title)
            source.set_elapsed(s.position_ms())
            source.playback = s.playback
        for field_name in ("title", "artist", "image_url", "duration_ms", "shuffle", "repeat", "uri"):
            setattr(target, field_name, getattr(source, field_name))
        target.set_elapsed(source.position_ms())
        target.playback = "playing"
        source.playback, source.title, source.artist, source.image_url = "stopped", None, None, None
        source.uri = ""
        self._state.touch()
        return True

    # -- library ---------------------------------------------------------------

    async def children(self, source: str, parent: LibItem | None, offset: int, flt: str) -> tuple[list[LibItem], bool]:
        await asyncio.sleep(MOCK_DELAY_S)
        lib = mock_library()
        if source == "recent":
            return lib["track"][:2] + lib["album"][2:3] + lib["radio"][:1], True
        if source == "favorites":
            items = [i for t in FILTERS[1:] for i in lib.get(t, []) if i.uri in self._favorites]
            return [i for i in items if flt in ("all", i.media_type)], True
        if source.startswith("lib:"):
            return lib.get(source[4:], []), True
        if source == "services":
            return [LibItem("Spotify", kind="folder", media_type="folder", source="browse:spotify://", icon="folder"),
                    LibItem("Local files", kind="folder", media_type="folder", source="browse:filesystem://", icon="folder")], True
        if source.startswith("browse:"):
            return lib["album"][:2], True
        if source == "item" and parent is not None and parent.media_type in ("album", "playlist"):
            name = parent.title
            tracks = [t for t in lib["track"] if t.subtitle.endswith(name)] or lib["track"][:6]
            return [*album_actions(), *tracks], True
        if source == "item" and parent is not None and parent.media_type == "artist":
            return [all_tracks_row(parent),
                    *[a for a in lib["album"] if a.subtitle.startswith(parent.title)]], True
        if source == "artist_tracks" and parent is not None:
            return [t for t in lib["track"] if t.subtitle.startswith(parent.title)], True
        return [], True

    async def search(self, text: str, flt: str) -> list[LibItem]:
        await asyncio.sleep(MOCK_DELAY_S)
        needle = text.lower()
        return [i for t in FILTERS[1:] if flt in ("all", t) for i in mock_library().get(t, []) if needle in f"{i.title} {i.subtitle}".lower()]

    async def play(self, player_id: str, item: LibItem, option: str, *, shuffle: bool = False) -> bool:
        if option == "replace" and item.media_type == "track":
            player = self._player(player_id)
            player.title, player.artist = item.title, item.subtitle.split(" · ")[0]
            player.image_url, player.playback, player.uri = item.image_url, "playing", item.uri
            player.set_elapsed(0)
            player.duration_ms = 200_000
            self._state.touch()
        return True

    # -- favorites ---------------------------------------------------------------

    async def _look_up_favorites(self) -> None:
        book = self._state.favorites
        while True:
            await book.event.wait()
            book.event.clear()
            await asyncio.sleep(MOCK_DELAY_S)
            while book.wanted:
                uri, _ = book.wanted.popitem()
                book.put([uri], uri in self._favorites)
            self._state.touch()

    async def favorite_state(self, uri: str) -> bool | None:
        await asyncio.sleep(MOCK_DELAY_S)
        return uri in self._favorites

    async def set_favorite(self, uri: str, favorite: bool) -> bool:
        await asyncio.sleep(MOCK_DELAY_S)
        (self._favorites.add if favorite else self._favorites.discard)(uri)
        self._state.favorites.put([uri], favorite)
        self._updated(f"{FAVORITE_CHANGED}{uri}")
        return True

    # -- queue -------------------------------------------------------------------

    def _set_current(self, player: Player, row: QueueRow) -> None:
        player.title, player.artist, player.duration_ms = row.title, row.subtitle, row.duration_s * 1000
        player.uri = row.uri
        player.set_elapsed(0)
        player.playback = "playing"
        self._updated()

    def _queue(self, queue_id: str) -> tuple[Player, list[QueueRow]]:
        return self._player(queue_id), self._queues.setdefault(queue_id, [])

    def _index(self, rows: list[QueueRow], item_id: str) -> int | None:
        index = next((i for i, r in enumerate(rows) if r.item_id == item_id), None)
        if index is None:
            self._state.show_toast("Music Assistant refused that", problem=True)
        return index

    async def queue_items(self, queue_id: str, offset: int, limit: int) -> list[QueueRow]:
        await asyncio.sleep(MOCK_DELAY_S)
        return self._queues.get(queue_id, [])[offset : offset + limit]

    async def queue_play(self, queue_id: str, item_id: str) -> bool:
        player, rows = self._queue(queue_id)
        index = self._index(rows, item_id)
        if index is None:
            return False
        player.queue_index = index
        self._set_current(player, rows[index])
        return True

    async def queue_move(self, queue_id: str, item_id: str, shift: int) -> bool:
        player, rows = self._queue(queue_id)
        frm = self._index(rows, item_id)
        if frm is None:
            return False
        cur = player.queue_index or 0
        to = cur + 1 if shift == 0 else frm + shift
        if frm <= cur or not cur < to < len(rows):
            self._state.show_toast("Music Assistant refused that", problem=True)
            return False
        rows.insert(to, rows.pop(frm))
        self._updated(queue_id)
        return True

    async def queue_remove(self, queue_id: str, item_id: str) -> bool:
        player, rows = self._queue(queue_id)
        index = self._index(rows, item_id)
        if index is None:
            return False
        del rows[index]
        player.queue_size = len(rows)
        self._updated(queue_id)
        return True

    async def queue_add_next(self, queue_id: str, uri: str) -> bool:
        player, rows = self._queue(queue_id)
        found = next((i for items in mock_library().values() for i in items if i.uri == uri), None)
        title = found.title if found else uri.rsplit("/", 1)[-1]
        self._next_id += 1
        rows.insert((player.queue_index or 0) + 1, QueueRow(f"new{self._next_id}", title, "", MOCK_TRACK_S, uri))
        player.queue_size = len(rows)
        self._updated(queue_id)
        return True

    # -- sound -------------------------------------------------------------------

    async def sound_get(self, player_id: str) -> SoundSettings:
        await asyncio.sleep(MOCK_DELAY_S)
        if player_id == "office":
            raise PermissionError("mock: not an admin")
        return self._sound.get(player_id, SoundSettings())

    async def sound_save(self, player_id: str, settings: SoundSettings) -> None:
        await asyncio.sleep(MOCK_DELAY_S)
        self._sound[player_id] = settings
        self._updated(f"{DSP_CHANGED}{player_id}")

    async def seek(self, player_id: str, position_ms: int) -> None:
        player = self._player(player_id)
        player.set_elapsed(position_ms)
        self._state.touch()
