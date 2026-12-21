"""Library screen: drill-down, paging, search, pins and playback routing."""

import asyncio
import time

from spinzero.input import KeyEvent
from spinzero.keymap import Action, hold_action, lookup
from spinzero.library import PAGE, LibItem, LibraryScreen, ListPage, crumb, fit_top, is_pinned, root_page, window, with_headings
from spinzero.mock import MOCK_SELF_ID, MockMA, mock_library, mock_players
from spinzero.pins import MAX_PINS, PinStore
from spinzero.state import AppState


def _state(active: str | None = None) -> AppState:
    s = AppState()
    s.update(api_status="connected", self_player_id=MOCK_SELF_ID, active_player_id=active, view="library")
    s.players = mock_players()
    return s


def _screen(tmp_path, active: str | None = None, remote=None):
    s = _state(active)
    return s, LibraryScreen(s, remote or MockMA(s), PinStore(tmp_path / "pins.json"))


def _toast(s: AppState) -> str:
    return s.toast_text(time.monotonic()) or ""


async def _settle() -> None:
    await asyncio.sleep(0.1)


def _select_title(screen: LibraryScreen, title: str) -> None:
    page = screen.page
    screen.move([i.title for i in page.items].index(title) - page.selected)


# -- pure helpers -------------------------------------------------------------


def test_window_keeps_the_selection_in_view():
    assert window(0, 0, 10, 4) == 0
    assert window(5, 0, 10, 4) == 2
    assert window(1, 2, 10, 4) == 1
    assert window(3, 8, 5, 4) == 1  # the list got shorter


def test_breadcrumb_shows_the_level_above_and_this_one():
    a, b = ListPage("ALBUMS", "lib:album"), ListPage("Low Tide", "item")
    assert crumb([root_page()]) == (None, "LIBRARY")
    assert crumb([root_page(), a]) == ("LIBRARY", "ALBUMS")
    assert crumb([root_page(), a, b]) == ("ALBUMS", "Low Tide")


def test_rows_of_mixed_height_stay_in_view():
    items = with_headings(mock_library()["artist"] + mock_library()["album"])
    assert [i.height for i in items[:2]] == [14, 28]
    last = len(items) - 1
    top = fit_top(items, last, 0, 116)
    assert sum(i.height for i in items[top : last + 1]) <= 116
    assert fit_top(items, 1, top, 116) == 1


def test_keys_on_the_library_screen():
    assert lookup("KEY_N", "library") is Action.PLAY_NEXT
    assert lookup("KEY_P", "library") is Action.PIN
    assert lookup("KEY_LEFT", "library") is Action.FILTER_PREV
    assert lookup("KEY_SLASH", "now") is Action.SEARCH
    assert hold_action("library") is Action.ADD_TO_QUEUE


# -- drill-down -----------------------------------------------------------------


def test_open_an_album_and_play_its_rows(tmp_path):
    s, screen = _screen(tmp_path, active="kitchen")

    async def go():
        _select_title(screen, "Library")
        await screen.select()
        _select_title(screen, "Albums")
        await screen.select()
        await _settle()
        assert [i.title for i in screen.page.items][:2] == ["Low Tide", "Paper Rooms"]
        _select_title(screen, "Afterglow")
        await screen.select()
        await _settle()
        assert crumb(s.library_stack) == ("ALBUMS", "Afterglow")
        assert [i.title for i in screen.page.items][:4] == ["Afterglow", "Play", "Shuffle", "Velvet"]
        assert screen.page.selected == 1  # the header is never selected
        screen.move(-1)
        assert screen.page.selected == 1 and screen.page.top == 0
        _select_title(screen, "Neon Fern")
        await screen.select()  # a track plays now, replacing the queue
        assert s.players["kitchen"].title == "Neon Fern"
        assert _toast(s) == "Playing in Kitchen"
        await screen.add_to_queue()
        assert _toast(s) == "Added to queue · Kitchen"
        _select_title(screen, "Play")
        await screen.add_to_queue()  # hold 5 only adds tracks
        assert _toast(s) == "Added to queue · Kitchen"
        await screen.play_next()  # N on the Play row: the whole album
        assert _toast(s) == "Plays next · Kitchen"
        assert screen.back() and screen.back() and screen.back()
        assert not screen.back()  # top level: Esc goes on to Now Playing

    asyncio.run(go())


def test_this_device_plays_through_its_music_assistant_player(tmp_path):
    s, screen = _screen(tmp_path)
    calls = []

    class Remote(MockMA):
        async def play(self, player_id, item, option, *, shuffle=False):
            calls.append((player_id, item.title, option, shuffle))
            return True

    s, screen = _screen(tmp_path, remote=Remote(s))
    item = mock_library()["album"][0]
    screen.page.items = [LibItem("Shuffle", kind="action", action="shuffle")]
    screen.page.parent = item

    asyncio.run(screen.select())
    assert calls == [(MOCK_SELF_ID, "Low Tide", "replace", True)]

    s.players.pop(MOCK_SELF_ID)  # not in Music Assistant yet
    asyncio.run(screen.select())
    assert len(calls) == 1 and "is not in Music Assistant yet" in _toast(s)


