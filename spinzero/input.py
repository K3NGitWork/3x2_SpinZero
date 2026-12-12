"""Keyboard and device-status input.

- :class:`EvdevKeyboard` reads the CardputerZero keyboard (``tca8418c``) with
  python-evdev. The launcher reads the same device, so we never grab it.
- :class:`HeadphoneWatcher` follows the ES8389 jack-detect switch.
- :func:`poll_device_status` reads battery and network state from sysfs.

Keys are delivered as ``KeyEvent`` to a callback; the app maps them to actions.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .state import AppState

logger = logging.getLogger(__name__)

KEYBOARD_NAMES = ("tca8418c",)
ESC_LONG_PRESS_S = 0.6  # Esc held this long quits SpinZero (back to the launcher)
ESC_HOLD = "KEY_ESC_HOLD"  # the event sent once Esc has been held ESC_LONG_PRESS_S
BATTERY_DIR = Path("/sys/class/power_supply/bq27220-0")
NET_DIR = Path("/sys/class/net")


@dataclass(frozen=True)
class KeyEvent:
    key: str  # evdev name, e.g. "KEY_5"
    repeat: bool = False
    ctrl: bool = False
    shift: bool = False
    up: bool = False  # key released (only sent for RELEASE_KEYS)


# Keys whose release the app needs (key 5's long press on list screens).
RELEASE_KEYS = frozenset({"KEY_5"})


KeyCallback = Callable[[KeyEvent], None]


class EvdevKeyboard:
    """Reads key presses from the CardputerZero keyboard via evdev."""

    def __init__(self, on_key: KeyCallback, device_path: str | None = None) -> None:
        self._on_key = on_key
        self._device_path = device_path
        self._ctrl = False
        self._shift = False
        self._esc_hold: asyncio.TimerHandle | None = None  # Esc is down: fires ESC_HOLD unless released first

    @staticmethod
    def find_device() -> str | None:
        import evdev  # imported here so --windowed/--mock work without evdev

        fallback = None
        for path in evdev.list_devices():
            try:
                dev = evdev.InputDevice(path)
            except OSError:
                continue
            caps = dev.capabilities().get(evdev.ecodes.EV_KEY, [])
            if dev.name in KEYBOARD_NAMES:
                return path
            if fallback is None and evdev.ecodes.KEY_A in caps and evdev.ecodes.KEY_5 in caps:
                fallback = path
        return fallback

    async def run(self) -> None:
        import evdev

        while True:
            path = self._device_path or self.find_device()
            if path is None:
                logger.error("No keyboard found under /dev/input (is the user in the 'input' group?)")
                await asyncio.sleep(5)
                continue
            try:
                device = evdev.InputDevice(path)
                logger.info("Reading keys from %s (%s)", path, device.name)
                async for event in device.async_read_loop():
                    if event.type == evdev.ecodes.EV_KEY:
                        self._handle(evdev.ecodes.KEY.get(event.code, ""), event.value)
            except OSError as exc:
                logger.warning("Keyboard read failed (%s), reopening", exc)
                await asyncio.sleep(1)

    def _esc_held(self) -> None:
        self._esc_hold = None  # the release that follows sends nothing
        self._on_key(KeyEvent(ESC_HOLD))

    def _handle(self, name: str | list[str], value: int) -> None:
        if isinstance(name, list):  # some codes have several names
            name = name[0]
        if not name:
            return
        if name in ("KEY_LEFTCTRL", "KEY_RIGHTCTRL"):
            self._ctrl = value != 0
            return
        if name in ("KEY_LEFTSHIFT", "KEY_RIGHTSHIFT"):
            self._shift = value != 0
            return
        if name == "KEY_ESC":
            # A short press is Esc (back), sent on release; held ESC_LONG_PRESS_S it is ESC_HOLD (quit),
            # sent at once so the user sees SpinZero close while still holding the key.
            if value == 1 and self._esc_hold is None:
                self._esc_hold = asyncio.get_running_loop().call_later(ESC_LONG_PRESS_S, self._esc_held)
            elif value == 0 and self._esc_hold is not None:
                self._esc_hold.cancel()
                self._esc_hold = None
                self._on_key(KeyEvent("KEY_ESC"))
            return
        if value == 1:
            self._on_key(KeyEvent(name, ctrl=self._ctrl, shift=self._shift))
        elif value == 2:
            self._on_key(KeyEvent(name, repeat=True, ctrl=self._ctrl, shift=self._shift))
        elif value == 0 and name in RELEASE_KEYS:
            self._on_key(KeyEvent(name, up=True))


class HeadphoneWatcher:
    """Tracks the 3.5 mm jack via the ``ES8389-Audio Headphones`` switch device."""

    def __init__(self, state: AppState) -> None:
        self._state = state

    async def run(self) -> None:
        try:
            import evdev
        except ImportError:
            return
        for path in evdev.list_devices():
            try:
                dev = evdev.InputDevice(path)
            except OSError:
                continue
            if "Headphone" not in dev.name or evdev.ecodes.EV_SW not in dev.capabilities():
                continue
            sw = evdev.ecodes.SW_HEADPHONE_INSERT
            try:
                self._state.update(headphones=switch_is_on(dev.fd, sw))
                async for event in dev.async_read_loop():
                    if event.type == evdev.ecodes.EV_SW and event.code == sw:
                        self._state.update(headphones=bool(event.value))
            except OSError as exc:
                logger.info("Headphone detection stopped: %s", exc)
            return


def switch_is_on(fd: int, code: int) -> bool:
    """Current state of switch ``code`` via the EVIOCGSW ioctl (python-evdev has no helper)."""
    import fcntl

    size = 8  # bytes; SW_MAX is 0x10
    request = (2 << 30) | (size << 16) | (ord("E") << 8) | 0x1B  # _IOR('E', 0x1b, len)
    buf = bytearray(size)
    try:
        fcntl.ioctl(fd, request, buf)
    except OSError:
        return False
    return bool(buf[code // 8] & (1 << (code % 8)))


def read_battery() -> tuple[int | None, bool]:
    try:
        pct = int((BATTERY_DIR / "capacity").read_text().strip())
        status = (BATTERY_DIR / "status").read_text().strip()
        return max(0, min(100, pct)), status == "Charging"
    except (OSError, ValueError):
        return None, False


def read_network_up() -> bool | None:
    """True if any non-loopback interface has carrier, None if unknown."""
    try:
        interfaces = [p for p in NET_DIR.iterdir() if p.name != "lo"]
    except OSError:
        return None
    for iface in interfaces:
        try:
            if (iface / "operstate").read_text().strip() == "up":
                return True
        except OSError:
            continue
    return False


async def poll_device_status(state: AppState, interval_s: float = 10.0) -> None:
    """Battery and network link, refreshed every ``interval_s`` seconds."""
    while True:
        pct, charging = await asyncio.to_thread(read_battery)
        up = await asyncio.to_thread(read_network_up)
        state.update(battery_pct=pct, charging=charging, wifi=up)
        await asyncio.sleep(interval_s)
