"""Music Assistant API client: finding the server, logging in, staying connected.

Sendspin makes SpinZero a speaker; this connection makes it a remote: it keeps
``AppState.players`` in step with every Music Assistant player and sends
transport and volume commands to players other than this one, and serves the
Library, Queue and Sound screens. It runs beside the Sendspin
client in the same event loop. Playback on this device never depends on it:
when the API is down, Sendspin keeps playing.

Finding the server and logging in, in this order:

1. ``music_assistant.url`` from the config, else the URL that worked last time,
   else the host that dialled our Sendspin port, at port 8095.
2. ``music_assistant.token`` from the config, else the stored token, else
   ``username`` and ``password`` from the config, else the login screen.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import aiohttp
from PIL import Image, UnidentifiedImageError

from .config import MA_DEFAULT_PORT, MusicAssistantConfig, bracket_ipv6, normalize_ma_url
from .favorites import FAVORITE_CHANGED, split_uri
from .library import FILTERS, PAGE, PROVIDER_ORDER, LibItem, album_actions, all_tracks_row
from .ma_auth import TOKEN_NAME, StoredLogin, TokenStore, looks_like_home_assistant_token
from .queue import QueueRow
from .sound import DSP_CHANGED, SoundSettings, merge_dsp, settings_from_dsp
from .state import AppState, Player

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT_S = 20  # a NAS-hosted server may have to spin up its disk first
RETRY_S = (2, 5, 10, 30, 60)
STALE_URL_ATTEMPTS = 3  # failed connects before the live Sendspin host wins over the stored URL
FIND_SERVER_S = 15  # wait this long for Music Assistant to dial us before asking for its address

class LoginError(Exception):
    """Shown on the login screen."""

    def __init__(self, message: str, *, ask_server: bool = False) -> None:
        super().__init__(message)
        self.ask_server = ask_server  # the server address is the problem: show its field


# The API schema from which these music/* calls take limit and offset
# (music_assistant_client.constants). Older servers get the whole list at once.
PAGED_LISTING_SCHEMA = {
    "get_album_tracks": 89,
    "get_artist_albums": 92,
    "get_artist_tracks": 92,
    "get_playlist_tracks": 93,
    "get_podcast_episodes": 93,
    "browse": 94,
}
GROUP_MUTE_SCHEMA = 101  # players/cmd/group_volume_mute
FAVORITE_USER_SCHEMA = 101  # favorites per user, music/favorites/set_item, and an event for each change
FAVORITE_TIMEOUT_S = 30  # adding an item from outside the library looks its details up online first


class MAService:
    """Owns the Music Assistant API connection."""

    def __init__(self, config: MusicAssistantConfig, state: AppState, *, store: TokenStore | None = None) -> None:
        self._config = config
        self._state = state
        self._store = store or TokenStore()
        self._client: Any = None
        self._session: aiohttp.ClientSession | None = None
        self._wake = asyncio.Event()
        self._login_request: tuple[str, str, str] | None = None
        self._connected = False
        self._base_url = ""  # the server URL in use, for relative image paths
        self._unpaged: dict[tuple[str, ...], list[Any]] = {}  # see _page
        # Told about every update: None after the players changed, a queue id when that queue's tracks changed.
        self.on_update: Callable[[str | None], None] | None = None

    # -- lifecycle -------------------------------------------------------

    async def run(self) -> None:
        from music_assistant_client.exceptions import (
            CannotConnect,
            ConnectionClosed,
            ConnectionFailed,
            InvalidServerVersion,
            MusicAssistantClientException,
        )
        from music_assistant_models.errors import AuthenticationFailed, AuthenticationRequired, InvalidToken, MusicAssistantError

        connector = aiohttp.TCPConnector(ssl=None if self._config.verify_ssl else False)
        self._session = aiohttp.ClientSession(connector=connector)
        attempt = 0
        searching_since = time.monotonic()
        try:
            while True:
                if self._login_request is not None and await self._handle_login_request():
                    attempt = 0  # a fresh login starts a fresh back-off
                url = self._resolve_url(prefer_live=attempt >= STALE_URL_ATTEMPTS)
                if not url:
                    # Music Assistant usually dials our Sendspin port within seconds;
                    # after FIND_SERVER_S the login screen asks for the address.
                    ask = time.monotonic() - searching_since >= FIND_SERVER_S
                    self._set_login_needed(ask_server=ask, status="login" if ask else "connecting")
                    await self._wait_for_input(timeout=1.0)
                    continue
                token = self._token_for()
                if not token and self._config.username and self._config.password:
                    try:
                        token = await self._login(url, self._config.username, self._config.password)
                    except LoginError as exc:
                        self._state.update(api_status="error", api_error=str(exc))
                        await self._sleep_retry(attempt)
                        attempt += 1
                        continue
                if not token:
                    self._set_login_needed(ask_server=False)
                    await self._wait_for_input(timeout=None)
                    continue
                self._state.update(api_status="connecting", api_error=None)
                self._connected = False
                try:
                    await self._serve(url, token)
                except (AuthenticationFailed, AuthenticationRequired, InvalidToken) as exc:
                    logger.warning("Music Assistant rejected the token: %s", exc)
                    if self._config.token:
                        if looks_like_home_assistant_token(self._config.token):
                            logger.warning(
                                "music_assistant.token is a Home Assistant token. Make one in Music Assistant itself: "
                                "http://<server>:8095 > Settings > Users > ... > Access tokens > New token"
                            )
                            self._state.update(api_status="error", api_error="HA TOKEN, NOT MA")
                        else:
                            self._state.update(api_status="error", api_error="TOKEN REJECTED")
                        await self._sleep_retry(len(RETRY_S) - 1)
                    elif self._config.username:
                        # A fresh login with the config password next time, but not in a tight loop.
                        self._store.clear_token()
                        self._state.update(api_status="error", api_error="LOGIN REJECTED")
                        await self._sleep_retry(attempt)
                        attempt += 1
                    else:
                        self._store.clear_token()
                        self._state.login.error = "LOGIN EXPIRED"
                        self._state.login.dismissed = False  # a new problem: show the screen again
                        self._set_login_needed(ask_server=False)
                    continue
                except InvalidServerVersion as exc:
                    logger.error("Music Assistant version mismatch: %s", exc)
                    self._state.update(api_status="error", api_error="UPDATE MUSIC ASSISTANT")
                    await self._sleep_retry(len(RETRY_S) - 1)
                    continue
                except (CannotConnect, ConnectionFailed, ConnectionClosed, aiohttp.ClientError, OSError, TimeoutError) as exc:
                    logger.info("Music Assistant API not reachable at %s (%s)", url, type(exc).__name__)
                except (MusicAssistantError, MusicAssistantClientException) as exc:
                    # Never let the API take the player down: log it and retry like a lost connection.
                    logger.warning("Music Assistant API error at %s: %s", url, exc)
                if self._connected:
                    attempt = 0  # it worked until now: retry soon
                self._state.update(api_status="offline")
                await self._sleep_retry(attempt)
                attempt += 1
        finally:
            await self.shutdown()

    async def shutdown(self) -> None:
        if self._client is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._client.disconnect(), 1)
            self._client = None
        if self._session is not None:
            with contextlib.suppress(Exception):
                await self._session.close()
            self._session = None

    def reconnect_now(self) -> None:
        self._wake.set()

    async def _sleep_retry(self, attempt: int) -> None:
        await self._wait_for_input(timeout=RETRY_S[min(attempt, len(RETRY_S) - 1)])

    async def _wait_for_input(self, timeout: float | None) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._wake.wait(), timeout)
        self._wake.clear()

    # -- URL and token ---------------------------------------------------

    def _resolve_url(self, *, prefer_live: bool = False) -> str:
        """Config URL, else the stored one, else the host that dialled our Sendspin port.

        ``prefer_live``: the stored URL keeps failing, so try the live host first
        (the server may have a new address).
        """
        if self._config.url:
            return self._config.url
        stored = self._store.load().url
        live = ""
        if self._state.server_host:
            live = f"http://{bracket_ipv6(self._state.server_host)}:{MA_DEFAULT_PORT}"
        if prefer_live and live:
            return live
        return stored or live

    def _token_for(self) -> str:
        # Tokens belong to the server, not to an address, so a stored one stays valid after a move.
        return self._config.token or self._store.load().token

    def _set_login_needed(self, *, ask_server: bool, status: str = "login") -> None:
        login = self._state.login
        if ask_server and not login.ask_server:
            login.show_server()
        login.busy = False
        self._state.update(api_status=status)
        self._state.touch()

    def submit_login(self, server: str, username: str, password: str) -> None:
        """From the login screen."""
        self._login_request = (server, username, password)
        self._state.login.busy = True
        self._state.login.error = None
        self._state.touch()
        self._wake.set()

    async def _handle_login_request(self) -> bool:
        """Log in with what the screen sent. True when a new token was stored."""
        request, self._login_request = self._login_request, None
        if request is None:
            return False
        server, username, password = request
        login = self._state.login
        try:
            url = normalize_ma_url(server) if server.strip() else self._resolve_url()
            if not url:
                raise LoginError("TYPE THE SERVER ADDRESS", ask_server=True)
            await self._login(url, username, password)
        except (LoginError, ValueError) as exc:
            error = exc if isinstance(exc, LoginError) else LoginError("CHECK THE SERVER ADDRESS", ask_server=True)
            login.busy, login.error = False, str(error)
            if error.ask_server:
                login.show_server()
            self._state.touch()
            return False
        login.busy, login.error, login.password = False, None, ""
        self._state.update(api_status="connecting")  # closes the form while we connect
        return True

    async def _login(self, url: str, username: str, password: str) -> str:
        from music_assistant_client.auth_helpers import login_with_token
        from music_assistant_client.exceptions import CannotConnect, ConnectionFailed, MusicAssistantClientException
        from music_assistant_models.errors import LoginFailed, MusicAssistantError

        try:
            _user, token = await asyncio.wait_for(
                login_with_token(url, username, password, token_name=TOKEN_NAME, aiohttp_session=self._session), CONNECT_TIMEOUT_S
            )
        except LoginFailed as exc:
            raise LoginError("WRONG USERNAME OR PASSWORD") from exc
        except (CannotConnect, ConnectionFailed, aiohttp.ClientError, OSError, TimeoutError) as exc:
            logger.info("Login: cannot reach %s (%s)", url, type(exc).__name__)
            raise LoginError("SERVER NOT FOUND", ask_server=True) from exc
        except (MusicAssistantError, MusicAssistantClientException) as exc:
            logger.warning("Login failed: %s", exc)
            raise LoginError("LOGIN FAILED") from exc
        self._store.save(StoredLogin(url=url, token=token, username=username))
        logger.info("Logged in to Music Assistant at %s as %s", url, username)
        return token

    # -- connection ------------------------------------------------------

    async def _serve(self, url: str, token: str) -> None:
        from music_assistant_client import MusicAssistantClient
        from music_assistant_models.enums import EventType

        client = MusicAssistantClient(url, self._session, token=token)
        await asyncio.wait_for(client.connect(), CONNECT_TIMEOUT_S)
        self._client = client
        ready = asyncio.Event()
        listen = asyncio.create_task(client.start_listening(ready))
        waiter = asyncio.create_task(ready.wait())
        try:
            done, _ = await asyncio.wait({listen, waiter}, timeout=CONNECT_TIMEOUT_S * 3, return_when=asyncio.FIRST_COMPLETED)
            if listen in done:
                listen.result()  # raises the connection error
                return
            if waiter not in done:
                raise TimeoutError("no initial state from Music Assistant")
            self._connected = True
            self._base_url = url
            self._remember(url, token)
            info = client.server_info
            logger.info("Music Assistant API connected: %s", getattr(info, "server_version", "?"))
            self._state.login.hide_server()
            unsubscribe = [
                client.subscribe(self._on_change, (EventType.PLAYER_ADDED, EventType.PLAYER_UPDATED, EventType.PLAYER_REMOVED)),
                client.subscribe(self._on_change, (EventType.QUEUE_ADDED, EventType.QUEUE_UPDATED, EventType.QUEUE_TIME_UPDATED)),
                client.subscribe(self._on_queue_items, EventType.QUEUE_ITEMS_UPDATED),
                client.subscribe(self._on_dsp, EventType.PLAYER_DSP_CONFIG_UPDATED),
                client.subscribe(self._on_favorite, EventType.FAVORITE_UPDATED),
                client.subscribe(self._on_library_item, EventType.MEDIA_ITEM_UPDATED),
                client.subscribe(self._on_library_item_deleted, EventType.MEDIA_ITEM_DELETED),
            ]
            self._state.favorites.clear()  # they may have changed while we were away
            self._state.update(api_status="connected", api_error=None)
            self._sync_players()
            self._favorite_changed("")
            background = [asyncio.create_task(self._fetch_images()), asyncio.create_task(self._look_up_favorites())]
            try:
                await listen
            finally:
                for task in background:
                    task.cancel()
                for unsub in unsubscribe:
                    with contextlib.suppress(Exception):
                        unsub()
        finally:
            if self._state.players:
                s = self._state
                if not s.active_is_self:
                    s.show_toast(f"Lost Music Assistant · now on {s.player_name}", problem=True)
                s.players = {}  # the active player falls back to this device until we are back
                s.touch()
            waiter.cancel()
            if not listen.done():
                listen.cancel()
                with contextlib.suppress(BaseException):
                    await listen
            with contextlib.suppress(Exception):
                await client.disconnect()
            self._client = None

    def _remember(self, url: str, token: str) -> None:
        """Keep the URL that worked (unless the config sets it), and never copy a config token to disk."""
        stored = self._store.load()
        keep_token = stored.token if self._config.token else token
        if self._config.url:
            if stored.token != keep_token:
                self._store.save(StoredLogin(url=stored.url, token=keep_token, username=stored.username))
            return
        if stored.url != url or stored.token != keep_token:
            self._store.save(StoredLogin(url=url, token=keep_token, username=stored.username))

    # -- players -------------------------------------------------------------

    def _on_change(self, _event: Any) -> None:
        self._sync_players()

    def _on_dsp(self, event: Any) -> None:
        if self.on_update is not None:
            self.on_update(f"{DSP_CHANGED}{getattr(event, 'object_id', '')}")

    def _on_queue_items(self, event: Any) -> None:
        if self.on_update is not None:
            self.on_update(getattr(event, "object_id", None))

    def _sync_players(self) -> None:
        client = self._client
        if client is None:
            return
        queues = {q.queue_id: q for q in client.player_queues.player_queues}
        players: dict[str, Player] = {}
        for ma_player in client.players.players:
            player = player_from_ma(ma_player, queues, self._absolute)
            if player is not None:
                players[player.player_id] = player
        self._state.players = players
        me = players.get(self._state.self_ma_player_id or "")
        if me is not None:
            self._state.self_track = (self._state.title, me.uri)
        self._check_active_player()
        self._state.touch()
        if self.on_update is not None:
            self.on_update(None)

    def _check_active_player(self) -> None:
        """An active player that left or went offline falls back to this device, with a toast."""
        s = self._state
        pid = s.active_player_id
        if pid is None or pid == s.self_ma_player_id:
            return
        player = s.players.get(pid)
        if player is not None and player.available:
            return
        s.active_player_id = None
        s.show_toast(f"{player.name if player else 'Player'} offline · now on {s.player_name}", problem=True)

    def _absolute(self, url: str | None) -> str | None:
        if not url:
            return None
        if url.startswith("/"):
            return self._base_url.rstrip("/") + url
        return url

    async def _fetch_images(self) -> None:
        """Fetch covers the UI asked for (other players' art), one at a time."""
        cache = self._state.images
        while True:
            await cache.event.wait()
            cache.event.clear()
            while cache.wanted:
                url, size = next(reversed(cache.wanted))  # newest first: what is on screen now
                try:
                    image = await self._fetch_image(url, size)
                except Exception:  # noqa: BLE001 - a bad cover must not stop the others
                    logger.exception("Cover %s failed", url)
                    image = None
                if image is None:
                    cache.fail(url, size)
                else:
                    cache.put(url, size, image)
                    self._state.touch()

    async def _fetch_image(self, url: str, size: int) -> Image.Image | None:
        if self._session is None:
            return None
        try:
            async with self._session.get(with_size(url, size), timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status != 200:
                    return None
                data = await resp.read()
        except (aiohttp.ClientError, OSError, TimeoutError) as exc:
            logger.debug("Cover %s failed: %s", url, exc)
            return None
        return await asyncio.to_thread(decode_image, data, size)

    # -- favorites -----------------------------------------------------------

    def _favorite_changed(self, uri: str) -> None:
        self._state.touch()
        if self.on_update is not None:
            self.on_update(f"{FAVORITE_CHANGED}{uri}")

    def _on_favorite(self, event: Any) -> None:
        """This user's favorite changed, here or in another client (servers with favorites per user)."""
        uri = str(_field(event.data, "uri") or event.object_id or "")
        if not uri:
            return
        book = self._state.favorites
        book.put([uri], _field(event.data, "favorite") is True)
        book.want(uri)  # the event names the library item only: learn its other uris too
        self._favorite_changed(uri)

    def _on_library_item(self, event: Any) -> None:
        """Older servers have one favorite flag for everyone, sent with the library item itself."""
        if self._schema() < FAVORITE_USER_SCHEMA:
            self._learn_library_item(event, favorite=_field(event.data, "favorite") is True)

    def _on_library_item_deleted(self, event: Any) -> None:
        self._learn_library_item(event, favorite=False)

    def _learn_library_item(self, event: Any, *, favorite: bool) -> None:
        book = self._state.favorites
        uris = {str(event.object_id or ""), *item_uris(event.data)} - {""}
        # a library sync sends thousands of these: only react to a change
        if favorite and any(book.known.get(u) is not True for u in uris) or not favorite and any(book.known.get(u) for u in uris):
            book.put(uris, favorite)
            self._favorite_changed(str(event.object_id or ""))

    async def _look_up_favorites(self) -> None:
        """Look up the rows and tracks the UI asked for, one at a time."""
        book = self._state.favorites
        while True:
            await book.event.wait()
            book.event.clear()
            while book.wanted:
                uri = next(reversed(book.wanted))  # newest first: what is on screen now
                try:
                    done = await asyncio.wait_for(self._favorite_lookup(uri), FAVORITE_TIMEOUT_S)
                except Exception as exc:  # noqa: BLE001 - one bad item must not stop the others
                    logger.debug("Favorite state of %s unknown: %r", uri, exc)
                    book.fail(uri)
                    continue
                if done is not None:
                    book.wanted.pop(uri, None)
                    self._state.touch()

    async def _favorite_lookup(self, uri: str) -> bool | None:
        """Whether Music Assistant has ``uri`` as a favorite; None when it changed while asking.

        Only library items can be favorites, so an item outside the library is none.
        """
        book = self._state.favorites
        revision = book.revision
        item = await self._library_item(uri)
        if book.revision != revision:
            return None
        favorite = item is not None and item.favorite is True
        book.put({uri, *item_uris(item)}, favorite)
        return favorite

    async def _library_item(self, uri: str) -> Any:
        """The library item behind a library or provider uri, or None."""
        from music_assistant_models.enums import MediaType

        provider, media_type, item_id = split_uri(uri)
        return await self._music().get_library_item_by_prov_id(MediaType(media_type), item_id, provider)

    async def favorite_state(self, uri: str) -> bool | None:
        """Ask Music Assistant whether ``uri`` is a favorite; None when it does not answer."""
        try:
            item = await asyncio.wait_for(self._library_item(uri), FAVORITE_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 - the caller says so
            logger.warning("Favorite state of %s unknown: %r", uri, exc)
            return None
        return item is not None and item.favorite is True

    async def set_favorite(self, uri: str, favorite: bool) -> bool:
        """Add an item to the favorites or remove it. Adding also puts it in the library. True when done."""
        from music_assistant_client.exceptions import MusicAssistantClientException
        from music_assistant_models.errors import MusicAssistantError

        try:
            await asyncio.wait_for(self._write_favorite(uri, favorite), FAVORITE_TIMEOUT_S)
        except TimeoutError:
            logger.warning("Music Assistant did not answer when changing the favorite %s", uri)
            self._state.show_toast("No answer from Music Assistant", problem=True)
            self._state.favorites.want(uri)  # it may have worked after all
            return False
        except (MusicAssistantError, MusicAssistantClientException, aiohttp.ClientError, OSError) as exc:
            logger.warning("Music Assistant refused to change the favorite %s: %s", uri, exc)
            text = "Not connected to Music Assistant" if self._client is None else "Music Assistant refused that"
            self._state.show_toast(text, problem=True)
            return False
        return True

    async def _write_favorite(self, uri: str, favorite: bool) -> None:
        m = self._music()
        if favorite:
            await m.add_item_to_favorites(uri)
        elif self._schema() >= FAVORITE_USER_SCHEMA:
            await m.set_item_favorite(uri, None)  # None clears it; False would be a dislike
        else:
            item = await self._library_item(uri)
            if item is not None:
                await m.remove_item_from_favorites(item.media_type, item.item_id)

    # -- commands for other players -------------------------------------------

    def _queue_id(self, player_id: str) -> str:
        """The queue that plays in ``player_id`` (its leader's, when it is synced)."""
        player = self._state.queue_player(player_id)
        return player.queue_key if player is not None else player_id

    async def _call(self, name: str, *args: Any, **kwargs: Any) -> bool:
        """Send a command; a refused one is logged and toasted, never raised into the key handler."""
        from music_assistant_client.exceptions import MusicAssistantClientException
        from music_assistant_models.errors import MusicAssistantError

        client = self._client
        if client is None:
            self._state.show_toast("Not connected to Music Assistant", problem=True)
            return False
        target, method = name.split(".")
        try:
            await getattr(getattr(client, target), method)(*args, **kwargs)
        except (MusicAssistantError, MusicAssistantClientException, aiohttp.ClientError, OSError) as exc:
            logger.warning("Music Assistant refused %s: %s", name, exc)
            self._state.show_toast("Music Assistant refused that", problem=True)
            return False
        return True

    async def play_pause(self, player_id: str) -> None:
        await self._call("player_queues.play_pause", self._queue_id(player_id))

    async def next_track(self, player_id: str) -> None:
        await self._call("player_queues.next", self._queue_id(player_id))

    async def previous_track(self, player_id: str) -> None:
        await self._call("player_queues.previous", self._queue_id(player_id))

    async def set_volume(self, player_id: str, volume: int, *, group: bool | None = None) -> None:
        """Volume of a player; ``group`` picks group or own volume (default: group volume for a group)."""
        player = self._state.players.get(player_id)
        if group is None:
            group = player is not None and player.uses_group_volume
        if group:
            if player is not None:
                player.group_volume, player.group_muted = volume, False  # optimistic; the next player event confirms
                self._state.touch()
            await self._call("players.group_volume", player_id, volume)
            return
        if player is not None:
            player.volume, player.muted = volume, False
            self._state.touch()
        await self._call("players.volume_set", player_id, volume)

    async def set_mute(self, player_id: str, muted: bool, *, group: bool | None = None) -> None:
        player = self._state.players.get(player_id)
        if group is None:
            group = player is not None and player.uses_group_volume
        if group and self._schema() < GROUP_MUTE_SCHEMA and player is not None and player.members:
            # older servers have no group mute: mute every member instead
            for member in player.members:
                await self._call("players.volume_mute", member, muted)
        elif group:
            await self._call("players.group_volume_mute", player_id, muted)
        else:
            await self._call("players.volume_mute", player_id, muted)

    async def set_shuffle(self, player_id: str, enabled: bool) -> None:
        await self._call("player_queues.shuffle", self._queue_id(player_id), enabled)

    async def set_repeat(self, player_id: str, mode: str) -> None:
        from music_assistant_models.enums import RepeatMode

        await self._call("player_queues.repeat", self._queue_id(player_id), RepeatMode(mode))

    async def seek(self, player_id: str, position_ms: int) -> None:
        await self._call("player_queues.seek", self._queue_id(player_id), position_ms // 1000)

    async def transfer(self, source_player_id: str, target_player_id: str) -> bool:
        """Move the queue (and position) playing in one player to another. True when sent."""
        if self._queue_id(source_player_id) == self._queue_id(target_player_id):
            self._state.show_toast("Already playing here")  # e.g. a member of the group that plays it
            return False
        return await self._call("player_queues.transfer", self._queue_id(source_player_id), self._queue_id(target_player_id), True)

    # -- library -------------------------------------------------------------

    def _item(self, item: Any) -> LibItem:
        if getattr(item, "provider", "") == "library" and hasattr(item, "favorite"):
            # other items (mappings, provider results) do not reliably say: the UI asks for those it shows
            self._state.favorites.put(item_uris(item), item.favorite is True)
        return lib_item_from_ma(item, self._image_url(item))

    def _image_url(self, item: Any) -> str | None:
        client = self._client
        if client is None:
            return None
        try:
            return client.get_media_item_image_url(item, size=0)
        except Exception:  # noqa: BLE001 - a missing cover is not an error
            return None

    def _music(self) -> Any:
        if self._client is None:
            raise ConnectionError("not connected to Music Assistant")
        return self._client.music

    async def children(self, source: str, parent: LibItem | None, offset: int, flt: str) -> tuple[list[LibItem], bool]:
        """One page of a Library list, and whether it was the last page."""
        m = self._music()
        if source == "recent":
            items = await m.recently_played(limit=PAGE, fully_played_only=False)
            return [self._item(i) for i in items], True
        if source == "favorites":
            types = [t for t in FILTERS if t != "all"] if flt == "all" else [flt]
            per = 10 if flt == "all" else PAGE
            out: list[LibItem] = []
            for t in types:
                out += [self._item(i) for i in await self._library_items(t, offset, per, favorite=True)]
            return out, flt == "all" or len(out) < per
        if source.startswith("lib:"):
            items = await self._library_items(source[4:], offset, PAGE)
            return [self._item(i) for i in items], len(items) < PAGE
        if source == "services":
            return [self._item(i) for i in await m.browse(None)], True
        if source.startswith("browse:"):
            items = await self._page(m.browse, (source[7:],), offset)
            return [self._item(i) for i in items], len(items) < PAGE
        if source == "artist_tracks" and parent is not None:
            items = await self._page(m.get_artist_tracks, item_ref(parent), offset)
            return [self._item(i) for i in items], len(items) < PAGE
        if source == "item" and parent is not None:
            return await self._open(parent, offset)
        return [], True

    async def _library_items(self, media_type: str, offset: int, limit: int, *, favorite: bool | None = None) -> list[Any]:
        m = self._music()
        getter = {
            "artist": m.get_library_artists,
            "album": m.get_library_albums,
            "track": m.get_library_tracks,
            "playlist": m.get_library_playlists,
            "radio": m.get_library_radios,
            "podcast": m.get_library_podcasts,
            "audiobook": m.get_library_audiobooks,
        }.get(media_type)
        if getter is None:
            return []
        return list(await getter(favorite=favorite, limit=limit, offset=offset, order_by="sort_name"))

    async def _open(self, parent: LibItem, offset: int) -> tuple[list[LibItem], bool]:
        """An artist (all tracks, then albums), album or playlist (Play, Shuffle, then tracks), podcast."""
        m = self._music()
        ref = item_ref(parent)
        head: list[LibItem] = []
        if parent.media_type == "artist":
            if offset == 0:
                head.append(all_tracks_row(parent))
            albums = await self._page(m.get_artist_albums, ref, offset)
            return head + [self._item(i) for i in albums], len(albums) < PAGE
        if parent.media_type in ("album", "playlist") and offset == 0:
            head = album_actions()
        if parent.media_type == "album":
            tracks = await self._page(m.get_album_tracks, ref, offset)
        elif parent.media_type == "playlist":
            tracks = await self._page(m.get_playlist_tracks, ref, offset)
        elif parent.media_type == "podcast":
            tracks = await self._page(m.get_podcast_episodes, ref, offset)
        elif parent.media_type == "folder" and parent.source.startswith("browse:"):
            tracks = await self._page(m.browse, (parent.source[7:],), offset)
        else:
            return [], True
        return head + [self._item(t) for t in tracks], len(tracks) < PAGE

    def _schema(self) -> int:
        """The server's API schema version (a high number until connected, so nothing is held back)."""
        info = self._client.server_info if self._client is not None else None
        return info.schema_version if info is not None else 10_000

    async def _page(self, call: Callable[..., Awaitable[list[Any]]], args: tuple[str, ...], offset: int) -> list[Any]:
        """One PAGE of a music listing from ``offset``.

        Servers with an API schema below PAGED_LISTING_SCHEMA[call] refuse limit and
        offset on these calls (the client raises "Command not available"), so there the
        whole list is fetched once and the following pages are cut from that copy.
        """
        if self._schema() >= PAGED_LISTING_SCHEMA.get(call.__name__, 0):
            return list(await call(*args, limit=PAGE, offset=offset))
        key = (call.__name__, *args)
        if offset == 0 or key not in self._unpaged:
            self._unpaged = {key: list(await call(*args))}  # only the list being scrolled is kept
        return self._unpaged[key][offset : offset + PAGE]

    async def search(self, text: str, flt: str) -> list[LibItem]:
        """Results from the library and every service, grouped by type."""
        from music_assistant_models.enums import MediaType

        types = [MediaType(t) for t in FILTERS if t != "all"] if flt == "all" else [MediaType(flt)]
        res = await self._music().search(text, media_types=types, limit=6 if flt == "all" else 30)
        out: list[LibItem] = []
        for group in (res.artists, res.albums, res.tracks, res.playlists, res.radio, res.podcasts, res.audiobooks):
            out += [self._item(i) for i in group]
        return out

    async def play(self, player_id: str, item: LibItem, option: str, *, shuffle: bool = False) -> bool:
        """Play ``item`` in a player: replace (play now), next, or add (end of the queue)."""
        from music_assistant_models.enums import QueueOption

        target = self._queue_id(player_id)
        return await self._call("player_queues.play_media", target, item.uri, QueueOption(option), shuffle=shuffle)

    # -- sound ---------------------------------------------------------------

    async def _dsp(self, coro: Any) -> Any:
        """Run a DSP call; refusals become PermissionError (not an admin) or NotImplementedError (not supported)."""
        from music_assistant_models.errors import ActionUnavailable, InsufficientPermissions, UnsupportedFeaturedException

        try:
            return await coro
        except InsufficientPermissions as exc:
            raise PermissionError(str(exc)) from exc
        except (ActionUnavailable, UnsupportedFeaturedException) as exc:
            raise NotImplementedError(str(exc)) from exc

    def _config_api(self) -> Any:
        """The client's config API (player DSP settings live there)."""
        if self._client is None:
            raise ConnectionError("not connected to Music Assistant")
        return self._client.config

    async def sound_get(self, player_id: str) -> SoundSettings:
        """SpinZero's sound settings in the player's DSP chain."""
        return settings_from_dsp(await self._dsp(self._config_api().get_player_dsp_config(player_id)))

    async def sound_save(self, player_id: str, settings: SoundSettings) -> None:
        """Write the settings into the player's DSP chain, keeping every filter SpinZero does not own."""
        config = self._config_api()
        current = await self._dsp(config.get_player_dsp_config(player_id))
        await self._dsp(config.save_player_dsp_config(player_id, merge_dsp(current, settings)))

    # -- queue ---------------------------------------------------------------

    async def queue_items(self, queue_id: str, offset: int, limit: int) -> list[QueueRow]:
        """``limit`` tracks of a queue from position ``offset`` (raises when not connected)."""
        if self._client is None:
            raise ConnectionError("not connected to Music Assistant")
        items = await self._client.player_queues.get_queue_items(queue_id, limit=limit, offset=offset)
        return [queue_row_from_ma(i) for i in items]

    async def queue_play(self, queue_id: str, item_id: str) -> bool:
        """Play the queue from this track on."""
        return await self._call("player_queues.play_index", queue_id, item_id)

    async def queue_move(self, queue_id: str, item_id: str, shift: int) -> bool:
        """Move a track ``shift`` places down (up when negative); 0 makes it play next."""
        return await self._call("player_queues.move_item", queue_id, item_id, shift)

    async def queue_remove(self, queue_id: str, item_id: str) -> bool:
        """Take a track out (Music Assistant keeps played and buffered ones)."""
        return await self._call("player_queues.delete_item", queue_id, item_id)

    async def queue_add_next(self, queue_id: str, uri: str) -> bool:
        """Put a track in after the current one (Undo after a remove)."""
        from music_assistant_models.enums import QueueOption

        return await self._call("player_queues.play_media", queue_id, uri, QueueOption.NEXT)


# ---------------------------------------------------------------------------
# helpers (pure, tested without a server)


def with_size(url: str, size: int) -> str:
    """Ask Music Assistant's image proxy for a thumbnail of ``size`` px."""
    parts = urlparse(url)
    if "imageproxy" not in parts.path:
        return url
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "size"]
    query.append(("size", str(size)))
    return urlunparse(parts._replace(query=urlencode(query)))


def decode_image(data: bytes, size: int) -> Image.Image | None:
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except (UnidentifiedImageError, OSError):
        return None
    img = img.convert("RGB")
    w, h = img.size
    side = min(w, h)
    img = img.crop(((w - side) // 2, (h - side) // 2, (w + side) // 2, (h + side) // 2))
    return img.resize((size, size), Image.LANCZOS) if size and side != size else img


def _field(data: Any, name: str) -> Any:
    """A field of event data, which arrives as a dict or as a model."""
    return data.get(name) if isinstance(data, dict) else getattr(data, name, None)


def item_uris(item: Any) -> set[str]:
    """Every uri a library item goes by: its own, and one per provider mapping (by instance and by domain)."""
    if item is None:
        return set()
    media_type = _enum(_field(item, "media_type"))
    uris = {str(_field(item, "uri") or "")}
    for m in _field(item, "provider_mappings") or []:
        for provider in (_field(m, "provider_instance"), _field(m, "provider_domain")):
            if provider and _field(m, "item_id"):
                uris.add(f"{provider}://{media_type}/{_field(m, 'item_id')}")
    return uris - {""}


def _enum(value: Any) -> str:
    return str(getattr(value, "value", value) or "")


def player_from_ma(player: Any, queues: dict[str, Any], absolute: Callable[[str | None], str | None]) -> Player | None:
    """A Player from a Music Assistant Player (None for players the UI should not list)."""
    ptype = _enum(getattr(player, "type", "player"))
    if not getattr(player, "enabled", True) or getattr(player, "hide_in_ui", False) or ptype in ("protocol", "display"):
        return None
    media = getattr(player, "current_media", None)
    queue_id = getattr(media, "source_id", None) or getattr(player, "active_source", None) or player.player_id
    queue = queues.get(queue_id) or queues.get(player.player_id)
    state = _enum(getattr(player, "playback_state", "idle"))
    playback = {"playing": "playing", "paused": "paused"}.get(state, "stopped")
    if queue is not None and getattr(queue, "active", False):
        elapsed, updated = queue.elapsed_time, queue.elapsed_time_last_updated
    elif media is not None and getattr(media, "elapsed_time", None) is not None:
        elapsed, updated = media.elapsed_time, getattr(media, "elapsed_time_last_updated", None)
    else:
        elapsed, updated = getattr(player, "elapsed_time", None) or 0, getattr(player, "elapsed_time_last_updated", None)
    elapsed_ms = int(float(elapsed or 0) * 1000)
    if playback == "playing" and updated:
        elapsed_ms += int(max(0.0, time.time() - float(updated)) * 1000)
    current = getattr(queue, "current_item", None) if queue is not None else None
    title = getattr(media, "title", None) or (getattr(current, "name", None) if current is not None else None)
    repeat = _enum(getattr(queue, "repeat_mode", "off")) if queue is not None else "off"
    if current is not None:
        provider = queue_item_provider(current)
    else:  # another source (AirPlay, Spotify Connect…): the scheme of what plays, spotify://track/…
        uri = str(getattr(media, "uri", "") or "")
        provider = uri.split("://")[0] if "://" in uri and not uri.startswith(("http", "library")) else ""
    track_uri = str(getattr(getattr(current, "media_item", None), "uri", "") or getattr(media, "uri", "") or "")
    return Player(
        player_id=player.player_id,
        name=str(player.name),
        is_group_player=ptype == "group",
        available=bool(getattr(player, "available", True)),
        powered=getattr(player, "powered", None),
        playback=playback,  # type: ignore[arg-type]
        volume=getattr(player, "volume_level", None),
        muted=bool(getattr(player, "volume_muted", False)),
        group_volume=getattr(player, "group_volume", None),
        group_muted=bool(getattr(player, "group_volume_muted", False)),
        members=list(getattr(player, "group_members", None) or []),
        protocol_ids=frozenset(
            [str(getattr(p, "output_protocol_id", "")) for p in getattr(player, "output_protocols", None) or []]
            + [str(getattr(p, "protocol_id", "")) for p in getattr(player, "protocols", None) or []]
        )
        - {"", "native"},
        synced_to=getattr(player, "synced_to", None),
        queue_id=queue.queue_id if queue is not None else None,
        queue_index=getattr(queue, "current_index", None) if queue is not None else None,
        queue_size=int(getattr(queue, "items", 0) or 0) if queue is not None else 0,
        title=title,
        artist=getattr(media, "artist", None),
        image_url=absolute(getattr(media, "image_url", None)),
        duration_ms=int(float(getattr(media, "duration", None) or 0) * 1000),
        elapsed_ms=elapsed_ms,
        elapsed_at=time.monotonic(),
        shuffle=bool(getattr(queue, "shuffle_enabled", False)) if queue is not None else False,
        repeat=repeat if repeat in ("off", "one", "all") else "off",  # type: ignore[arg-type]
        provider=provider,
        uri=track_uri,
    )


def _artists(item: Any) -> str:
    names = [getattr(a, "name", "") for a in getattr(item, "artists", None) or []]
    return ", ".join(n for n in names if n)


def item_ref(item: LibItem) -> tuple[str, str]:
    """(item_id, provider) for the music/* calls, from the item or its uri (``provider://type/id``)."""
    p = item.payload
    item_id = str(getattr(p, "item_id", "") or "")
    provider = str(getattr(p, "provider", "") or "")
    if not item_id and "://" in item.uri:
        provider, rest = item.uri.split("://", 1)
        item_id = rest.split("/", 1)[-1]
    return item_id, provider


SUBTITLES = {"artist": "Artist", "playlist": "Playlist", "radio": "Radio", "podcast": "Podcast", "podcast_episode": "Episode"}


def queue_row_from_ma(item: Any) -> QueueRow:
    """A Queue row from a Music Assistant QueueItem (the track's own name, not "Artist - Title")."""
    media = getattr(item, "media_item", None)
    title = str(getattr(media, "name", "") or getattr(item, "name", "") or "?")
    subtitle = _artists(media) if media is not None else ""
    if not subtitle and media is not None:
        subtitle = SUBTITLES.get(_enum(getattr(media, "media_type", "")), "")
    duration = getattr(item, "duration", None) or getattr(media, "duration", None)
    uri = str(getattr(media, "uri", "") or "") if media is not None else ""
    return QueueRow(str(item.queue_item_id), title, subtitle, int(duration) if isinstance(duration, int | float) else 0, uri,
                    queue_item_provider(item))


def queue_item_provider(item: Any) -> str:
    """Where a queue item plays from: the stream MA picked once it has, else the track's own providers."""
    stream = getattr(item, "streamdetails", None)
    provider = str(getattr(stream, "provider", "") or "").split("--")[0] if stream is not None else ""
    if provider and provider != "library":
        return provider
    media = getattr(item, "media_item", None)
    return provider_of(media) if media is not None else ""


def provider_of(item: Any) -> str:
    """The provider domain an item plays from: an available mapping, local and media servers first."""
    domains = [str(getattr(m, "provider_domain", "") or "") for m in getattr(item, "provider_mappings", None) or []
               if getattr(m, "available", True)]
    domains = [d for d in domains if d and d != "library"]
    if domains:
        return min(domains, key=lambda d: (PROVIDER_ORDER.index(d) if d in PROVIDER_ORDER else len(PROVIDER_ORDER), d))
    provider = str(getattr(item, "provider", "") or "").split("--")[0]  # an instance id: spotify--x7Fq
    return "" if provider == "library" else provider


def lib_item_from_ma(item: Any, image_url: str | None) -> LibItem:
    """A Library row from a Music Assistant media item, item mapping or browse folder."""
    media_type = _enum(getattr(item, "media_type", ""))
    name = str(getattr(item, "name", "") or getattr(item, "title", "") or "?")
    uri = str(getattr(item, "uri", "") or "")
    if media_type == "folder":
        path = getattr(item, "path", None) or ""
        return LibItem(name, kind="folder", media_type="folder", source=f"browse:{path}", uri=uri, image_url=image_url, icon="folder", payload=item)
    if media_type == "track":
        album = getattr(getattr(item, "album", None), "name", "")
        subtitle = " · ".join(p for p in (_artists(item), album) if p)
    elif media_type == "album":
        year = getattr(item, "year", None)
        subtitle = " · ".join(p for p in (_artists(item), str(year) if year else "") if p) or "Album"
    elif media_type == "audiobook":
        subtitle = _artists(item) or "Audiobook"
    else:
        subtitle = SUBTITLES.get(media_type, "")
    duration = getattr(item, "duration", None)
    number = getattr(item, "track_number", None)
    return LibItem(
        name, subtitle, "media", media_type, uri, image_url=image_url, icon=media_type or "track", payload=item,
        duration_s=int(duration) if isinstance(duration, int | float) else 0,
        number=int(number) if isinstance(number, int) else 0,
        provider=provider_of(item),
    )
