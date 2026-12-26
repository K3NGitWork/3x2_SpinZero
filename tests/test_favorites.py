"""Favorites: Music Assistant is the only store; the L key, the marks and changes made elsewhere."""

import asyncio
import re
import time
from types import SimpleNamespace

import pytest
from PIL import ImageChops

from spinzero.favorites import FavoriteBook, FavoriteKey, can_be_favorite, delete_old_pins
from spinzero.input import KeyEvent
from spinzero.keymap import HELP_PAGES, Action, lookup
from spinzero.library import LibraryScreen, ListPage, detail_header, root_page
from spinzero.mock import MOCK_SELF_ID, MockMA, MockSendspin, mock_library, mock_players
from spinzero.state import AppState
from spinzero.ui import Renderer

LIB, SPOT = "library://track/5", "spotify://track/x"


def _state(**changes) -> AppState:
    s = AppState()
    s.update(**{"api_status": "connected", "self_player_id": MOCK_SELF_ID, "view": "library", **changes})
    s.players = mock_players()
    return s


def _toast(s: AppState) -> tuple[str, bool]:
    return s.toast_text(time.monotonic()) or "", s.toast_problem


class Remote:
    """Answers set_favorite when told to."""

    def __init__(self, s: AppState, *, ok: bool = True) -> None:
        self.s, self.ok, self.calls, self.go = s, ok, [], asyncio.Event()

    async def favorite_state(self, uri):
        return False

    async def set_favorite(self, uri, favorite):
        self.calls.append(favorite)
        await self.go.wait()
        if not self.ok:
            self.s.show_toast("Music Assistant refused that", problem=True)
        return self.ok


# -- the key ----------------------------------------------------------------------


def test_the_change_shows_at_once_and_is_undone_when_refused():
    async def go(ok: bool):
        s = _state()
        s.favorites.put([LIB], False)
        remote = Remote(s, ok=ok)
        press = asyncio.create_task(FavoriteKey(s, remote).toggle(LIB))
        await asyncio.sleep(0)
        assert s.favorites.get(LIB) is True  # before the answer
        remote.go.set()
        await press
        return s

    s = asyncio.run(go(True))
    assert s.favorites.get(LIB) is True and _toast(s) == ("Added to favorites", False)
    s = asyncio.run(go(False))
    assert s.favorites.get(LIB) is False and _toast(s) == ("Music Assistant refused that", True)


def test_pressing_again_before_the_answer_sends_the_last_wish():
    async def go():
        s = _state()
        s.favorites.put([LIB], False)
        remote = Remote(s)
        key = FavoriteKey(s, remote)
        press = asyncio.create_task(key.toggle(LIB))
        await asyncio.sleep(0)
        await key.toggle(LIB)
        assert s.favorites.get(LIB) is False
        remote.go.set()
        await press
        assert remote.calls == [True, False] and s.favorites.known[LIB] is False
        assert _toast(s) == ("Removed from favorites", False)

    asyncio.run(go())


def test_without_a_connection_nothing_changes():
    s = _state(api_status="offline")
    s.favorites.put([LIB], True)
    remote = Remote(s)
    asyncio.run(FavoriteKey(s, remote).toggle(LIB))
    assert not remote.calls and s.favorites.get(LIB) is True
    assert _toast(s) == ("Not connected to Music Assistant", True)


def test_episodes_and_foreign_audio_cannot_be_favorites():
    assert can_be_favorite(LIB) and can_be_favorite("builtin://radio/http://x/y")
    for uri in ("library://podcast_episode/1", "http://stream/1", "", "spotify://track/"):
        assert not can_be_favorite(uri)
        s = _state()
        remote = Remote(s)
        asyncio.run(FavoriteKey(s, remote).toggle(uri))
        assert not remote.calls and _toast(s)[1]