def test_pages_load_more_near_the_end_and_drop_late_loads(tmp_path):
    s = _state()
    offsets = []

    class Remote:
        async def children(self, source, parent, offset, flt):
            offsets.append(offset)
            await asyncio.sleep(0.01)
            items = [LibItem(f"t{offset + i}", media_type="track", uri=f"u{offset + i}") for i in range(PAGE)]
            return items, offset + PAGE >= 2 * PAGE

    screen = LibraryScreen(s, Remote(), PinStore(tmp_path / "pins.json"))

    async def go():
        page = ListPage("TRACKS", "lib:track")
        screen._push(page)  # noqa: SLF001
        await _settle()
        assert len(page.items) == PAGE and not page.done
        screen.move(PAGE - 3)
        await _settle()
        assert len(page.items) == 2 * PAGE and page.done and offsets == [0, PAGE]
        page.generation += 1  # a reload happened meanwhile
        screen._load(page)  # noqa: SLF001
        page.generation += 1
        await _settle()
        assert len(page.items) == 2 * PAGE  # the late load was dropped

    asyncio.run(go())


def test_a_failed_load_shows_on_the_page(tmp_path):
    s = _state()

    class Remote:
        async def children(self, *args):
            raise RuntimeError("boom")

    screen = LibraryScreen(s, Remote(), PinStore(tmp_path / "pins.json"))

    async def go():
        page = ListPage("RADIO", "lib:radio")
        screen._push(page)  # noqa: SLF001
        await _settle()
        assert page.error == "COULD NOT LOAD" and not page.loading

    asyncio.run(go())


# -- search ---------------------------------------------------------------------


def test_search_waits_for_typing_to_pause_and_filters(tmp_path):
    s = _state()
    searches = []

    class Remote:
        async def search(self, text, flt):
            searches.append((text, flt))
            return [LibItem(text, media_type="track", uri="u")]

    screen = LibraryScreen(s, Remote(), PinStore(tmp_path / "pins.json"))

    async def go():
        screen.open_search()
        assert s.search_focus and screen.page.source == "search"
        for ch in "aino":
            screen.type_char(ch)
        await asyncio.sleep(0.5)
        assert searches == [("aino", "all")]  # one search after the last key
        screen.change_filter(1)
        await _settle()
        assert searches[-1] == ("aino", "artist")
        screen.leave_field()
        assert not s.search_focus
        s.update(search_focus=True)
        assert screen.back() and s.search_text == ""  # Esc clears the text first
        await _settle()
        assert screen.page.items == []
        assert screen.back() and len(s.library_stack) == 1  # then leaves search

    asyncio.run(go())


def test_typing_goes_to_the_search_field(tmp_path):
    from spinzero.config import parse_config
    from spinzero.display import ImageDisplay
    from spinzero.main import App

    async def go():
        app = App(parse_config({"ui": {"dim_after_s": 0}, "logging": {"file": None}}), ImageDisplay(), mock=True)
        app._make_services()  # run() does this before the first key
        s = app.state
        app.library = LibraryScreen(s, MockMA(s), PinStore(tmp_path / "pins.json"))
        s.update(view="library")
        app.library.open_search()
        for key in ("KEY_A", "KEY_I", "KEY_N"):
            app.on_key(KeyEvent(key))
        app.on_key(KeyEvent("KEY_5"))  # a digit is text here, not Select
        assert s.search_text == "ain5" and s.view == "library"
        app.on_key(KeyEvent("KEY_BACKSPACE"))
        assert s.search_text == "ain"
        app.on_key(KeyEvent("KEY_ESC"))  # clears the text
        app.on_key(KeyEvent("KEY_ESC"))  # leaves search
        assert s.search_text == "" and len(s.library_stack) == 1 and s.view == "library"
        app.on_key(KeyEvent("KEY_ESC"))  # top level: Now Playing
        await _settle()
        assert s.view == "now"
        app.on_key(KeyEvent("KEY_SLASH"))
        await _settle()
        assert s.view == "library" and s.search_focus

    asyncio.run(go())


# -- pins -------------------------------------------------------------------------


def test_pins_are_kept_on_the_device_up_to_nine(tmp_path):
    s, screen = _screen(tmp_path)
    tracks = mock_library()["track"]
    screen.page.items = tracks[:MAX_PINS + 1]
    for i in range(MAX_PINS + 1):
        screen.page.selected = i
        screen.toggle_pin()
    assert len(s.pins) == MAX_PINS and "unpin one first" in _toast(s)
    assert len(PinStore(tmp_path / "pins.json").load()) == MAX_PINS
    screen.page.selected = 0
    screen.toggle_pin()
    assert _toast(s) == "Unpinned" and not is_pinned(s.pins, tracks[0])
    screen.page.items = [LibItem("Albums", kind="folder", source="lib:album")]
    screen.toggle_pin()  # folders cannot be pinned
    assert len(s.pins) == MAX_PINS - 1


