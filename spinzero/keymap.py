"""Key to action mapping.

Keys arrive as Linux evdev names (``KEY_5``, ``KEY_UP``...). The CardputerZero
keyboard driver turns Fn combinations into their own key codes (Fn+F is
``KEY_UP``, Fn+Q is ``KEY_PLAYPAUSE``), so this table needs no modifier
tracking except Ctrl.

Layout (matches the design and the M5 guideline):

- 3 / 9: previous / next screen (edge tabs, wrapping); Tab: next screen;
  Fn+1 to Fn+5 (F1 to F5): jump to Library, Now Playing, Queue, Players, Sound
  (Fn+2 is Now Playing, the start screen);
  "/": search (the Library)
- 4 5 6: the main three actions of the screen; 5 is always the main action.
  On list screens 4 / 6 move the selection, 5 acts on release and holding it
  (``ui.hold_ms``) is the second action (:data:`HOLD`)
- 7 / 8: volume down / up on every screen
- F Z X C double as Up Left Down Right without Fn (M5 recommendation)
"""

from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .state import View


class Action(Enum):
    PREV_SCREEN = "prev_screen"
    NEXT_SCREEN = "next_screen"
    PLAY_PAUSE = "play_pause"
    PREV_TRACK = "prev_track"
    NEXT_TRACK = "next_track"
    VOL_DOWN = "vol_down"
    VOL_UP = "vol_up"
    MUTE = "mute"
    SHUFFLE = "shuffle"
    REPEAT = "repeat"
    SEEK_BACK = "seek_back"
    SEEK_FWD = "seek_fwd"
    HELP = "help"
    BACK = "back"  # Esc short press
    RECONNECT = "reconnect"
    SEARCH = "search"
    GO_PLAYERS = "go_players"
    GO_LIBRARY = "go_library"
    GO_NOW = "go_now"
    GO_QUEUE = "go_queue"
    GO_SOUND = "go_sound"
    SELECT_UP = "select_up"
    SELECT_DOWN = "select_down"
    PAGE_UP = "page_up"
    PAGE_DOWN = "page_down"
    SELECT = "select"  # 5 / Enter on a list
    # Players
    MAKE_ACTIVE = "make_active"
    MOVE_HERE = "move_here"
    ROW_PLAY_PAUSE = "row_play_pause"
    ROW_MUTE = "row_mute"
    ROW_VOL_UP = "row_vol_up"
    ROW_VOL_DOWN = "row_vol_down"
    EXPAND = "expand"
    COLLAPSE = "collapse"
    # Library
    ADD_TO_QUEUE = "add_to_queue"
    PLAY_NEXT = "play_next"
    FAVORITE = "favorite"  # Library: the selected item; Now Playing: the playing track
    LEVEL_UP = "level_up"  # Backspace: one level up
    FILTER_PREV = "filter_prev"
    FILTER_NEXT = "filter_next"
    # Queue
    PICK_UP = "pick_up"
    REMOVE = "remove"
    UNDO = "undo"
    # Sound
    VALUE_DOWN = "value_down"
    VALUE_UP = "value_up"
    RESET = "reset"
    LOUDNESS = "loudness"


GO_VIEW: dict[Action, View] = {
    Action.GO_PLAYERS: "players",
    Action.GO_LIBRARY: "library",
    Action.GO_NOW: "now",
    Action.GO_QUEUE: "queue",
    Action.GO_SOUND: "sound",
}


# Keys that act the same on every screen.
GLOBAL: dict[str, Action] = {
    "KEY_3": Action.PREV_SCREEN,
    "KEY_9": Action.NEXT_SCREEN,
    "KEY_TAB": Action.NEXT_SCREEN,
    "KEY_7": Action.VOL_DOWN,
    "KEY_8": Action.VOL_UP,
    "KEY_MINUS": Action.VOL_DOWN,
    "KEY_EQUAL": Action.VOL_UP,
    "KEY_VOLUMEDOWN": Action.VOL_DOWN,
    "KEY_VOLUMEUP": Action.VOL_UP,
    "KEY_MUTE": Action.MUTE,
    "KEY_M": Action.MUTE,
    "KEY_PLAYPAUSE": Action.PLAY_PAUSE,
    "KEY_PLAY": Action.PLAY_PAUSE,
    "KEY_PAUSE": Action.PLAY_PAUSE,
    "KEY_PREVIOUSSONG": Action.PREV_TRACK,
    "KEY_NEXTSONG": Action.NEXT_TRACK,
    "KEY_SPACE": Action.PLAY_PAUSE,
    "KEY_S": Action.SHUFFLE,
    "KEY_R": Action.REPEAT,
    "KEY_H": Action.HELP,
    "KEY_HELP": Action.HELP,
    "KEY_ESC": Action.BACK,
    "KEY_SLASH": Action.SEARCH,
    "KEY_F1": Action.GO_LIBRARY,
    "KEY_F2": Action.GO_NOW,
    "KEY_F3": Action.GO_QUEUE,
    "KEY_F4": Action.GO_PLAYERS,
    "KEY_F5": Action.GO_SOUND,
}

