"""Music Assistant API: URL and token choice, and the token file (no server needed)."""

import asyncio
import json
import stat

from spinzero.config import normalize_ma_url as normalize_url
from spinzero.config import parse_config
from spinzero.ma_auth import StoredLogin, TokenStore
from spinzero.ma_client import MAService
from spinzero.state import AppState


def _service(tmp_path, **ma):
    cfg = parse_config({"music_assistant": ma}).music_assistant
    store = TokenStore(tmp_path / "ma.json")
    return MAService(cfg, AppState(), store=store), store


def test_normalize_url():
    assert normalize_url("192.168.1.10") == "http://192.168.1.10:8095"
    assert normalize_url(" mass.local/ ") == "http://mass.local:8095"
    assert normalize_url("https://mass.example.com") == "https://mass.example.com"
    assert normalize_url("http://10.0.0.2:9000") == "http://10.0.0.2:9000"
    assert normalize_url("fe80::1") == "http://[fe80::1]:8095"
    assert normalize_url("http://[fe80::1]") == "http://[fe80::1]:8095"
    assert normalize_url("") == ""


def test_token_store_is_private_and_has_no_password(tmp_path):
    store = TokenStore(tmp_path / "sub" / "ma.json")
    store.save(StoredLogin(url="http://ma:8095", token="tok", username="seb"))
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    data = json.loads(store.path.read_text())
    assert data == {"url": "http://ma:8095", "token": "tok", "username": "seb"}
    store.clear_token()
    assert store.load() == StoredLogin(url="http://ma:8095", token="", username="seb")


def test_token_store_survives_a_broken_file(tmp_path):
    store = TokenStore(tmp_path / "ma.json")
    store.path.write_text("not json")
    assert store.load() == StoredLogin()


def test_url_order_config_then_stored_then_live(tmp_path):
    svc, store = _service(tmp_path)
    assert svc._resolve_url() == ""  # noqa: SLF001
    svc._state.server_host = "192.168.1.20"  # noqa: SLF001
    assert svc._resolve_url() == "http://192.168.1.20:8095"  # noqa: SLF001
    store.save(StoredLogin(url="http://old:8095", token="t"))
    assert svc._resolve_url() == "http://old:8095"  # noqa: SLF001
    assert svc._resolve_url(prefer_live=True) == "http://192.168.1.20:8095"  # noqa: SLF001
    svc, _ = _service(tmp_path, url="http://fixed:8095")
    svc._state.server_host = "192.168.1.20"  # noqa: SLF001
    assert svc._resolve_url(prefer_live=True) == "http://fixed:8095"  # noqa: SLF001


def test_config_token_wins_and_is_never_written(tmp_path):
    svc, store = _service(tmp_path, token="cfg-token")
    store.save(StoredLogin(url="http://old:8095", token="stored"))
    assert svc._token_for() == "cfg-token"  # noqa: SLF001
    svc._remember("http://new:8095", "cfg-token")  # noqa: SLF001
    assert store.load() == StoredLogin(url="http://new:8095", token="stored")


def test_remember_keeps_a_working_login(tmp_path):
    svc, store = _service(tmp_path)
    svc._remember("http://ma:8095", "tok")  # noqa: SLF001
    assert store.load() == StoredLogin(url="http://ma:8095", token="tok")
    svc, store = _service(tmp_path, url="http://cfg:8095")
    svc._remember("http://cfg:8095", "tok2")  # noqa: SLF001
    assert store.load().url == "http://ma:8095" and store.load().token == "tok2"


def test_login_without_any_server_asks_for_the_address(tmp_path):
    svc, _ = _service(tmp_path)
    svc.submit_login("", "seb", "pw")
    assert svc._state.login.busy  # noqa: SLF001
    asyncio.run(svc._handle_login_request())  # noqa: SLF001
    login = svc._state.login  # noqa: SLF001
    assert login.error == "TYPE THE SERVER ADDRESS" and login.ask_server and login.focus == 0 and not login.busy


def test_unreachable_server_shows_server_not_found(tmp_path):
    svc, _ = _service(tmp_path)

    async def go():
        import aiohttp

        svc._session = aiohttp.ClientSession()  # noqa: SLF001
        try:
            svc.submit_login("127.0.0.1:9", "seb", "pw")
            await svc._handle_login_request()  # noqa: SLF001
        finally:
            await svc._session.close()  # noqa: SLF001

    asyncio.run(go())
    login = svc._state.login  # noqa: SLF001
    assert login.error == "SERVER NOT FOUND" and login.ask_server and not login.busy


def test_bad_server_address_is_a_login_error_not_a_crash(tmp_path):
    svc, _ = _service(tmp_path)
    svc.submit_login("1.2.3.4:80a", "seb", "pw")
    assert asyncio.run(svc._handle_login_request()) is False  # noqa: SLF001
    login = svc._state.login  # noqa: SLF001
    assert login.error == "CHECK THE SERVER ADDRESS" and login.ask_server and not login.busy


