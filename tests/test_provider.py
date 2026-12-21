"""Where music plays from: the LOCAL / PLEX / SPOT tag on library rows, the queue and Now Playing."""

from types import SimpleNamespace

from PIL import ImageChops

from spinzero.library import LibItem, ListPage, detail_header, provider_tag, root_page
from spinzero.ma_client import lib_item_from_ma, provider_of, queue_item_provider, queue_row_from_ma
from spinzero.mock import MOCK_SELF_ID, mock_players
from spinzero.state import AppState
from spinzero.ui import Renderer


def _mapping(domain: str, *, available: bool = True) -> SimpleNamespace:
    return SimpleNamespace(provider_domain=domain, available=available)


def _track(provider: str = "library", *mappings: SimpleNamespace) -> SimpleNamespace:
    return SimpleNamespace(media_type="track", name="Song", uri="library://track/1", provider=provider,
                           provider_mappings=list(mappings), artists=[], album=None,
                           duration=200, track_number=1)


def test_tags_are_short_and_known_services_have_their_own():
    assert provider_tag("filesystem_local") == provider_tag("filesystem_smb") == "LOCAL"
    assert (provider_tag("plex"), provider_tag("spotify"), provider_tag("tidal")) == ("PLEX", "SPOT", "TIDAL")
    assert provider_tag("") == provider_tag("library") == ""
    assert provider_tag("nugs_net") == "NUGS"  # an unknown one: its first letters
    assert all(len(provider_tag(d)) <= 5 for d in ("filesystem_local", "apple_music", "audiobookshelf", "verylongname"))


def test_a_library_item_plays_from_an_available_mapping_local_first():
    item = _track("library", _mapping("spotify"), _mapping("filesystem_local", available=False), _mapping("plex"))
    assert provider_of(item) == "plex"  # local is not available, a media server beats a stream service
    assert provider_of(_track("library", _mapping("spotify"), _mapping("filesystem_smb"))) == "filesystem_smb"
    assert provider_of(_track("library")) == ""
    assert provider_of(_track("spotify--x7Fq")) == "spotify"  # no mappings: the instance id's domain
    assert lib_item_from_ma(_track("library", _mapping("tidal")), None).provider == "tidal"


def test_a_queue_item_names_the_stream_ma_picked():
    media = _track("library", _mapping("filesystem_local"), _mapping("spotify"))
    picked = SimpleNamespace(queue_item_id="q1", name="Song", duration=200, media_item=media,
                             streamdetails=SimpleNamespace(provider="spotify--a1"))
    assert queue_item_provider(picked) == "spotify"
    not_yet = SimpleNamespace(**{**vars(picked), "streamdetails": None})
    assert queue_row_from_ma(not_yet).provider == "filesystem_local"


def test_rows_and_now_playing_draw_the_tag_and_leave_player_for_it():
    r = Renderer()
    s = AppState()
    s.update(api_status="connected", self_player_id=MOCK_SELF_ID, view="library")
    s.players.update(mock_players())
    frames = []
    for provider in ("", "plex"):
        item = LibItem("Album", "Band", "media", "album", "x://album/1", provider=provider)
        s.library_stack[:] = [root_page(), ListPage("ALBUMS", "lib:album", items=[item], done=True)]
        frames.append(r.render(s, now=0.0))
    changed = ImageChops.difference(*frames).getbbox()
    assert changed is not None and changed[0] > 240  # the tag sits at the row's right end, nothing else moved
    # an album's own tracks share its tag, so only its header carries it
    album = LibItem("Album", "Band", "media", "album", "x://album/1", provider="plex")
    assert detail_header(album).provider == "plex"
    s.update(active_player_id="kitchen", view="now")
    assert s.now_playing().provider == "plex"
