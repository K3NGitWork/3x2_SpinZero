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
from .keymap import HELP_PAGES
from .library import (
    FILTER_LABELS,
    FILTERS,
    LIST_H,
    ROW_H,
    LibItem,
    ListPage,
    crumb,
    fit_top,
    list_height,
    provider_tag,
    root_page,
)
from .players import VISIBLE_ROWS, PlayerRow, build_rows, group_label, selected_index, visible_top
from .queue import QueueList, QueueRow
from .render import (
    BG,
    BLUE,
    DIM,
    DIMMER,
    FG,
    GREEN,
    GRID,
    MARKER_FRAMES,
    ORANGE,
    RED,
    REPEAT_OFF,
    RING,
    SELECTED,
    WARM,
    Canvas,
    Color,
    ellipsize,
    font,
)
from .sound import BALANCE_STEPS, SOUND_ROWS, TONE_DB, SoundSettings, format_balance, format_db, speaker_rows
from .splash import ARM_FRAMES
from .state import COVER_PX, TAB_LABELS, VIEW_TITLES, VIEWS, AppState, NowPlaying, Player, format_time, view_step

logger = logging.getLogger(__name__)

# key bar geometry (M5 guideline: icons centred over keys 4-8 at y 153)
KEY_X = (49, 105, 161, 217, 273)
KEY_BAR_TOP = 136
SPIN_RPM = 33.3
STACK_X, STACK_Y, STACK_W, STACK_H = 10, 25, 98, 96  # turntable + art + arm layers
MARQUEE_DELAY_S = 1.5
MARQUEE_SPEED = 30.0  # px/s
MARQUEE_PAUSE_S = 2.0
TITLE_X, TITLE_W = 120, 192
CONFIG_PATH_TEXT = "~/.config/SpinZero/config.yaml"
PLAYER_MAX_W, PLAYER_MIN_W = 62, 46  # the active player's name in the status bar; it gives way a little to the title
LABEL_X = 41  # after the five carousel dots
DOTS_X, DOTS_Y, DOT_STEP = 8, 6, 6  # the carousel dots
TOAST_X, TOAST_Y, TOAST_W, TOAST_H = 8, 110, 304, 22
CRUMB_MAX_W = 92  # the current level in the breadcrumb
LIST_TOP = 20  # list screens: 4 rows of ROW_H (28 px) and a peek of the next
FILTERED_LIST_TOP = 36  # below the filter strip (Favorites, Search)
ROW_X, ROW_W = 8, 300  # a row; the selection brackets sit on its corners
CELL_PX = 24  # cover or boxed type icon at the start of a row
ROW_TEXT_X = ROW_X + 6 + CELL_PX + 8
SCROLL_X = 313  # the 2 px scroll track
STRIP_Y, STRIP_W = 19, 304  # the type filter strip
HEADER_BG = (0x16, 0x16, 0x16)  # album / playlist header row
LOGIN_X, LOGIN_W, LOGIN_FIELD_H = 92, 216, 19  # the sign-in column right of the illustration
SCREEN_H = 170
SEARCH_MIN_W = 120  # the search field in the status bar
CRUMB_PARENT_MIN_W = 30  # the level above in the breadcrumb, before it is dropped
MESSAGE_TOP = 50  # empty and error states: icon centre
TOAST_TEXT_X = TOAST_X + 21  # after the orange / red square
QUEUE_HEAD_Y = 18  # the Queue's line above the list: position, time left, shuffle / repeat
QUEUE_TOP, QUEUE_H = 34, 102  # the Queue's list: three rows and a peek of the fourth
MOVING_BG = (0x22, 0x22, 0x22)  # a picked-up Queue track
QUEUE_EMPTY_TOP, QUEUE_EMPTY_KEYS_GAP = 46, 38  # the empty Queue: icon centre, second line to the key caps
LEVEL_BARS = (8, 13, 5)  # heights of the orange bars in the current track's cell
HEAD_ICON_GAP = 6  # between the shuffle and repeat icons
HELP_COL_W, HELP_COL_GAP, HELP_KEY_W, HELP_ROW_H = 146, 12, 58, 15  # the help overlay's two columns
SOUND_LABEL_W = 72  # Sound: the row name, then the slider
SLIDER_X, SLIDER_W = ROW_X + 6 + SOUND_LABEL_W + 10, 121  # centred on 0; ticks at the quarters
SLIDER_PX = 6  # per dB (bass, treble) or per balance step
LOCK_BOX = (24, 44, 272, 62)  # Sound: the "needs an admin account" box (x, y, w, h)
LOCK_TEXT_X = 43  # in the box, after the lock
LOCK_FADE = 0.65  # how far the rows behind the box fade to the background
TOGGLE_W, TOGGLE_H = 44, 14  # Sound: the ON|OFF switch
SPEAKER_NAME_W = 120  # Sound: the speaker's name between ‹ and ›
# loading placeholder bars: title and subtitle widths, by row
PLACEHOLDER_TITLE_W, PLACEHOLDER_SUB_W = (150, 110, 170), (90, 70, 110)


def draw_turntable_card(
    c: Canvas, arm_frame: int, title: str, lines: tuple[tuple[str, Color], tuple[str, Color]], status: str, color: Color, dots: int | None
) -> None:
    """The empty turntable with a title, two lines and a status word (dots after it, unless None).

    Shared by the waiting screen and the boot splash (tools/render_splash.py), so the
    splash hands over to the first real frame without a jump.
    """
    c.paste(r.asset("turntable_waiting.png"), 10, 25)
    c.paste(r.asset(f"arm_{arm_frame:02d}.png"), 10, 25)
    sans = font("sans", 15)
    c.text(TITLE_X, 30, ellipsize(title, sans, TITLE_W), sans, FG, line_height=18)
    mono = font("mono", 12)
    for y, (text, line_color) in zip((56, 71), lines, strict=True):
        c.text(TITLE_X, y, text, mono, line_color, line_height=15, spacing=0.5)
    right = c.text(TITLE_X, 102, status, mono, color, line_height=15, spacing=1)
    if dots is not None:
        c.dots(right + 6, 109, color, dots)


