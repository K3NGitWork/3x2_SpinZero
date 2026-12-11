"""Display back ends.

- :class:`FramebufferDisplay`: the CardputerZero panel via ``/dev/fb0`` (RGB565),
  plus the backlight in sysfs.
- :class:`PygameDisplay`: a desktop window for ``--windowed`` development; it
  also turns window key presses into evdev key names.
- :class:`ImageDisplay`: headless; keeps the last frame (screenshots, tests).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import Callable
from pathlib import Path

import numpy as np
from PIL import Image

from . import splash
from .render import HEIGHT, WIDTH

logger = logging.getLogger(__name__)

FB_DEVICE = "/dev/fb0"
BACKLIGHT_DIR = Path("/sys/class/backlight/backlight")


def to_rgb565(image: Image.Image) -> bytes:
    """Pack an RGB image as little-endian RGB565."""
    a = np.asarray(image.convert("RGB"), dtype=np.uint16)
    packed = ((a[..., 0] >> 3) << 11) | ((a[..., 1] >> 2) << 5) | (a[..., 2] >> 3)
    return packed.astype("<u2").tobytes()


class Display:
    """Interface: ``show(frame)``, ``set_dimmed(bool)``, ``close()``."""

    def show(self, frame: Image.Image) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    def set_dimmed(self, dimmed: bool) -> None:
        pass

    def close(self) -> None:
        pass


class Backlight:
    """Saves the launcher's brightness, dims, and restores it on exit."""

    def __init__(self, directory: Path = BACKLIGHT_DIR, dim_level: int = 15) -> None:
        self._file = directory / "brightness"
        self._dim_level = dim_level
        self._saved: int | None = None
        try:
            self._saved = int(self._file.read_text().strip())
        except (OSError, ValueError):
            logger.info("No writable backlight at %s; dimming disabled", directory)

    def _write(self, value: int) -> None:
        try:
            self._file.write_text(str(value))
        except OSError as exc:
            logger.debug("Backlight write failed: %s", exc)

    def set_dimmed(self, dimmed: bool) -> None:
        if self._saved is None:
            return
        self._write(min(self._dim_level, self._saved) if dimmed else self._saved)

    def restore(self) -> None:
        if self._saved is not None:
            self._write(self._saved)


class FramebufferDisplay(Display):
    """Writes frames to a Linux framebuffer in RGB565."""

    def __init__(self, device: str = FB_DEVICE, dim_level: int = 15) -> None:
        name = Path(device).name
        sysfs = Path("/sys/class/graphics") / name
        self._bpp = _read_int(sysfs / "bits_per_pixel", 16)
        stride = _read_int(sysfs / "stride", 0)
        size = (sysfs / "virtual_size").read_text().strip() if (sysfs / "virtual_size").exists() else ""
        self._width, self._height = (int(v) for v in size.split(",")) if size else (WIDTH, HEIGHT)
        self._stride = stride or self._width * self._bpp // 8
        if self._bpp != 16:
            raise RuntimeError(f"{device} is {self._bpp} bpp; SpinZero expects RGB565")
        if self._width < WIDTH or self._height < HEIGHT:
            raise RuntimeError(f"{device} is {self._width}x{self._height}; need {WIDTH}x{HEIGHT}")
        self._fd = os.open(device, os.O_RDWR)
        self._backlight = Backlight(dim_level=dim_level)
        self._splash_stopped = False
        logger.info("Framebuffer %s: %dx%d, stride %d", device, self._width, self._height, self._stride)

    def show(self, frame: Image.Image) -> None:
        if not self._splash_stopped:
            splash.stop()  # the first real frame replaces the boot splash
            self._splash_stopped = True
        data = to_rgb565(frame)
        row = WIDTH * 2
        if self._stride == row:
            os.pwrite(self._fd, data, 0)
            return
        for y in range(HEIGHT):
            os.pwrite(self._fd, data[y * row : (y + 1) * row], y * self._stride)

    def set_dimmed(self, dimmed: bool) -> None:
        self._backlight.set_dimmed(dimmed)

    def close(self) -> None:
        """Blank the panel and give the backlight back to the launcher."""
        with contextlib.suppress(OSError):
            os.pwrite(self._fd, bytes(self._stride * self._height), 0)
        self._backlight.restore()
        with contextlib.suppress(OSError):
            os.close(self._fd)


