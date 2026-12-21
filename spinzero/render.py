"""Pillow drawing primitives for the 320x170 panel: palette, fonts, assets, text."""

from __future__ import annotations

import functools
import logging
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

logger = logging.getLogger(__name__)

MARKER_FRAMES = 72  # pre-rendered positions of the spinning 12 o'clock marker (marker_NN.png)

WIDTH, HEIGHT = 320, 170
ASSETS = Path(__file__).parent / "assets"

# Palette from the design canvas (dark theme, RGB565-friendly flat fills).
BG = (0x0E, 0x0E, 0x0E)
FG = (0xED, 0xED, 0xED)
DIM = (0x8C, 0x8C, 0x8C)
DIMMER = (0x5A, 0x5A, 0x5A)
REPEAT_OFF = (0x4A, 0x4A, 0x4A)
GRID = (0x3A, 0x3A, 0x3A)
RING = (0x2E, 0x2E, 0x2E)
ORANGE = (0xFF, 0x5A, 0x00)
BLUE = (0x5B, 0x7F, 0xFF)
GREEN = (0x2F, 0xD4, 0x7F)
RED = (0xFF, 0x45, 0x60)
SELECTED = (0x1E, 0x1E, 0x1E)  # list row under the cursor
WARM = (0x1A, 0x12, 0x0C)  # row background of the active player / playing track

Color = tuple[int, int, int]

FONT_DIRS = (
    Path("/usr/share/fonts/truetype"),
    Path("/usr/share/fonts/TTF"),
    Path("/usr/share/fonts"),
    Path.home() / ".local/share/fonts",
)
FONT_FILES = {
    "sans": ("DejaVuSans.ttf",),
    "sans_bold": ("DejaVuSans-Bold.ttf", "DejaVuSans.ttf"),
    "mono": ("JetBrainsMono-Regular.ttf", "DejaVuSansMono.ttf"),
    "mono_light": ("JetBrainsMono-ExtraLight.ttf", "JetBrainsMono-Light.ttf", "JetBrainsMono-Regular.ttf", "DejaVuSansMono.ttf"),
}


@functools.cache
def _find_font_file(name: str) -> Path | None:
    for directory in FONT_DIRS:
        if not directory.is_dir():
            continue
        hit = next(directory.rglob(name), None)
        if hit is not None:
            return hit
    return None


@functools.cache
def font(kind: str, size: int) -> ImageFont.FreeTypeFont:
    """``sans`` (DejaVu Sans), ``mono`` (JetBrains Mono) or ``mono_light`` (ExtraLight 200)."""
    for name in FONT_FILES[kind]:
        path = _find_font_file(name)
        if path is not None:
            return ImageFont.truetype(str(path), size)
    logger.warning("No font found for %s, using Pillow's default", kind)
    return ImageFont.load_default(size)


@functools.cache
def asset(name: str) -> Image.Image:
    """Load a PNG from assets/ once. Callers must not draw on the result."""
    img = Image.open(ASSETS / name)
    img.load()
    return img


@functools.cache
def has_icon(icon: str, px: int) -> bool:
    """Whether assets/icons holds ``icon`` at size ``px``."""
    return (ASSETS / "icons" / f"{icon}_{px}.png").is_file()


@functools.cache
def tinted(icon: str, px: int, color: Color) -> Image.Image:
    """An icon mask from assets/icons tinted to ``color`` as RGBA."""
    mask = asset(f"icons/{icon}_{px}.png")
    if mask.mode != "L":
        mask = mask.convert("L")
    out = Image.new("RGBA", mask.size, (*color, 255))
    out.putalpha(mask)
    return out