@dataclass
class KeySlot:
    icon: str | None  # None = empty slot
    color: tuple[int, int, int]
    ring: bool = False  # key 5's circled main action
    px: int = 20
    badge: str | None = None  # icon of what holding this key does (shown on a small orange disc)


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
        self._static_frame: tuple[tuple, Image.Image] | None = None
        self._stacks: dict[tuple[int, int, int], Image.Image] = {}
        self.animating = False

    # -- entry -------------------------------------------------------------

    def render(self, s: AppState, now: float | None = None, wall: time.struct_time | None = None) -> Image.Image:
        now = time.monotonic() if now is None else now
        wall = time.localtime() if wall is None else wall
        self.animating = False
        frame = self._screen(s, wall, now)
        if s.help_open:
            self.animating = False  # the overlay hides what moves
            if s.pairing_open or s.login_open:
                frame = Canvas().image  # their keys are not the screen's: no key bar under the help
            self._help(Canvas.wrap(frame), s, wall)
        else:
            self._toast(frame, s, now)
        return frame

    def _screen(self, s: AppState, wall: time.struct_time, now: float) -> Image.Image:
        """The current screen, without toast or help."""
        c = Canvas()
        if s.pairing_open:
            self._pairing(c, s, wall, now)
        elif s.login_open:
            self._login(c, s, wall, now)
        elif s.view != "now":
            self._list_screen(c, s, wall, now)
        else:
            np = s.now_playing(now)
            if np.title:
                return self._now_playing_frame(s, np, wall, now)
            self._now_playing(c, s, np, wall, now)
        return c.image

    def _now_playing_frame(self, s: AppState, np: NowPlaying, wall: time.struct_time, now: float) -> Image.Image:
        """Now Playing with a track: reuse the static part, redraw only the turntable."""
        playing = np.playback == "playing"
        stack = self._turntable_stack(np, playing, now)
        key = self._static_frame_key(s, np, wall, now)
        if key is not None and self._static_frame is not None and self._static_frame[0] == key:
            frame = self._static_frame[1].copy()
            if playing:
                self.animating = True
        else:
            c = Canvas()
            self._now_playing(c, s, np, wall, now)
            frame = c.image
            self._static_frame = (key, frame.copy()) if key is not None else None
        frame.paste(stack, (STACK_X, STACK_Y))
        return frame

    def _static_frame_key(self, s: AppState, np: NowPlaying, wall: time.struct_time, now: float) -> tuple | None:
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

    def _status_bar(
        self,
        c: Canvas,
        s: AppState,
        label: str,
        wall: time.struct_time,
        *,
        trail: tuple[str | None, str] | None = None,
        search: bool = False,
        now: float = 0.0,
    ) -> None:
        """Where you are (five dots, then the title, a breadcrumb or the search field), the active player, status icons, clock."""
        mono, sans = font("mono", 12), font("sans", 12)
        right_edge = self._status_right(c, s, wall) - 5
        if s.api_status == "error" and s.api_error:
            # Why the Music Assistant remote is not connected (the player itself may be fine).
            c.text(8, 0, ellipsize(s.api_error, mono, right_edge - 8), mono, RED, line_height=16, spacing=0.5)
            return
        # the active player, right-aligned before the status icons; it gives way so the title fits
        if search:
            need = SEARCH_MIN_W
        elif trail is not None and trail[0] is not None:
            need = min(c.text_width(trail[1], mono), CRUMB_MAX_W) + 2 * c.text_width("‹", mono) + CRUMB_PARENT_MIN_W + 12
        else:
            need = c.text_width(trail[1] if trail else label, mono, 1)
        player_w = max(PLAYER_MIN_W, min(PLAYER_MAX_W, right_edge - 14 - 8 - LABEL_X - need))
        label_text, more = s.active_label, ""
        head, sep, tail = label_text.rpartition(" + ")
        if sep and tail.isdigit():  # Living r… +1: the count stays when the name is cut
            label_text, more = head, f"+{tail}"
        more_w = c.text_width(more, sans) + 4 if more else 0
        name = ellipsize(label_text, sans, player_w - more_w)
        player_x = right_edge - c.text_width(name, sans) - more_w - 14
        c.icon(s.active_icon, 11, FG, player_x + 5.5, 8)
        end = c.text(player_x + 14, 0, name, sans, FG, line_height=16)
        if more:
            c.text(end + 4, 0, more, sans, DIM, line_height=16)
        left_end = player_x - 8
        if search:
            self._search_field(c, s, left_end, now)
            return
        self._carousel_dots(c, s)
        x = LABEL_X
        if trail is None or trail[0] is None:
            c.text(x, 0, ellipsize(trail[1] if trail else label, mono, left_end - x, 1), mono, DIM, line_height=16, spacing=1)
            return
        parent, current = trail
        current = ellipsize(current, mono, CRUMB_MAX_W)
        cur_w = c.text_width(current, mono)
        arrow_w = c.text_width("‹", mono)
        x = c.text(x, 0, "‹", mono, DIMMER, line_height=16) + 4
        parent_w = left_end - x - cur_w - arrow_w - 8
        if parent_w >= 2 * arrow_w:  # the level above, when there is room for it ("L…")
            x = c.text(x, 0, ellipsize(parent, mono, parent_w), mono, DIM, line_height=16) + 4
            x = c.text(x, 0, "›", mono, DIMMER, line_height=16) + 4
        c.text(x, 0, ellipsize(current, mono, left_end - x), mono, FG, line_height=16)

    @staticmethod
    def _carousel_dots(c: Canvas, s: AppState) -> None:
        """Five 4 px dots at the top left: which screen of the carousel this is."""
        for i, view in enumerate(VIEWS):
            if view == s.view:
                c.rect(DOTS_X + DOT_STEP * i, DOTS_Y, 4, 4, FG)
            else:
                c.outline(DOTS_X + DOT_STEP * i, DOTS_Y, 4, 4, DIMMER)

    def _search_field(self, c: Canvas, s: AppState, right: float, now: float) -> None:
        """The search text field in place of the title: orange underline and cursor while typing."""
        sans = font("sans", 12)
        focus = s.search_focus
        col = ORANGE if focus else DIM
        c.icon("search", 11, col, 13.5, 7)
        text_x, width = 23, round(right) - 23 - 8
        text = s.search_text
        w = c.text_width(text, sans)
        if w > width:
            c.text_clipped(text_x, 1, width, text, sans, FG, line_height=13, offset=w - width)
            w = width
        elif text:
            c.text(text_x, 1, text, sans, FG, line_height=13)
        elif not focus:
            c.text(text_x, 0, "SEARCH", font("mono", 12), DIM, line_height=16, spacing=1)
        if focus:
            c.rect(text_x + w + 1, 2, 6, 11, ORANGE)
        c.rect(8, 14, round(right) - 8, 1, col if focus else DIMMER)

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
        x = 312 - c.text_width(clock, mono) - 5
        # battery: 15x8 outline + 1x4 nub
        if s.battery_pct is not None:
            x -= 16
            col = GREEN if s.charging else (RED if s.battery_pct <= 10 else DIM)
            c.outline(x, 4, 15, 8, col)
            fill = round(11 * s.battery_pct / 100)
            c.rect(x + 2, 6, fill, 4, col)
            c.rect(x + 15, 6, 1, 4, col)
            x -= 5
        if s.headphones:
            x -= 11
            c.icon("headphones", 11, DIM, x + 5.5, 8)
            x -= 5
        if s.wifi is not None:
            x -= 12
            c.icon("wifi" if s.wifi else "wifi_off", 12, DIM if s.wifi else RED, x + 6, 8)
            x -= 5
        x -= 11
        icon, col = self._ma_link(s)
        c.icon(icon, 11, col, x + 5.5, 8)
        return x

    @staticmethod
    def _ma_link(s: AppState) -> tuple[str, Color]:
        """One Music Assistant icon for both links (the player and the remote): solid when both work,
        dashed while waiting, orange when it needs you (pairing, login), red when a link is down."""
        player = {
            "connected": ("ma", DIM),
            "waiting": ("ma_dashed", DIM),
            "starting": ("ma_dashed", DIM),
            "pairing": ("ma_dashed", ORANGE),
        }.get(s.ma_status, ("ma_dashed", RED))
        if player[0] != "ma" or s.api_status in ("off", "connected"):
            return player
        return {"connecting": ("ma_dashed", DIM), "login": ("ma_dashed", ORANGE)}.get(s.api_status, ("ma_dashed", RED))

    def _edge_tabs(self, c: Canvas, left_label: str, right_label: str) -> None:
        mono12 = font("mono", 12)  # the brief's minimum; three letters fill the 22 px tab
        for x, chevron, label in ((0, "chevron_left", left_label), (298, "chevron_right", right_label)):
            c.rect(x, KEY_BAR_TOP + 6, 22, 28, GRID)
            c.icon(chevron, 10, FG, x + 11, KEY_BAR_TOP + 14)
            c.text(x + 11, KEY_BAR_TOP + 20, label, mono12, FG, line_height=13, anchor="m")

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
                if slot.badge:  # what holding 5 does: a small orange disc with its icon
                    bx, by = x + 1, KEY_BAR_TOP + 15
                    c.ring(bx, by, 15, BG, width=2, fill=ORANGE)
                    c.icon(slot.badge, 9, BG, bx + 7.5, by + 7.5)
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
        """A one-line inverted strip above the key bar for about 2 s; keys keep working.

        Orange square = done, red = a problem. The part after " · " (usually the player) is grey,
        and the line along the bottom runs down while it shows.
        """
        text = s.toast_text(now)
        if text is None:
            return
        self.animating = True
        c = Canvas.wrap(img)
        mono = font("mono", 12)
        c.rect(TOAST_X, TOAST_Y, TOAST_W, TOAST_H, FG)
        c.rect(TOAST_X + 8, TOAST_Y + 8, 6, 6, RED if s.toast_problem else ORANGE)
        head, _, tail = text.upper().partition(" · ")
        x, end = TOAST_TEXT_X, TOAST_X + TOAST_W - 8
        if s.toast_key is not None:  # [U] UNDO, right-aligned
            key, word = s.toast_key
            end -= c.text_width(word, mono, 0.5)
            c.text(end, TOAST_Y + 4, word, mono, BG, line_height=14, spacing=0.5)
            w = c.text_width(key, mono, 0.5) + 6
            end -= 4 + w
            c.outline(end, TOAST_Y + 4, w, 14, BG)
            c.text(end + 3, TOAST_Y + 3, key, mono, BG, line_height=15, spacing=0.5)
            end -= 10
        x = c.text(x, TOAST_Y + 4, ellipsize(head, mono, end - x, 0.5), mono, BG, line_height=14, spacing=0.5)
        if tail and x + 20 < end:
            c.text(x + 6, TOAST_Y + 4, ellipsize(f"· {tail}", mono, end - x - 6, 0.5), mono, DIMMER, line_height=14, spacing=0.5)
        left = max(0.0, s.toast_until - now) / max(0.1, s.toast_seconds)
        c.rect(TOAST_X, TOAST_Y + TOAST_H - 2, round(TOAST_W * min(1.0, left)), 2, DIM)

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

        # title (marquee) and artist + source, favorite, shuffle, repeat
        sans14 = font("sans", 14)
        self._title(c, np.title or "", sans14, now)
        sans12 = font("sans", 12)
        artist_w = TITLE_W - (11 + 6 + 11 + 6)
        if np.favorite:
            artist_w -= 11 + 6
            c.icon("heart", 11, FG, TITLE_X + artist_w + 6 + 5.5, 47.5)
        artist_w -= self._provider_tag(c, TITLE_X + artist_w, 47, np.provider)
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
            self._player_line(c, np, TITLE_X, 114, TITLE_W - dur_w - 8)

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

    def _player_line(self, c: Canvas, np: NowPlaying, x: float, y: float, width: float) -> None:
        """The active player under the progress bar: speaker, remote or group icon, then its name."""
        remote = np.remote
        c.icon(np.player_icon, 11, ORANGE if remote else DIM, x + 5.5, y + 7.5)
        sans12, mono = font("sans", 12), font("mono", 12)
        if remote:  # Kitchen REMOTE: SpinZero only controls it
            tag_w = c.text_width(" REMOTE", mono, 1)
            end = c.text(x + 16, y, ellipsize(np.player, sans12, width - 16 - tag_w), sans12, FG, line_height=15)
            c.text(end + 4, y, "REMOTE", mono, DIM, line_height=15, spacing=1)
        else:
            label = np.player if np.player_icon == "group" else f"{np.player} · This device"
            c.text(x + 16, y, ellipsize(label, sans12, width - 16), sans12, DIM, line_height=15)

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
        self._anim.arm_frame = 0
        mono = font("mono", 12)
        if s.ma_status == "error":
            lines = ("AUDIO PROBLEM", RED), (ellipsize(s.ma_error or "", mono, TITLE_W), DIM)
            status, color, dots = "SEE THE LOG FILE", DIM, None
        elif s.ma_status == "offline":
            lines = ("LOST MUSIC ASSISTANT", DIM), ("CHECK WI-FI", DIM)
            status, color, dots = "OFFLINE", RED, self._phase(now)
        else:
            lines = ("ADD THIS SPEAKER IN", DIM), ("MUSIC ASSISTANT", DIM)
            status, color, dots = "WAITING", ORANGE, self._phase(now)
        draw_turntable_card(c, 0, s.player_name, lines, status, color, dots)
        off = GRID
        self._key_bar(
            c,
            [KeySlot("prev", off), KeySlot("play", off, ring=True), KeySlot("next", off), KeySlot("vol_down", GREEN), KeySlot("vol_up", GREEN)],
            self._tabs(s),
        )

    def _idle(self, c: Canvas, s: AppState, np: NowPlaying, wall: time.struct_time) -> None:
        """Nothing plays in the active player: clock, the last track and where to find music."""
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
            self._player_line(c, np, 16, 100, 288)
        hints = [("/", "SEARCH"), ("3", VIEW_TITLES[view_step("now", -1)])]
        if last:
            hints.append(("5", "RESUME"))
        self._key_caps(c, 160, 119, hints)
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

    # -- list screens (Players, Library, Queue, Sound) -------------------------

    def _list_screen(self, c: Canvas, s: AppState, wall: time.struct_time, now: float) -> None:
        """The frame every list screen shares: status bar, the list, the key bar."""
        page = (s.library_stack or [root_page()])[-1]
        library = s.view == "library" and s.api_ready
        if library and page.source == "search":
            self._status_bar(c, s, "", wall, search=True, now=now)
        elif library:
            self._status_bar(c, s, "", wall, trail=crumb(s.library_stack))
        else:
            self._status_bar(c, s, VIEW_TITLES[s.view], wall)
        mono = font("mono", 12)
        key5: tuple[str, str | None] | None = ("check", None)  # key 5's icon and its hold badge
        if not s.api_ready:  # the remote is down; the player itself may be fine
            c.icon("ma_dashed", 24, RED, 160, 44)
            c.text(160, 64, "NOT CONNECTED TO MUSIC ASSISTANT", mono, FG, line_height=15, spacing=0.5, anchor="m")
            if s.api_status in ("login", "error"):
                self._key_caps(c, 160, 80, [("CTRL+R", "LOG IN" if s.api_status == "login" else "RETRY")])
            else:
                w = c.text_width("RETRYING", mono, 1) + 20
                x = c.text(160 - w / 2, 79, "RETRYING", mono, ORANGE, line_height=15, spacing=1)
                c.dots(x + 6, 86, ORANGE, self._phase(now))
            c.text(160, 103, f"MUSIC KEEPS PLAYING ON {s.player_name.upper()}", mono, DIM, line_height=15, spacing=1, anchor="m")
            key5 = None
        elif s.view == "players":
            self._players(c, s)
            key5 = ("check", "arrow_right")  # make active · hold: move the music here
        elif library:
            self._library(c, s, page, now)
            key5 = self._library_key5(s, page)
        elif s.view == "queue":
            key5 = self._queue(c, s, now)
        else:
            key5 = self._sound(c, s, now)
        off = key5 is None
        icon, badge = key5 or ("reset" if s.view == "sound" else "play", None)  # greyed out
        self._key_bar(
            c,
            [
                KeySlot("arrow_up", GRID if off else BLUE),
                KeySlot(icon, GRID if off else ORANGE, ring=True, badge=badge),
                KeySlot("arrow_down", GRID if off else FG),
                KeySlot("vol_down", GREEN),
                KeySlot("vol_up", GREEN),
            ],
            self._tabs(s),
        )

    @staticmethod
    def _library_key5(s: AppState, page: ListPage) -> tuple[str, str | None] | None:
        """Key 5 follows the row: open (→), play (▶); a track also shows the add-to-queue badge."""
        item = page.selected_item()
        if item is None or s.search_focus:  # typing: 4, 5 and 6 are digits
            return None
        if item.opens or (item.kind == "action" and item.action == "search"):
            return ("arrow_right", None)
        return ("play", "queue" if item.is_track else None)

    @staticmethod
    def _brackets(c: Canvas, x: int, y: int, w: int, h: int, color: Color = ORANGE) -> None:
        """The selection: four 6 px corner brackets, 2 px thick, around a row."""
        for bx in (x, x + w - 6):
            for by in (y, y + h - 6):
                c.rect(bx, by if by == y else y + h - 2, 6, 2, color)
                c.rect(bx if bx == x else x + w - 2, by, 2, 6, color)

    @staticmethod
    def _cell(c: Canvas, x: int, y: int, icon: str, color: Color) -> None:
        """A 24 px boxed type icon at the start of a row (when there is no cover)."""
        c.outline(x, y, CELL_PX, CELL_PX, GRID)
        c.icon(icon if r.has_icon(icon, 14) else "folder", 14, color, x + CELL_PX / 2, y + CELL_PX / 2)

    def _scroll_mark(self, c: Canvas, list_top: int, track_h: int, first: float, shown: float) -> None:
        """A 2 px track at the right edge; the thumb shows which part of the list is on screen."""
        if shown >= 1:
            return
        c.rect(SCROLL_X, list_top, 2, track_h, RING)
        h = max(8, round(track_h * shown))
        c.rect(SCROLL_X, list_top + round((track_h - h) * min(1.0, first / max(1e-6, 1 - shown))), 2, h, DIM)

    # -- Players ----------------------------------------------------------------

    def _players(self, c: Canvas, s: AppState) -> None:
        """Every player and group: icon, name, state and volume; the active player in orange."""
        rows = build_rows(s)
        index = selected_index(s, rows)
        top = visible_top(s, rows)
        for i, row in enumerate(rows[top : top + VISIBLE_ROWS]):
            self._player_row(c, s, row, LIST_TOP + i * ROW_H, selected=top + i == index)
        if len(rows) > VISIBLE_ROWS:
            self._scroll_mark(c, LIST_TOP, LIST_H - 4, top / len(rows), VISIBLE_ROWS / len(rows))

    def _player_row(self, c: Canvas, s: AppState, row: PlayerRow, y: int, *, selected: bool) -> None:
        player = row.player
        active = row.is_active(s)
        bright = row.usable and not row.off  # off and unavailable rows are dimmed
        if active:
            c.rect(ROW_X, y, ROW_W, ROW_H, WARM)
        if selected:
            self._brackets(c, ROW_X, y, ROW_W, ROW_H)
        indent = 14 * row.depth
        cell_x = ROW_X + 8 + indent
        icon = "speaker" if row.is_self else ("group" if player.is_group and row.depth == 0 else "cast")
        self._cell(c, cell_x, y + 2, icon, ORANGE if active else (DIM if bright else DIMMER))
        sans = font("sans", 12)
        right = ROW_X + ROW_W - 6
        if row.expandable:
            c.icon("chevron_down" if row.expanded else "chevron_right", 10, DIM, right - 4, y + ROW_H / 2)
            right -= 12
        volume, muted = row.volume(s)
        if row.usable and volume is not None:
            if muted:
                c.icon("vol_mute", 20, RED, right - 10, y + ROW_H / 2)
            else:
                big = font("mono_light", 18)
                c.text(right, y + 4, str(volume), big, GREEN if active else (DIM if bright else DIMMER), line_height=20, anchor="r")
        elif not bright:
            c.text(right, y + 4, "–", font("mono_light", 18), DIMMER, line_height=20, anchor="r")
        name_x = cell_x + CELL_PX + 8
        text_w = right - 34 - name_x
        label = group_label(s, row)
        name_col = ORANGE if active else (FG if bright else DIMMER)
        c.text(name_x, y + 1, ellipsize(label, sans, text_w), sans, name_col, line_height=15)
        playback, title = row.playing(s)
        x = name_x
        if not row.usable:
            state = "Unavailable"
        elif row.off:
            state = "Off"
        elif playback == "playing" and title:
            for i, h in enumerate((5, 9, 7)):  # level bars before what plays
                c.rect(x + 3 * i, y + 23 - h, 2, h, ORANGE)
            x += 13
            state = title
        elif playback == "paused":
            state = f"Paused · {title}" if title else "Paused"
        else:
            state = "Idle"
        if row.depth > 0 and not row.is_self and bright:
            state = "Member"  # what plays is on the group row above
        if row.is_self:
            state = f"This device · {state}"
        sub_col = FG if playback == "playing" and bright and title else (DIM if bright else DIMMER)
        c.text(x, y + 14, ellipsize(state, sans, text_w - (x - name_x)), sans, sub_col, line_height=13)

    # -- Library --------------------------------------------------------------

    def _library(self, c: Canvas, s: AppState, page: ListPage, now: float) -> None:
        list_top, height = LIST_TOP, list_height(page)
        if page.has_filter:
            self._filter_strip(c, page)
            list_top = FILTERED_LIST_TOP
        top = fit_top(page.items, page.selected, page.top, height)
        y = list_top
        for index in range(top, len(page.items)):
            item = page.items[index]
            if y >= list_top + height:
                break
            self._library_item(c, s, page, item, y, selected=index == page.selected, now=now)
            y += item.height
        c.rect(0, list_top + height, SCROLL_X, SCREEN_H - list_top - height, BG)  # the next row only peeks in; the key bar follows
        if page.items:
            total_h = sum(i.height for i in page.items)
            above = sum(i.height for i in page.items[:top])
            self._scroll_mark(c, list_top, height - 4, above / total_h, min(1.0, height / total_h))
            return
        if page.loading:
            self._placeholder_rows(c, list_top, height)
        elif page.error:
            hint = "SIGN IN AGAIN IN MUSIC ASSISTANT" if page.source.startswith("browse:") else "CHECK MUSIC ASSISTANT"
            keys = [("5", "TRY AGAIN"), ("ESC", "BACK")] if page.source != "search" else [("ESC", "BACK"), ("3", VIEW_TITLES[view_step(s.view, -1)])]
            self._list_message(c, "cloud", RED, page.error, hint, keys)
        else:
            text = s.search_text.strip()
            if page.source == "search" and text:
                self._list_message(c, "search", DIMMER, f"NO RESULTS FOR “{text}”", "TRY FEWER LETTERS", [("ESC", "CLEAR"), ("Z/C", "FILTER")])
            elif page.source == "search":
                self._list_message(c, "search", DIMMER, "TYPE TO SEARCH", "LIBRARY AND EVERY SERVICE", [])
            else:
                empty = {"favorites": ("NO FAVORITES YET", "L ADDS THE SELECTED ITEM"),
                         "recent": ("NOTHING PLAYED YET", "")}.get(page.source, ("NOTHING HERE", ""))
                self._list_message(c, None, DIMMER, *empty, [("ESC", "BACK")])

    def _filter_strip(self, c: Canvas, page: ListPage) -> None:
        """‹ ALL ARTISTS ALBUMS … ›, the chosen type on orange; scrolls so the chosen one is in view."""
        mono = font("mono", 12)
        words = [FILTER_LABELS[f] for f in FILTERS]
        widths = [c.text_width(w, mono) + 6 for w in words]
        lead = c.text_width("‹", mono) + 4
        avail = STRIP_W - 2 * lead
        chosen = FILTERS.index(page.filter)
        start = 0
        while sum(widths[start : chosen + 1]) + 2 * (chosen - start) > avail:
            start += 1
        c.text(ROW_X, STRIP_Y, "‹", mono, FG, line_height=14)
        x = ROW_X + lead
        for i in range(start, len(words)):
            if x + widths[i] > ROW_X + STRIP_W - lead:
                break
            if i == chosen:
                c.rect(x, STRIP_Y, widths[i], 14, ORANGE)
            c.text(x + 3, STRIP_Y, words[i], mono, BG if i == chosen else DIM, line_height=14)
            x += widths[i] + 2
        c.text(ROW_X + STRIP_W, STRIP_Y, "›", mono, FG, line_height=14, anchor="r")

    def _placeholder_rows(self, c: Canvas, list_top: int, height: int) -> None:
        """Loading: grey rows where the list will be (no animation)."""
        for i in range(height // ROW_H):
            y = list_top + i * ROW_H
            c.rect(ROW_X + 6, y + 2, CELL_PX, CELL_PX, RING)
            c.rect(ROW_TEXT_X, y + 7, PLACEHOLDER_TITLE_W[i % 3], 8, RING)
            c.rect(ROW_TEXT_X, y + 19, PLACEHOLDER_SUB_W[i % 3], 6, SELECTED)

    def _list_message(
        self, c: Canvas, icon: str | None, color: Color, line1: str, line2: str, keys: list[tuple[str, str]],
        *, top: int = MESSAGE_TOP, keys_gap: int = 46,  # 46: the Library's empty and error states
    ) -> None:
        """Empty and error states: an icon (centred on ``top``), two lines, and the keys that help."""
        mono = font("mono", 12)
        y = top
        if icon is not None:
            c.icon(icon, 24, color, 160, y)
        y += 20
        c.text(160, y, ellipsize(line1, mono, 296, 1), mono, FG, line_height=15, spacing=1, anchor="m")
        if line2:
            c.text(160, y + 15, ellipsize(line2, mono, 296, 1), mono, DIM, line_height=15, spacing=1, anchor="m")
        if keys:
            self._key_caps(c, 160, y + keys_gap, keys)

    def _key_caps(self, c: Canvas, cx: float, y: float, keys: list[tuple[str, str]]) -> None:
        """``[ESC] CLEAR   [Z/C] FILTER``: boxed keys, dim words, centred on ``cx``."""
        mono = font("mono", 12)
        parts = [(c.text_width(k, mono, 1) + 6, c.text_width(d, mono, 1)) for k, d in keys]
        x = cx - (sum(kw + 5 + dw for kw, dw in parts) + 14 * (len(keys) - 1)) / 2
        for (key, desc), (kw, dw) in zip(keys, parts, strict=True):
            c.outline(round(x), round(y), kw, 14, DIMMER)
            c.text(x + 3, y - 1, key, mono, FG, line_height=15, spacing=1)
            c.text(x + kw + 5, y - 1, desc, mono, DIM, line_height=15, spacing=1)
            x += kw + 5 + dw + 14

    @staticmethod
    def _provider_tag(c: Canvas, right: int, cy: int, provider: str) -> int:
        """A small outlined tag (LOCAL, PLEX, SPOT…) ending at ``right``; the width it took, gap included (0 for none)."""
        tag = provider_tag(provider)
        if not tag:
            return 0
        tiny = font("mono", 9)
        w = c.text_width(tag, tiny) + 6
        c.outline(right - w, cy - 6, w, 12, DIMMER)
        c.text(right - w + 3, cy - 6, tag, tiny, DIM, line_height=12)
        return w + 6

    def _library_item(self, c: Canvas, s: AppState, page: ListPage, item: LibItem, y: int, *, selected: bool, now: float) -> None:
        mono, sans = font("mono", 12), font("sans", 12)
        if item.kind == "heading":  # TRACKS ............ 7
            c.text(ROW_X + 6, y, item.title, mono, DIMMER, line_height=14, spacing=1)
            c.text(ROW_X + ROW_W - 6, y, item.subtitle, mono, DIMMER, line_height=14, anchor="r")
            return
        header = item.kind == "header"
        if header:
            c.rect(ROW_X, y, ROW_W, ROW_H, HEADER_BG)
        if selected:
            self._brackets(c, ROW_X, y, ROW_W, ROW_H)
        numbered = page.is_tracklist and item.is_track
        cell_x, right = ROW_X + 6, ROW_X + ROW_W - 6
        # what starts the row: a cover, a type icon in a box, a track number, or a bare action icon
        if numbered:
            c.text(cell_x + CELL_PX / 2, y + 7, str(page.track_number(item)), mono, DIM, line_height=14, anchor="m")
        elif item.kind == "action" and item.action != "search":
            c.icon(item.icon, 14, ORANGE if selected else FG, cell_x + CELL_PX / 2, y + ROW_H / 2)
        else:
            cover = s.images.get(item.image_url, COVER_PX) if item.image_url else None
            if cover is not None:
                c.paste(cover, cell_x, y + 2)
            else:
                icon = item.icon or ("folder" if item.opens else "track")
                self._cell(c, cell_x, y + 2, icon, ORANGE if selected else (FG if item.action == "search" else DIM))
        # what ends it: a duration or the / key
        if numbered and item.duration_s:
            duration = format_time(item.duration_s * 1000)
            c.text(right, y + 7, duration, mono, DIM, line_height=14, anchor="r")
            right -= c.text_width(duration, mono) + 8
        elif item.action == "search":
            w = c.text_width("/", mono) + 6
            c.outline(right - w, y + 7, w, 14, DIMMER)
            c.text(right - w + 3, y + 6, "/", mono, FG, line_height=15)
            right -= w + 8
        # where it plays from; an album's tracks all share the header's tag
        if item.kind in ("media", "header") and not (numbered and page.parent is not None and page.parent.media_type == "album"):
            tag_w = self._provider_tag(c, right, y + ROW_H // 2, item.provider)
            right -= tag_w + 2 if tag_w else 0
        if item.kind in ("media", "header") and s.favorites.get(item.uri):
            c.icon("heart", 11, ORANGE, right - 5.5, y + ROW_H / 2)
            right -= 19
        text_x = ROW_TEXT_X
        title_font = font("sans_bold", 12) if header else sans
        title_col = ORANGE if selected and item.kind == "action" and item.action != "search" else FG
        subtitle = item.subtitle
        if header:
            subtitle = page.header_subtitle(item)
        if numbered:
            subtitle = ""
        width = right - text_x
        title_y = y + (1 if subtitle else 7)
        if selected:  # the selected row scrolls a long title instead of cutting it
            a = self._anim
            if item.title != a.row_title:
                a.row_title, a.row_since = item.title, now
            offset = self._marquee(c.text_width(item.title, title_font) - width, now - a.row_since)
            c.text_clipped(text_x, title_y, width, item.title, title_font, title_col, line_height=15, offset=offset)
        else:
            c.text(text_x, title_y, ellipsize(item.title, title_font, width), title_font, title_col, line_height=15)
        if subtitle:
            c.text(text_x, y + 14, ellipsize(subtitle, sans, width), sans, DIM, line_height=13)

    # -- Queue ----------------------------------------------------------------

    def _queue(self, c: Canvas, s: AppState, now: float) -> tuple[str, str | None] | None:
        """The active player's queue: played tracks dimmed, the current one warm, what comes next.

        Returns key 5's icon and hold badge (None: 4, 5 and 6 do nothing).
        """
        q = s.queue
        player = s.queue_player(s.active_id)
        cur = player.queue_index if player is not None else None
        if not q.rows:
            if q.queue_id is None:
                self._list_message(c, None, DIMMER, f"{s.player_name.upper()} IS NOT IN MUSIC ASSISTANT YET", "", [])
            elif q.loading or not (q.done or q.error):
                self._placeholder_rows(c, QUEUE_TOP, QUEUE_H)
            elif q.error:
                self._list_message(c, "cloud", RED, q.error, "CHECK MUSIC ASSISTANT", [("ESC", "BACK")])
            else:
                self._list_message(c, "queue_empty", DIMMER, "QUEUE EMPTY", "PICK SOMETHING TO PLAY",
                                   [("FN+1", "LIBRARY"), ("/", "SEARCH")], top=QUEUE_EMPTY_TOP, keys_gap=QUEUE_EMPTY_KEYS_GAP)
            return None
        self._queue_head(c, q, player, cur, now)
        y = QUEUE_TOP
        for index in range(q.top, q.end):
            if y >= QUEUE_TOP + QUEUE_H:
                break
            row = q.row(index)
            assert row is not None
            self._queue_row(c, row, y, index, cur, moving=q.moving and index == q.selected, selected=index == q.selected, now=now)
            y += ROW_H
        c.rect(0, QUEUE_TOP + QUEUE_H, SCROLL_X, SCREEN_H - QUEUE_TOP - QUEUE_H, BG)  # the fourth row only peeks in
        total = q.total(player)
        self._scroll_mark(c, QUEUE_TOP, QUEUE_H - 4, q.top / total, min(1.0, QUEUE_H / ROW_H / total))
        if q.moving:
            return ("check", None)
        return ("play", "move" if cur is None or q.selected > cur else None)

    def _queue_head(self, c: Canvas, q: QueueList, player: Player | None, cur: int | None, now: float) -> None:
        """``12 OF 48   2:41:07 LEFT`` and shuffle / repeat; while moving: ``MOVING [5] DROP [ESC] CANCEL``."""
        mono = font("mono", 12)
        x, y = ROW_X + 6, QUEUE_HEAD_Y
        if q.moving:
            x = c.text(x, y, "MOVING", mono, ORANGE, line_height=14, spacing=1) + 10
            for key, word, border in (("5", "DROP", ORANGE), ("ESC", "CANCEL", DIMMER)):
                w = c.text_width(key, mono, 1) + 6
                c.outline(round(x), y, w, 13, border)
                c.text(x + 3, y - 1, key, mono, ORANGE if border == ORANGE else FG, line_height=15, spacing=1)
                x = c.text(x + w + 4, y, word, mono, DIM, line_height=14, spacing=1) + 10
            return
        total = q.total(player)
        if cur is None:
            c.text(x, y, f"{total} TRACKS", mono, FG, line_height=14, spacing=1)
        else:
            x = c.text(x, y, f"{cur + 1} OF {total}", mono, FG, line_height=14, spacing=1) + 10
            left, exact = q.remaining_ms(cur, player.position_ms(now) if player is not None else 0)
            if left:
                c.text(x, y, f"{format_time(left)}{'' if exact else '+'} LEFT", mono, DIM, line_height=14, spacing=1)
        shuffle, repeat = (player.shuffle, player.repeat) if player is not None else (False, "off")
        right = ROW_X + ROW_W - 2
        c.icon("shuffle", 11, FG if shuffle else REPEAT_OFF, right - 11 - HEAD_ICON_GAP - 5.5, y + 7)
        c.icon("repeat", 11, FG if repeat != "off" else REPEAT_OFF, right - 5.5, y + 7)
        if repeat == "one":
            c.rect(right - 2, y + 11, 2, 2, ORANGE)

    def _queue_row(self, c: Canvas, row: QueueRow, y: int, index: int, cur: int | None, *,
                   moving: bool, selected: bool, now: float) -> None:
        mono, sans = font("mono", 12), font("sans", 12)
        played = cur is not None and index < cur
        current = index == cur
        x, right = ROW_X, ROW_X + ROW_W - 6
        title_col, sub_col, end_col = FG, DIM, DIM
        if moving:  # lifted: inset, on grey, outlined in orange
            x = ROW_X + 6
            c.rect(x, y, ROW_W - 4, ROW_H, MOVING_BG)
            c.outline(x, y, ROW_W - 4, ROW_H, ORANGE)
            right = x + ROW_W - 4 - 6
        elif current:
            c.rect(ROW_X, y, ROW_W, ROW_H, WARM)
            title_col = end_col = ORANGE
        elif played:
            title_col = sub_col = end_col = DIMMER
        if selected and not moving:
            self._brackets(c, ROW_X, y, ROW_W, ROW_H)
        cell_x = x + 6
        c.outline(cell_x, y + 2, CELL_PX, CELL_PX, RING if played else GRID)
        if moving:
            c.icon("move", 14, ORANGE, cell_x + CELL_PX / 2, y + ROW_H / 2)
        elif current:
            for i, h in enumerate(LEVEL_BARS):
                c.rect(cell_x + 6 + 5 * i, y + 2 + CELL_PX - 6 - h, 3, h, ORANGE)
        else:
            c.icon("played" if played else "lines", 12, DIMMER if played else DIM, cell_x + CELL_PX / 2, y + ROW_H / 2)
        if row.duration_s:
            duration = format_time(row.duration_s * 1000)
            c.text(right, y + 7, duration, mono, end_col, line_height=14, anchor="r")
            right -= c.text_width(duration, mono) + 8
        right -= self._provider_tag(c, right, y + ROW_H // 2, row.provider)
        text_x = cell_x + CELL_PX + 8
        width = right - text_x
        title_y = y + (1 if row.subtitle else 7)
        if selected:  # a long title scrolls on the selected row
            a = self._anim
            if row.title != a.row_title:
                a.row_title, a.row_since = row.title, now
            offset = self._marquee(c.text_width(row.title, sans) - width, now - a.row_since)
            bg = MOVING_BG if moving else (WARM if current else BG)
            c.text_clipped(text_x, title_y, width, row.title, sans, title_col, line_height=15, offset=offset, background=bg)
        else:
            c.text(text_x, title_y, ellipsize(row.title, sans, width), sans, title_col, line_height=15)
        if row.subtitle:
            c.text(text_x, y + 14, ellipsize(row.subtitle, sans, width), sans, sub_col, line_height=13)

    # -- Sound ----------------------------------------------------------------

    def _sound(self, c: Canvas, s: AppState, now: float) -> tuple[str, str | None] | None:
        """Bass, treble, balance, loudness (and the speaker of a group): one row each.

        Returns key 5's icon (reset), or None when nothing can change.
        """
        v = s.sound
        speakers, rows = speaker_rows(s)
        if v.player_id is None:
            self._list_message(c, None, DIMMER, f"{s.player_name.upper()} IS NOT IN MUSIC ASSISTANT YET", "", [])
            return None
        if v.problem == "failed":
            self._list_message(c, "cloud", RED, "COULD NOT LOAD SOUND SETTINGS", "CHECK MUSIC ASSISTANT", [("ESC", "BACK")])
            return None
        if v.settings is None and v.problem is None:
            self._placeholder_rows(c, LIST_TOP, LIST_H)
            return None
        settings = v.settings or SoundSettings()
        selected = min(v.selected, len(rows) - 1)
        for i, row in enumerate(rows[v.top : v.top + SOUND_ROWS]):
            index = v.top + i
            self._sound_row(c, s, row, settings, speakers, LIST_TOP + i * ROW_H, selected=index == selected and v.problem is None)
        if len(rows) > SOUND_ROWS:
            self._scroll_mark(c, LIST_TOP, LIST_H - 4, v.top / len(rows), SOUND_ROWS / len(rows))
        if v.saving:  # subtle: three dots after the title while a save waits
            self.animating = True
            c.dots(LABEL_X + c.text_width(VIEW_TITLES["sound"], font("mono", 12), 1) + 6, 8, DIM, self._phase(now))
        if v.problem is not None:
            self._sound_locked(c, v.problem)
            return None
        return ("reset", None)

    def _sound_row(self, c: Canvas, s: AppState, row: str, settings: SoundSettings, speakers: list[str], y: int, *, selected: bool) -> None:
        mono, sans = font("mono", 12), font("sans", 12)
        if row == "speaker":
            c.rect(ROW_X, y, ROW_W, ROW_H, HEADER_BG)
        if selected:
            self._brackets(c, ROW_X, y, ROW_W, ROW_H)
        mid, right = y + 7, ROW_X + ROW_W - 6
        c.text(ROW_X + 6, mid, row.upper(), mono, FG if selected else DIM, line_height=14, spacing=1)
        if row == "speaker":
            pid = s.sound.player_id
            player = s.players.get(pid) if pid else None
            x = c.text(SLIDER_X, mid, "‹", mono, ORANGE, line_height=14) + 8
            c.icon("cast", 11, FG, x + 5.5, y + ROW_H / 2)
            x = c.text(x + 11 + 8, mid, ellipsize(player.name if player else "?", sans, SPEAKER_NAME_W), sans, FG, line_height=14) + 8
            c.text(x, mid, "›", mono, ORANGE, line_height=14)
            index = speakers.index(pid) + 1 if pid in speakers else 0
            c.text(right, mid, f"{index} OF {len(speakers)}", mono, DIM, line_height=14, anchor="r")
            return
        if row == "loudness":
            c.text(SLIDER_X, mid, "LOW-VOL LIFT", mono, DIMMER, line_height=14)
            self._toggle(c, right, mid, settings.loudness)
            return
        value = getattr(settings, row)
        self._slider(c, y + 9, value, TONE_DB if row != "balance" else BALANCE_STEPS, ORANGE if selected else FG, balance=row == "balance")
        text = format_balance(value) if row == "balance" else format_db(value)
        if selected:
            text = f"‹ {text} ›"
        c.text(right, mid, text, mono, ORANGE if selected else FG, line_height=14, anchor="r")

    @staticmethod
    def _slider(c: Canvas, top: int, value: int, limit: int, color: Color, *, balance: bool) -> None:
        """A bar centred on 0: quarter ticks, the 0 mark, a fill from 0 to the value and a ring knob."""
        mono = font("mono", 12)
        x, centre = SLIDER_X, SLIDER_X + SLIDER_W // 2
        if balance:
            c.text(x - 12, top - 2, "L", mono, DIMMER, line_height=12)
            c.text(x + SLIDER_W + 3, top - 2, "R", mono, DIMMER, line_height=12)
        for tick in (0, SLIDER_W // 4, 3 * SLIDER_W // 4, SLIDER_W - 1):
            c.rect(x + tick, top + 4, 1, 3, GRID)
        c.rect(x, top + 4, SLIDER_W, 1, GRID)
        c.rect(centre, top, 1, 10, DIM)
        end = centre + max(-limit, min(limit, value)) * SLIDER_PX
        c.rect(min(centre, end), top + 3, abs(end - centre) + 1, 3, color)
        c.ring(end - 3, top + 1, 7, color, width=2, fill=BG)

    @staticmethod
    def _toggle(c: Canvas, right: int, y: int, on: bool) -> None:
        """``ON|OFF``: the chosen half filled."""
        mono = font("mono", 12)
        w, h = TOGGLE_W, TOGGLE_H
        x = right - w
        c.outline(x, y, w, h, ORANGE if on else DIMMER)
        half = w // 2
        c.rect(x + (0 if on else half), y, half, h, ORANGE if on else DIMMER)
        c.text(x + half / 2, y - 1, "ON", mono, BG if on else DIMMER, line_height=15, anchor="m")
        c.text(x + half + half / 2, y - 1, "OFF", mono, DIMMER if on else BG, line_height=15, anchor="m")

    def _sound_locked(self, c: Canvas, problem: str) -> None:
        """The rows fade; a box says why nothing can change. Volume keeps working."""
        x, y, w, h = LOCK_BOX
        area = (ROW_X, LIST_TOP, ROW_X + ROW_W, LIST_TOP + LIST_H)
        faded = Image.blend(c.image.crop(area), Image.new("RGB", (area[2] - area[0], area[3] - area[1]), BG), LOCK_FADE)
        c.image.paste(faded, area[:2])
        c.rect(x, y, w, h, BG)
        c.outline(x, y, w, h, DIMMER)
        mono = font("mono", 12)
        if problem == "locked":
            c.icon("lock", 22, ORANGE, x + LOCK_TEXT_X / 2, y + h / 2)
            lines = (("NEEDS A MUSIC ASSISTANT", FG), ("ADMIN ACCOUNT", FG), ("VOLUME STILL WORKS", DIM))
        else:
            lines = (("THIS SPEAKER HAS NO", FG), ("SOUND SETTINGS", FG), ("VOLUME STILL WORKS", DIM))
        for i, (line, color) in enumerate(lines):
            c.text(x + LOCK_TEXT_X, y + 8 + 15 * i, line, mono, color, line_height=15, spacing=0.5)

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
        """Sign in to Music Assistant: two boxed fields at a time, typed on the keyboard.

        The server address is asked for only when it could not be found by itself.
        """
        self._status_simple(c, "SPINZERO", wall, icons=True, s=s)
        form = s.login
        mono = font("mono", 12)
        no_server = form.ask_server and form.focus == 0
        c.paste(r.asset("login_no_server.png" if form.ask_server else "login.png"), 18, 46)
        x, y = LOGIN_X, 20
        c.text(x, y, "MUSIC ASSISTANT", mono, DIM, line_height=15, spacing=1)
        y += 17
        title_font = font("mono", 16)
        c.text(x, y, "SERVER NOT FOUND" if form.ask_server else "SIGN IN", title_font, RED if form.ask_server else FG, line_height=20, spacing=1)
        y += 24
        if form.busy:
            end = c.text(x, y, "SIGNING IN", mono, ORANGE, line_height=15, spacing=1)
            c.dots(end + 6, y + 7, ORANGE, self._phase(now))
        elif form.error and not (form.ask_server and form.error == "SERVER NOT FOUND"):
            c.text(x, y, ellipsize(form.error, mono, LOGIN_W, 1), mono, RED, line_height=15, spacing=1)
        elif form.ask_server:
            c.text(x, y, "TYPE ITS ADDRESS, E.G.", mono, DIM, line_height=15, spacing=1)
            y += 14
            c.text(x, y, "192.168.1.20", mono, FG, line_height=15)
        elif s.server_host:
            end = c.text(x, y, "FOUND", mono, GREEN, line_height=15, spacing=1)
            c.text(end + 6, y, ellipsize(s.server_host, mono, LOGIN_W - (end + 6 - x)), mono, FG, line_height=15)
        y += 21
        # two fields: the focused one and the next (or the one before, on the last field)
        first = form.first_field
        shown = [form.focus, form.focus + 1] if form.focus < form.LAST else [form.focus - 1, form.focus]
        shown = [i for i in shown if i >= first] or [form.focus]
        labels = {0: "ADDR", 1: "USER", 2: "PASS"}
        for index in shown:
            focused = index == form.focus and not form.busy
            wrong = focused and form.error is not None and not form.busy and not no_server
            c.outline(x, y, LOGIN_W, LOGIN_FIELD_H, RED if wrong else (ORANGE if focused else GRID))
            c.text(x + 6, y + 2, labels[index], mono, DIM, line_height=15, spacing=1)
            raw = form.value(index)
            value = "*" * len(raw) if index == 2 else raw
            vx, vw = x + 46, LOGIN_W - 46 - 14
            right = c.text_width(value, mono)
            if right > vw:  # keep the end (where the cursor is) in view
                c.text_clipped(vx, y + 2, vw, value, mono, FG, line_height=15, offset=right - vw)
                right = vw
            else:
                c.text(vx, y + 2, value, mono, FG, line_height=15)
            if focused:
                c.rect(vx + right + 2, y + 4, 6, 11, ORANGE)
            y += LOGIN_FIELD_H + 3
        last = form.focus >= form.LAST
        self._footer_hints(c, [("ENTER", FG, "SIGN IN" if last else "NEXT"), ("ESC", FG, "CANCEL"), ("FN+H", FG, "HELP")])

    # -- Help ----------------------------------------------------------------

    def _help(self, c: Canvas, s: AppState, wall: time.struct_time) -> None:
        """Fn+H: the keys of this screen, in two columns, over the screen (its key bar stays)."""
        c.rect(0, 0, r.WIDTH, KEY_BAR_TOP, BG)
        mono = font("mono", 12)
        self._carousel_dots(c, s)
        c.text(LABEL_X, 0, f"HELP · {VIEW_TITLES[s.view]}", mono, DIM, line_height=16, spacing=1)
        c.text(r.WIDTH - 8, 0, time.strftime("%H:%M", wall), mono, FG, line_height=16, anchor="r")
        for col, rows in enumerate(HELP_PAGES.get(s.view, HELP_PAGES["now"])):
            x = ROW_X + col * (HELP_COL_W + HELP_COL_GAP)
            for i, (keys, desc) in enumerate(rows):
                y = LIST_TOP + i * HELP_ROW_H
                kx = x
                for part, color in self._help_keys(keys):
                    kx = c.text(kx, y, part, mono, color, line_height=HELP_ROW_H)
                c.text(x + HELP_KEY_W, y, desc.format(seek=self._seek_step_s), mono, DIM, line_height=HELP_ROW_H)

    @staticmethod
    def _help_keys(keys: str) -> list[tuple[str, Color]]:
        """The keys in the colours of the key bar: 4 blue, 5 (and holding it) orange, 7 / 8 green, Fn+H orange."""
        if keys.startswith("4 / 6"):
            return [("4", BLUE), (keys[1:], FG)]
        if keys.startswith("7 / 8"):
            return [(keys, GREEN)]
        if keys.startswith(("5", "HOLD 5", "· 5", "FN+H")):
            return [(keys, ORANGE)]
        return [(keys, FG)]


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
