"""The Library screen: home, browse and search as one drill-down list.

The top level holds Search, Recently played, Favorites, Library and Services. Opening a row pushes a :class:`ListPage` on ``AppState.library_stack``;
Esc / Backspace pops it. Pages load from Music Assistant 50 rows at a time as
the selection nears the end, and a page load that arrives after the user moved
on is dropped (``generation``).

Key 5 follows the row: open folders, albums, artists and playlists; play an
album's Play row; shuffle its Shuffle row; play a track (or radio, episode)
now, replacing the queue. Holding 5 adds a track to the end of the queue. N
plays next, L adds the row to the Music Assistant favorites or removes it (see
:mod:`favorites`).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from .favorites import FAVORITE_CHANGED, FavoriteKey
from .state import AppState

if TYPE_CHECKING:
    from .services import Remote

logger = logging.getLogger(__name__)

PAGE = 50
LOAD_AHEAD = 5  # load the next page when the selection is this close to the end
SEARCH_DELAY_S = 0.3  # search after the last key
REFRESH_DELAY_S = 0.3  # reload an open Favorites list after the last change
LOAD_TIMEOUT_S = 15  # a list that takes longer is asked for again, once

# media types that start playback when chosen, and those that open a list
TRACK_TYPES = frozenset({"track", "radio", "podcast_episode", "audiobook"})
OPENABLE_TYPES = frozenset({"artist", "album", "playlist", "podcast", "folder"})
SEARCH_MAX_CHARS = 64
FILTERS: tuple[str, ...] = ("all", "artist", "album", "track", "playlist", "radio", "podcast", "audiobook")
FILTER_LABELS = {
    "all": "ALL", "artist": "ARTISTS", "album": "ALBUMS", "track": "TRACKS",
    "playlist": "LISTS", "radio": "RADIO", "podcast": "PODCASTS", "audiobook": "BOOKS",
}
FILTERED_SOURCES = frozenset({"favorites", "search"})

# title, icon, source, subtitle
ROOT: tuple[tuple[str, str, str, str], ...] = (
    ("Search…", "search", "search", ""),
    ("Recently played", "clock", "recent", "Everywhere"),
    ("Favorites", "heart", "favorites", "Artists, albums, tracks, radio…"),
    ("Library", "disc", "library", "Artists, albums, tracks, radio…"),
    ("Services", "cloud", "services", "Spotify, Tidal, local files…"),
)
ROW_H = 28
HEADING_H = 14  # a group label in search results
LIST_H = 116  # 4 rows and a peek of the next
FILTERED_LIST_H = 100  # below the filter strip
LIBRARY_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("Artists", "artist"),
    ("Albums", "album"),
    ("Tracks", "track"),
    ("Playlists", "playlist"),
    ("Radio", "radio"),
    ("Podcasts", "podcast"),
    ("Audiobooks", "audiobook"),
)

# the short tag a media row ends with, by Music Assistant provider domain; other domains get their first letters
PROVIDER_TAGS = {
    "filesystem_local": "LOCAL", "filesystem_smb": "LOCAL", "filesystem_nfs": "LOCAL",
    "plex": "PLEX", "spotify": "SPOT", "spotify_connect": "SPOT", "tidal": "TIDAL", "qobuz": "QOBZ",
    "deezer": "DEEZ", "ytmusic": "YT", "apple_music": "APPL", "jellyfin": "JELLY", "opensubsonic": "SUBS",
    "subsonic": "SUBS", "soundcloud": "SC", "radiobrowser": "RADIO", "tunein": "TUNE", "audiobookshelf": "ABS",
    "podcastfeed": "FEED", "itunes_podcasts": "POD", "bandcamp": "BAND", "builtin": "URL",
}
PROVIDER_TAG_CHARS = 5
# when one item plays from several providers, the tag names the first of these it has
PROVIDER_ORDER = ("filesystem_local", "filesystem_smb", "filesystem_nfs", "plex", "jellyfin", "opensubsonic", "subsonic")


def provider_tag(domain: str) -> str:
    """The short tag for a provider domain ("" for none)."""
    if not domain or domain == "library":
        return ""
    return PROVIDER_TAGS.get(domain) or domain.split("_")[0][:PROVIDER_TAG_CHARS].upper()


@dataclass
class LibItem:
    """One row: a folder to open, a media item, or an action (Play / Shuffle of an album)."""

    title: str
    subtitle: str = ""
    # header: the album / playlist header row; heading: a group label in search results. Neither is ever selected.
    kind: Literal["folder", "media", "action", "header", "heading"] = "media"
    media_type: str = ""
    uri: str = ""
    source: str = ""  # folders: what to load when opened
    action: str = ""  # actions: play | shuffle
    image_url: str | None = None
    icon: str = ""  # shown when there is no cover
    payload: Any = None  # the Music Assistant item, for follow-up calls
    duration_s: int = 0  # tracks: shown on album and playlist pages
    number: int = 0  # tracks: position on the album
    provider: str = ""  # media: the Music Assistant provider domain it plays from (filesystem_local, spotify…)

    @property
    def plays(self) -> bool:
        """Chosen with 5, it starts playing (a track, radio station, episode or audiobook)."""
        return self.kind == "media" and self.media_type in TRACK_TYPES

    @property
    def is_track(self) -> bool:
        """Only single tracks go to the end of the queue with hold 5."""
        return self.kind == "media" and self.media_type == "track"

    @property
    def opens(self) -> bool:
        """Chosen with 5, it opens a list."""
        return self.kind == "folder" or (self.kind == "media" and self.media_type in OPENABLE_TYPES)

    @property
    def selectable(self) -> bool:
        """Header rows and group labels are skipped by the selection."""
        return self.kind not in ("header", "heading")

    @property
    def height(self) -> int:
        """Row height in px: 14 for a search group label, 28 for every other row."""
        return HEADING_H if self.kind == "heading" else ROW_H

@dataclass
class ListPage:
    """One level of the drill-down, with its selection and paging."""

    title: str
    source: str
    parent: LibItem | None = None  # the item this page was opened from
    items: list[LibItem] = field(default_factory=list)
    selected: int = 0
    top: int = 0
    loading: bool = False
    done: bool = False  # every page loaded
    error: str | None = None
    filter: str = "all"
    generation: int = 0  # bumps on reload, so late page loads are dropped

    def clear(self, error: str | None = None) -> None:
        """No rows (before a reload, or after a failed or empty search)."""
        self.items, self.selected, self.top, self.error, self.loading = [], 0, 0, error, False

    def selected_item(self) -> LibItem | None:
        item = self.items[self.selected] if 0 <= self.selected < len(self.items) else None
        return item if item is not None and item.selectable else None

    @property
    def first_row(self) -> int:
        """The first row that can be selected (below the album header or a search group label)."""
        return next((i for i, it in enumerate(self.items) if it.selectable), 0)

    def first_selectable(self) -> None:
        self.selected = self.first_row

    @property
    def is_tracklist(self) -> bool:
        """An album or playlist: header, Play, Shuffle, then numbered tracks with durations."""
        return self.source == "item" and self.parent is not None and self.parent.media_type in ("album", "playlist")

    def track_number(self, item: LibItem) -> int:
        """The number a track row shows: its place on the album, or on the playlist."""
        if self.parent is not None and self.parent.media_type == "album" and item.number:
            return item.number
        tracks = [i for i in self.items if i.is_track]
        return next((n for n, t in enumerate(tracks, 1) if t is item), 0)

    def header_subtitle(self, header: LibItem) -> str:
        """``Aino Vesala · 11 tracks · 47 min`` (the count gets a + while more pages are to come)."""
        tracks = [i for i in self.items if i.is_track]
        minutes = round(sum(i.duration_s for i in tracks) / 60)
        count = f"{len(tracks)}{'' if self.done else '+'} tracks"
        artist = header.subtitle.split(" · ")[0]
        return " · ".join(p for p in (artist, count, f"{minutes} min" if minutes and self.done else "") if p)

    @property
    def has_filter(self) -> bool:
        """Favorites and Search: Left / Right pick the media type."""
        return self.source in FILTERED_SOURCES


def fit_top(items: list[LibItem], selected: int, top: int, height: int) -> int:
    """First row on screen for rows of mixed height: ``selected`` fully in view, moving as little as possible."""
    if not items:
        return 0
    top = max(0, min(top, selected, len(items) - 1))
    while top < selected and sum(i.height for i in items[top : selected + 1]) > height:
        top += 1
    while top > 0 and sum(i.height for i in items[top - 1 :]) <= height:
        top -= 1  # the end of the list in view: no empty space below it
    return top


def list_height(page: ListPage) -> int:
    """Pixels the list gets: less on Favorites and Search, where the filter strip sits on top."""
    return FILTERED_LIST_H if page.has_filter else LIST_H


def window(selected: int, top: int, total: int, visible: int) -> int:
    """First row on screen: keeps ``selected`` in view and moves as little as possible."""
    top = min(top, max(0, total - visible))
    if selected < top:
        return selected
    if selected >= top + visible:
        return selected - visible + 1
    return top


def crumb(stack: list[ListPage]) -> tuple[str | None, str]:
    """The status-bar breadcrumb: (the level above, this level); the top level has no level above."""
    if len(stack) <= 1:
        return None, "LIBRARY"
    return stack[-2].title, stack[-1].title


def album_actions() -> list[LibItem]:
    """The Play and Shuffle rows at the top of an album or playlist."""
    return [LibItem("Play", kind="action", action="play", icon="play"), LibItem("Shuffle", kind="action", action="shuffle", icon="shuffle")]


def all_tracks_row(artist: LibItem) -> LibItem:
    """The first row of an artist: every track. It opens with the artist as its parent."""
    return LibItem("All tracks", kind="folder", source="artist_tracks", icon="track", payload=artist)


def detail_header(parent: LibItem) -> LibItem:
    """The small header of an album or playlist: cover, title, artist (track count added when drawn)."""
    return LibItem(parent.title, parent.subtitle, "header", parent.media_type, parent.uri, image_url=parent.image_url, icon=parent.icon or parent.media_type,
                   provider=parent.provider)


def with_headings(items: list[LibItem]) -> list[LibItem]:
    """Search results grouped by type, with a label row (TRACKS, 7) in front of each group."""
    counts: dict[str, int] = {}
    for item in items:
        counts[item.media_type] = counts.get(item.media_type, 0) + 1
    out: list[LibItem] = []
    for item in items:
        if not out or out[-1].media_type != item.media_type:
            count = counts[item.media_type]
            out.append(LibItem(FILTER_LABELS.get(item.media_type, item.media_type.upper()), str(count), "heading", item.media_type))
        out.append(item)
    return out


def root_page() -> ListPage:
    """The top level: Search, Recently played, Favorites, Library, Services."""
    items = [
        LibItem(t, sub, kind="folder" if src != "search" else "action", source=src, action="search" if src == "search" else "", icon=icon)
        for t, icon, src, sub in ROOT
    ]
    return ListPage("LIBRARY", "root", items=items, done=True)


def library_page() -> ListPage:
    """The library categories: artists, albums, tracks and so on."""
    items = [LibItem(t, kind="folder", source=f"lib:{mt}", icon=mt) for t, mt in LIBRARY_CATEGORIES]
    return ListPage("LIBRARY", "library", items=items, done=True)


class LibraryScreen:
    """Key actions of the Library screen. Music Assistant calls go through ``remote``."""

    def __init__(self, state: AppState, remote: Remote) -> None:
        self._state = state
        self._remote = remote
        self._favorite_key = FavoriteKey(state, remote)
        self._refresh_task: asyncio.Task[None] | None = None
        self._search_task: asyncio.Task[None] | None = None
        self._loads: set[asyncio.Task[None]] = set()

    # -- navigation --------------------------------------------------------

    @property
    def page(self) -> ListPage:
        s = self._state
        if not s.library_stack:
            s.library_stack.append(root_page())
        return s.library_stack[-1]

    def move(self, step: int) -> None:
        """Up / down the list, over header rows; loads the next page when the end is near."""
        page = self.page
        if not page.items:
            return
        last = len(page.items) - 1
        index = max(0, min(last, page.selected + step))
        direction = 1 if step > 0 else -1
        while not page.items[index].selectable and 0 < index < last:
            index += direction
        if not page.items[index].selectable:  # a header at either end: stay on the nearest row
            index = page.selected
        page.selected = index
        if index == page.first_row:
            page.top = 0  # back at the first row: show the header above it
        page.top = fit_top(page.items, page.selected, page.top, list_height(page))
        self._state.touch()
        if not page.done and not page.loading and page.selected >= len(page.items) - LOAD_AHEAD:
            self._load(page)

    def page_move(self, direction: int) -> None:
        """Fn+L / Fn+M: one screen up or down."""
        self.move(direction * (list_height(self.page) // ROW_H))

    def back(self) -> bool:
        """One level up. False at the top level (Esc then goes to Now Playing)."""
        s = self._state
        if s.search_focus and self.page.source == "search":
            if s.search_text:
                self._set_search("")  # Esc clears first, then leaves
                return True
            s.update(search_focus=False)
        if len(s.library_stack) <= 1:
            return False
        s.library_stack.pop()
        s.touch()
        return True

    def open_search(self) -> None:
        """"/" from anywhere: the search page with the cursor in the field."""
        s = self._state
        if self.page.source != "search":
            s.library_stack[:] = [root_page(), ListPage("SEARCH", "search", done=True)]
            s.update(search_text="")  # a new search page starts empty
        s.update(view="library", search_focus=True)
        s.touch()

    def change_filter(self, step: int) -> None:
        """Left / Right on Favorites and Search: the next media type."""
        page = self.page
        if not page.has_filter:
            return
        page.filter = FILTERS[(FILTERS.index(page.filter) + step) % len(FILTERS)]
        if page.source == "search":
            self._schedule_search(0)
        else:
            self._reload(page)

    # -- text in the search field -----------------------------------------

    def type_char(self, char: str) -> None:
        if len(self._state.search_text) < SEARCH_MAX_CHARS:
            self._set_search(self._state.search_text + char)

    def delete_char(self) -> None:
        self._set_search(self._state.search_text[:-1])

    def leave_field(self) -> None:
        """Enter / Down: into the results."""
        if self.page.items:
            self._state.update(search_focus=False)

    def _set_search(self, text: str) -> None:
        self._state.update(search_text=text)
        self._schedule_search(SEARCH_DELAY_S if text.strip() else 0)  # an empty field clears at once

    def _schedule_search(self, delay: float) -> None:
        if self._search_task is not None:
            self._search_task.cancel()
        self._search_task = asyncio.get_running_loop().create_task(self._search(delay))

    async def _search(self, delay: float) -> None:
        await asyncio.sleep(delay)
        s, page = self._state, self.page
        if page.source != "search":
            return
        text = s.search_text.strip()
        page.generation += 1
        gen = page.generation
        if not text:
            page.clear()
            s.touch()
            return
        page.loading = True
        s.touch()
        try:
            items = await self._remote.search(text, page.filter)
            error = None
        except Exception as exc:  # noqa: BLE001 - shown on the page, never raised into the UI
            logger.warning("Search failed: %s", exc)
            items, error = [], "SEARCH FAILED"
        if page.generation != gen:
            return
        page.clear(error)
        page.items, page.done = with_headings(items) if page.filter == "all" else items, True
        page.first_selectable()
        s.touch()

    # -- loading -------------------------------------------------------------

    def _push(self, page: ListPage) -> None:
        self._state.library_stack.append(page)
        self._state.touch()
        self._load(page)

    def _reload(self, page: ListPage) -> None:
        page.clear()
        page.done = False
        page.generation += 1
        self._load(page)

    def _load(self, page: ListPage) -> None:
        page.loading = True
        self._state.touch()
        task = asyncio.get_running_loop().create_task(self._load_page(page, page.generation, len(page.items)))
        self._loads.add(task)
        task.add_done_callback(self._loads.discard)

    async def _load_page(self, page: ListPage, gen: int, offset: int) -> None:
        try:
            items, done = await self._fetch(page, offset)
            error = None
        except TimeoutError:
            logger.warning("Loading %s timed out twice (%d s each)", page.source, LOAD_TIMEOUT_S)
            items, done, error = [], True, "NO ANSWER FROM MUSIC ASSISTANT"
        except Exception as exc:  # noqa: BLE001 - shown on the page
            logger.warning("Loading %s failed: %s", page.source, exc)
            name = page.parent.title.upper() if page.parent is not None else page.title.upper()
            items, done, error = [], True, f"{name} IS UNAVAILABLE" if page.source.startswith("browse:") else "COULD NOT LOAD"
        if page.generation != gen:
            return
        first = not page.items
        if first and page.is_tracklist and page.parent is not None and error is None:  # no "0 tracks" header over an error
            items = [detail_header(page.parent), *items]
        page.items.extend(items)
        if first:
            page.first_selectable()
        page.done, page.error, page.loading = done, error, False
        self._state.touch()

    async def _fetch(self, page: ListPage, offset: int) -> tuple[list[LibItem], bool]:
        """One page from Music Assistant. A request that hangs (a sleeping disk spinning up,
        a slow provider) is asked again once, then reported (5 tries again)."""
        for attempt in (1, 2):
            try:
                return await asyncio.wait_for(self._remote.children(page.source, page.parent, offset, page.filter), LOAD_TIMEOUT_S)
            except TimeoutError:
                if attempt == 2:
                    raise
                logger.info("Loading %s took over %d s, asking again", page.source, LOAD_TIMEOUT_S)
        raise AssertionError("unreachable")

    def sync(self, changed: str | None = None) -> None:
        """A favorite changed (here or elsewhere): bring an open Favorites list up to date."""
        if changed is None or not changed.startswith(FAVORITE_CHANGED):
            return
        if not any(p.source == "favorites" for p in self._state.library_stack):
            return
        if self._refresh_task is not None:
            self._refresh_task.cancel()
        self._refresh_task = asyncio.get_running_loop().create_task(self._refresh_favorites())

    async def _refresh_favorites(self) -> None:
        """Load the rows of the Favorites list again, keeping the selected one selected."""
        await asyncio.sleep(REFRESH_DELAY_S)
        page = next((p for p in self._state.library_stack if p.source == "favorites"), None)
        if page is None:
            return
        gen, done = page.generation, False
        items: list[LibItem] = []
        try:
            while not done and len(items) < max(1, len(page.items)):
                more, done = await self._fetch(page, len(items))
                items += more
        except Exception as exc:  # noqa: BLE001 - the rows on screen stay
            logger.warning("Refreshing the favorites failed: %s", exc)
            return
        if page.generation != gen:
            return
        selected = page.selected_item()
        page.generation += 1  # a page load still on its way is out of date
        page.items, page.done, page.loading, page.error = items, done, False, None
        uris = [i.uri for i in items]
        if selected is not None and selected.uri in uris:
            page.selected = uris.index(selected.uri)
        else:
            page.selected = max(0, min(page.selected, len(items) - 1))
        page.top = fit_top(items, page.selected, page.top, list_height(page))
        self._state.touch()

    def retry(self) -> bool:
        """5 on a list that failed to load: load it again. False when there is nothing to retry."""
        page = self.page
        if page.items or page.loading or not page.error or page.source == "search":
            return False
        self._reload(page)
        return True

    # -- actions on the selected row -------------------------------------------

    async def select(self) -> None:
        """5 / Enter: open, play the Play row, shuffle the Shuffle row, or play a track now."""
        page = self.page
        item = page.selected_item()
        if item is None:
            self.retry()
            return
        if item.kind == "action" and item.action == "search":
            self.open_search()
        elif item.kind == "action":
            await self._play(page.parent or item, "replace", shuffle=item.action == "shuffle")
        elif item.opens:
            if item.kind == "folder":
                source = item.source or "library"
                parent = item.payload if isinstance(item.payload, LibItem) else item  # All tracks: the artist
                self._push(library_page() if source == "library" else ListPage(item.title.upper(), source, parent=parent))
            else:
                self._push(ListPage(item.title, "item", parent=item))
        else:
            await self._play(item, "replace")

    async def add_to_queue(self) -> None:
        """Hold 5: a track goes to the end of the queue. Other rows: nothing."""
        item = self.page.selected_item()
        if item is not None and item.is_track:
            await self._play(item, "add")

    async def play_next(self) -> None:
        item = self.page.selected_item()
        if item is None:
            return
        if item.kind == "action":
            item = self.page.parent
        if item is not None and item.kind == "media":
            await self._play(item, "next")

    async def toggle_favorite(self) -> None:
        """L: add the selected item to the favorites, or remove it. Folders and actions: nothing."""
        item = self.page.selected_item()
        if item is not None and item.kind == "media" and item.uri:
            await self._favorite_key.toggle(item.uri)

    async def _play(self, item: LibItem, option: str, *, shuffle: bool = False) -> None:
        s = self._state
        player_id = s.self_ma_player_id if s.active_is_self else s.active_player_id
        if player_id is None or player_id not in s.players:
            s.show_toast(f"{s.player_name} is not in Music Assistant yet", problem=True)
            return
        if await self._remote.play(player_id, item, option, shuffle=shuffle):
            player = s.active_label
            s.show_toast({"add": f"Added to queue · {player}", "next": f"Plays next · {player}"}.get(option, f"Playing in {player}"))

