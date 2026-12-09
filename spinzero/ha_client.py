"""Home Assistant WebSocket client.

One WebSocket to ``/api/websocket``: authenticate with a long-lived token,
``subscribe_entities`` for the configured entities (compact state diffs), and
``call_service`` when a key is pressed. Reconnects with backoff on its own and
never raises into the rest of the app.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import time
from typing import Any

import aiohttp

from .config import HAEntityConfig, HomeAssistantConfig
from .state import AppState, HAEntity, entity_slug

logger = logging.getLogger(__name__)

BACKOFF_S = (1, 2, 5, 10, 30)
CALL_TIMEOUT_S = 10.0
PENDING_TIMEOUT_S = 3.0

DEFAULT_ACTION = {
    "light": "toggle",
    "switch": "toggle",
    "fan": "toggle",
    "input_boolean": "toggle",
    "cover": "toggle",
    "automation": "toggle",
    "siren": "toggle",
    "humidifier": "toggle",
    "climate": "toggle",
    "scene": "run",
    "script": "run",
    "button": "press",
    "input_button": "press",
    "media_player": "media_play_pause",
}

DEFAULT_ICON = {
    "light": "bulb",
    "fan": "fan",
    "scene": "scene",
    "script": "script",
    "button": "button",
    "input_button": "button",
    "media_player": "tv",
}


class AuthError(Exception):
    """The token was rejected; retrying will not help."""


def websocket_url(base_url: str) -> str:
    """http://host:8123 -> ws://host:8123/api/websocket (a trailing slash is fine)."""
    base_url = base_url.strip().rstrip("/")
    if base_url.startswith("https://"):
        return "wss://" + base_url[len("https://") :] + "/api/websocket"
    if base_url.startswith("http://"):
        return "ws://" + base_url[len("http://") :] + "/api/websocket"
    raise ValueError(f"not an http(s) URL: {base_url}")


def resolve_action(entity: HAEntityConfig) -> str:
    return entity.action or DEFAULT_ACTION.get(entity.domain, "toggle")


def service_for(domain: str, action: str) -> tuple[str, str]:
    """Map a configured action to the (domain, service) to call."""
    if action == "run":
        return domain, "turn_on"
    if action == "press":
        return domain, "press"
    if action == "media_play_pause":
        return "media_player", "media_play_pause"
    if action in ("toggle", "turn_on", "turn_off"):
        return domain, action
    raise ValueError(f"unknown action {action}")


def build_entities(configs: tuple[HAEntityConfig, ...]) -> list[HAEntity]:
    return [
        HAEntity(
            entity_id=c.entity_id,
            name=(c.name or entity_slug(c.entity_id)),
            icon=c.icon or DEFAULT_ICON.get(c.domain, "power"),
            action=resolve_action(c),
        )
        for c in configs
    ]


def apply_entities_event(
    current: dict[str, dict[str, Any]], event: dict[str, Any]
) -> set[str]:
    """Apply one ``subscribe_entities`` event to ``current`` in place.

    The compact format sends ``a`` (added: full state), ``c`` (changed: ``+``
    keys to set, ``-`` attribute keys to remove) and ``r`` (removed ids).
    State is under ``s`` and attributes under ``a``. Returns changed ids.
    """
    changed: set[str] = set()
    for entity_id, full in (event.get("a") or {}).items():
        current[entity_id] = {"s": full.get("s", "unknown"), "a": dict(full.get("a") or {})}
        changed.add(entity_id)
    for entity_id, diff in (event.get("c") or {}).items():
        entry = current.setdefault(entity_id, {"s": "unknown", "a": {}})
        plus = diff.get("+") or {}
        if "s" in plus:
            entry["s"] = plus["s"]
        if "a" in plus:
            entry["a"].update(plus["a"])
        minus = diff.get("-") or {}
        for key in minus.get("a") or []:
            entry["a"].pop(key, None)
        changed.add(entity_id)
    for entity_id in event.get("r") or []:
        current[entity_id] = {"s": "unavailable", "a": {}}
        changed.add(entity_id)
    return changed