def test_l_works_in_the_library_and_on_now_playing_but_types_in_search():
    from spinzero.config import parse_config
    from spinzero.display import ImageDisplay
    from spinzero.main import App

    assert lookup("KEY_L", "now") is lookup("KEY_L", "library") is Action.FAVORITE
    assert lookup("KEY_L", "queue") is None and lookup("KEY_F", "library") is Action.SELECT_UP
    assert lookup("KEY_PAGEUP", "library") is Action.PAGE_UP  # Fn+L

    async def go():
        app = App(parse_config({"ui": {"dim_after_s": 0}, "logging": {"file": None}}), ImageDisplay(), mock=True)
        app._make_services()  # noqa: SLF001
        s = app.state
        s.update(api_status="connected", self_player_id=MOCK_SELF_ID)
        s.players = mock_players()
        MockSendspin(s).load_static(2)  # Velvet, not a favorite
        app.on_key(KeyEvent("KEY_L"))
        await asyncio.sleep(0.2)
        assert s.now_playing().favorite and _toast(s) == ("Added to favorites", False)
        app.library.open_search()
        app.on_key(KeyEvent("KEY_L"))
        assert s.search_text == "l"

    asyncio.run(go())


# -- the Library --------------------------------------------------------------------


def test_the_top_level_has_five_rows_and_scrolls():
    s = _state()
    screen = LibraryScreen(s, MockMA(s))
    page = screen.page
    assert [i.title for i in page.items] == ["Search…", "Recently played", "Favorites", "Library", "Services"]
    for row, top in enumerate((0, 0, 0, 0, 1)):
        assert (page.selected, page.top) == (row, top)
        screen.move(1)
    assert page.selected == 4  # stays on the last row
    screen.move(-4)
    assert (page.selected, page.top) == (0, 0)
    # the scroll bar: right-hand track, its bright part at the top, then at the bottom
    def bar():
        img = Renderer().render(s, now=0.0)
        return [y for y in range(20, 132) if img.getpixel((313, y)) == (0x8C, 0x8C, 0x8C)]
    first = bar()
    screen.move(4)
    last = bar()
    assert first[0] == 20 and last[-1] >= 130 and last[0] > first[0]


def test_an_open_favorites_list_follows_changes_and_keeps_the_selection():
    async def go():
        s = _state()
        remote = MockMA(s)
        screen = LibraryScreen(s, remote)
        remote.on_update = screen.sync
        screen.move(2)
        await screen.select()
        await asyncio.sleep(0.1)
        titles = [i.title for i in screen.page.items]
        assert "Low Tide" in titles
        screen.move(titles.index("Low Tide"))
        await remote.set_favorite("mock://artist/Hollow Pines", True)  # made elsewhere
        await asyncio.sleep(0.5)
        assert "Hollow Pines" in [i.title for i in screen.page.items]
        assert screen.page.selected_item().title == "Low Tide"
        await screen.toggle_favorite()
        await asyncio.sleep(0.5)
        assert "Low Tide" not in [i.title for i in screen.page.items]
        assert screen.page.selected_item() is not None

    asyncio.run(go())


def test_removing_the_last_favorite_leaves_an_empty_list():
    async def go():
        s = _state()
        remote = MockMA(s)
        remote._favorites = {"mock://album/Low Tide"}  # noqa: SLF001
        screen = LibraryScreen(s, remote)
        remote.on_update = screen.sync
        screen.move(2)
        await screen.select()
        await asyncio.sleep(0.1)
        await screen.toggle_favorite()
        await asyncio.sleep(0.5)
        assert screen.page.items == [] and screen.page.selected_item() is None
        Renderer().render(s)

    asyncio.run(go())


def test_folders_and_actions_are_left_alone():
    s = _state()
    remote = Remote(s)
    screen = LibraryScreen(s, remote)
    asyncio.run(screen.toggle_favorite())  # the Search row
    assert not remote.calls and _toast(s) == ("", False)


def _boxes(s: AppState, uri: str) -> tuple[int, int, int, int]:
    """Where the frame changes when ``uri`` becomes a favorite."""
    frames = []
    for favorite in (False, True):
        s.favorites.put([uri], favorite)
        s.touch()
        frames.append(Renderer().render(s, now=0.0))
    return ImageChops.difference(*frames).getbbox()