def test_hiding_the_server_row_moves_focus_off_it():
    from spinzero.state import LoginForm

    form = LoginForm()
    form.show_server()
    assert form.focus == 0
    form.hide_server()
    assert form.focus == 1 and not form.ask_server
    form.move_focus(-1)
    assert form.focus == 2


class _OldServerMusic:
    """Mimics music_assistant_client on a server whose schema refuses limit/offset on track listings."""

    def __init__(self, n: int) -> None:
        self.tracks = [type("Track", (), {"media_type": "track", "name": f"T{i}", "uri": f"x://track/{i}"})() for i in range(n)]
        self.calls: list[dict] = []

    async def get_playlist_tracks(self, item_id, provider, **kw):
        self.calls.append(kw)
        if "limit" in kw or "offset" in kw:
            raise RuntimeError("Command not available due to incompatible server version")
        return self.tracks


def _with_fake_client(service, music, schema):
    service._client = type("Client", (), {"server_info": type("Info", (), {"schema_version": schema})(), "music": music})()
    service._client.get_media_item_image_url = lambda *_a, **_k: None


def test_old_server_gets_whole_playlist_once_and_pages_locally(tmp_path):
    from spinzero.library import PAGE, LibItem

    service, _ = _service(tmp_path)
    music = _OldServerMusic(PAGE + 5)
    _with_fake_client(service, music, schema=80)
    playlist = LibItem("Mix", kind="media", media_type="playlist", uri="library://playlist/7")

    async def go():
        first, done1 = await service.children("item", playlist, 0, "all")
        second, done2 = await service.children("item", playlist, PAGE, "all")
        return first, done1, second, done2

    first, done1, second, done2 = asyncio.run(go())
    assert [i.title for i in first if i.is_track][:2] == ["T0", "T1"] and not done1
    assert [i.title for i in second] == [f"T{i}" for i in range(PAGE, PAGE + 5)] and done2
    assert music.calls == [{}]  # one unpaged call, the second page came from the copy


def test_new_server_pages_on_the_server(tmp_path):
    from spinzero.library import PAGE, LibItem

    service, _ = _service(tmp_path)

    class NewMusic(_OldServerMusic):
        async def get_playlist_tracks(self, item_id, provider, **kw):
            self.calls.append(kw)
            return self.tracks[kw["offset"] : kw["offset"] + kw["limit"]]

    music = NewMusic(3)
    _with_fake_client(service, music, schema=130)
    playlist = LibItem("Mix", kind="media", media_type="playlist", uri="library://playlist/7")
    asyncio.run(service.children("item", playlist, 0, "all"))
    assert music.calls == [{"limit": PAGE, "offset": 0}]


def test_paging_schemas_match_the_client_library():
    from music_assistant_client import constants as c

    from spinzero.ma_client import PAGED_LISTING_SCHEMA

    assert PAGED_LISTING_SCHEMA == {
        "get_album_tracks": c.ALBUM_TRACKS_LISTING_SCHEMA_VERSION,
        "get_artist_albums": c.ARTIST_LISTING_SCHEMA_VERSION,
        "get_artist_tracks": c.ARTIST_LISTING_SCHEMA_VERSION,
        "get_playlist_tracks": c.PLAYLIST_PODCAST_LISTING_SCHEMA_VERSION,
        "get_podcast_episodes": c.PLAYLIST_PODCAST_LISTING_SCHEMA_VERSION,
        "browse": c.VERSIONS_BROWSE_LISTING_SCHEMA_VERSION,
    }


def test_sound_settings_reach_the_config_api(tmp_path):
    """self._config is the SpinZero config, so the client's config API needs its own name."""
    from spinzero.sound import SoundSettings

    service, _ = _service(tmp_path)
    saved = []

    class ConfigApi:
        async def get_player_dsp_config(self, player_id):
            return type("DSP", (), {"enabled": False, "filters": []})()

        async def save_player_dsp_config(self, player_id, config):
            saved.append((player_id, config))
            return config

    service._client = type("Client", (), {"config": ConfigApi(), "server_info": None})()

    async def go():
        got = await service.sound_get("kitchen")
        await service.sound_save("kitchen", SoundSettings(bass=2))
        return got

    assert asyncio.run(go()) == SoundSettings()
    assert saved and saved[0][0] == "kitchen"


def test_home_assistant_tokens_are_told_apart_from_music_assistant_ones():
    import base64
    import json

    from spinzero.ma_auth import looks_like_home_assistant_token

    def jwt(claims: dict) -> str:
        body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
        return f"eyJhbGciOiJIUzI1NiJ9.{body}.c2ln"

    assert looks_like_home_assistant_token(jwt({"iss": "abc123", "iat": 1797063507, "exp": 2112423507}))
    assert not looks_like_home_assistant_token(jwt({"sub": "user1", "jti": "t1", "exp": 2112423507, "is_long_lived": True}))
    assert not looks_like_home_assistant_token("not-a-jwt")
    assert not looks_like_home_assistant_token("a.%%%.c")
