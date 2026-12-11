"""Sendspin player for Music Assistant.

One :class:`aiosendspin.client.SendspinClient` with the player, controller,
metadata and artwork roles. Synchronized playback is the ``sendspin`` package's
own :class:`AudioStreamHandler` (PortAudio, FLAC/PCM, clock sync), so we do not
reimplement the audio engine.

By default the client listens: it advertises ``_sendspin._tcp`` over mDNS and
Music Assistant connects to it. ``mode: connect`` dials a fixed server URL.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import logging
import time
from pathlib import Path
from urllib.parse import urlparse
from typing import Any

from aiohttp import ClientError, web
from aiosendspin.client import ClientListener, PairingSupport, SendspinClient
from aiosendspin.models.artwork import ArtworkChannel
from aiosendspin.models.core import GroupUpdateServerPayload, ServerCommandPayload, ServerStatePayload
from aiosendspin.models.player import ClientHelloPlayerSupport
from aiosendspin.models.types import (
    ArtworkSource,
    MediaCommand,
    PairAbortReason,
    PictureFormat,
    PlaybackStateType,
    PlayerCommand,
    RepeatMode,
    Roles,
    UndefinedField,
)
from aiosendspin.noise.driver import HandshakeAbortedError

from PIL import Image, UnidentifiedImageError
from sendspin.audio_connector import AudioStreamHandler
from sendspin.audio_devices import detect_supported_audio_formats, resolve_audio_device
from sendspin.settings import get_client_identity, get_client_pairing_store
from sendspin.utils import get_device_info

from .config import DATA_DIR, STATE_DIR, SendspinConfig
from .state import AppState

logger = logging.getLogger(__name__)

ARTWORK_PX = 128  # the design shows 64 px; 2x gives a clean downscale and crop
PLAYER_STATE_FILE = STATE_DIR / "player.json"
AUDIO_RETRY_S = (2, 5, 10, 30)
DISCONNECT_TIMEOUT_S = 1.0  # part of the 2 s shutdown budget


class PlayerStore:
    """Persists volume, mute and output delay across restarts (the spec asks for it)."""

    def __init__(self, path: Path, initial_volume: int, output_delay_ms: float) -> None:
        self._path = path
        self.volume = initial_volume
        self.muted = False
        self.output_delay_ms = output_delay_ms
        try:
            data = json.loads(path.read_text())
            self.volume = int(data.get("volume", self.volume))
            self.muted = bool(data.get("muted", False))
            self.output_delay_ms = float(data.get("output_delay_ms", self.output_delay_ms))
        except (FileNotFoundError, ValueError, OSError):
            pass

    def save(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(
                json.dumps(
                    {"volume": self.volume, "muted": self.muted, "output_delay_ms": self.output_delay_ms}
                )
            )
        except OSError as exc:
            logger.warning("Could not save player state: %s", exc)


class SendspinService:
    """Owns the Sendspin client, the audio engine and the controller commands."""

    def __init__(self, config: SendspinConfig, state: AppState) -> None:
        self._config = config
        self._state = state
        self._store = PlayerStore(PLAYER_STATE_FILE, config.initial_volume, config.output_delay_ms)
        self._client: SendspinClient | None = None
        self._audio: AudioStreamHandler | None = None
        self._listener: ClientListener | None = None
        self._supported: set[MediaCommand] = set()
        self._connected = asyncio.Event()
        self._reconnect = asyncio.Event()
        state.update(player_name=config.player_name)

    # -- lifecycle -------------------------------------------------------

    async def run(self) -> None:
        settings_dir = str(DATA_DIR / "sendspin")
        identity = await get_client_identity("daemon", settings_dir)
        pairing_store = await get_client_pairing_store("daemon", settings_dir)

        audio_device = await self._wait_for_audio_device()

        self._audio = AudioStreamHandler(
            audio_device=audio_device,
            volume=self._store.volume,
            muted=self._store.muted,
            on_volume_change=self._on_player_volume,
        )
        await self._audio.read_initial_volume()
        formats = await asyncio.to_thread(detect_supported_audio_formats, audio_device)

        client = SendspinClient(
            identity=identity,
            client_name=self._config.player_name,
            roles=[Roles.PLAYER, Roles.CONTROLLER, Roles.METADATA, Roles.ARTWORK],
            pairing_store=pairing_store,
            pairing_support=PairingSupport(
                pairing_code_display=self._show_pairing_code,
                offer_static_pairing_code=True,
            ),
            device_info=get_device_info(manufacturer="M5Stack", product_name="CardputerZero SpinZero"),
            player_support=ClientHelloPlayerSupport(supported_formats=formats, buffer_capacity=8_000_000),
            artwork_channels=[
                ArtworkChannel(
                    source=ArtworkSource.ALBUM,
                    format=PictureFormat.JPEG,
                    width=ARTWORK_PX,
                    height=ARTWORK_PX,
                )
            ],
            output_delay_ms=self._store.output_delay_ms,
            state_supported_commands=[PlayerCommand.VOLUME, PlayerCommand.MUTE, PlayerCommand.SET_OUTPUT_DELAY],
            initial_volume=self._audio.volume,
            initial_muted=self._audio.muted,
        )
        self._client = client
        self._audio.attach_client(client)
        client.add_metadata_listener(self._on_metadata)
        client.add_controller_state_listener(self._on_controller_state)
        client.add_group_update_listener(self._on_group_update)
        client.add_server_command_listener(self._on_server_command)
        client.add_artwork_listener(self._on_artwork)
        client.add_disconnect_listener(self._on_disconnect)
        client.add_pairing_abort_listener(self._on_pairing_abort)

        logger.info("Sendspin client id %s, audio device %s", identity.peer_id, audio_device.name)
        self._state.update(self_player_id=identity.peer_id)
        try:
            if self._config.mode == "connect" and self._config.server_url:
                self._state.update(server_host=urlparse(self._config.server_url).hostname)
                await self._connect_loop(self._config.server_url)
            else:
                await self._listen(identity.peer_id)
        finally:
            await self.shutdown()

    async def _wait_for_audio_device(self) -> Any:
        """Resolve the configured output, retrying until it exists.

        A missing or busy device (USB DAC unplugged, PipeWire not up yet) shows
        an error on screen and is retried every few seconds, or at once on
        Ctrl+R. The other screens keep working meanwhile.
        """
        device_arg = None if self._config.audio_device in ("", "default") else self._config.audio_device
        attempt = 0
        while True:
            try:
                device = await asyncio.to_thread(resolve_audio_device, device_arg)
            except ValueError as exc:
                if attempt == 0:
                    logger.error("Audio device problem: %s (retrying)", exc)
                self._state.update(ma_status="error", ma_error="AUDIO DEVICE NOT FOUND")
            else:
                if attempt:
                    logger.info("Audio device is back: %s", device.name)
                    self._state.update(ma_status="starting", ma_error=None)
                return device
            delay = AUDIO_RETRY_S[min(attempt, len(AUDIO_RETRY_S) - 1)]
            attempt += 1
            self._reconnect.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._reconnect.wait(), delay)

    async def cancel_pairing(self) -> None:
        """Esc on the pairing screen: abort the attempt, keep the connection."""
        if self._client is not None:
            with contextlib.suppress(Exception):
                await self._client.cancel_pairing()
        self._state.update(pairing_code=None, ma_status=self._status_after_pairing())

    async def shutdown(self) -> None:
        """Say goodbye to the server and release the audio device."""
        if self._audio is not None:
            with contextlib.suppress(Exception):
                await self._audio.shutdown()
            self._audio = None
        if self._client is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._client.disconnect(), DISCONNECT_TIMEOUT_S)
            self._client = None
        if self._listener is not None:
            with contextlib.suppress(Exception):
                await self._listener.stop()
            self._listener = None
        self._store.save()

    async def _listen(self, client_id: str) -> None:
        self._state.update(ma_status="waiting")
        self._listener = ClientListener(
            client_id=client_id,
            on_connection=self._handle_server_connection,
            port=self._config.listen_port,
            client_name=self._config.player_name,
        )
        await self._listener.start()
        logger.info("Listening for Music Assistant on port %d (mDNS)", self._config.listen_port)
        await asyncio.Event().wait()

    async def _handle_server_connection(self, ws: web.WebSocketResponse) -> None:
        """Same admission handling as the sendspin daemon: block while the connection lives."""
        client = self._client
        assert client is not None
        previous = client.server_info
        attach = asyncio.create_task(client.attach_websocket(ws))
        while not attach.done():
            current = client.server_info
            if current is not None and current is not previous:
                break
            await asyncio.sleep(0.01)
        else:
            exc = attach.exception()
            if exc is not None:
                logger.warning("Handshake with server failed: %s", exc)
            return
        logger.info("Music Assistant connected: %s", current.name)
        peer = ws.get_extra_info("peername")
        if isinstance(peer, (tuple, list)) and peer:
            # Music Assistant dialled us, so its address is the API's host too.
            self._state.update(server_host=str(peer[0]))
        if previous is not None and self._audio is not None:
            await self._audio.handle_disconnect()
        self._state.update(ma_status="connected", pairing_code=None, ma_error=None)
        try:
            await attach
        except Exception:
            logger.exception("Sendspin connection error")

    async def _connect_loop(self, url: str) -> None:
        backoff = 1.0
        client = self._client
        assert client is not None
        while True:
            self._state.update(ma_status="waiting" if backoff == 1.0 else "offline")
            try:
                await client.connect(url)
                backoff = 1.0
                self._state.update(ma_status="connected", pairing_code=None, ma_error=None)
                done = asyncio.Event()
                unsubscribe = client.add_disconnect_listener(done.set)
                await done.wait()
                unsubscribe()
            except (TimeoutError, OSError, ClientError, RuntimeError, HandshakeAbortedError) as exc:
                logger.warning("Sendspin connection failed (%s), retrying in %.0fs", type(exc).__name__, backoff)
            self._reconnect.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._reconnect.wait(), backoff)
            backoff = min(backoff * 2, 60.0)

    def reconnect_now(self) -> None:
        self._reconnect.set()

    # -- callbacks from the client --------------------------------------

    def _on_metadata(self, payload: ServerStatePayload | None) -> None:
        if payload is None:
            self._state.update(title=None, artist=None, album=None, duration_ms=0, progress_ms=0)
            return
        meta = payload.metadata
        if isinstance(meta, UndefinedField):
            return
        changes: dict[str, Any] = {"title": meta.title, "artist": meta.artist, "album": meta.album}
        if meta.title:
            changes["last_track"] = " · ".join(p for p in (meta.title, meta.artist) if p)
        if meta.progress is not None:
            pos = self._client.current_track_position() if self._client else None
            changes.update(
                progress_ms=pos if pos is not None else meta.progress.track_progress,
                duration_ms=meta.progress.track_duration,
                playback_speed=meta.progress.playback_speed / 1000,
                progress_at=time.monotonic(),
            )
        else:
            changes.update(progress_ms=0, duration_ms=0, playback_speed=0.0)
        self._state.update(**changes)

    def _on_controller_state(self, payload: ServerStatePayload | None) -> None:
        if payload is None or isinstance(payload.controller, UndefinedField):
            self._supported = set()
            return
        c = payload.controller
        self._supported = set(c.supported_commands)
        self._state.update(
            volume=c.volume,
            muted=c.muted,
            shuffle=c.shuffle,
            repeat=c.repeat.value if isinstance(c.repeat, RepeatMode) else "off",
            has_controller_state=True,
        )

    def _on_group_update(self, payload: GroupUpdateServerPayload) -> None:
        changes: dict[str, Any] = {}
        if payload.group_name is not None:
            changes["group_name"] = payload.group_name
        if payload.playback_state is not None:
            playback = payload.playback_state.value
            if playback != self._state.playback:
                # freeze the extrapolated position at the moment playback changes
                changes["progress_ms"] = self._state.position_ms()
                changes["progress_at"] = time.monotonic()
            changes["playback"] = playback
            if payload.playback_state == PlaybackStateType.PLAYING and self._state.playback_speed == 0:
                changes["playback_speed"] = 1.0
        if changes:
            self._state.update(**changes)

    def _on_server_command(self, payload: ServerCommandPayload) -> None:
        cmd = payload.player
        if cmd is None or self._audio is None:
            return
        if cmd.command == PlayerCommand.VOLUME and cmd.volume is not None:
            self._audio.set_volume(cmd.volume, muted=self._audio.muted)
        elif cmd.command == PlayerCommand.MUTE and cmd.mute is not None:
            self._audio.set_volume(self._audio.volume, muted=cmd.mute)
        elif cmd.command == PlayerCommand.SET_OUTPUT_DELAY and self._client is not None:
            new_delay = self._client.output_delay_ms
            delta_us = int((new_delay - self._store.output_delay_ms) * 1000)
            if delta_us:
                self._audio.notify_delay_change(delta_us)
            self._store.output_delay_ms = new_delay
            self._store.save()
            logger.info("Server set output delay to %.0f ms", new_delay)

    def _on_player_volume(self, volume: int, muted: bool) -> None:
        self._store.volume = volume
        self._store.muted = muted
        self._store.save()

    def _on_artwork(self, channel: int, data: bytes) -> None:
        if channel != 0:
            return
        image: Image.Image | None = None
        if data:
            try:
                image = Image.open(io.BytesIO(data))
                image.load()
            except (UnidentifiedImageError, OSError) as exc:
                logger.warning("Bad artwork image: %s", exc)
        self._state.update(artwork=image, artwork_version=self._state.artwork_version + 1)

    def _on_disconnect(self) -> None:
        logger.info("Music Assistant disconnected")
        self._supported = set()
        # A dropped session (Wi-Fi, server restart) is OFFLINE until the server
        # comes back; in listen mode Music Assistant redials us when it sees us again.
        self._state.update(
            ma_status="offline",
            playback="stopped",
            pairing_code=None,
        )
        if self._audio is not None:
            asyncio.get_running_loop().create_task(self._audio.handle_disconnect())

    async def _show_pairing_code(self, pairing_code: str | None, *, grouped: str | None) -> None:
        if grouped:
            logger.info("Pairing code requested by Music Assistant")
            self._state.update(ma_status="pairing", pairing_code=grouped)
        else:
            self._state.update(pairing_code=None)
            if self._state.ma_status == "pairing":
                self._state.update(ma_status=self._status_after_pairing())

    def _on_pairing_abort(self, reason: PairAbortReason) -> None:
        logger.warning("Pairing aborted: %s", reason.value)
        self._state.update(pairing_code=None, ma_status=self._status_after_pairing())

    def _status_after_pairing(self) -> str:
        """Pairing runs on a live connection: when it ends we are still connected."""
        client = self._client
        return "connected" if client is not None and client.connected else "waiting"

    # -- commands (from the keyboard) -----------------------------------

    async def _command(self, command: MediaCommand, **kwargs: Any) -> None:
        client = self._client
        if client is None or not client.connected:
            return
        if self._supported and command not in self._supported:
            logger.debug("Server does not support %s now", command.value)
            return
        try:
            await client.send_group_command(command, **kwargs)
        except (ValueError, RuntimeError, ConnectionError) as exc:
            logger.info("Command %s not sent: %s", command.value, exc)

    async def play_pause(self) -> None:
        playing = self._state.playback == "playing"
        await self._command(MediaCommand.PAUSE if playing else MediaCommand.PLAY)

    async def next_track(self) -> None:
        await self._command(MediaCommand.NEXT)

    async def previous_track(self) -> None:
        await self._command(MediaCommand.PREVIOUS)

    async def change_volume(self, delta: int) -> None:
        target = max(0, min(100, self._state.volume + delta))
        self._state.update(volume=target)  # optimistic; the server confirms
        await self._command(MediaCommand.VOLUME, volume=target)

    async def toggle_mute(self) -> None:
        await self._command(MediaCommand.MUTE, mute=not self._state.muted)

    async def toggle_shuffle(self) -> None:
        await self._command(MediaCommand.UNSHUFFLE if self._state.shuffle else MediaCommand.SHUFFLE)

    async def cycle_repeat(self) -> None:
        nxt = {"off": MediaCommand.REPEAT_ALL, "all": MediaCommand.REPEAT_ONE, "one": MediaCommand.REPEAT_OFF}
        await self._command(nxt[self._state.repeat])

    async def seek_relative(self, offset_ms: int) -> None:
        await self._command(MediaCommand.SEEK_RELATIVE, offset_ms=offset_ms)