NOW_PLAYING: dict[str, Action] = {
    "KEY_4": Action.PREV_TRACK,
    "KEY_5": Action.PLAY_PAUSE,
    "KEY_6": Action.NEXT_TRACK,
    "KEY_ENTER": Action.PLAY_PAUSE,
    "KEY_LEFT": Action.SEEK_BACK,
    "KEY_Z": Action.SEEK_BACK,
    "KEY_RIGHT": Action.SEEK_FWD,
    "KEY_C": Action.SEEK_FWD,
    "KEY_UP": Action.VOL_UP,
    "KEY_F": Action.VOL_UP,
    "KEY_DOWN": Action.VOL_DOWN,
    "KEY_X": Action.VOL_DOWN,
    "KEY_L": Action.FAVORITE,
}

# Every list screen (Players, Library, Queue, Sound). Each screen adds its own keys.
LIST: dict[str, Action] = {
    "KEY_4": Action.SELECT_UP,
    "KEY_6": Action.SELECT_DOWN,
    "KEY_UP": Action.SELECT_UP,
    "KEY_F": Action.SELECT_UP,
    "KEY_DOWN": Action.SELECT_DOWN,
    "KEY_X": Action.SELECT_DOWN,
    "KEY_5": Action.SELECT,
    "KEY_ENTER": Action.SELECT,
    "KEY_PAGEUP": Action.PAGE_UP,  # Fn+L (assumed, not yet seen on hardware)
    "KEY_PAGEDOWN": Action.PAGE_DOWN,  # Fn+M
}

# Players: 7 / 8 and M act on the selected row, not the active player.
PLAYERS: dict[str, Action] = {
    **LIST,
    "KEY_5": Action.MAKE_ACTIVE,
    "KEY_ENTER": Action.MAKE_ACTIVE,
    "KEY_P": Action.ROW_PLAY_PAUSE,
    "KEY_M": Action.ROW_MUTE,
    "KEY_7": Action.ROW_VOL_DOWN,
    "KEY_8": Action.ROW_VOL_UP,
    "KEY_MINUS": Action.ROW_VOL_DOWN,
    "KEY_EQUAL": Action.ROW_VOL_UP,
    "KEY_LEFT": Action.COLLAPSE,
    "KEY_Z": Action.COLLAPSE,
    "KEY_RIGHT": Action.EXPAND,
    "KEY_C": Action.EXPAND,
}

# Library: 5 / Enter follow the row (open, play, shuffle, play now); hold 5 adds a track to the queue.
LIBRARY: dict[str, Action] = {
    **LIST,
    "KEY_N": Action.PLAY_NEXT,
    "KEY_L": Action.FAVORITE,
    "KEY_BACKSPACE": Action.LEVEL_UP,
    "KEY_LEFT": Action.FILTER_PREV,
    "KEY_Z": Action.FILTER_PREV,
    "KEY_RIGHT": Action.FILTER_NEXT,
    "KEY_C": Action.FILTER_NEXT,
}

# Queue: 5 / Enter play from the selected track (or drop a picked-up one); hold 5 picks it up.
QUEUE: dict[str, Action] = {
    **LIST,
    "KEY_N": Action.PLAY_NEXT,
    "KEY_BACKSPACE": Action.REMOVE,
    "KEY_DELETE": Action.REMOVE,
    "KEY_U": Action.UNDO,
}

# Sound: Left / Right change the selected row, 5 and 0 reset it, Enter switches loudness.
SOUND: dict[str, Action] = {
    **LIST,
    "KEY_5": Action.RESET,
    "KEY_0": Action.RESET,
    "KEY_ENTER": Action.LOUDNESS,
    "KEY_LEFT": Action.VALUE_DOWN,
    "KEY_Z": Action.VALUE_DOWN,
    "KEY_RIGHT": Action.VALUE_UP,
    "KEY_C": Action.VALUE_UP,
}

SCREENS: dict[View, dict[str, Action]] = {
    "now": NOW_PLAYING,
    "players": PLAYERS,
    "library": LIBRARY,
    "queue": QUEUE,
    "sound": SOUND,
}

# Screens where holding 5 does something (the key bar shows an orange badge on 5).
HOLD: dict[View, Action] = {"players": Action.MOVE_HERE, "library": Action.ADD_TO_QUEUE, "queue": Action.PICK_UP}

# Actions that follow key auto-repeat while held.
REPEATABLE = {
    Action.VOL_DOWN,
    Action.VOL_UP,
    Action.SEEK_BACK,
    Action.SEEK_FWD,
    Action.SELECT_UP,
    Action.SELECT_DOWN,
    Action.PAGE_UP,
    Action.PAGE_DOWN,
    Action.ROW_VOL_UP,
    Action.ROW_VOL_DOWN,
    Action.VALUE_DOWN,
    Action.VALUE_UP,
}