class HAClient:
    """Keeps ``AppState.ha_*`` in sync with Home Assistant."""

    def __init__(self, config: HomeAssistantConfig, state: AppState) -> None:
        self._config = config
        self._state = state
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._raw: dict[str, dict[str, Any]] = {}
        self._reconnect = asyncio.Event()
        state.update(ha_entities=build_entities(config.entities))

    # -- public API ------------------------------------------------------

    def reconnect_now(self) -> None:
        """Skip the current backoff wait (or retry after an auth failure)."""
        self._reconnect.set()

    async def activate(self, entity: HAEntity) -> None:
        """Run the entity's action. Shows SENT until HA reports the new state."""
        if self._ws is None or self._ws.closed:
            logger.info("HA not connected, ignoring %s", entity.entity_id)
            return
        domain, service = service_for(entity.domain, entity.action)
        self._state.ha_pending[entity.entity_id] = time.monotonic()
        self._state.touch()
        try:
            await self._call(
                {
                    "type": "call_service",
                    "domain": domain,
                    "service": service,
                    "target": {"entity_id": entity.entity_id},
                }
            )
            logger.info("Called %s.%s on %s", domain, service, entity.entity_id)
        except Exception as exc:  # noqa: BLE001 - show and log, never crash the UI
            logger.warning("Service call for %s failed: %s", entity.entity_id, exc)
            self._state.ha_pending.pop(entity.entity_id, None)
            self._state.touch()
            return
        # Stateless entities (scene, script, button) never send a state change: clear SENT soon.
        asyncio.get_running_loop().call_later(PENDING_TIMEOUT_S, self._expire_pending, entity.entity_id)

    # -- lifecycle -------------------------------------------------------

    async def run(self) -> None:
        if not self._config.enabled:
            self._state.update(ha_status="disabled")
            return
        url = websocket_url(self._config.url)
        attempt = 0
        connector = aiohttp.TCPConnector(ssl=None if self._config.verify_ssl else False)
        async with aiohttp.ClientSession(connector=connector) as session:
            while True:
                self._state.update(ha_status="connecting" if attempt == 0 else "offline")
                try:
                    await self._session(session, url)
                    attempt = 0
                except AuthError:
                    logger.error("Home Assistant rejected the access token")
                    self._state.update(ha_status="auth_failed")
                    self._reconnect.clear()
                    await self._reconnect.wait()  # only an explicit retry (Ctrl+R) helps
                    attempt = 0
                    continue
                except (aiohttp.ClientError, OSError, TimeoutError, ValueError) as exc:
                    logger.warning("Home Assistant connection failed: %s", exc)
                finally:
                    self._ws = None
                    self._cancel_pending()
                delay = BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)]
                attempt += 1
                self._state.update(ha_status="offline")
                self._reconnect.clear()
                try:
                    await asyncio.wait_for(self._reconnect.wait(), delay)
                except TimeoutError:
                    pass

    async def _session(self, session: aiohttp.ClientSession, url: str) -> None:
        logger.info("Connecting to Home Assistant at %s", url)
        async with session.ws_connect(url, heartbeat=30, max_msg_size=16 * 1024 * 1024) as ws:
            await self._authenticate(ws)
            self._ws = ws
            self._raw.clear()
            reader = asyncio.create_task(self._reader(ws))
            try:
                ids = [e.entity_id for e in self._state.ha_entities]
                if ids:
                    await self._call({"type": "subscribe_entities", "entity_ids": ids})
                self._state.update(ha_status="connected")
                logger.info("Home Assistant connected, %d entities", len(ids))
                await reader
            finally:
                reader.cancel()

    async def _authenticate(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        msg = await asyncio.wait_for(ws.receive_json(), 10)
        if msg.get("type") != "auth_required":
            raise ValueError(f"unexpected first message {msg.get('type')}")
        await ws.send_json({"type": "auth", "access_token": self._config.token})
        msg = await asyncio.wait_for(ws.receive_json(), 10)
        if msg.get("type") == "auth_invalid":
            raise AuthError(msg.get("message", ""))
        if msg.get("type") != "auth_ok":
            raise ValueError(f"unexpected auth reply {msg.get('type')}")
        logger.info("Authenticated with Home Assistant %s", msg.get("ha_version", ""))

    async def _reader(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        async for frame in ws:
            if frame.type != aiohttp.WSMsgType.TEXT:
                if frame.type in (aiohttp.WSMsgType.ERROR, aiohttp.WSMsgType.CLOSED):
                    break
                continue
            data = frame.json()
            for msg in data if isinstance(data, list) else [data]:
                self._dispatch(msg)

    def _dispatch(self, msg: dict[str, Any]) -> None:
        kind = msg.get("type")
        if kind == "result":
            fut = self._pending.pop(msg.get("id", -1), None)
            if fut is not None and not fut.done():
                if msg.get("success"):
                    fut.set_result(msg.get("result") or {})
                else:
                    err = msg.get("error") or {}
                    fut.set_exception(RuntimeError(err.get("message", "service call failed")))
        elif kind == "event":
            event = msg.get("event") or {}
            if any(k in event for k in ("a", "c", "r")):
                self._apply(event)

    def _apply(self, event: dict[str, Any]) -> None:
        changed = apply_entities_event(self._raw, event)
        if not changed:
            return
        for entity in self._state.ha_entities:
            if entity.entity_id in changed:
                raw = self._raw[entity.entity_id]
                entity.state = str(raw["s"])
                entity.attributes = raw["a"]
                self._state.ha_pending.pop(entity.entity_id, None)
        self._state.touch()

    async def _call(self, payload: dict[str, Any]) -> dict[str, Any]:
        ws = self._ws
        if ws is None:
            raise ConnectionError("not connected")
        msg_id = next(self._ids)
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[msg_id] = fut
        await ws.send_json({"id": msg_id, **payload})
        return await asyncio.wait_for(fut, CALL_TIMEOUT_S)

    def _cancel_pending(self) -> None:
        for fut in self._pending.values():
            fut.cancel()
        self._pending.clear()

    def _expire_pending(self, entity_id: str) -> None:
        sent = self._state.ha_pending.get(entity_id)
        if sent is not None and time.monotonic() - sent >= PENDING_TIMEOUT_S - 0.05:
            del self._state.ha_pending[entity_id]
            self._state.touch()
