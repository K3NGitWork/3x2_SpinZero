"""Step 3: the five screens, the active player and its routing, hold 5."""

import asyncio
import time
from types import SimpleNamespace

from spinzero.config import parse_config
from spinzero.control import ActivePlayer
from spinzero.display import ImageDisplay
from spinzero.input import KeyEvent
from spinzero.keymap import Action, lookup
from spinzero.ma_client import MAService, player_from_ma, with_size
from spinzero.main import App
from spinzero.mock import MOCK_SELF_ID, mock_players
from spinzero.state import AppState, Player, view_step


def _connected_state(active: str | None) -> AppState:
    s = AppState()
    s.update(api_status="connected", self_player_id=MOCK_SELF_ID, active_player_id=active)
    s.players = mock_players()
    return s


# -- navigation -------------------------------------------------------------


def test_carousel_wraps_both_ways():
    assert view_step("now", -1) == "library" and view_step("now", 1) == "queue"
    assert view_step("queue", 1) == "sound" and view_step("sound", 1) == "players"
    assert view_step("library", 1) == "now" and view_step("players", -1) == "sound"


def test_screen_keys():
    assert lookup("KEY_F1", "now") is Action.GO_LIBRARY
    assert lookup("KEY_F2", "queue") is Action.GO_NOW
    assert lookup("KEY_F3", "now") is Action.GO_QUEUE
    assert lookup("KEY_F4", "now") is Action.GO_PLAYERS
    assert lookup("KEY_F5", "now") is Action.GO_SOUND
    assert lookup("KEY_SLASH", "players") is Action.SEARCH
    assert lookup("KEY_4", "now") is Action.PREV_TRACK
    assert lookup("KEY_4", "library") is Action.SELECT_UP
    assert lookup("KEY_6", "queue") is Action.SELECT_DOWN
    assert lookup("KEY_8", "sound") is Action.VOL_UP


# -- active player ------------------------------------------------------------


def test_this_device_is_active_by_default_and_when_the_api_is_down():
    s = _connected_state("kitchen")
    assert not s.active_is_self and s.active_label == "Kitchen" and s.active_icon == "cast"
    s.update(api_status="offline")
    assert s.active_is_self  # the choice is kept for when the API is back
    assert s.active_player_id == "kitchen"
    s = _connected_state(None)
    assert s.active_is_self and s.active_icon == "speaker"


def test_now_playing_follows_another_player():
    s = _connected_state("living")
    np = s.now_playing()
    assert np.remote and np.title == "Velvet" and np.volume == 45  # group volume
    assert np.player == "Living room + 1" and np.player_icon == "group"


class _Recorder:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        async def call(*args):
            self.calls.append((name, *args))

        return call


def test_routing_sendspin_for_this_device_api_for_other_players():
    async def go():
        s = _connected_state(None)
        sendspin, remote = _Recorder(), _Recorder()
        player = ActivePlayer(s, sendspin, remote)
        await player.play_pause()
        await player.change_volume(5)
        s.update(active_player_id="kitchen")
        await player.play_pause()
        await player.change_volume(5)
        await player.toggle_mute()
        await player.cycle_repeat()
        s.update(active_player_id="living")
        await player.change_volume(-50)
        return sendspin.calls, remote.calls

    sendspin, remote = asyncio.run(go())
    assert sendspin == [("play_pause",), ("change_volume", 5)]
    assert remote == [
        ("play_pause", "kitchen"),
        ("set_volume", "kitchen", 40),
        ("set_mute", "kitchen", True),
        ("set_repeat", "kitchen", "all"),
        ("set_volume", "living", 0),
    ]


def test_active_player_that_goes_offline_falls_back_with_a_toast(tmp_path):
    cfg = parse_config(None).music_assistant
    s = _connected_state("kitchen")
    svc = MAService(cfg, s)
    s.players["kitchen"].available = False
    svc._check_active_player()  # noqa: SLF001
    assert s.active_player_id is None and s.active_is_self
    assert "Kitchen offline · now on" in (s.toast_text(time.monotonic()) or "")


