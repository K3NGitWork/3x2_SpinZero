"""Screens and the render loop.

:class:`Renderer` turns :class:`AppState` into one 320x170 frame, following the
SpinZero design canvas pixel for pixel. :class:`UI` runs the loop: it waits for
a state change (or an animation tick), draws, and pushes the frame to the
display only if it differs from the last one.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field

from PIL import Image

from . import render as r
from .render import BG, BLUE, DIM, DIMMER, FG, GREEN, GRID, ORANGE, RED, REPEAT_OFF, Canvas, ellipsize, font
from .state import HA_COLUMNS, HA_PAGE_SIZE, MOMENTARY_DOMAINS, AppState, HAEntity, format_time

logger = logging.getLogger(__name__)

# key bar geometry (M5 guideline: icons centred over keys 4-8 at y 153)
KEY_X = (49, 105, 161, 217, 273)
KEY_BAR_TOP = 136
ARM_FRAMES = 18
MARKER_FRAMES = 72  # pre-rendered positions of the spinning 12 o'clock marker
SPIN_RPM = 33.3
STACK_X, STACK_Y, STACK_W, STACK_H = 10, 25, 98, 96  # turntable + art + arm layers
MARQUEE_DELAY_S = 1.5
MARQUEE_SPEED = 30.0  # px/s
MARQUEE_PAUSE_S = 2.0
TITLE_X, TITLE_W = 120, 192
CONFIG_PATH_TEXT = "~/.config/SpinZero/config.yaml"


@dataclass
class KeySlot:
    icon: str | None  # None = empty slot
    color: tuple[int, int, int]
    ring: bool = False  # key 5's circled main action
    px: int = 20


@dataclass
class _Anim:
    arm_frame: int = 0
    title: str | None = None
    title_since: float = 0.0
    dots_epoch: float = field(default_factory=time.monotonic)
    spin_deg: float = 0.0
    spin_at: float | None = None


class Renderer:
    """Draws frames. Keeps small animation state (tonearm, marquee)."""

    def __init__(self, ha_enabled: bool = True, seek_step_s: int = 10) -> None:
        self._anim = _Anim()
        self.ha_enabled = ha_enabled
        self._seek_step_s = seek_step_s
        self._art_cache: tuple[int, Image.Image | None] = (-1, None)
        # Fast path while playing: the frame minus the turntable is reused until
        # something in it changes, and only the spinning turntable is redrawn.
        self._rest: tuple[tuple, Image.Image] | None = None
        self._stacks: dict[tuple[int, int, int], Image.Image] = {}
        self.animating = False

    # -- entry -------------------------------------------------------------

    def render(self, s: AppState, now: float | None = None, wall: time.struct_time | None = None) -> Image.Image:
        now = time.monotonic() if now is None else now
        wall = time.localtime() if wall is None else wall
        self.animating = False
        c = Canvas()
        if s.help_open:
            self._help(c, s, wall)
        elif s.ma_status == "pairing" and s.pairing_code:
            self._pairing(c, s, wall, now)
        elif s.view == "ha":
            self._home_assistant(c, s, wall, now)
        elif s.has_track:
            return self._now_playing_frame(s, wall, now)
        else:
            self._now_playing(c, s, wall, now)
        return c.image

    def _now_playing_frame(self, s: AppState, wall: time.struct_time, now: float) -> Image.Image:
        """Now Playing with a track: reuse the static part, redraw only the turntable."""
        playing = s.playback == "playing"
        stack = self._turntable_stack(s, playing, now)
        key = self._rest_key(s, wall, now)
        if key is not None and self._rest is not None and self._rest[0] == key:
            frame = self._rest[1].copy()
            if playing:
                self.animating = True
        else:
            c = Canvas()
            self._now_playing(c, s, wall, now)
            frame = c.image
            self._rest = (key, frame.copy()) if key is not None else None
        frame.paste(stack, (STACK_X, STACK_Y))
        return frame

    def _rest_key(self, s: AppState, wall: time.struct_time, now: float) -> tuple | None:
        """What the non-turntable part depends on, or None while it animates by itself."""
        if font("sans", 14).getlength(s.title or "") > TITLE_W:
            return None  # marquee
        if s.ma_status in ("offline", "waiting") or s.wifi is False:
            return None  # RECONNECTING dots
        return (s.version, s.position_ms(now) // 1000, wall.tm_hour, wall.tm_min, self.ha_enabled)

    def render_config_error(self, field_name: str, message: str, wall: time.struct_time | None = None) -> Image.Image:
        wall = time.localtime() if wall is None else wall
        c = Canvas()
        self._status_simple(c, "SPINZERO", wall, icons=False)
        c.paste(r.asset("error_config.png"), 18, 46)
        mono, mono16 = font("mono", 12), font("mono", 16)
        x, w = 92, 220
        c.text(x, 20, "CONFIG FILE", mono, DIM, line_height=15, spacing=1)
        c.text(x, 37, "CONFIG ERROR", mono16, RED, line_height=20, spacing=1)
        right = c.text(x, 65, "FIELD", mono, DIM, line_height=15)
        c.text(right + 8, 65, ellipsize(field_name, mono, w - (right + 8 - x)), mono, FG, line_height=15)
        c.text(x, 80, ellipsize(message, mono, w), mono, FG, line_height=15)
        c.text(x, 103, CONFIG_PATH_TEXT, mono, FG, line_height=15)
        c.text(x, 118, "FIX IT, THEN START AGAIN", mono, DIM, line_height=15)
        self._footer_hints(c, [("ESC", FG, "QUIT")])
        return c.image

    # -- shared chrome -----------------------------------------------------

    def _phase(self, now: float, period: float = 0.4, steps: int = 3) -> int:
        """1..steps, advancing every ``period`` s; marks the frame as animating."""
        self.animating = True
        return int((now - self._anim.dots_epoch) / period) % steps + 1

    def _status_bar(self, c: Canvas, s: AppState, label: str, page: int, wall: time.struct_time) -> None:
        # left: page dots + label
        for i in range(2):
            x = 8 + i * 7
            if i == page:
                c.rect(x, 6, 5, 5, FG)
            else:
                c.outline(x, 6, 5, 5, DIMMER)
        c.text(23, 0, label, font("mono", 12), DIM, line_height=16, spacing=1)
        self._status_right(c, s, wall)

    def _status_simple(self, c: Canvas, label: str, wall: time.struct_time, *, icons: bool, s: AppState | None = None) -> None:
        c.text(8, 0, label, font("mono", 12), DIM, line_height=16, spacing=1)
        if icons and s is not None:
            self._status_right(c, s, wall)
        else:
            c.text(312, 0, time.strftime("%H:%M", wall), font("mono", 12), FG, line_height=16, anchor="r")

    def _status_right(self, c: Canvas, s: AppState, wall: time.struct_time) -> None:
        mono = font("mono", 12)
        clock = time.strftime("%H:%M", wall)
        c.text(312, 0, clock, mono, FG, line_height=16, anchor="r")
        x = 312 - c.text_width(clock, mono) - 6
        # battery: 15x8 outline + 1x4 nub
        if s.battery_pct is not None:
            x -= 16
            col = GREEN if s.charging else (RED if s.battery_pct <= 10 else DIM)
            c.outline(x, 4, 15, 8, col)
            fill = round(11 * s.battery_pct / 100)
            c.rect(x + 2, 6, fill, 4, col)
            c.rect(x + 15, 6, 1, 4, col)
            x -= 6
        if s.headphones:
            x -= 11
            c.icon("headphones", 11, DIM, x + 5.5, 8)
            x -= 6
        if s.wifi is not None:
            x -= 12
            c.icon("wifi" if s.wifi else "wifi_off", 12, DIM if s.wifi else RED, x + 6, 8)
            x -= 6
        if s.ha_status != "disabled":
            x -= 11
            if s.ha_status == "auth_failed":
                c.icon("ha_error", 11, RED, x + 5.5, 8)
            else:
                c.icon("ha", 11, DIM if s.ha_status == "connected" else RED, x + 5.5, 8)
            x -= 6
        x -= 11
        ma = {
            "connected": ("ma", DIM),
            "waiting": ("ma_dashed", DIM),
            "starting": ("ma_dashed", DIM),
            "pairing": ("ma_dashed", ORANGE),
        }.get(s.ma_status, ("ma_dashed", RED))
        c.icon(ma[0], 11, ma[1], x + 5.5, 8)

    def _edge_tabs(self, c: Canvas, left_label: str, right_label: str) -> None:
        mono10 = font("mono", 10)
        for x, chevron, label in ((0, "chevron_left", left_label), (298, "chevron_right", right_label)):
            c.rect(x, KEY_BAR_TOP + 6, 22, 28, GRID)
            c.icon(chevron, 10, FG, x + 11, KEY_BAR_TOP + 14)
            c.text(x + 11, KEY_BAR_TOP + 20, label, mono10, FG, line_height=11, anchor="m")

    def _key_bar(self, c: Canvas, slots: list[KeySlot], tabs: tuple[str, str] | None) -> None:
        if tabs is not None:
            self._edge_tabs(c, *tabs)
        cy = KEY_BAR_TOP + 16
        for x, slot in zip(KEY_X, slots, strict=True):
            if slot.icon is None:
                continue
            if slot.ring:
                c.ring(x - 11, KEY_BAR_TOP + 5, 22, slot.color, width=2)
                c.icon(slot.icon, 12, slot.color, x, cy)
            else:
                c.icon(slot.icon, slot.px, slot.color, x, cy)
            c.rect(x, KEY_BAR_TOP + 29, 1, 5, slot.color if slot.color != GRID else GRID)

    def _footer_hints(self, c: Canvas, hints: list[tuple[str, tuple[int, int, int], str]], *, left: int = 0, width: int = 320) -> None:
        mono = font("mono", 12)
        parts = [(k, kc, f" {d}") for k, kc, d in hints]
        total = sum(c.text_width(k, mono, 1) + c.text_width(d, mono, 1) for k, _, d in parts) + 20 * (len(parts) - 1)
        x = left + (width - total) / 2
        for k, kc, d in parts:
            x = c.text(x, KEY_BAR_TOP + 10, k, mono, kc, line_height=15, spacing=1) + 1
            x = c.text(x, KEY_BAR_TOP + 10, d, mono, DIM, line_height=15, spacing=1) + 20

    def _tabs(self) -> tuple[str, str]:
        return ("HA", "HA") if self.ha_enabled else ("NOW", "NOW")

    # -- Now Playing --------------------------------------------------------

    def _now_playing(self, c: Canvas, s: AppState, wall: time.struct_time, now: float) -> None:
        self._status_bar(c, s, "NOW PLAYING", 0, wall)
        if s.ma_status in ("waiting", "starting", "error", "offline") and not s.has_track:
            self._waiting(c, s, now)
            return
        if not s.has_track:
            self._idle(c, s, wall)
            return
        playing = s.playback == "playing"
        # The turntable layers at (10,25)-(108,121) are pasted on top by _now_playing_frame.

        # title (marquee) and artist + shuffle/repeat
        sans14 = font("sans", 14)
        self._title(c, s.title or "", sans14, now)
        sans12 = font("sans", 12)
        artist_w = TITLE_W - (11 + 6 + 11 + 6)
        c.text(TITLE_X, 40, ellipsize(s.artist or "", sans12, artist_w), sans12, DIM, line_height=15)
        c.icon("shuffle", 11, FG if s.shuffle else REPEAT_OFF, 312 - 11 - 6 - 5.5, 47.5)
        c.icon("repeat", 11, FG if s.repeat != "off" else REPEAT_OFF, 312 - 5.5, 47.5)
        if s.repeat == "one":
            c.rect(312 - 2, 51, 2, 2, ORANGE)

        # big numerals: position and volume
        num = font("mono_light", 34)
        pos = s.position_ms(now)
        c.text(TITLE_X, 61, format_time(pos), num, FG, line_height=36)
        vol_text = str(s.volume)
        right = 312
        vol_w = c.text_width(vol_text, num)
        c.text(right, 61, vol_text, num, DIMMER if s.muted else GREEN, line_height=36, anchor="r")
        c.text(right - vol_w - 4, 77, "MUTE" if s.muted else "VOL", font("mono", 12), RED if s.muted else DIM, line_height=14, spacing=1, anchor="r")

        # progress bar
        c.rect(TITLE_X, 107, TITLE_W, 1, GRID)
        c.rect(311, 104, 1, 7, GRID)
        if s.duration_ms > 0:
            filled = round(TITLE_W * min(1.0, pos / s.duration_ms))
            c.rect(TITLE_X, 107, filled, 1, ORANGE)
            kx = TITLE_X + max(0, min(TITLE_W - 7, filled - 3))
            c.ring(kx, 104, 7, ORANGE, width=2, fill=BG)

        # bottom row: group (or reconnecting) and duration
        mono = font("mono", 12)
        dur = format_time(s.duration_ms) if s.duration_ms > 0 else "LIVE"
        dur_w = c.text_width(dur, mono)
        c.text(312, 114, dur, mono, DIM, line_height=15, anchor="r")
        if s.ma_status in ("offline", "waiting") or s.wifi is False:
            x = c.text(TITLE_X, 114, "RECONNECTING", mono, RED, line_height=15, spacing=1)
            c.dots(x + 6, 121, RED, self._phase(now))
        else:
            group = s.group_name or s.player_name
            c.text(TITLE_X, 114, ellipsize(group, sans12, TITLE_W - dur_w - 8), sans12, DIM, line_height=15)

        if playing:
            self.animating = True  # the turntable spins and the position ticks
        self._key_bar(
            c,
            [
                KeySlot("prev", BLUE),
                KeySlot("pause" if playing else "play", ORANGE, ring=True),
                KeySlot("next", FG),
                KeySlot("vol_down", GREEN),
                KeySlot("vol_up", GREEN),
            ],
            self._tabs(),
        )

    def _turntable_stack(self, s: AppState, playing: bool, now: float) -> Image.Image:
        """Turntable, spinning marker, round art and tonearm as one opaque 98x96 tile."""
        a = self._anim
        target = ARM_FRAMES - 1 if playing else 0
        if a.arm_frame != target:
            a.arm_frame += 1 if target > a.arm_frame else -1
            self.animating = True
        # The platter spins up while the arm swings in and coasts down while it
        # swings out: speed follows the arm's travel, eased, so it never jumps.
        travel = a.arm_frame / (ARM_FRAMES - 1)
        speed = SPIN_RPM * 6 * travel * travel * (3 - 2 * travel)  # deg/s, smoothstep
        if speed > 0 and a.spin_at is not None:
            a.spin_deg = (a.spin_deg + (now - a.spin_at) * speed) % 360
        a.spin_at = now if speed > 0 else None
        marker = int(a.spin_deg / 360 * MARKER_FRAMES) % MARKER_FRAMES

        key = (s.artwork_version, a.arm_frame, marker)
        tile = self._stacks.get(key)
        if tile is None:
            if len(self._stacks) > 2 * MARKER_FRAMES:
                self._stacks.clear()
            c = Canvas(STACK_W, STACK_H)
            c.paste(r.asset("turntable.png"), 0, 0)
            c.paste(r.asset(f"marker_{marker:02d}.png"), 0, 0)
            art = self._art(s)
            if art is not None:
                c.paste(art, 23 - STACK_X, 44 - STACK_Y)
            else:
                c.ring(23 - STACK_X, 44 - STACK_Y, 64, r.RING, width=1, fill=r.RING)
            c.paste(r.asset(f"arm_{a.arm_frame:02d}.png"), 0, 0)
            tile = self._stacks[key] = c.image
        return tile

    def _art(self, s: AppState) -> Image.Image | None:
        version, img = self._art_cache
        if version != s.artwork_version:
            img = r.circle_crop(s.artwork) if s.artwork is not None else None
            self._art_cache = (s.artwork_version, img)
        return img

    def _title(self, c: Canvas, title: str, fnt, now: float) -> None:  # noqa: ANN001
        a = self._anim
        if title != a.title:
            a.title, a.title_since = title, now
        overflow = c.text_width(title, fnt) - TITLE_W
        offset = 0.0
        if overflow > 0:
            self.animating = True
            scroll_s = overflow / MARQUEE_SPEED
            cycle = MARQUEE_DELAY_S + scroll_s + MARQUEE_PAUSE_S
            t = (now - a.title_since) % cycle
            if t > MARQUEE_DELAY_S:
                offset = min(overflow, (t - MARQUEE_DELAY_S) * MARQUEE_SPEED)
        c.text_clipped(TITLE_X, 22, TITLE_W, title, fnt, FG, line_height=18, offset=round(offset))

    def _waiting(self, c: Canvas, s: AppState, now: float) -> None:
        c.paste(r.asset("turntable_waiting.png"), 10, 25)
        self._anim.arm_frame = 0
        c.paste(r.asset("arm_00.png"), 10, 25)
        x = TITLE_X
        c.text(x, 30, ellipsize(s.player_name, font("sans", 15), TITLE_W), font("sans", 15), FG, line_height=18)
        mono = font("mono", 12)
        if s.ma_status == "error":
            c.text(x, 56, "AUDIO PROBLEM", mono, RED, line_height=15, spacing=0.5)
            c.text(x, 71, ellipsize(s.ma_error or "", mono, TITLE_W), mono, DIM, line_height=15, spacing=0.5)
            c.text(x, 102, "SEE THE LOG FILE", mono, DIM, line_height=15, spacing=1)
        elif s.ma_status == "offline":
            c.text(x, 56, "LOST MUSIC ASSISTANT", mono, DIM, line_height=15, spacing=0.5)
            c.text(x, 71, "CHECK WI-FI", mono, DIM, line_height=15, spacing=0.5)
            right = c.text(x, 102, "OFFLINE", mono, RED, line_height=15, spacing=1)
            c.dots(right + 6, 109, RED, self._phase(now))
        else:
            c.text(x, 56, "ADD THIS SPEAKER IN", mono, DIM, line_height=15, spacing=0.5)
            c.text(x, 71, "MUSIC ASSISTANT", mono, DIM, line_height=15, spacing=0.5)
            right = c.text(x, 102, "WAITING", mono, ORANGE, line_height=15, spacing=1)
            c.dots(right + 6, 109, ORANGE, self._phase(now))
        off = GRID
        self._key_bar(
            c,
            [KeySlot("prev", off), KeySlot("play", off, ring=True), KeySlot("next", off), KeySlot("vol_down", GREEN), KeySlot("vol_up", GREEN)],
            self._tabs(),
        )

    def _idle(self, c: Canvas, s: AppState, wall: time.struct_time) -> None:
        c.text(160, 22, time.strftime("%H:%M", wall), font("mono_light", 64), FG, line_height=68, anchor="m")
        mono = font("mono", 12)
        date = time.strftime("%Y-%m-%d · %a", wall).upper()
        total = 12 + 8 + c.text_width(date, mono)
        x0 = 160 - total / 2
        c.icon("clock", 12, DIM, x0 + 6, 97.5)
        c.text(x0 + 20, 90, date, mono, DIM, line_height=15)
        if s.last_track:
            right = c.text(16, 112, "LAST", mono, DIM, line_height=15, spacing=1)
            sans12 = font("sans", 12)
            c.text(right + 8, 112, ellipsize(s.last_track, sans12, 304 - right - 8), sans12, FG, line_height=15)
        off = GRID
        self._key_bar(
            c,
            [
                KeySlot("prev", off),
                KeySlot("play", ORANGE if s.last_track else off, ring=True),
                KeySlot("next", off),
                KeySlot("vol_down", GREEN),
                KeySlot("vol_up", GREEN),
            ],
            self._tabs(),
        )

    # -- Pairing -------------------------------------------------------------

    def _pairing(self, c: Canvas, s: AppState, wall: time.struct_time, now: float) -> None:
        self._status_simple(c, "PAIRING", wall, icons=True, s=s)
        c.text(160, 26, "ENTER IN MUSIC ASSISTANT", font("mono", 12), DIM, line_height=16, spacing=1, anchor="m")
        groups = (s.pairing_code or "").split()
        num = font("mono_light", 52)
        colors = (BLUE, ORANGE, FG, GREEN)
        widths = [max(62, c.text_width(g, num)) for g in groups]
        total = sum(widths) + 18 * (len(groups) - 1)
        x = 160 - total / 2
        for i, (g, w) in enumerate(zip(groups, widths, strict=True)):
            col = colors[i % len(colors)]
            c.text(x + w / 2, 50, g, num, col, line_height=56, anchor="m")
            c.rect(round(x), 108, round(w), 1, col)
            x += w + 18
        c.text(160, 119, ellipsize(s.player_name, font("sans", 12), 280), font("sans", 12), DIM, line_height=15, anchor="m")
        self._footer_hints(c, [("ESC", FG, "CANCEL"), ("FN+H", FG, "HELP")])

    # -- Home Assistant ------------------------------------------------------

    def _home_assistant(self, c: Canvas, s: AppState, wall: time.struct_time, now: float) -> None:
        label = "HOME" if s.ha_pages == 1 else f"HOME {s.ha_page + 1}/{s.ha_pages}"
        self._status_bar(c, s, label, 1, wall)
        if s.ha_status in ("disabled", "auth_failed") or not s.ha_entities:
            self._ha_message(c, s)
            return
        mono = font("mono", 12)
        start = s.ha_page * HA_PAGE_SIZE
        entities = s.ha_entities[start : start + HA_PAGE_SIZE]
        cell_w, cell_h, gap = 100, 36, 2
        for i, entity in enumerate(entities):
            col, row = i % HA_COLUMNS, i // HA_COLUMNS
            x, y = 8 + col * (cell_w + gap), 22 + row * (cell_h + gap)
            self._ha_cell(c, entity, x, y, cell_w, cell_h, selected=(start + i == s.ha_selected), s=s, now=now, mono=mono)
        offline = s.ha_status != "connected"
        self._key_bar(
            c,
            [
                KeySlot("arrow_left", BLUE),
                KeySlot("power", GRID if offline else ORANGE, ring=True),
                KeySlot("arrow_right", FG),
                KeySlot("vol_down", GREEN),
                KeySlot("vol_up", GREEN),
            ],
            ("NOW", "NOW"),
        )

    def _ha_cell(self, c: Canvas, e: HAEntity, x: int, y: int, w: int, h: int, *, selected: bool, s: AppState, now: float, mono) -> None:  # noqa: ANN001, PLR0913
        pending = e.entity_id in s.ha_pending
        if selected:
            for bx, by, sx, sy in ((x, y, 1, 1), (x + w - 1, y, -1, 1), (x, y + h - 1, 1, -1), (x + w - 1, y + h - 1, -1, -1)):
                c.rect(min(bx, bx + sx * 5), by if sy > 0 else by - 1, 6, 2, ORANGE)
                c.rect(bx if sx > 0 else bx - 1, min(by, by + sy * 5), 2, 6, ORANGE)
        connected = s.ha_status == "connected"
        if pending:
            name_col = state_col = ORANGE
            icon_col = ORANGE
        elif e.lit and connected:
            name_col, state_col, icon_col = FG, FG, FG
        else:
            name_col, state_col, icon_col = DIM, DIM, r.OFF_ICON
        if e.lit and e.domain in MOMENTARY_DOMAINS and not pending:
            state_col = DIM
        top = y + (h - 30) // 2
        c.icon(e.icon, 14, icon_col, x + 6 + 7, top + 7.5)
        name = ellipsize(e.name.upper(), mono, w - 12 - 19)
        c.text(x + 6 + 19, top, name, mono, name_col, line_height=15)
        if pending:
            right = c.text(x + 6 + 19, top + 15, "SENT", mono, ORANGE, line_height=15)
            c.dots(right + 5, top + 22, ORANGE, self._phase(now))
        else:
            label = e.label if connected else "—"
            indent = 0 if label == "UNAVAILABLE" else 19
            c.text(x + 6 + indent, top + 15, ellipsize(label, mono, w - 12 - indent), mono, state_col, line_height=15)

    def _ha_message(self, c: Canvas, s: AppState) -> None:
        mono, mono16 = font("mono", 12), font("mono", 16)
        x = 92
        c.paste(r.asset("error_token.png"), 14, 46)
        c.text(x, 28, "HOME ASSISTANT", mono, DIM, line_height=15, spacing=1)
        if s.ha_status == "auth_failed":
            c.text(x, 45, "TOKEN REJECTED", mono16, RED, line_height=20, spacing=1)
            c.text(x, 73, "PUT A NEW TOKEN IN", mono, DIM, line_height=15)
        elif s.ha_status == "disabled":
            c.text(x, 45, "NOT SET UP", mono16, ORANGE, line_height=20, spacing=1)
            c.text(x, 73, "ADD url AND token IN", mono, DIM, line_height=15)
        else:
            c.text(x, 45, "NO ENTITIES", mono16, ORANGE, line_height=20, spacing=1)
            c.text(x, 73, "ADD entities IN", mono, DIM, line_height=15)
        c.text(x, 88, CONFIG_PATH_TEXT, mono, FG, line_height=15)
        c.text(x, 111, "MUSIC KEEPS PLAYING", mono, DIM, line_height=15)
        self._edge_tabs(c, "NOW", "NOW")
        self._footer_hints(c, [("ESC", FG, "NOW PLAYING"), ("7/8", GREEN, "VOL")], left=30, width=260)

    # -- Help ----------------------------------------------------------------

    def _help(self, c: Canvas, s: AppState, wall: time.struct_time) -> None:
        on_ha = s.view == "ha"
        self._status_simple(c, "HELP · HOME" if on_ha else "HELP · NOW PLAYING", wall, icons=False)
        if on_ha:
            left = [
                ("3 / 9", DIM, "SCREENS"), ("TAB", FG, "NEXT SCREEN"), ("4 / 6", BLUE, "PREV/NEXT"),
                ("5", ORANGE, "RUN"), ("7 / 8", GREEN, "VOLUME"), ("F / X", FG, "UP/DOWN"),
                ("Z / C", FG, "PAGE"), ("ENTER", FG, "RUN"),
            ]
            right = [
                ("M", FG, "MUTE"), ("FN+Q", FG, "PLAY/PAUSE"), ("FN+W/E", FG, "PREV/NEXT"),
                ("CTRL+R", FG, "RECONNECT"), ("FN+S/D", FG, "VOLUME"), ("ESC", FG, "NOW PLAYING"),
                ("HOLD ESC", FG, "LAUNCHER"), ("FN+H", ORANGE, "CLOSE"),
            ]
        else:
            left = [
                ("3 / 9", DIM, "SCREENS"), ("TAB", FG, "NEXT SCREEN"), ("4 / 6", BLUE, "PREV/NEXT"),
                ("5", ORANGE, "PLAY/PAUSE"), ("7 / 8", GREEN, "VOLUME"), ("M", FG, "MUTE"),
                ("Z / C", FG, f"SEEK ±{self._seek_step_s} S"), ("S", FG, "SHUFFLE"),
            ]
            right = [
                ("R", FG, "REPEAT"), ("FN+Q", FG, "PLAY/PAUSE"), ("FN+W/E", FG, "PREV/NEXT"),
                ("FN+A", FG, "MUTE"), ("FN+S/D", FG, "VOLUME"), ("ESC", FG, "QUIT"),
                ("HOLD ESC", FG, "LAUNCHER"), ("FN+H", ORANGE, "CLOSE"),
            ]
        mono = font("mono", 12)
        for col, rows in enumerate((left, right)):
            x = 8 + col * (146 + 12)
            for i, (key, kc, desc) in enumerate(rows):
                y = 24 + i * 15
                if key == "4 / 6":
                    nx = c.text(x, y, "4", mono, BLUE, line_height=15)
                    c.text(nx, y, " / 6", mono, FG, line_height=15)
                else:
                    c.text(x, y, key, mono, kc, line_height=15)
                c.text(x + 66, y, desc, mono, FG if key == "FN+H" else DIM, line_height=15)


class UI:
    """Render loop: draw on change, at most ``fps_active`` while animating."""

    def __init__(self, state: AppState, display, renderer: Renderer, *, fps_active: int, fps_idle: int) -> None:  # noqa: ANN001
        self._state = state
        self._display = display
        self._renderer = renderer
        self._fps_active = fps_active
        self._fps_idle = fps_idle
        self._last: bytes | None = None
        self.frames_pushed = 0

    def draw_once(self) -> Image.Image:
        frame = self._renderer.render(self._state)
        data = frame.tobytes()
        if data != self._last:
            self._display.show(frame)
            self._last = data
            self.frames_pushed += 1
        return frame

    async def run(self) -> None:
        while True:
            started = time.monotonic()
            try:
                self.draw_once()
            except Exception:  # noqa: BLE001 - a drawing bug must not kill playback
                logger.exception("Render failed")
            if self._renderer.animating:
                timeout = 1 / self._fps_active
            else:
                timeout = 1 / self._fps_idle
            elapsed = time.monotonic() - started
            await self._state.wait_changed(max(0.0, timeout - elapsed))
