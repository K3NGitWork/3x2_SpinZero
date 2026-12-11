"""Music Assistant API client: finding the server, logging in, staying connected.

Sendspin makes SpinZero a speaker; this connection makes it a remote (rooms,
library, queues and sound settings build on it). It runs beside the Sendspin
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
import logging
import time
from typing import Any

import aiohttp

from .config import MA_DEFAULT_PORT, MusicAssistantConfig, bracket_ipv6, normalize_ma_url
from .ma_auth import TOKEN_NAME, StoredLogin, TokenStore
from .state import AppState

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT_S = 10
RETRY_S = (2, 5, 10, 30, 60)
STALE_URL_ATTEMPTS = 3  # failed connects before the live Sendspin host wins over the stored URL
FIND_SERVER_S = 15  # wait this long for Music Assistant to dial us before asking for its address

class LoginError(Exception):
    """Shown on the login screen."""

    def __init__(self, message: str, *, ask_server: bool = False) -> None:
        super().__init__(message)
        self.ask_server = ask_server  # the server address is the problem: show its field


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
            self._remember(url, token)
            info = client.server_info
            logger.info("Music Assistant API connected: %s", getattr(info, "server_version", "?"))
            self._state.login.hide_server()
            self._state.update(api_status="connected", api_error=None)
            await listen
        finally:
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
