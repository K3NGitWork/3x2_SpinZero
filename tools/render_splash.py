"""Pre-render the boot splash into spinzero/assets/splash.bin.

The splash plays before Pillow and numpy are imported (see spinzero/splash.py),
so its frames are stored as zlib-compressed raw RGB565: 18 frames of the
tonearm swinging onto the record, then 3 frames of "STARTING" dots.

The version is drawn into the frames, so run this after every version bump too
(tests/test_splash.py fails until you do), and after changing the turntable,
arm or fonts:  python tools/render_splash.py
"""

from __future__ import annotations

import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from spinzero import __version__  # noqa: E402
from spinzero import render as r  # noqa: E402
from spinzero.display import to_rgb565  # noqa: E402
from spinzero.render import DIM, FG, ORANGE, Canvas, font  # noqa: E402
from spinzero.splash import ARM_FRAMES, SPLASH_FILE, SPLASH_VERSION_FILE  # noqa: E402


def frame(arm: int, dots: int) -> bytes:
    c = Canvas()
    c.text(8, 0, "SPINZERO", font("mono", 12), DIM, line_height=16, spacing=1)
    c.text(312, 0, f"V{__version__}", font("mono", 12), DIM, line_height=16, spacing=1, anchor="r")
    c.paste(r.asset("turntable_waiting.png"), 10, 25)
    c.paste(r.asset(f"arm_{arm:02d}.png"), 10, 25)
    x = 120
    c.text(x, 30, "SpinZero", font("sans", 15), FG, line_height=18)
    mono = font("mono", 12)
    c.text(x, 56, "MUSIC ASSISTANT", mono, DIM, line_height=15, spacing=0.5)
    c.text(x, 71, "SPEAKER + REMOTE", mono, DIM, line_height=15, spacing=0.5)
    right = c.text(x, 102, "STARTING", mono, ORANGE, line_height=15, spacing=1)
    c.dots(right + 6, 109, ORANGE, dots)
    return to_rgb565(c.image)


def main() -> int:
    frames = [frame(i, 1) for i in range(ARM_FRAMES)]
    frames += [frame(ARM_FRAMES - 1, phase) for phase in (1, 2, 3)]
    SPLASH_FILE.write_bytes(zlib.compress(b"".join(frames), 9))
    SPLASH_VERSION_FILE.write_text(__version__ + "\n")
    print(f"wrote {SPLASH_FILE} ({SPLASH_FILE.stat().st_size} bytes, {len(frames)} frames)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
