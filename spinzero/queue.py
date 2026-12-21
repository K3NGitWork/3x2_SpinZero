"""The Queue screen: what plays in the active player, and what comes next.

A long queue is not loaded at once: :class:`QueueList` holds a window of rows
around the current track (``offset`` is the queue position of the first
loaded row) and grows a page at a time as the selection nears either end.
Selections and moves use queue positions, not window indexes.

Keys (``keymap.QUEUE``): 5 / Enter play from the selected track, N makes it
play next, Backspace removes it (U undoes that while the toast shows), hold 5
picks it up; then 4 / 6 move it one place per press, 5 drops it and Esc puts
it back. Music Assistant only moves or removes tracks after the current one,
so the played tracks and the current one stay where they are.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from .services import Remote
    from .state import AppState, Player

logger = logging.getLogger(__name__)

LoadMode = Literal["replace", "append", "prepend"]

PAGE = 100  # rows per load
MAX_WINDOW = 500  # most rows one refresh reloads
LOAD_AHEAD = 5  # load the next page this many rows before the end of the window
BEFORE_CURRENT = 10  # played rows loaded above the current track
VISIBLE_ROWS = 3  # full 28 px rows between the header line and the key bar (a fourth peeks in)
UNDO_S = 6.0  # how long the "Removed" toast (and with it U) lasts
UNDO_SEARCH = 4  # rows after the current track searched for the track put back


@dataclass(frozen=True)
class QueueRow:
    """One track in a queue, as the Queue screen shows it."""

    item_id: str  # Music Assistant's queue item id
    title: str
    subtitle: str = ""
    duration_s: int = 0
    uri: str = ""
    provider: str = ""  # the Music Assistant provider domain it plays from


@dataclass
class QueueList:
    """The loaded window of the active player's queue, and the Queue screen's selection in it."""

    queue_id: str | None = None
    rows: list[QueueRow] = field(default_factory=list)
    offset: int = 0  # queue position of rows[0]
    done: bool = False  # the last row of the queue is loaded
    selected: int = 0  # queue position of the selection
    top: int = 0  # queue position of the first row on screen
    moving_from: int | None = None  # a picked-up track: where it was
    loading: bool = False
    error: str | None = None
    stale: bool = False  # Music Assistant changed the queue: reload when possible
    recenter: bool = False  # select the track after the current one when the rows come in
    generation: int = 0  # bumped by every new load: older answers are dropped
    undo: tuple[QueueRow, int, str] | None = None  # the last removed row, its position and queue

    @property
    def end(self) -> int:
        return self.offset + len(self.rows)

    @property
    def moving(self) -> bool:
        return self.moving_from is not None

    def row(self, index: int) -> QueueRow | None:
        i = index - self.offset
        return self.rows[i] if 0 <= i < len(self.rows) else None

    @property
    def selected_row(self) -> QueueRow | None:
        return self.row(self.selected)

    def clear(self) -> None:
        self.rows, self.offset, self.done = [], 0, False
        self.selected = self.top = 0
        self.moving_from, self.loading, self.error, self.stale, self.undo = None, False, None, False, None
        self.generation += 1

    def scroll(self) -> None:
        """Keep the selection on screen (and inside the window)."""
        if self.rows:
            self.selected = max(self.offset, min(self.end - 1, self.selected))
        if self.selected < self.top:
            self.top = self.selected
        elif self.selected >= self.top + VISIBLE_ROWS:
            self.top = self.selected - VISIBLE_ROWS + 1
        self.top = max(self.offset, self.top)

    def center(self, current: int | None) -> None:
        """The current track second from the top, the one after it selected."""
        if current is None or self.row(current) is None:
            self.selected = self.top = self.offset
        else:
            self.selected, self.top = current + 1, current - 1
        self.scroll()

    def shift(self, frm: int, to: int) -> None:
        """Move the row at queue position ``frm`` to ``to`` (both loaded)."""
        self.rows.insert(to - self.offset, self.rows.pop(frm - self.offset))

    def total(self, player: Player | None) -> int:
        """Tracks in the queue: Music Assistant's count, or what is loaded when that is behind."""
        return max(self.end, player.queue_size if player is not None else 0)

    def remaining_ms(self, current: int | None, position_ms: int) -> tuple[int, bool]:
        """Time from ``position_ms`` in the current track to the end of the loaded rows; exact when the end is loaded."""
        if current is None or self.row(current) is None:
            return 0, False
        rows = self.rows[current - self.offset :]
        total = sum(r.duration_s for r in rows) * 1000 - position_ms
        return max(0, total), self.done