class Canvas:
    """A 320x170 RGB frame with the drawing helpers the screens need."""

    def __init__(self, width: int = WIDTH, height: int = HEIGHT) -> None:
        self.image = Image.new("RGB", (width, height), BG)
        self.draw = ImageDraw.Draw(self.image)

    @classmethod
    def wrap(cls, image: Image.Image) -> Canvas:
        """Draw on an existing frame."""
        c = cls.__new__(cls)
        c.image = image
        c.draw = ImageDraw.Draw(image)
        return c

    # -- shapes -----------------------------------------------------------

    def rect(self, x: int, y: int, w: int, h: int, fill: Color) -> None:
        if w > 0 and h > 0:
            self.draw.rectangle((x, y, x + w - 1, y + h - 1), fill=fill)

    def outline(self, x: int, y: int, w: int, h: int, color: Color, width: int = 1) -> None:
        self.draw.rectangle((x, y, x + w - 1, y + h - 1), outline=color, width=width)

    def ring(self, x: int, y: int, size: int, color: Color, width: int = 2, fill: Color | None = None) -> None:
        self.draw.ellipse((x, y, x + size - 1, y + size - 1), outline=color, width=width, fill=fill)

    def paste(self, img: Image.Image, x: int, y: int) -> None:
        if img.mode == "RGBA":
            self.image.paste(img, (x, y), img)
        else:
            self.image.paste(img, (x, y))

    def icon(self, name: str, px: int, color: Color, cx: float, cy: float) -> None:
        """Draw an icon centred on (cx, cy)."""
        self.paste(tinted(name, px, color), round(cx - px / 2), round(cy - px / 2))

    def dots(self, x: int, cy: int, color: Color, phase: int, *, count: int = 3, off: Color = DIMMER) -> int:
        """The design's progress dots: 3x3 squares, 2 px apart; ``phase`` lights the first n."""
        for i in range(count):
            self.rect(x + i * 5, cy - 1, 3, 3, color if i < phase else off)
        return x + count * 5 - 2

    # -- text -------------------------------------------------------------

    @staticmethod
    def text_width(text: str, fnt: ImageFont.FreeTypeFont, spacing: float = 0) -> int:
        if not text:
            return 0
        width = fnt.getlength(text)
        return round(width + spacing * (len(text) - 1))

    def text(
        self,
        x: float,
        top: float,
        text: str,
        fnt: ImageFont.FreeTypeFont,
        color: Color,
        *,
        line_height: float | None = None,
        spacing: float = 0,
        anchor: str = "l",
    ) -> int:
        """Draw one line in a CSS-like line box starting at ``top``. Returns the right edge.

        ``anchor`` is l (x is the left edge), m (centre) or r (right edge).
        """
        if not text:
            return round(x)
        ascent, descent = fnt.getmetrics()
        lh = line_height if line_height is not None else ascent + descent
        baseline = top + (lh - (ascent + descent)) / 2 + ascent
        width = self.text_width(text, fnt, spacing)
        if anchor == "m":
            x -= width / 2
        elif anchor == "r":
            x -= width
        if spacing:
            cx = x
            for ch in text:
                self.draw.text((cx, baseline), ch, font=fnt, fill=color, anchor="ls")
                cx += fnt.getlength(ch) + spacing
        else:
            self.draw.text((x, baseline), text, font=fnt, fill=color, anchor="ls")
        return round(x + width)

    def text_clipped(
        self,
        x: int,
        top: int,
        width: int,
        text: str,
        fnt: ImageFont.FreeTypeFont,
        color: Color,
        *,
        line_height: int,
        offset: float = 0,
        background: Color = BG,
    ) -> None:
        """Draw text hard-clipped to [x, x+width) (no fade: RGB565 bands), shifted left by ``offset``."""
        layer = Image.new("RGB", (width, line_height), background)
        sub = Canvas.__new__(Canvas)
        sub.image = layer
        sub.draw = ImageDraw.Draw(layer)
        sub.text(-offset, 0, text, fnt, color, line_height=line_height)
        self.image.paste(layer, (x, top))


def ellipsize(text: str, fnt: ImageFont.FreeTypeFont, max_width: float, spacing: float = 0) -> str:
    if Canvas.text_width(text, fnt, spacing) <= max_width:
        return text
    ell = "…"
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if Canvas.text_width(text[:mid].rstrip() + ell, fnt, spacing) <= max_width:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + ell


def circle_crop(img: Image.Image, size: int = 64) -> Image.Image:
    """Square-crop, resize and mask album art to the 64 px record label."""
    w, h = img.size
    side = min(w, h)
    img = img.convert("RGB").crop(((w - side) // 2, (h - side) // 2, (w + side) // 2, (h + side) // 2))
    img = img.resize((size, size), Image.Resampling.LANCZOS)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(img, (0, 0), asset("art_mask.png") if size == 64 else None)
    return out