def lookup(key: str, view: View, *, ctrl: bool = False) -> Action | None:
    """Action for ``key`` on ``view``, or None."""
    if ctrl:
        return Action.RECONNECT if key == "KEY_R" else None
    return SCREENS.get(view, NOW_PLAYING).get(key) or GLOBAL.get(key)


def hold_action(view: View) -> Action | None:
    """What holding 5 does on ``view`` (None: 5 acts on press, as on Now Playing)."""
    return HOLD.get(view)


# Text entry (login fields): evdev key -> (plain, shifted) character.
_PUNCT: dict[str, tuple[str, str]] = {
    "KEY_SPACE": (" ", " "),
    "KEY_MINUS": ("-", "_"),
    "KEY_EQUAL": ("=", "+"),
    "KEY_DOT": (".", ">"),
    "KEY_COMMA": (",", "<"),
    "KEY_SLASH": ("/", "?"),
    "KEY_SEMICOLON": (";", ":"),
    "KEY_APOSTROPHE": ("'", '"'),
    "KEY_LEFTBRACE": ("[", "{"),
    "KEY_RIGHTBRACE": ("]", "}"),
    "KEY_BACKSLASH": ("\\", "|"),
    "KEY_GRAVE": ("`", "~"),
}
_SHIFTED_DIGITS = dict(zip("1234567890", "!@#$%^&*()", strict=True))


def key_char(key: str, *, shift: bool = False) -> str | None:
    """The character a key types in a text field (US layout, as printed on the keys)."""
    if key in _PUNCT:
        return _PUNCT[key][1 if shift else 0]
    if not key.startswith("KEY_"):
        return None
    name = key[4:]
    if len(name) == 1 and name.isalpha():
        return name.upper() if shift else name.lower()
    if len(name) == 1 and name.isdigit():
        return _SHIFTED_DIGITS[name] if shift else name
    return None


# The help overlay (Fn+H): one page per screen, two columns of (keys, what they do).
# "{seek}" is the seek step in seconds.
HelpRows = tuple[tuple[str, str], ...]
HELP_PAGES: dict[View, tuple[HelpRows, HelpRows]] = {
    "now": (
        (("4 / 6", "PREV/NEXT"), ("5", "PLAY/PAUSE"), ("7 / 8", "VOLUME"), ("Z / C", "SEEK ±{seek} S"),
         ("M", "MUTE"), ("S / R", "SHUF/REPEAT"), ("L", "FAVORITE")),
        (("3/9 TAB", "SCREENS"), ("FN+QWE", "MEDIA"), ("CTRL+R", "LOG IN"), ("ESC", "HOLD TO QUIT"),
         ("FN+1…5", "JUMP TO"), ("/", "SEARCH"), ("FN+H", "CLOSE")),
    ),
    "library": (
        (("4 / 6", "SELECT"), ("5 ENTER", "OPEN/PLAY"), ("HOLD 5", "ADD TO QUEUE"),
         ("N", "PLAY NEXT"), ("L", "FAVORITE"), ("ESC ⌫", "BACK")),
        (("Z / C", "FILTER"), ("FN+L/M", "PAGE"), ("7 / 8", "VOLUME"), ("3/9 TAB", "SCREENS"),
         ("FN+1…5", "JUMP TO"), ("/", "SEARCH"), ("FN+H", "CLOSE")),
    ),
    "queue": (
        (("4 / 6", "SELECT"), ("5 ENTER", "START HERE"), ("HOLD 5", "PICK UP"), ("· 4 / 6", "MOVE IT"),
         ("· 5", "DROP"), ("· ESC", "CANCEL"), ("⌫", "REMOVE")),
        (("N", "PLAY NEXT"), ("U", "UNDO"), ("7 / 8", "VOLUME"), ("FN+L/M", "PAGE"),
         ("ESC", "NOW PLAYING"), ("FN+1…5", "JUMP TO"), ("FN+H", "CLOSE")),
    ),
    "players": (
        (("4 / 6", "SELECT"), ("5 ENTER", "MAKE ACTIVE"), ("HOLD 5", "MOVE HERE"), ("P", "PLAY/PAUSE"),
         ("7 / 8", "PLAYER VOL"), ("M", "MUTE PLAYER"), ("Z / C", "FOLD GROUP")),
        (("3/9 TAB", "SCREENS"), ("FN+L/M", "PAGE"), ("ESC", "NOW PLAYING"), ("FN+1…5", "JUMP TO"),
         ("/", "SEARCH"), ("FN+H", "CLOSE")),
    ),
    "sound": (
        (("4 / 6", "SELECT"), ("Z / C", "VALUE -/+"), ("5 0", "RESET ROW"), ("ENTER", "LOUDNESS"),
         ("7 / 8", "VOLUME")),
        (("3/9 TAB", "SCREENS"), ("ESC", "NOW PLAYING"), ("FN+1…5", "JUMP TO"), ("/", "SEARCH"),
         ("FN+H", "CLOSE")),
    ),
}