def test_player_from_ma_reads_a_music_assistant_player():
    player = SimpleNamespace(
        player_id="kitchen",
        name="Kitchen",
        type="player",
        available=True,
        enabled=True,
        hide_in_ui=False,
        playback_state="playing",
        volume_level=30,
        volume_muted=False,
        group_volume=None,
        group_volume_muted=False,
        group_members=[],
        synced_to=None,
        active_source="kitchen",
        elapsed_time=None,
        elapsed_time_last_updated=None,
        current_media=SimpleNamespace(
            title="Song", artist="Band", image_url="/imageproxy?path=x", duration=200.0,
            source_id="kitchen", elapsed_time=None,
        ),
    )
    queue = SimpleNamespace(
        queue_id="kitchen", active=True, elapsed_time=12.0, elapsed_time_last_updated=time.time(),
        shuffle_enabled=True, repeat_mode="one", current_item=None,
    )
    player = player_from_ma(player, {"kitchen": queue}, lambda u: "http://ma:8095" + u if u else None)
    assert player is not None
    assert (player.title, player.artist, player.volume, player.shuffle, player.repeat) == ("Song", "Band", 30, True, "one")
    assert player.image_url == "http://ma:8095/imageproxy?path=x"
    assert 11_000 < player.position_ms() < 14_000
    hidden = SimpleNamespace(**{**vars(player), "type": "protocol"})
    assert player_from_ma(hidden, {}, lambda u: u) is None


def test_with_size_only_touches_the_image_proxy():
    assert with_size("http://ma:8095/imageproxy?path=a&size=0", 120) == "http://ma:8095/imageproxy?path=a&size=120"
    assert with_size("http://cdn/cover.jpg", 120) == "http://cdn/cover.jpg"


def test_player_label_for_a_synced_leader():
    s = _connected_state(None)
    assert s.player_label(s.players["living"]) == "Living room + 1"
    assert Player("x", "X").is_group is False


# -- hold 5 -----------------------------------------------------------------


def test_hold_5_on_a_list_screen():
    async def go():
        cfg = parse_config({"ui": {"dim_after_s": 0, "hold_ms": 200}, "logging": {"file": None}})
        app = App(cfg, ImageDisplay(), mock=True)
        seen: list[Action] = []

        async def record(action):
            seen.append(action)

        app.dispatch = record
        app.state.update(view="players")
        # short press: the main action, on release
        app.on_key(KeyEvent("KEY_5"))
        await asyncio.sleep(0.05)
        assert seen == []
        app.on_key(KeyEvent("KEY_5", up=True))
        await asyncio.sleep(0.01)
        # long press: the second action fires once while held, the release does nothing
        app.on_key(KeyEvent("KEY_5"))
        app.on_key(KeyEvent("KEY_5", repeat=True))
        await asyncio.sleep(0.3)
        app.on_key(KeyEvent("KEY_5", repeat=True))
        app.on_key(KeyEvent("KEY_5", up=True))
        await asyncio.sleep(0.01)
        # Now Playing: 5 acts on press
        app.state.update(view="now")
        app.on_key(KeyEvent("KEY_5"))
        app.on_key(KeyEvent("KEY_5", up=True))
        await asyncio.sleep(0.01)
        return seen

    assert asyncio.run(go()) == [Action.MAKE_ACTIVE, Action.MOVE_HERE, Action.PLAY_PAUSE]


def test_hold_5_ignores_a_screen_change_mid_press():
    async def go():
        cfg = parse_config({"ui": {"dim_after_s": 0, "hold_ms": 200}, "logging": {"file": None}})
        app = App(cfg, ImageDisplay(), mock=True)
        seen: list[Action] = []

        async def record(action):
            seen.append(action)

        app.dispatch = record
        app.state.update(view="players")
        app.on_key(KeyEvent("KEY_5"))
        app.state.update(view="library")
        app.on_key(KeyEvent("KEY_5", up=True))
        await asyncio.sleep(0.3)
        return seen

    assert asyncio.run(go()) == []


def test_a_failed_cover_is_retried_later(monkeypatch):
    from spinzero import state as state_mod

    cache = state_mod.ImageCache()
    assert cache.get("http://x/a.jpg", 120) is None and ("http://x/a.jpg", 120) in cache.wanted
    cache.fail("http://x/a.jpg", 120)
    assert cache.get("http://x/a.jpg", 120) is None and not cache.wanted
    monkeypatch.setattr(state_mod, "IMAGE_RETRY_S", 0)
    cache.get("http://x/a.jpg", 120)
    assert ("http://x/a.jpg", 120) in cache.wanted