@pytest.mark.parametrize("row", ["list", "header", "track"])
def test_library_rows_show_the_heart(row):
    s = _state()
    lib = mock_library()
    album = lib["album"][0]
    tracks = [t for t in lib["track"] if t.subtitle.endswith(album.title)]
    if row == "list":
        item, page = album, ListPage("ALBUMS", "lib:album", items=[album], done=True)
    else:
        page = ListPage(album.title, "item", parent=album, items=[detail_header(album), *tracks], selected=2, done=True)
        item = album if row == "header" else tracks[0]
    s.library_stack[:] = [root_page(), page]
    left, top, right, bottom = _boxes(s, item.uri)
    assert right - left <= 11 and bottom - top <= 11 and left > 200


def test_now_playing_heart_sits_left_of_shuffle_for_every_player():
    for active in (None, "kitchen"):
        s = _state(view="now", active_player_id=active)
        MockSendspin(s).load_static(0)
        left, top, right, bottom = _boxes(s, s.now_playing().uri)
        assert right <= 278 and right > 255 and top >= 41 and bottom <= 54  # the tag moves left with it


def test_the_heart_stays_while_music_assistant_is_away():
    s = _state(view="now")
    MockSendspin(s).load_static(0)
    s.self_track = (s.title, LIB)
    s.favorites.put([LIB], True)
    s.players = {}
    s.update(api_status="offline", ma_status="offline")
    assert s.now_playing().favorite
    s.update(title="Another")
    assert not s.now_playing().favorite


# -- the Music Assistant side ----------------------------------------------------------


def _library_track(favorite):
    mapping = SimpleNamespace(provider_instance="spotify--a1", provider_domain="spotify", item_id="x", available=True)
    return SimpleNamespace(media_type="track", name="Song", uri=LIB, item_id="5", provider="library", favorite=favorite,
                           provider_mappings=[mapping], artists=[], album=None)


class Music:
    def __init__(self) -> None:
        self.favorite, self.calls, self.error = None, [], None

    async def get_library_item_by_prov_id(self, media_type, item_id, provider):
        return _library_track(self.favorite) if (provider, item_id) in (("library", "5"), ("spotify", "x")) else None

    async def add_item_to_favorites(self, uri):
        self.calls.append(("add", uri))
        if self.error:
            raise self.error

    async def set_item_favorite(self, uri, favorite):
        self.calls.append(("set", uri, favorite))

    async def remove_item_from_favorites(self, media_type, item_id):
        self.calls.append(("remove", media_type, item_id))


def _service(tmp_path, schema: int):
    from spinzero.config import MusicAssistantConfig
    from spinzero.ma_auth import TokenStore
    from spinzero.ma_client import MAService

    s = AppState()
    service = MAService(MusicAssistantConfig(), s, store=TokenStore(tmp_path / "login.json"))
    music = Music()
    service._client = SimpleNamespace(server_info=SimpleNamespace(schema_version=schema), music=music,  # noqa: SLF001
                                      get_media_item_image_url=lambda *_a, **_k: None)
    return service, s, music


def test_add_and_remove_on_new_and_old_servers(tmp_path):
    for schema, removal in ((133, ("set", SPOT, None)), (65, ("remove", "track", "5"))):
        service, _, music = _service(tmp_path, schema)
        assert asyncio.run(service.set_favorite(SPOT, True)) and asyncio.run(service.set_favorite(SPOT, False))
        assert music.calls == [("add", SPOT), removal]


def test_a_refusal_and_a_silent_server_are_problems(tmp_path, monkeypatch):
    from music_assistant_models.errors import MediaNotFoundError

    service, s, music = _service(tmp_path, 133)
    music.error = MediaNotFoundError("gone")
    assert not asyncio.run(service.set_favorite(SPOT, True))
    assert _toast(s) == ("Music Assistant refused that", True)

    async def hang(_uri):
        await asyncio.sleep(10)

    monkeypatch.setattr("spinzero.ma_client.FAVORITE_TIMEOUT_S", 0.02)
    music.add_item_to_favorites = hang
    assert not asyncio.run(service.set_favorite(SPOT, True))
    assert _toast(s) == ("No answer from Music Assistant", True)


