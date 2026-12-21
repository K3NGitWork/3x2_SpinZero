"""Queue screen: loading around the current track, playing, moving, removing and undo."""

import asyncio
import time

from spinzero.keymap import Action, hold_action, lookup
from spinzero.ma_client import queue_row_from_ma
from spinzero.mock import KITCHEN_CURRENT, KITCHEN_QUEUE_LEN, MOCK_SELF_ID, MockMA, mock_players
from spinzero.queue import QueueList, QueueRow, QueueScreen
from spinzero.state import AppState


def _screen(active: str | None = "kitchen") -> tuple[AppState, QueueScreen, MockMA]:
    s = AppState()
    s.update(api_status="connected", self_player_id=MOCK_SELF_ID, active_player_id=active, view="queue")
    s.players = mock_players()
    remote = MockMA(s)
    screen = QueueScreen(s, remote)
    remote.on_update = screen.sync
    return s, screen, remote


async def _settle() -> None:
    await asyncio.sleep(0.15)


def _titles(q: QueueList) -> list[str]:
    return [r.title for r in q.rows]


def _toast(s: AppState) -> str:
    return s.toast_text(time.monotonic()) or ""


def test_keys():
    assert lookup("KEY_N", "queue") is Action.PLAY_NEXT
    assert lookup("KEY_BACKSPACE", "queue") is Action.REMOVE
    assert lookup("KEY_U", "queue") is Action.UNDO
    assert hold_action("queue") is Action.PICK_UP


def test_window_helpers():
    q = QueueList(rows=[QueueRow(f"i{i}", f"T{i}", duration_s=60) for i in range(5)], offset=10, done=True)
    assert q.end == 15 and q.row(12).title == "T2" and q.row(9) is None
    q.center(11)
    assert (q.selected, q.top) == (12, 10)
    assert q.remaining_ms(11, 30_000) == (4 * 60_000 - 30_000, True)
    q.shift(12, 14)
    assert _titles(q) == ["T0", "T1", "T3", "T4", "T2"]


def test_row_from_music_assistant_uses_the_track_name():
    class Artist:
        name = "Aino Vesala"

    class Track:
        name, uri, media_type, artists, duration = "Harbour Lights", "lib://track/1", "track", [Artist()], 214

    class Item:
        queue_item_id, name, duration, media_item = "q1", "Aino Vesala - Harbour Lights", 214.0, Track()

    assert queue_row_from_ma(Item()) == QueueRow("q1", "Harbour Lights", "Aino Vesala", 214, "lib://track/1")


def test_opening_shows_the_current_track_and_selects_the_next():
    async def run():
        s, screen, _ = _screen()
        screen.open()
        await _settle()
        q = s.queue
        assert q.queue_id == "kitchen" and q.done and q.offset == 1  # 10 played rows above the current one
        assert q.selected == KITCHEN_CURRENT + 1 and q.top == KITCHEN_CURRENT - 1
        assert len(q.rows) == KITCHEN_QUEUE_LEN - 1

    asyncio.run(run())


def test_play_from_here_and_play_next():
    async def run():
        s, screen, _ = _screen()
        screen.open()
        await _settle()
        screen.move(2)
        target = s.queue.selected_row
        await screen.play_next()
        assert "Plays next" in _toast(s)
        await _settle()
        assert s.queue.row(KITCHEN_CURRENT + 1) == target
        screen.move(-2)  # the selection stayed where it was: back to the track that now plays next
        await screen.select()
        assert s.players["kitchen"].queue_index == KITCHEN_CURRENT + 1
        assert s.players["kitchen"].title == target.title

    asyncio.run(run())


def test_pick_up_move_and_drop():
    async def run():
        s, screen, remote = _screen()
        screen.open()
        await _settle()
        q = s.queue
        row = q.selected_row
        await screen.pick_up()
        assert q.moving
        screen.move(-1)  # cannot pass the current track
        assert q.selected == KITCHEN_CURRENT + 1
        screen.move(2)
        assert q.row(KITCHEN_CURRENT + 3) == row
        await screen.select()  # 5 drops it
        await _settle()
        assert not q.moving
        assert remote._queues["kitchen"][KITCHEN_CURRENT + 3] == row

    asyncio.run(run())


def test_cancel_puts_the_track_back():
    async def run():
        s, screen, _ = _screen()
        screen.open()
        await _settle()
        q = s.queue
        before = list(q.rows)
        await screen.pick_up()
        screen.move(3)
        assert screen.cancel_move()
        assert q.rows == before and not q.moving
        assert not screen.cancel_move()

    asyncio.run(run())


def test_played_and_current_tracks_stay_put():
    async def run():
        s, screen, _ = _screen()
        screen.open()
        await _settle()
        screen.move(-1)  # the current track
        await screen.pick_up()
        assert not s.queue.moving and "upcoming" in _toast(s)
        await screen.remove()
        assert len(s.queue.rows) == KITCHEN_QUEUE_LEN - 1

    asyncio.run(run())


def test_remove_and_undo():
    async def run():
        s, screen, remote = _screen()
        screen.open()
        await _settle()
        screen.move(2)
        index, row = s.queue.selected, s.queue.selected_row
        await screen.remove()
        assert row not in s.queue.rows
        assert s.toast_key == ("U", "UNDO") and "Removed" in _toast(s)
        await screen.undo()
        await _settle()
        rows = remote._queues["kitchen"]
        assert rows[index].uri == row.uri and len(rows) == KITCHEN_QUEUE_LEN
        assert "Back in the queue" in _toast(s)
        await screen.undo()  # only once
        assert len(remote._queues["kitchen"]) == KITCHEN_QUEUE_LEN

    asyncio.run(run())


def test_undo_ends_with_the_toast():
    async def run():
        s, screen, remote = _screen()
        screen.open()
        await _settle()
        await screen.remove()
        s.show_toast("Something else")
        await screen.undo()
        assert len(remote._queues["kitchen"]) == KITCHEN_QUEUE_LEN - 1

    asyncio.run(run())


def test_changes_elsewhere_reload_the_rows():
    async def run():
        s, screen, remote = _screen()
        screen.open()
        await _settle()
        rows = remote._queues["kitchen"]
        rows.insert(20, QueueRow("x", "From the phone"))
        remote._updated("kitchen")
        await _settle()
        assert "From the phone" in _titles(s.queue)

    asyncio.run(run())


def test_another_player_shows_its_own_queue():
    async def run():
        s, screen, _ = _screen()
        screen.open()
        await _settle()
        s.active_player_id = None  # this device
        screen.sync()
        await _settle()
        assert s.queue.queue_id == MOCK_SELF_ID and len(s.queue.rows) == 3

    asyncio.run(run())


def test_a_failed_load_does_not_retry_in_a_loop():
    async def run():
        s, screen, remote = _screen()
        screen.open()
        await _settle()
        calls = 0

        async def broken(*_args):
            nonlocal calls
            calls += 1
            raise ConnectionError("down")

        remote.queue_items = broken
        screen.move(len(s.queue.rows))  # to the end: but the window is the whole queue, so force a load
        s.queue.done = False
        screen.sync()
        await _settle()
        assert calls == 1 and s.queue.error

    asyncio.run(run())


def test_an_own_change_keeps_the_selection():
    async def run():
        s, screen, _ = _screen()
        screen.open()
        await _settle()
        screen.move(3)
        row = s.queue.selected_row
        screen.sync("kitchen")  # what Music Assistant sends after any change
        await _settle()
        assert s.queue.selected_row == row

    asyncio.run(run())
