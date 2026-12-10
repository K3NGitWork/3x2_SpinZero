"""Stand-ins for Music Assistant and Home Assistant (``--mock``).

They drive :class:`AppState` exactly like the real clients do, so the whole UI
can be tried on the device or on a desktop without any server.
"""

from __future__ import annotations

import asyncio
import logging
import time

from PIL import Image, ImageDraw

from .state import MOMENTARY_DOMAINS, AppState, HAEntity

logger = logging.getLogger(__name__)

TRACKS = (
    ("Harbour Lights", "Aino Vesala", "Low Tide", 214_000, ((255, 90, 0), (40, 20, 80))),
    ("Slow Motion", "Hollow Pines", "Paper Rooms", 362_000, ((91, 127, 255), (10, 30, 40))),
    ("Velvet", "Tessa Marlow", "Afterglow", 251_000, ((47, 212, 127), (20, 40, 30))),
)

ENTITIES = (
    ("light.living_room", "Living room", "bulb", "toggle", "on", {"brightness": 191}),
    ("light.kitchen", "Kitchen", "bulb", "toggle", "off", {}),
    ("light.desk_lamp", "Desk lamp", "bulb", "toggle", "on", {"brightness": 102}),
    ("fan.bedroom", "Bedroom fan", "fan", "toggle", "off", {}),
    ("switch.coffee", "Coffee", "power", "toggle", "off", {}),
    ("media_player.tv", "TV", "tv", "media_play_pause", "unavailable", {}),
    ("scene.movie_night", "Movie night", "scene", "turn_on", "scening", {}),
    ("script.good_night", "Good night", "script", "turn_on", "off", {}),
    ("button.doorbell_test", "Doorbell", "button", "press", "unknown", {}),
    ("light.hallway", "Hallway", "bulb", "toggle", "off", {}),
    ("light.porch", "Porch", "bulb", "toggle", "on", {"brightness": 255}),
)


def make_artwork(top: tuple[int, int, int], bottom: tuple[int, int, int], size: int = 128) -> Image.Image:
    """A simple two-tone cover with a ring, so the circle crop is visible."""
    img = Image.new("RGB", (size, size))
    draw = ImageDraw.Draw(img)
    for y in range(size):
        t = y / (size - 1)
        draw.line([(0, y), (size, y)], fill=tuple(round(a + (b - a) * t) for a, b in zip(top, bottom, strict=True)))
    draw.ellipse((size * 0.3, size * 0.3, size * 0.7, size * 0.7), outline=(237, 237, 237), width=max(2, size // 32))
    return img


class MockSendspin:
    """Pretends to be a Music Assistant player with a three-track queue."""

    def __init__(self, state: AppState, *, startup_delay_s: float = 1.5) -> None:
        self._state = state
        self._delay = startup_delay_s
        self._index = 0
        self._pre_mute_volume = 60

    async def run(self) -> None:
        self._state.update(player_name="SpinZero", ma_status="waiting", volume=60)
        await asyncio.sleep(self._delay)
        self._state.update(ma_status="connected", group_name="Living room", shuffle=False, repeat="off")
        self._load(0, playing=True)
        while True:
            await asyncio.sleep(0.5)
            s = self._state
            if s.playback == "playing" and s.duration_ms and s.position_ms() >= s.duration_ms:
                self._advance(1)

    def load_static(self, index: int = 0, *, playing: bool = True, position_ms: int = 62_000) -> None:
        """Set a track without running the loop (screenshots)."""
        self._state.update(ma_status="connected", group_name="Living room", volume=60)
        self._load(index, playing=playing, position_ms=position_ms)

    def _load(self, index: int, *, playing: bool, position_ms: int = 0) -> None:
        self._index = index % len(TRACKS)
        title, artist, album, duration, colors = TRACKS[self._index]
        s = self._state
        s.update(
            title=title,
            artist=artist,
            album=album,
            duration_ms=duration,
            progress_ms=position_ms,
            progress_at=time.monotonic(),
            playback="playing" if playing else "paused",
            playback_speed=1.0 if playing else 0.0,
            artwork=make_artwork(*colors),
            artwork_version=s.artwork_version + 1,
            last_track=f"{title} · {artist}",
        )

    def _advance(self, step: int) -> None:
        self._load(self._index + step, playing=self._state.playback == "playing")

    async def shutdown(self) -> None:
        pass

    async def cancel_pairing(self) -> None:
        self._state.update(pairing_code=None, ma_status="waiting")

    def reconnect_now(self) -> None:
        logger.info("mock: reconnect")

    async def play_pause(self) -> None:
        s = self._state
        pos = s.position_ms()
        playing = s.playback != "playing"
        s.update(
            playback="playing" if playing else "paused",
            playback_speed=1.0 if playing else 0.0,
            progress_ms=pos,
            progress_at=time.monotonic(),
        )

    async def next_track(self) -> None:
        self._advance(1)

    async def previous_track(self) -> None:
        if self._state.position_ms() > 3000:
            self._state.update(progress_ms=0, progress_at=time.monotonic())
        else:
            self._advance(-1)

    async def change_volume(self, delta: int) -> None:
        self._state.update(volume=max(0, min(100, self._state.volume + delta)), muted=False)

    async def toggle_mute(self) -> None:
        self._state.update(muted=not self._state.muted)

    async def toggle_shuffle(self) -> None:
        self._state.update(shuffle=not self._state.shuffle)

    async def cycle_repeat(self) -> None:
        nxt = {"off": "all", "all": "one", "one": "off"}[self._state.repeat]
        self._state.update(repeat=nxt)

    async def seek_relative(self, offset_ms: int) -> None:
        s = self._state
        pos = max(0, min(s.duration_ms, s.position_ms() + offset_ms))
        s.update(progress_ms=pos, progress_at=time.monotonic())


class MockHA:
    """Eleven demo entities over two pages; toggles answer after 300 ms."""

    def __init__(self, state: AppState) -> None:
        self._state = state
        state.update(
            ha_status="connected",
            ha_entities=[HAEntity(eid, name, icon, action, st, dict(attrs)) for eid, name, icon, action, st, attrs in ENTITIES],
        )

    async def run(self) -> None:
        await asyncio.Event().wait()

    def reconnect_now(self) -> None:
        pass

    async def activate(self, entity: HAEntity) -> None:
        if not entity.available:
            return
        s = self._state
        s.ha_pending[entity.entity_id] = time.monotonic()
        s.touch()
        await asyncio.sleep(0.3)
        if entity.domain in ("light", "fan", "switch"):
            entity.state = "off" if entity.state == "on" else "on"
            if entity.domain == "light" and entity.state == "on":
                entity.attributes.setdefault("brightness", 255)
        elif entity.domain == "script":
            entity.state = "on"
            asyncio.get_running_loop().call_later(2, self._script_done, entity)
        if entity.domain in MOMENTARY_DOMAINS:
            await asyncio.sleep(2.7)
        s.ha_pending.pop(entity.entity_id, None)
        s.touch()

    def _script_done(self, entity: HAEntity) -> None:
        entity.state = "off"
        self._state.touch()