def test_a_pin_opens_by_looking_up_its_uri(tmp_path):
    s, screen = _screen(tmp_path)
    album = mock_library()["album"][0]
    PinStore(tmp_path / "pins.json").save([album.to_pin()])
    s, screen = _screen(tmp_path)
    assert s.pins[0]["uri"] == album.uri

    async def go():
        _select_title(screen, "Pinned")
        await screen.select()
        assert [i.title for i in screen.page.items] == ["Low Tide"]
        await screen.select()
        await _settle()
        assert screen.page.parent.payload is None or screen.page.title == "Low Tide"
        assert [i.title for i in screen.page.items][:2] == ["Low Tide", "Play"]

    asyncio.run(go())


def test_a_broken_pins_file_is_ignored(tmp_path):
    path = tmp_path / "pins.json"
    path.write_text("{not json")
    assert PinStore(path).load() == []
    path.write_text('[{"title": "x"}, {"uri": "u", "title": "y"}]')
    assert [p["title"] for p in PinStore(path).load()] == ["y"]


def test_all_tracks_of_an_artist(tmp_path):
    s, screen = _screen(tmp_path, active="kitchen")
    artist = next(a for a in mock_library()["artist"] if a.title == "Aino Vesala")

    async def go():
        screen._push(ListPage(artist.title, "item", parent=artist))  # noqa: SLF001
        await _settle()
        assert screen.page.items[0].title == "All tracks"
        await screen.select()
        await _settle()
        assert screen.page.parent is artist
        assert [i.title for i in screen.page.items][:2] == ["Harbour Lights", "Undertow"]

    asyncio.run(go())


def test_hold_5_queues_only_tracks_and_new_search_starts_empty(tmp_path):
    s, screen = _screen(tmp_path, active="kitchen")
    screen.page.items = [mock_library()["radio"][0]]

    async def go():
        await screen.add_to_queue()
        assert _toast(s) == ""
        s.update(search_text="old")
        screen.open_search()
        assert s.search_text == ""

    asyncio.run(go())


def test_search_results_are_grouped_and_headings_skipped(tmp_path):
    _, screen = _screen(tmp_path)

    async def go():
        screen.open_search()
        for ch in "aino":
            screen.type_char(ch)
        await asyncio.sleep(0.5)
        page = screen.page
        kinds = [(i.kind, i.title) for i in page.items]
        assert kinds[0] == ("heading", "ARTISTS") and ("heading", "ALBUMS") in kinds
        assert page.selected == 1
        screen.leave_field()
        screen.move(1)  # over the ALBUMS label
        assert page.selected_item().media_type == "album"
        screen.page_move(1)
        assert page.selected_item() is not None
        screen.change_filter(2)  # albums only: no labels
        await _settle()
        assert all(i.kind != "heading" for i in page.items)

    asyncio.run(go())


def test_tracklist_numbers_header_and_pin():
    from spinzero.library import detail_header, pinned_subtitle

    lib = mock_library()
    album = lib["album"][2]  # Afterglow, five tracks
    tracks = [t for t in lib["track"] if t.subtitle.endswith(album.title)]
    page = ListPage(album.title, "item", parent=album, items=[detail_header(album), *tracks], done=True)
    assert page.is_tracklist and page.track_number(tracks[1]) == 2
    assert page.header_subtitle(page.items[0]).startswith("Tessa Marlow · 5 tracks · ")
    assert is_pinned([album.to_pin()], page.items[0])  # the header carries the album's uri
    playlist = LibItem("Mix", "Playlist", "media", "playlist", "mock://playlist/mix")
    mixed = ListPage("Mix", "item", parent=playlist, items=[detail_header(playlist), tracks[3], tracks[0]], done=True)
    assert [mixed.track_number(t) for t in mixed.items[1:]] == [1, 2]  # place on the playlist, not on the album
    assert pinned_subtitle([]) == "Nothing pinned yet · P pins"
    assert pinned_subtitle([album.to_pin()]) == "1 of 9 · Afterglow"


def test_a_hanging_list_is_asked_again_then_offers_a_retry(tmp_path, monkeypatch):
    import spinzero.library as library

    monkeypatch.setattr(library, "LOAD_TIMEOUT_S", 0.05)
    monkeypatch.setattr("spinzero.mock.MOCK_DELAY_S", 0)

    class SlowMA(MockMA):
        hang = 2  # calls that never answer (a disk spinning up)

        async def children(self, *args):
            if self.hang:
                self.hang -= 1
                await asyncio.sleep(10)
            return await super().children(*args)

    async def go():
        s = AppState()
        remote = SlowMA(s)
        screen = LibraryScreen(s, remote, PinStore(tmp_path / "pins.json"))
        screen._push(ListPage("Mix", "item", parent=LibItem("Mix", kind="media", media_type="playlist", uri="library://playlist/1")))  # noqa: SLF001
        await asyncio.sleep(0.3)
        page = screen.page
        assert page.error == "NO ANSWER FROM MUSIC ASSISTANT" and not page.items  # asked twice, both hung
        await screen.select()  # 5 on the error: try again
        await asyncio.sleep(0.2)
        return page

    page = asyncio.run(go())
    assert page.error is None and not page.loading
