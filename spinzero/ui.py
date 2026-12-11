"""Screens and the render loop.

:class:`Renderer` turns :class:`AppState` into one 320x170 frame, following the
SpinZero design canvas pixel for pixel. :class:`UI` runs the loop: it waits for
a state change (or an animation tick), draws, and pushes the frame to the
display only if it differs from the last one.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from PIL import Image

from . import render as r
from .keymap import hold_action
from .library import FILTER_LABELS, LibItem, ListPage, breadcrumb, is_pinned, root_page, visible_rows, window
from .render import BG, BLUE, DIM, DIMMER, FG, GREEN, GRID, ORANGE, RED, REPEAT_OFF, SELECTED, TOAST_BG, WARM, Canvas, ellipsize, font
from .rooms import VISIBLE_ROWS, RoomRow, build_rows, group_label, selected_index, visible_top
from .state import COVER_PX, TAB_LABELS, VIEW_TITLES, AppState, NowPlaying, format_time, view_step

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
ROOM_MAX_W = 78  # about 10 characters of the active room in the status bar
TOAST_Y = 112
LIST_TOP, ROW_H = 20, 28  # list screens: 4 rows of 28 px
ROW_RIGHT = 316  # row background width (the scroll mark sits right of it)
ROW_ICON_X, ROW_TEXT_X = 14, 26  # icon centre and text start in a row
ROW_VOLUME_X, ROW_CHEVRON_X = 300, 307  # right edge of a row's volume, centre of its group chevron


@dataclass
class KeySlot:
    icon: str | None  # None = empty slot
    color: tuple[int, int, int]
    ring: bool = False  # key 5's circled main action
    px: int = 20
    badge: bool = False  # orange dot: holding this key does something too


@dataclass
class _Anim:
    arm_frame: int = 0
    title: str | None = None
    title_since: float = 0.0
    row_title: str | None = None  # the selected Library row, which scrolls when too long
    row_since: float = 0.0
    dots_epoch: float = field(default_factory=time.monotonic)
    spin_deg: float = 0.0
    spin_at: float | None = None


class Renderer:
    """Draws frames. Keeps small animation state (tonearm, marquee)."""

    def __init__(self, seek_step_s: int = 10) -> None:
        self._anim = _Anim()
        self._seek_step_s = seek_step_s
        self._art_cache: tuple[tuple, Image.Image | None] = ((), None)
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
        elif s.login_open:
            self._login(c, s, wall, now)
        elif s.view != "now":
            self._list_screen(c, s, wall, now)
        else:
            np = s.now_playing(now)
            if np.title:
                frame = self._now_playing_frame(s, np, wall, now)
                self._toast(frame, s, now)
                return frame
            self._now_playing(c, s, np, wall, now)
        self._toast(c.image, s, now)
        return c.image

    def _now_playing_frame(self, s: AppState, np: NowPlaying, wall: time.struct_time, now: float) -> Image.Image:
        """Now Playing with a track: reuse the static part, redraw only the turntable."""
        playing = np.playback == "playing"
        stack = self._turntable_stack(np, playing, now)
        key = self._rest_key(s, np, wall, now)
        if key is not None and self._rest is not None and self._rest[0] == key:
            frame = self._rest[1].copy()
            if playing:
                self.animating = True
        else:
            c = Canvas()
            self._now_playing(c, s, np, wall, now)
            frame = c.image
            self._rest = (key, frame.copy()) if key is not None else None
        frame.paste(stack, (STACK_X, STACK_Y))
        return frame

    def _rest_key(self, s: AppState, np: NowPlaying, wall: time.struct_time, now: float) -> tuple | None:
        """What the non-turntable part depends on, or None while it animates by itself."""
        if font("sans", 14).getlength(np.title or "") > TITLE_W:
            return None  # marquee
        if self._reconnecting(s, np):
            return None  # RECONNECTING dots
        return (s.version, np.position_ms // 1000, wall.tm_hour, wall.tm_min, np.art_key)

    @staticmethod
    def _reconnecting(s: AppState, np: NowPlaying) -> bool:
        return not np.remote and (s.ma_status in ("offline", "waiting") or s.wifi is False)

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

    def _status_bar(self, c: Canvas, s: AppState, label: str, wall: time.struct_time) -> None:
        """Screen title, then the active room (icon + name), then the status icons and clock."""
        mono = font("mono", 12)
        right_edge = self._status_right(c, s, wall) - 8
        if s.api_status == "error" and s.api_error:
            # Why the Music Assistant remote is not connected (the player itself may be fine).
            c.text(8, 0, ellipsize(s.api_error, mono, right_edge - 8), mono, RED, line_height=16, spacing=0.5)
            return
        x = c.text(8, 0, label, mono, DIM, line_height=16, spacing=1) + 8
        room_w = min(ROOM_MAX_W, right_edge - x - 15)
        if room_w >= 24:
            remote = not s.active_is_self
            col = ORANGE if remote else DIM
            c.icon(s.active_icon, 11, col, x + 5.5, 8)
            c.text(x + 15, 0, ellipsize(s.active_label, font("sans", 12), room_w), font("sans", 12), FG if remote else DIM, line_height=16)

    def _status_simple(self, c: Canvas, label: str, wall: time.struct_time, *, icons: bool, s: AppState | None = None) -> None:
        c.text(8, 0, label, font("mono", 12), DIM, line_height=16, spacing=1)
        if icons and s is not None:
            self._status_right(c, s, wall)
        else:
            c.text(312, 0, time.strftime("%H:%M", wall), font("mono", 12), FG, line_height=16, anchor="r")

    def _status_right(self, c: Canvas, s: AppState, wall: time.struct_time) -> float:
        """Draws the right-hand icons and clock; returns where they start."""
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
        api = {
            "connected": DIM,
            "connecting": GRID,
            "login": ORANGE,
        }.get(s.api_status, RED)
        if s.api_status != "off":
            x -= 11
            c.icon("remote", 11, api, x + 5.5, 8)
            x -= 6
        x -= 11
        ma = {
            "connected": ("ma", DIM),
            "waiting": ("ma_dashed", DIM),
            "starting": ("ma_dashed", DIM),
            "pairing": ("ma_dashed", ORANGE),
        }.get(s.ma_status, ("ma_dashed", RED))
        c.icon(ma[0], 11, ma[1], x + 5.5, 8)
        return x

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
                if slot.badge:
                    c.ring(x + 6, KEY_BAR_TOP + 2, 7, ORANGE, width=1, fill=ORANGE)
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

    @staticmethod
    def _tabs(s: AppState) -> tuple[str, str]:
        """Edge tab labels: the screens left and right of this one."""
        return TAB_LABELS[view_step(s.view, -1)], TAB_LABELS[view_step(s.view, 1)]

    def _toast(self, img: Image.Image, s: AppState, now: float) -> None:
        """A one-line message above the bottom bar for about 2 s; keys keep working."""
        text = s.toast_text(now)
        if text is None:
            return
        c = Canvas.wrap(img)
        sans = font("sans", 12)
        w = min(296, c.text_width(text, sans) + 20)
        x = round(160 - w / 2)
        c.rect(x, TOAST_Y, w, 20, TOAST_BG)
        c.rect(x, TOAST_Y, 2, 20, ORANGE)
        c.text(160, TOAST_Y + 3, ellipsize(text, sans, w - 20), sans, FG, line_height=15, anchor="m")

    # -- Now Playing --------------------------------------------------------

    def _now_playing(self, c: Canvas, s: AppState, np: NowPlaying, wall: time.struct_time, now: float) -> None:
        self._status_bar(c, s, VIEW_TITLES["now"], wall)
        if not np.remote and s.ma_status in ("waiting", "starting", "error", "offline") and not np.title:
            self._waiting(c, s, now)
            return
        if not np.title:
            self._idle(c, s, np, wall)
            return
        playing = np.playback == "playing"
        # The turntable layers at (10,25)-(108,121) are pasted on top by _now_playing_frame.

        # title (marquee) and artist + shuffle/repeat
        sans14 = font("sans", 14)
        self._title(c, np.title or "", sans14, now)
        sans12 = font("sans", 12)
        artist_w = TITLE_W - (11 + 6 + 11 + 6)
        c.text(TITLE_X, 40, ellipsize(np.artist or "", sans12, artist_w), sans12, DIM, line_height=15)
        c.icon("shuffle", 11, FG if np.shuffle else REPEAT_OFF, 312 - 11 - 6 - 5.5, 47.5)
        c.icon("repeat", 11, FG if np.repeat != "off" else REPEAT_OFF, 312 - 5.5, 47.5)
        if np.repeat == "one":
            c.rect(312 - 2, 51, 2, 2, ORANGE)

        # big numerals: position and volume
        num = font("mono_light", 34)
        pos = np.position_ms
        c.text(TITLE_X, 61, format_time(pos), num, FG, line_height=36)
        vol_text = str(np.volume)
        right = 312
        vol_w = c.text_width(vol_text, num)
        c.text(right, 61, vol_text, num, DIMMER if np.muted else GREEN, line_height=36, anchor="r")
        c.text(right - vol_w - 4, 77, "MUTE" if np.muted else "VOL", font("mono", 12), RED if np.muted else DIM, line_height=14, spacing=1, anchor="r")

        # progress bar
        c.rect(TITLE_X, 107, TITLE_W, 1, GRID)
        c.rect(311, 104, 1, 7, GRID)
        if np.duration_ms > 0:
            filled = round(TITLE_W * min(1.0, pos / np.duration_ms))
            c.rect(TITLE_X, 107, filled, 1, ORANGE)
            kx = TITLE_X + max(0, min(TITLE_W - 7, filled - 3))
            c.ring(kx, 104, 7, ORANGE, width=2, fill=BG)

        # bottom row: group (or reconnecting) and duration
        mono = font("mono", 12)
        dur = format_time(np.duration_ms) if np.duration_ms > 0 else "LIVE"
        dur_w = c.text_width(dur, mono)
        c.text(312, 114, dur, mono, DIM, line_height=15, anchor="r")
        if self._reconnecting(s, np):
            x = c.text(TITLE_X, 114, "RECONNECTING", mono, RED, line_height=15, spacing=1)
            c.dots(x + 6, 121, RED, self._phase(now))
        else:
            self._room_line(c, np, TITLE_X, 114, TITLE_W - dur_w - 8)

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
            self._tabs(s),
        )

    def _turntable_stack(self, np: NowPlaying, playing: bool, now: float) -> Image.Image:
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

        key = (np.art_key, a.arm_frame, marker)
        tile = self._stacks.get(key)
        if tile is None:
            if len(self._stacks) > 2 * MARKER_FRAMES:
                self._stacks.clear()
            c = Canvas(STACK_W, STACK_H)
            c.paste(r.asset("turntable.png"), 0, 0)
            c.paste(r.asset(f"marker_{marker:02d}.png"), 0, 0)
            art = self._art(np)
            if art is not None:
                c.paste(art, 23 - STACK_X, 44 - STACK_Y)
            else:
                c.ring(23 - STACK_X, 44 - STACK_Y, 64, r.RING, width=1, fill=r.RING)
            c.paste(r.asset(f"arm_{a.arm_frame:02d}.png"), 0, 0)
            tile = self._stacks[key] = c.image
        return tile

    def _art(self, np: NowPlaying) -> Image.Image | None:
        key, img = self._art_cache
        if key != np.art_key:
            img = r.circle_crop(np.art) if np.art is not None else None
            self._art_cache = (np.art_key, img)
        return img

    def _room_line(self, c: Canvas, np: NowPlaying, x: float, y: float, width: float) -> None:
        """The active room under the progress bar: speaker, remote or group icon, then its name."""
        remote = np.remote
        c.icon(np.room_icon, 11, ORANGE if remote else DIM, x + 5.5, y + 7.5)
        sans12 = font("sans", 12)
        c.text(x + 16, y, ellipsize(np.room, sans12, width - 16), sans12, FG if remote else DIM, line_height=15)

    def _title(self, c: Canvas, title: str, fnt, now: float) -> None:  # noqa: ANN001
        a = self._anim
        if title != a.title:
            a.title, a.title_since = title, now
        offset = self._marquee(c.text_width(title, fnt) - TITLE_W, now - a.title_since)
        c.text_clipped(TITLE_X, 22, TITLE_W, title, fnt, FG, line_height=18, offset=offset)

    def _marquee(self, overflow: float, shown_s: float) -> int:
        """How far a too-long text has scrolled after ``shown_s``: wait, scroll, pause, repeat."""
        if overflow <= 0:
            return 0
        self.animating = True
        cycle = MARQUEE_DELAY_S + overflow / MARQUEE_SPEED + MARQUEE_PAUSE_S
        t = shown_s % cycle
        return round(min(overflow, (t - MARQUEE_DELAY_S) * MARQUEE_SPEED)) if t > MARQUEE_DELAY_S else 0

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
            self._tabs(s),
        )

    def _idle(self, c: Canvas, s: AppState, np: NowPlaying, wall: time.struct_time) -> None:
        """Nothing plays in the active room: clock, the last track and where to find music."""
        c.text(160, 18, time.strftime("%H:%M", wall), font("mono_light", 64), FG, line_height=68, anchor="m")
        mono = font("mono", 12)
        date = time.strftime("%Y-%m-%d · %a", wall).upper()
        total = 12 + 8 + c.text_width(date, mono)
        x0 = 160 - total / 2
        c.icon("clock", 12, DIM, x0 + 6, 89.5)
        c.text(x0 + 20, 82, date, mono, DIM, line_height=15)
        last = s.last_track if not np.remote else None
        if last:
            right = c.text(16, 100, "LAST", mono, DIM, line_height=15, spacing=1)
            sans12 = font("sans", 12)
            c.text(right + 8, 100, ellipsize(last, sans12, 304 - right - 8), sans12, FG, line_height=15)
        elif np.remote:
            self._room_line(c, np, 16, 100, 288)
        self._inline_hints(c, 160, 118, [("/", "SEARCH"), ("3", "LIBRARY")])
        off = GRID
        self._key_bar(
            c,
            [
                KeySlot("prev", off),
                KeySlot("play", ORANGE if last else off, ring=True),
                KeySlot("next", off),
                KeySlot("vol_down", GREEN),
                KeySlot("vol_up", GREEN),
            ],
            self._tabs(s),
        )

    def _inline_hints(self, c: Canvas, cx: float, y: float, hints: list[tuple[str, str]]) -> None:
        """``3 LIBRARY · / SEARCH``, centred on ``cx``: keys bright, words dim."""
        mono = font("mono", 12)
        parts: list[tuple[str, tuple[int, int, int]]] = []
        for i, (key, desc) in enumerate(hints):
            if i:
                parts.append(("  ·  ", DIMMER))
            parts += [(key, FG), (f" {desc}", DIM)]
        x = cx - sum(c.text_width(t, mono, 1) for t, _ in parts) / 2
        for text, col in parts:
            x = c.text(x, y, text, mono, col, line_height=15, spacing=1)

    # -- list screens (Rooms, Library, Queue, Sound) -------------------------

    def _list_screen(self, c: Canvas, s: AppState, wall: time.struct_time, now: float) -> None:
        """The frame every list screen shares; the lists themselves arrive in steps 4 to 7."""
        page = (s.library_stack or [root_page()])[-1]
        label = ellipsize(breadcrumb(s.library_stack), font("mono", 12), 150) if s.view == "library" else VIEW_TITLES[s.view]
        self._status_bar(c, s, label, wall)
        mono = font("mono", 12)
        if not s.api_ready:
            c.text(160, 46, "NOT CONNECTED TO", mono, DIM, line_height=15, spacing=1, anchor="m")
            c.text(160, 62, "MUSIC ASSISTANT", mono, DIM, line_height=15, spacing=1, anchor="m")
            if s.api_status in ("login", "error"):
                self._inline_hints(c, 160, 92, [("CTRL+R", "LOG IN" if s.api_status == "login" else "RETRY")])
            else:
                x = c.text(124, 92, "RETRYING", mono, ORANGE, line_height=15, spacing=1)
                c.dots(x + 6, 99, ORANGE, self._phase(now))
        elif s.view == "rooms":
            self._rooms(c, s)
        elif s.view == "library":
            self._library(c, s, page, now)
        else:
            c.text(160, 54, "COMING SOON", mono, DIM, line_height=15, spacing=1, anchor="m")
        hold = hold_action(s.view) is not None
        if s.view == "library":  # holding 5 only adds tracks
            item = page.selected_item()
            hold = item is not None and item.is_track and not s.search_focus
        self._key_bar(
            c,
            [
                KeySlot("arrow_up", BLUE),
                KeySlot("check", ORANGE, ring=True, badge=hold),
                KeySlot("arrow_down", FG),
                KeySlot("vol_down", GREEN),
                KeySlot("vol_up", GREEN),
            ],
            self._tabs(s),
        )

    # -- Rooms ----------------------------------------------------------------

    def _rooms(self, c: Canvas, s: AppState) -> None:
        """Every player and group: icon, name, state and volume; the active room in orange."""
        rows = build_rows(s)
        index = selected_index(s, rows)
        top = visible_top(s, rows)
        for i, row in enumerate(rows[top : top + VISIBLE_ROWS]):
            self._room_row(c, s, row, LIST_TOP + i * ROW_H, selected=top + i == index)
        self._scroll_mark(c, top, len(rows), LIST_TOP, VISIBLE_ROWS)

    def _room_row(self, c: Canvas, s: AppState, row: RoomRow, y: int, *, selected: bool) -> None:
        room = row.room
        active = row.is_active(s)
        bright = row.usable and not row.off  # off and unavailable rows are dimmed
        if active or selected:
            c.rect(0, y, ROW_RIGHT, ROW_H - 1, WARM if active else SELECTED)
        if selected:
            c.rect(0, y, 2, ROW_H - 1, FG)
        indent = 14 * row.depth
        icon = "speaker" if row.is_self else ("group" if room.is_group and row.depth == 0 else "cast")
        c.icon(icon, 11, ORANGE if active else (DIM if bright else DIMMER), ROW_ICON_X + indent, y + 9)
        mono, sans = font("mono", 12), font("sans", 12)
        if row.expandable:
            c.icon("chevron_down" if row.expanded else "chevron_right", 10, DIM, ROW_CHEVRON_X, y + 9)
        volume, muted = row.volume(s)
        if row.usable and volume is not None:
            text, col = ("MUTE", RED) if muted else (str(volume), GREEN if bright else DIMMER)
            c.text(ROW_VOLUME_X, y + 1, text, mono, col, line_height=15, anchor="r")
        name_x = ROW_TEXT_X + indent
        label = group_label(s, row) + (" · THIS DEVICE" if row.is_self else "")
        name_col = ORANGE if active else (FG if bright else DIMMER)
        c.text(name_x, y + 1, ellipsize(label, sans, ROW_VOLUME_X - 34 - name_x), sans, name_col, line_height=15)
        playback, title = row.playing(s)
        if not row.usable:
            state = "Unavailable"
        elif row.off:
            state = "Off"
        elif playback in ("playing", "paused"):
            word = "Playing" if playback == "playing" else "Paused"
            state = f"{word} · {title}" if title else word
        else:
            state = "Idle"
        c.text(name_x, y + 14, ellipsize(state, sans, ROW_VOLUME_X - name_x), sans, DIM if bright else DIMMER, line_height=13)

    def _scroll_mark(self, c: Canvas, top: int, total: int, list_top: int, visible: int) -> None:
        """A thin bar at the right edge when the list is longer than the screen."""
        if total <= visible:
            return
        track = visible * ROW_H
        h = max(8, round(track * visible / total))
        y = list_top + round((track - h) * top / (total - visible))
        c.rect(317, list_top, 1, track, GRID)
        c.rect(316, y, 3, h, DIM)

    # -- Library --------------------------------------------------------------

    def _library(self, c: Canvas, s: AppState, page: ListPage, now: float) -> None:
        mono, sans = font("mono", 12), font("sans", 12)
        list_top, visible = LIST_TOP, visible_rows(page)
        if page.has_filter:
            self._library_header(c, s, page, now)
            list_top = LIST_TOP + ROW_H
        top = window(page.selected, page.top, len(page.items), visible)
        for i, item in enumerate(page.items[top : top + visible]):
            index = top + i
            y = list_top + i * ROW_H
            if item.kind == "header":
                self._library_header_row(c, s, page, item, y)
            else:
                self._library_row(c, s, item, y, selected=index == page.selected and not s.search_focus, now=now)
        self._scroll_mark(c, top, len(page.items), list_top, visible)
        if page.items:
            return
        y = list_top + 22
        if page.loading:
            self._placeholder_rows(c, list_top, visible, now)
        elif page.error:
            c.text(160, y, page.error, mono, RED, line_height=15, spacing=1, anchor="m")
        else:
            empty = {
                "pinned": "NOTHING PINNED YET · P PINS",
                "favorites": "NO FAVORITES YET",
                "recent": "NOTHING PLAYED YET",
                "search": f"NO RESULTS FOR {s.search_text.upper()}" if s.search_text.strip() else "TYPE TO SEARCH ALL SERVICES",
            }.get(page.source, "EMPTY")
            c.text(160, y, ellipsize(empty, sans if page.source == "search" else mono, 296), mono, DIM, line_height=15, spacing=0.5, anchor="m")

    def _library_header(self, c: Canvas, s: AppState, page: ListPage, now: float) -> None:
        """Search: the text field and the type filter. Favorites: the type filter."""
        mono, sans = font("mono", 12), font("sans", 12)
        y = LIST_TOP + 4
        flt = f"‹ {FILTER_LABELS[page.filter]} ›"
        flt_w = c.text_width(flt, mono, 1)
        c.text(312, y, flt, mono, FG, line_height=15, spacing=1, anchor="r")
        if page.source != "search":
            c.text(8, y, "SHOW", mono, DIM, line_height=15, spacing=1)
            return
        field_w = 304 - flt_w - 12
        c.icon("search", 11, ORANGE if s.search_focus else DIM, 14, y + 7)
        text = s.search_text
        if text:
            w = c.text_width(text, sans)
            x0 = 26
            if w > field_w - 30:
                c.text_clipped(x0, y, field_w - 26, text, sans, FG, line_height=15, offset=w - (field_w - 30))
                w = field_w - 30
            else:
                c.text(x0, y, text, sans, FG, line_height=15)
        else:
            w = 0
            if not s.search_focus:
                c.text(26, y, "SEARCH", mono, DIM, line_height=15, spacing=1)
        c.rect(8, y + 19, field_w, 1, ORANGE if s.search_focus else GRID)
        if s.search_focus and self._phase(now, period=0.5, steps=2) == 1:
            c.rect(26 + w + 1, y + 1, 6, 13, ORANGE)

    def _placeholder_rows(self, c: Canvas, list_top: int, visible: int, now: float) -> None:
        """Loading: grey rows where the list will be; the one in turn is a shade lighter."""
        lit = self._phase(now, period=0.4, steps=visible) - 1
        for i in range(visible):
            y = list_top + i * ROW_H
            col = GRID if i == lit else DIMMER
            c.rect(6, y + 2, COVER_PX, COVER_PX, col)
            c.rect(38, y + 5, 150 - 24 * (i % 2), 8, col)
            c.rect(38, y + 17, 90 + 20 * (i % 3), 6, col)

    def _library_header_row(self, c: Canvas, s: AppState, page: ListPage, item: LibItem, y: int) -> None:
        """An album / playlist header (cover, title, artist, track count) or a search group label."""
        mono, sans = font("mono", 12), font("sans", 12)
        if page.source != "item":  # a group label in search results
            label_w = c.text_width(item.title, mono, 1)
            c.text(8, y + 8, item.title, mono, DIM, line_height=15, spacing=1)
            c.rect(8 + label_w + 6, y + 15, 300 - label_w, 1, GRID)
            return
        cover = s.images.get(item.image_url, COVER_PX) if item.image_url else None
        if cover is not None:
            c.paste(cover, 6, y + 2)
        else:
            c.icon(item.icon if r.has_icon(item.icon, 11) else "album", 11, DIM, 18, y + 13)
        text_x = 6 + COVER_PX + 8
        tracks = sum(1 for it in page.items if it.is_track)
        count = f"{tracks} tracks" if page.done else f"{tracks}+ tracks"
        c.text(text_x, y + 1, ellipsize(item.title, sans, 300 - text_x), sans, FG, line_height=15)
        sub = " · ".join(p for p in (item.subtitle, count) if p)
        c.text(text_x, y + 14, ellipsize(sub, sans, 300 - text_x), sans, DIM, line_height=13)
        c.rect(6, y + ROW_H - 1, 306, 1, GRID)

    def _library_row(self, c: Canvas, s: AppState, item: LibItem, y: int, *, selected: bool, now: float = 0.0) -> None:
        if selected:
            c.rect(0, y, ROW_RIGHT, ROW_H - 1, SELECTED)
            c.rect(0, y, 2, ROW_H - 1, FG)
        sans = font("sans", 12)
        cover = s.images.get(item.image_url, COVER_PX) if item.image_url else None
        if cover is not None:
            c.paste(cover, 6, y + 2)
        else:
            icon = item.icon if item.icon and r.has_icon(item.icon, 11) else ("folder" if item.opens else "track")
            col = ORANGE if item.kind == "action" else DIM
            if item.icon in ("play", "shuffle"):
                c.icon(item.icon, 12 if item.icon == "play" else 11, col, 18, y + 13)
            else:
                c.icon(icon, 11, col, 18, y + 13)
        right = 300
        if item.opens:
            c.icon("chevron_right", 10, DIM, ROW_CHEVRON_X, y + 13)
        if is_pinned(s.pins, item):
            c.icon("pin", 11, ORANGE, right - 4, y + 13)
            right -= 16
        text_x = 6 + COVER_PX + 8
        title_col = ORANGE if item.kind == "action" else FG
        if selected:  # the selected row scrolls a long title instead of cutting it
            a = self._anim
            if item.title != a.row_title:
                a.row_title, a.row_since = item.title, now
            offset = self._marquee(c.text_width(item.title, sans) - (right - text_x), now - a.row_since)
            c.text_clipped(text_x, y + (1 if item.subtitle else 7), right - text_x, item.title, sans, title_col, line_height=15, offset=offset, background=SELECTED)
            if item.subtitle:
                c.text(text_x, y + 14, ellipsize(item.subtitle, sans, right - text_x), sans, DIM, line_height=13)
        elif item.subtitle:
            c.text(text_x, y + 1, ellipsize(item.title, sans, right - text_x), sans, title_col, line_height=15)
            c.text(text_x, y + 14, ellipsize(item.subtitle, sans, right - text_x), sans, DIM, line_height=13)
        else:
            c.text(text_x, y + 7, ellipsize(item.title, sans, right - text_x), sans, title_col, line_height=15)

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

    # -- Music Assistant login ----------------------------------------------

    def _login(self, c: Canvas, s: AppState, wall: time.struct_time, now: float) -> None:
        """Server (when it could not be found), username and password, typed on the keyboard."""
        self._status_simple(c, "MUSIC ASSISTANT LOGIN", wall, icons=True, s=s)
        form = s.login
        mono = font("mono", 12)
        label_x, field_x, field_w = 8, 92, 220
        rows = [("SERVER", 0), ("USER", 1), ("PASSWORD", 2)]
        for i, (label, index) in enumerate(rows):
            top = 22 + i * 24
            focused = index == form.focus and not form.busy
            editable = index != 0 or form.ask_server
            c.text(label_x, top + 2, label, mono, FG if focused else DIM, line_height=15, spacing=1)
            if index == 0 and not form.ask_server:
                value = s.server_host or "FOUND AUTOMATICALLY"
                c.text(field_x, top + 2, ellipsize(value, mono, field_w), mono, DIM, line_height=15)
                continue
            raw = form.value(index)
            value = "*" * len(raw) if index == 2 else raw
            right = c.text_width(value, mono)
            if right > field_w - 8:  # keep the end (where the cursor is) in view
                c.text_clipped(field_x, top + 2, field_w, value, mono, FG, line_height=15, offset=right - (field_w - 8))
                right = field_w - 8
            else:
                c.text(field_x, top + 2, value, mono, FG, line_height=15)
            c.rect(field_x, top + 18, field_w, 1, ORANGE if focused else GRID)
            if focused and editable and self._phase(now, period=0.5, steps=2) == 1:
                c.rect(field_x + right + 1, top + 3, 6, 13, ORANGE)
        y = 96
        if form.busy:
            right = c.text(label_x, y, "LOGGING IN", mono, ORANGE, line_height=15, spacing=1)
            c.dots(right + 6, y + 7, ORANGE, self._phase(now))
        elif form.error:
            c.text(label_x, y, ellipsize(form.error, mono, 304), mono, RED, line_height=15, spacing=1)
        else:
            c.text(label_x, y, "ONLY A TOKEN IS SAVED, NOT THE PASSWORD", mono, DIM, line_height=15)
        last = form.focus >= 2
        self._footer_hints(c, [("ENTER", FG, "LOG IN" if last else "NEXT"), ("TAB", FG, "FIELD"), ("ESC", FG, "LATER")])

    # -- Help ----------------------------------------------------------------

    def _help(self, c: Canvas, s: AppState, wall: time.struct_time) -> None:
        self._status_simple(c, "HELP · NOW PLAYING", wall, icons=False)
        left = [
            ("3 / 9", FG, "SCREENS"), ("4 / 6", BLUE, "PREV/NEXT"), ("5", ORANGE, "PLAY/PAUSE"),
            ("7 / 8", GREEN, "VOLUME"), ("M", FG, "MUTE"), ("Z / C", FG, f"SEEK ±{self._seek_step_s} S"),
            ("S", FG, "SHUFFLE"), ("R", FG, "REPEAT"),
        ]
        right = [
            ("FN+1-5", FG, "GO TO SCREEN"), ("/", FG, "SEARCH"), ("FN+Q", FG, "PLAY/PAUSE"),
            ("FN+W/E", FG, "PREV/NEXT"), ("CTRL+R", FG, "RETRY/LOGIN"), ("ESC", FG, "QUIT"),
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