def test_a_lookup_learns_every_uri_and_a_track_outside_the_library_is_no_favorite(tmp_path):
    service, s, music = _service(tmp_path, 133)
    music.favorite = True

    async def go():
        task = asyncio.create_task(service._look_up_favorites())  # noqa: SLF001
        assert s.favorites.get(SPOT) is None and s.favorites.get("tidal://track/9") is None  # asks
        await asyncio.sleep(0.02)
        task.cancel()

    asyncio.run(go())
    assert s.favorites.known == {SPOT: True, LIB: True, "spotify--a1://track/x": True, "tidal://track/9": False}


def test_a_change_made_elsewhere_arrives_as_an_event(tmp_path):
    updates = []
    service, s, _ = _service(tmp_path, 133)
    service.on_update = updates.append
    event = SimpleNamespace(object_id=LIB, data={"uri": LIB, "favorite": True, "user_id": "me"})
    service._on_favorite(event)  # noqa: SLF001
    assert s.favorites.get(LIB) is True and LIB in s.favorites.wanted and updates == [f"favorite:{LIB}"]
    event.data["favorite"] = False  # a dislike is not a favorite
    service._on_favorite(event)  # noqa: SLF001
    assert s.favorites.get(LIB) is False
    # new servers strip the flag from library events: it must not clear the heart
    s.favorites.put([LIB], True)
    item = SimpleNamespace(object_id=LIB, data={"uri": LIB, "media_type": "track", "favorite": None})
    service._on_library_item(item)  # noqa: SLF001
    assert s.favorites.get(LIB) is True

    service, s, _ = _service(tmp_path, 65)  # older: the library item itself says so
    mapping = {"provider_instance": "spotify--a1", "provider_domain": "spotify", "item_id": "x"}
    item = SimpleNamespace(object_id=LIB, data={"uri": LIB, "media_type": "track", "favorite": True, "provider_mappings": [mapping]})
    service._on_library_item(item)  # noqa: SLF001
    assert s.favorites.get(SPOT) is True
    service._on_library_item_deleted(item)  # noqa: SLF001
    assert s.favorites.get(SPOT) is False


def test_events_and_commands_exist_in_the_client_library():
    from music_assistant_client.music import Music as ClientMusic
    from music_assistant_models.enums import EventType, MediaType

    from spinzero.favorites import FAVORITE_TYPES

    assert EventType.FAVORITE_UPDATED and EventType.MEDIA_ITEM_UPDATED and EventType.MEDIA_ITEM_DELETED
    assert all(MediaType(t).value == t for t in FAVORITE_TYPES)
    for name in ("add_item_to_favorites", "set_item_favorite", "remove_item_from_favorites", "get_library_item_by_prov_id"):
        assert callable(getattr(ClientMusic, name))


def test_a_new_connection_forgets_what_was_known():
    book = FavoriteBook()
    book.put([LIB], True)
    book.want(SPOT)
    book.clear()
    assert book.get(LIB) is None and list(book.wanted) == [LIB]


# -- leftovers ----------------------------------------------------------------------------


def test_the_old_file_is_deleted(tmp_path):
    path = tmp_path / "pins.json"
    path.write_text("[]")
    delete_old_pins(path)
    delete_old_pins(path)  # already gone
    assert not path.exists()


def test_help_names_the_key_and_no_pins():
    words = [w for page in HELP_PAGES.values() for col in page for row in col for w in row]
    assert not [w for w in words if re.search(r"\bUN?PIN|\bPIN", w)]
    for view in ("library", "now"):
        assert ("L", "FAVORITE") in [row for col in HELP_PAGES[view] for row in col]
        assert all(len(col) * 15 <= 116 for col in HELP_PAGES[view])