def test_this_device_is_found_behind_the_universal_player():
    """MA lists a Sendspin client as a universal player with its own id (checked on MA 2.10.15)."""
    s = AppState()
    s.update(api_status="connected", self_player_id="sendspin-client-id")
    s.players = {
        "up2d7eb7de": Player("up2d7eb7de", "SpinZero", protocol_ids=frozenset({"sendspin-client-id"})),
        "kitchen": Player("kitchen", "Kitchen"),
    }
    assert s.self_ma_player_id == "up2d7eb7de"
    s.update(active_player_id="up2d7eb7de")
    assert s.active_is_self and s.active_player is s.players["up2d7eb7de"]
    s.update(active_player_id="kitchen")
    assert not s.active_is_self


def test_player_from_ma_collects_protocol_ids():
    player = SimpleNamespace(
        player_id="up2d7eb7de", name="SpinZero", type="player", available=False, enabled=True, hide_in_ui=False,
        playback_state="idle", current_media=None, active_source="up2d7eb7de",
        output_protocols=[SimpleNamespace(output_protocol_id="native"), SimpleNamespace(output_protocol_id="abc")],
        protocols=[SimpleNamespace(protocol_id="def")],
    )
    player = player_from_ma(player, {}, lambda u: u)
    assert player is not None and player.protocol_ids == {"abc", "def"}


# -- Players screen -------------------------------------------------------------


def _players_app():
    from spinzero.mock import MockMA, MockSendspin
    from spinzero.players import PlayersScreen, build_rows

    s = _connected_state(None)
    sendspin, remote = MockSendspin(s), MockMA(s)
    sendspin.load_static(0)
    s.update(view="players")
    return s, PlayersScreen(s, sendspin, remote), build_rows


def test_players_rows_this_device_first_followers_under_their_leader():
    s, _screen, build_rows = _players_app()
    rows = build_rows(s)
    assert [r.key for r in rows] == [MOCK_SELF_ID, "living", "bedroom", "kitchen", "office"]
    assert rows[0].is_self and rows[1].expandable and not rows[-1].player.available
    s.players_expanded.add("living")
    assert [r.key for r in build_rows(s)][1:4] == ["living", "living/living", "living/dining"]


def test_players_make_active_move_here_and_row_volume():
    s, screen, build_rows = _players_app()

    async def go():
        screen.move(3)  # kitchen
        screen.make_active()
        assert s.active_player_id == "kitchen" and not s.active_is_self
        screen.move(-2)  # living room group
        await screen.change_volume(5)
        assert s.players["living"].group_volume == 50 and s.players["living"].volume == 50
        screen.expand(True)
        screen.move(2)  # dining room, a member
        await screen.change_volume(-5)
        assert s.players["dining"].volume == 35
        screen.expand(False)  # Left on a member: back to the closed group
        assert s.players_cursor == "living" and "living" not in s.players_expanded
        await screen.move_here()  # kitchen's music moves to the living room
        assert s.active_player_id == "living" and s.players["living"].title == "Slow Motion"
        assert "Moved to Living room + Dining room" in (s.toast_text(time.monotonic()) or "")
        screen.move(10)  # office, offline
        screen.make_active()
        assert s.active_player_id == "living"

    asyncio.run(go())


def test_players_this_device_goes_over_sendspin():
    s, screen, _ = _players_app()

    async def go():
        await screen.change_volume(5)
        await screen.play_pause()

    asyncio.run(go())
    assert s.volume == 65 and s.playback == "paused"


def test_players_follower_active_marked_and_guards():
    s, screen, build_rows = _players_app()
    s.update(active_player_id="dining")  # a follower of the living room
    s.players_expanded.add("living")
    rows = {r.key: r for r in build_rows(s)}
    assert rows["living/dining"].is_active(s) and not rows["living/living"].is_active(s)
    assert rows["bedroom"].off

    async def go():
        s.update(players_cursor="living")
        await screen.move_here()  # dining already plays the living room's queue
        assert s.active_player_id == "dining"
        assert "Already playing here" in (s.toast_text(time.monotonic()) or "")
        s.update(players_cursor="office")
        await screen.change_volume(5)  # unavailable: nothing is sent
        assert s.players["office"].volume is None

    asyncio.run(go())


def test_this_device_keeps_its_own_row_while_following():
    s, _screen, build_rows = _players_app()
    s.players[MOCK_SELF_ID].synced_to = "living"
    assert build_rows(s)[0].key == MOCK_SELF_ID
