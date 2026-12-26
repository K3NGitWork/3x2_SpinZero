"""Music Assistant favorites: what is known of them, and the key that changes them.

Music Assistant is the only store. :class:`FavoriteBook` remembers for this session which
uris are favorites, so rows and Now Playing can be drawn; nothing is written to disk. An
item has several uris (``library://track/5``, ``spotify://track/x``), and the book holds
the state under each one it has learned.

The key shows the change at once: it is a *wish* until Music Assistant confirms it, and
dropping the wish undoes it.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

from .config import STATE_DIR

if TYPE_CHECKING:
    from .services import Remote
    from .state import AppState

logger = logging.getLogger(__name__)

FAVORITE_CHANGED = "favorite:"  # prefix of the update a remote sends when a favorite changed (then its uri)
FAVORITE_TYPES = frozenset({"artist", "album", "track", "playlist", "radio", "podcast", "audiobook"})  # what Music Assistant accepts
MAX_WANTED = 24  # rows asked for but not looked up yet
RETRY_S = 30
OLD_PINS_FILE = STATE_DIR / "pins.json"  # written by version 2.0 and older


def split_uri(uri: str) -> tuple[str, str, str]:
    """(provider, media type, item id) of ``provider://type/id``; empty strings for anything else."""
    provider, sep, rest = uri.partition("://")
    media_type, slash, item_id = rest.partition("/")
    return (provider, media_type, item_id) if sep and slash and item_id else ("", "", "")


def can_be_favorite(uri: str) -> bool:
    return split_uri(uri)[1] in FAVORITE_TYPES


class FavoriteBook:
    """Which uris are favorites, as Music Assistant last said.

    Like :class:`~spinzero.state.ImageCache`, the UI asks with :meth:`get`; an unknown uri
    is queued in ``wanted``, and the API task looks it up and calls :meth:`put`.
    """

    def __init__(self) -> None:
        self.known: dict[str, bool] = {}
        self.wishes: dict[str, bool] = {}  # key presses Music Assistant has not confirmed yet
        self.wanted: OrderedDict[str, None] = OrderedDict()
        self.event = asyncio.Event()
        self.revision = 0  # bumps on every put, so a late lookup cannot overwrite something newer
        self._failed: dict[str, float] = {}  # uri -> monotonic time of the last failed lookup

    def get(self, uri: str) -> bool | None:
        """The state to show; None while it is unknown."""
        if uri in self.wishes:
            return self.wishes[uri]
        if uri in self.known:
            return self.known[uri]
        if can_be_favorite(uri) and time.monotonic() - self._failed.get(uri, -RETRY_S) >= RETRY_S:
            self.want(uri)
        return None

    def want(self, uri: str) -> None:
        """Have the API task look ``uri`` up."""
        if uri not in self.wanted:
            self.wanted[uri] = None
            while len(self.wanted) > MAX_WANTED:
                self.wanted.popitem(last=False)
            self.event.set()

    def put(self, uris: Iterable[str], favorite: bool) -> None:
        self.revision += 1
        for uri in uris:
            self.known[uri] = favorite
            self._failed.pop(uri, None)

    def fail(self, uri: str) -> None:
        """A lookup failed: try again after RETRY_S, when the UI asks again."""
        self.wanted.pop(uri, None)
        self._failed[uri] = time.monotonic()

    def clear(self) -> None:
        """A new connection: anything may have changed meanwhile."""
        self.revision += 1
        self.known.clear()
        self._failed.clear()
        self.wanted.clear()  # the UI asks again for what it shows


class FavoriteKey:
    """The L key, on the Library's selected row and on the playing track."""

    def __init__(self, state: AppState, remote: Remote) -> None:
        self._state = state
        self._remote = remote
        self._busy: set[str] = set()

    async def toggle(self, uri: str) -> None:
        """Add ``uri`` to the favorites, or remove it. Shown at once; undone with a toast when it fails."""
        s, book = self._state, self._state.favorites
        if not can_be_favorite(uri):
            what = "Episodes" if split_uri(uri)[1] == "podcast_episode" else "This"
            s.show_toast(f"{what} can't be {'favorites' if what == 'Episodes' else 'a favorite'}", problem=True)
            return
        if not s.api_ready:
            s.show_toast("Not connected to Music Assistant", problem=True)
            return
        if uri in self._busy:
            if uri in book.wishes:  # pressed again before the answer: the running call sends it next
                book.wishes[uri] = not book.wishes[uri]
                s.touch()
            return
        self._busy.add(uri)
        try:
            current = book.get(uri)
            if current is None:
                current = await self._remote.favorite_state(uri)
                if current is None:
                    s.show_toast("No answer from Music Assistant", problem=True)
                    return
            wish = book.wishes[uri] = not current
            s.touch()
            sent = current
            while wish != sent:
                if not await self._remote.set_favorite(uri, wish):
                    return  # the remote showed why
                book.put([uri], wish)
                sent, wish = wish, book.wishes[uri]
            s.show_toast("Added to favorites" if sent else "Removed from favorites")
        finally:
            book.wishes.pop(uri, None)
            self._busy.discard(uri)
            s.touch()


def delete_old_pins(path: Path = OLD_PINS_FILE) -> None:
    """Version 2.0 kept a list of items on this device; favorites replaced it."""
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Cannot delete %s: %s", path, exc)
