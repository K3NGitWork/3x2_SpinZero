"""Boot splash: something on screen within ~100 ms of launch.

Importing the audio stack (numpy, PyAV, aiohttp, zeroconf...) takes a few
seconds on the CardputerZero. This module needs only the standard library: it
plays pre-rendered RGB565 frames (``assets/splash.bin``, made by
``tools/render_splash.py``) straight into the framebuffer from a background
thread, the tonearm swinging onto the record and then "STARTING" dots,
until the real UI draws its first frame and calls :func:`stop`.
"""

from __future__ import annotations

import os
import threading
import zlib
from pathlib import Path

WIDTH, HEIGHT = 320, 170
FRAME_BYTES = WIDTH * HEIGHT * 2
SPLASH_FILE = Path(__file__).parent / "assets" / "splash.bin"
SPLASH_VERSION_FILE = SPLASH_FILE.with_suffix(".version")  # the version drawn into splash.bin
ARM_FRAMES = 18  # tonearm frames (arm_NN.png, the UI and the splash); the splash plays them at ~30 fps
DOT_PERIOD_S = 0.4  # then the last frames cycle as dots
ARM_PERIOD_S = 1 / 30

_stop = threading.Event()
_thread: threading.Thread | None = None


def start(device: str = "/dev/fb0") -> bool:
    """Start the splash on ``device``. Returns False (and does nothing) if it cannot."""
    global _thread  # noqa: PLW0603 - one splash per process
    if _thread is not None:
        return True
    try:
        frames = _load_frames()
        fd = os.open(device, os.O_WRONLY)
    except (OSError, zlib.error, ValueError):
        return False
    stride = _stride(device)
    _thread = threading.Thread(target=_play, args=(fd, stride, frames), name="splash", daemon=True)
    _thread.start()
    return True


def stop() -> None:
    """Stop the splash and wait for its last write, so it never overdraws the UI."""
    _stop.set()
    if _thread is not None:
        _thread.join(timeout=1)


def _load_frames() -> list[bytes]:
    data = zlib.decompress(SPLASH_FILE.read_bytes())
    if not data or len(data) % FRAME_BYTES:
        raise ValueError("bad splash file")
    return [data[i : i + FRAME_BYTES] for i in range(0, len(data), FRAME_BYTES)]


def _stride(device: str) -> int:
    try:
        return int((Path("/sys/class/graphics") / Path(device).name / "stride").read_text())
    except (OSError, ValueError):
        return WIDTH * 2


def _write(fd: int, stride: int, frame: bytes) -> None:
    row = WIDTH * 2
    if stride == row:
        os.pwrite(fd, frame, 0)
        return
    for y in range(HEIGHT):
        os.pwrite(fd, frame[y * row : (y + 1) * row], y * stride)


def _play(fd: int, stride: int, frames: list[bytes]) -> None:
    try:
        arm, dots = frames[:ARM_FRAMES], frames[ARM_FRAMES:] or frames[-1:]
        for frame in arm:
            if _stop.is_set():
                return
            _write(fd, stride, frame)
            _stop.wait(ARM_PERIOD_S)
        i = 0
        while not _stop.is_set():
            _write(fd, stride, dots[i % len(dots)])
            i += 1
            _stop.wait(DOT_PERIOD_S)
    except OSError:
        pass
    finally:
        os.close(fd)