class ImageDisplay(Display):
    """Keeps the last frame in memory."""

    def __init__(self) -> None:
        self.frame: Image.Image | None = None
        self.dimmed = False

    def show(self, frame: Image.Image) -> None:
        self.frame = frame.copy()

    def set_dimmed(self, dimmed: bool) -> None:
        self.dimmed = dimmed


# pygame key names -> evdev names, for the keys whose names differ
_PYGAME_KEYS = {
    "escape": "KEY_ESC",
    "return": "KEY_ENTER",
    "space": "KEY_SPACE",
    "tab": "KEY_TAB",
    "left": "KEY_LEFT",
    "right": "KEY_RIGHT",
    "up": "KEY_UP",
    "down": "KEY_DOWN",
    "-": "KEY_MINUS",
    "=": "KEY_EQUAL",
    "f1": "KEY_F1",
    "f2": "KEY_F2",
    "f3": "KEY_F3",
    "f4": "KEY_F4",
    "f5": "KEY_F5",
    "backspace": "KEY_BACKSPACE",
    "delete": "KEY_DELETE",
    ".": "KEY_DOT",
    ",": "KEY_COMMA",
    "/": "KEY_SLASH",
    ";": "KEY_SEMICOLON",
    "'": "KEY_APOSTROPHE",
    "[": "KEY_LEFTBRACE",
    "]": "KEY_RIGHTBRACE",
    "\\": "KEY_BACKSLASH",
    "`": "KEY_GRAVE",
    "page up": "KEY_PAGEUP",
    "page down": "KEY_PAGEDOWN",
}


class PygameDisplay(Display):
    """A 3x scaled desktop window. Keys go to ``on_key(name, ctrl, shift, up)``."""

    def __init__(self, scale: int = 3) -> None:
        import pygame  # optional dependency, only for --windowed

        self._pg = pygame
        pygame.display.init()
        self._scale = scale
        self._screen = pygame.display.set_mode((WIDTH * scale, HEIGHT * scale))
        pygame.display.set_caption("SpinZero")
        self._dimmed = False
        self._last: Image.Image | None = None

    def show(self, frame: Image.Image) -> None:
        self._last = frame
        self._blit()

    def _blit(self) -> None:
        if self._last is None:
            return
        img = self._last.resize((WIDTH * self._scale, HEIGHT * self._scale), Image.NEAREST)
        if self._dimmed:
            img = img.point(lambda v: v // 3)
        surface = self._pg.image.frombytes(img.tobytes(), img.size, "RGB")
        self._screen.blit(surface, (0, 0))
        self._pg.display.flip()

    def set_dimmed(self, dimmed: bool) -> None:
        self._dimmed = dimmed
        self._blit()

    async def run_events(self, on_key: Callable[[str, bool, bool, bool], None], on_quit: Callable[[], None]) -> None:
        pg = self._pg
        while True:
            for event in pg.event.get():
                if event.type == pg.QUIT:
                    on_quit()
                    return
                if event.type in (pg.KEYDOWN, pg.KEYUP):
                    name = pg.key.name(event.key)
                    key = _PYGAME_KEYS.get(name) or (f"KEY_{name.upper()}" if len(name) == 1 and name.isalnum() else None)
                    if key:
                        on_key(key, bool(event.mod & pg.KMOD_CTRL), bool(event.mod & pg.KMOD_SHIFT), event.type == pg.KEYUP)
            await asyncio.sleep(1 / 60)

    def close(self) -> None:
        self._pg.quit()


def _read_int(path: Path, default: int) -> int:
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return default
