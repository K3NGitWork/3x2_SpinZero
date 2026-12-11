"""Key to action mapping.

Keys arrive as Linux evdev names (``KEY_5``, ``KEY_UP``...). The CardputerZero
keyboard driver turns Fn combinations into their own key codes (Fn+F is
``KEY_UP``, Fn+Q is ``KEY_PLAYPAUSE``), so this table needs no modifier
tracking except Ctrl.

Layout (matches the design and the M5 guideline):

- 3 / 9: previous / next screen (edge tabs); Tab: next screen
- 4 5 6: the main three actions of the screen; 5 is always the main action
- 7 / 8: volume down / up on every screen
- F Z X C double as Up Left Down Right without Fn (M5 recommendation)
"""

from __future__ import annotations

from enum import Enum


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
    "KEY_F1": Action.HELP,
    "KEY_ESC": Action.BACK,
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
}

# Actions that follow key auto-repeat while held.
REPEATABLE = {
    Action.VOL_DOWN,
    Action.VOL_UP,
    Action.SEEK_BACK,
    Action.SEEK_FWD,
}


def lookup(key: str, view: str, *, ctrl: bool = False) -> Action | None:
    """Action for ``key`` on ``view``, or None."""
    if ctrl:
        return Action.RECONNECT if key == "KEY_R" else None
    screen = NOW_PLAYING
    return screen.get(key) or GLOBAL.get(key)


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