class QueueScreen:
    """The Queue screen's actions, on the active player's queue (``remote``: MAService or MockMA)."""

    def __init__(self, state: AppState, remote: Remote) -> None:
        self._state = state
        self._remote = remote
        self._loads: set[asyncio.Task[None]] = set()

    @property
    def q(self) -> QueueList:
        return self._state.queue

    def player(self) -> Player | None:
        """The player that owns the shown queue (a synced player shows its leader's)."""
        s = self._state
        return s.queue_player(s.active_id) if s.api_ready else None

    def current(self) -> int | None:
        """Queue position of the track that plays now (None: the queue has not started)."""
        player = self.player()
        return player.queue_index if player is not None else None

    def _queue_id(self) -> str | None:
        player = self.player()
        return player.queue_key if player is not None else None

    # -- loading -----------------------------------------------------------

    def open(self) -> None:
        """The screen comes into view: refresh, and put the current track in view."""
        q = self.q
        q.recenter, q.stale = True, True
        if q.rows and q.queue_id == self._queue_id():
            q.center(self.current())
        self.sync()

    def sync(self, changed: str | None = None) -> None:
        """Load what the screen needs. Called after keys and on every Music Assistant update.

        ``changed``: a queue whose tracks changed (QUEUE_ITEMS_UPDATED).
        """
        s, q = self._state, self.q
        if changed is not None and changed == q.queue_id:
            q.stale = True
        if s.view != "queue" or q.moving or q.loading:
            return
        qid = self._queue_id()
        if qid != q.queue_id:
            q.clear()
            q.queue_id, q.recenter = qid, True
            s.touch()
            if qid is not None:
                self._reload()
        elif q.stale and qid is not None:
            self._reload()
        else:
            self._more()

    def _start(self, offset: int, limit: int, mode: LoadMode) -> None:
        q = self.q
        q.loading = True
        task = asyncio.get_running_loop().create_task(self._fetch(q.queue_id, q.generation, offset, limit, mode))
        self._loads.add(task)
        task.add_done_callback(self._loads.discard)

    def _reload(self) -> None:
        q = self.q
        q.stale = False
        q.generation += 1
        if q.recenter or not q.rows:
            self._start(max(0, (self.current() or 0) - BEFORE_CURRENT), PAGE, "replace")
        elif len(q.rows) > MAX_WINDOW:  # too much to reload at once: the part around the selection
            self._start(max(q.offset, q.selected - MAX_WINDOW // 2), MAX_WINDOW, "replace")
        else:
            self._start(q.offset, max(PAGE, len(q.rows)), "replace")

    def _more(self) -> None:
        """Grow the window when the selection nears one of its ends."""
        q = self.q
        if not q.rows or q.loading or q.error:  # after a failed load, wait for a refresh
            return
        if not q.done and q.selected >= q.end - LOAD_AHEAD:
            self._start(q.end, PAGE, "append")
        elif q.offset > 0 and q.selected < q.offset + LOAD_AHEAD and not q.moving:
            start = max(0, q.offset - PAGE)
            self._start(start, q.offset - start, "prepend")

    async def _fetch(self, queue_id: str | None, gen: int, offset: int, limit: int, mode: LoadMode) -> None:
        s, q = self._state, self.q
        try:
            rows = await self._remote.queue_items(queue_id, offset, limit)
            error = None
        except Exception as exc:  # noqa: BLE001 - shown on the screen
            logger.warning("Loading the queue failed: %s", exc)
            rows, error = [], "COULD NOT LOAD THE QUEUE"
        if q.generation != gen or q.queue_id != queue_id:
            return
        q.loading = False
        q.error = error
        if error is not None:
            pass  # rows already shown stay; the next refresh tries again
        elif mode == "replace" and q.moving:
            q.stale = True  # a track is picked up: its order wins until it is dropped
        elif mode == "replace":
            keep = q.selected_row
            q.rows, q.offset, q.done = rows, offset, len(rows) < limit
            if q.recenter:
                q.center(self.current())
                q.recenter = False
            elif keep is not None:
                q.selected = next((offset + i for i, r in enumerate(rows) if r.item_id == keep.item_id), q.selected)
        elif mode == "append":
            q.rows.extend(rows)
            q.done = len(rows) < limit
        else:
            q.rows[:0] = rows
            q.offset = offset
        q.scroll()
        s.touch()
        self.sync()

    # -- moving around ---------------------------------------------------------

    def move(self, step: int) -> None:
        """4 / 6: the selection, or the picked-up track, one row (or a page) up or down."""
        q = self.q
        if not q.rows:
            return
        q.recenter = False
        if q.moving:
            cur = self.current()
            lo = cur + 1 if cur is not None else q.offset
            to = max(lo, q.offset, min(q.end - 1, q.selected + step))
            if to != q.selected and q.row(to) is not None:
                q.shift(q.selected, to)
                q.selected = to
        else:
            q.selected = max(q.offset, min(q.end - 1, q.selected + step))
        q.scroll()
        self._state.touch()
        self._more()

    def page_move(self, step: int) -> None:
        """Fn+L / Fn+M: a screenful up or down."""
        self.move(step * VISIBLE_ROWS)

    # -- actions -----------------------------------------------------------------

    def _upcoming(self, index: int, what: str) -> bool:
        """Only tracks after the current one can be moved or removed (Music Assistant's rule)."""
        cur = self.current()
        if cur is None or index > cur:
            return True
        self._state.show_toast(f"Only upcoming tracks can be {what}", problem=True)
        return False

    async def select(self) -> None:
        """5 / Enter: play from the selected track, or drop the picked-up one."""
        q = self.q
        if q.moving:
            await self.drop()
            return
        q.recenter = False
        row = q.selected_row
        if row is not None and q.queue_id is not None:
            await self._remote.queue_play(q.queue_id, row.item_id)

    async def pick_up(self) -> None:
        """Hold 5: pick up the selected track (or drop the one already picked up)."""
        q = self.q
        if q.moving:
            await self.drop()
            return
        if q.selected_row is None or not self._upcoming(q.selected, "moved"):
            return
        q.moving_from, q.recenter = q.selected, False
        self._state.touch()

    async def drop(self) -> None:
        """Put the picked-up track down where it is now: one move in Music Assistant."""
        q = self.q
        frm, to, row = q.moving_from, q.selected, q.selected_row
        q.moving_from = None
        self._state.touch()
        moved = frm is not None and row is not None and q.queue_id is not None and to != frm  # a shift of 0 means "play next"
        if moved and not await self._remote.queue_move(q.queue_id, row.item_id, to - frm):
            q.stale = True  # show the real order again
        self.sync()

    def cancel_move(self) -> bool:
        """Esc (or leaving the screen): put the picked-up track back. False when nothing was picked up."""
        q = self.q
        if q.moving_from is None:
            return False
        if q.row(q.moving_from) is not None and q.selected_row is not None:
            q.shift(q.selected, q.moving_from)
            q.selected = q.moving_from
        q.moving_from = None
        q.scroll()
        self._state.touch()
        self.sync()
        return True

    async def play_next(self) -> None:
        """N: the selected track plays after the current one."""
        s, q = self._state, self.q
        row, cur = q.selected_row, self.current()
        if row is None or q.moving or q.queue_id is None or not self._upcoming(q.selected, "moved"):
            return
        nxt = cur + 1 if cur is not None else q.offset
        if q.selected != nxt:
            if not await self._remote.queue_move(q.queue_id, row.item_id, 0):
                return
            if q.row(nxt) is not None and q.selected_row == row:
                q.shift(q.selected, nxt)  # the selection stays in place, on the track that was below
        s.show_toast(f"Plays next · {s.active_label}")

    async def remove(self) -> None:
        """Backspace: take the selected track out of the queue; U puts it back while the toast shows."""
        s, q = self._state, self.q
        row, index, queue_id = q.selected_row, q.selected, q.queue_id
        if row is None or q.moving or queue_id is None or not self._upcoming(index, "removed"):
            return
        if not await self._remote.queue_remove(queue_id, row.item_id):
            return
        if row in q.rows:
            q.rows.remove(row)
        player = self.player()
        if player is not None and player.queue_size:
            player.queue_size -= 1  # until Music Assistant says so
        q.undo = (row, index, queue_id)
        q.scroll()
        s.show_toast(f"Removed · {row.title}", UNDO_S, key=("U", "UNDO"))

    async def undo(self) -> None:
        """U: put the last removed track back where it was.

        Music Assistant adds it after the current track; it is then found
        there (a new queue item id) and moved back to its old place.
        """
        s, q = self._state, self.q
        if q.undo is None or s.toast_key is None or s.toast_text(time.monotonic()) is None:
            return
        row, index, queue_id = q.undo
        q.undo = None
        s.update(toast=None, toast_key=None)
        known = {r.item_id for r in q.rows}
        if not row.uri:
            s.show_toast("Cannot put this one back", problem=True)
            return
        if not await self._remote.queue_add_next(queue_id, row.uri):
            return  # refused: the remote toasts
        start = (self.current() or 0) + 1
        try:
            found = await self._remote.queue_items(queue_id, start, UNDO_SEARCH)
        except Exception as exc:  # noqa: BLE001 - the track is back, only not in its old place
            logger.warning("Undo: cannot find the track again: %s", exc)
            found = []
        at = next((start + i for i, r in enumerate(found) if r.uri == row.uri and r.item_id not in known), None)
        if at is not None and index > at:  # its old place, unless that is now played (the track moved on)
            await self._remote.queue_move(queue_id, found[at - start].item_id, index - at)
        s.show_toast("Back in the queue")
        q.stale = True
        self.sync()
