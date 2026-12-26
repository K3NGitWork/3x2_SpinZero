#!/usr/bin/env python3
"""Pre-render the design's SVGs to PNGs under spinzero/assets/.

Run on a development machine (needs ``cairosvg``); the PNGs are committed so
the device never rasterizes vectors. Sources come from the SpinZero UI design
canvas (keys bar, status icons, entity icons, turntable layers).

- icons/<name>_<px>.png: white alpha masks, tinted at runtime
- turntable*.png, arm_NN.png, art_mask.png: colour layers for Now Playing
- error_*.png, icon_256.png: colour illustrations and the app icon
"""

from __future__ import annotations

import io
import math
import sys
from pathlib import Path

import cairosvg
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from spinzero.render import MARKER_FRAMES
from spinzero.splash import ARM_FRAMES

OUT = Path(__file__).resolve().parent.parent / "spinzero" / "assets"

# name -> (inner svg, viewBox size, stroke width in viewBox units, extra attrs)
ICONS: dict[str, str] = {
    "ma": '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="2.5"/>',
    "ma_dashed": '<circle cx="12" cy="12" r="9" stroke-dasharray="4 3"/><circle cx="12" cy="12" r="2.5"/>',
    "wifi": '<path d="M2 9a15 15 0 0 1 20 0M5.5 12.5a10 10 0 0 1 13 0M9 16a5 5 0 0 1 6 0M12 19.5v.5"/>',
    "wifi_off": '<path d="M2 9a15 15 0 0 1 20 0M5.5 12.5a10 10 0 0 1 13 0M9 16a5 5 0 0 1 6 0M3 3l18 18"/>',
    "remote": '<rect x="7" y="2" width="10" height="20" rx="3"/><circle cx="12" cy="8" r="2"/><path d="M10 14h4M10 18h4"/>',
    "headphones": '<path d="M4 15v-3a8 8 0 0 1 16 0v3"/><rect x="3" y="14" width="4" height="6" rx="1"/>'
    '<rect x="17" y="14" width="4" height="6" rx="1"/>',
    "shuffle": '<path d="M16 3h5v5M4 20L21 3M21 16v5h-5M15 15l6 6M4 4l5 5"/>',
    "repeat": '<path d="M17 2l3 3-3 3M4 11V9a4 4 0 0 1 4-4h16M7 22l-3-3 3-3M20 13v2a4 4 0 0 1-4 4H4"/>',
    "chevron_left": '<path d="M15 5l-7 7 7 7"/>',
    "chevron_right": '<path d="M9 5l7 7-7 7"/>',
    "chevron_down": '<path d="M5 9l7 7 7-7"/>',
    "prev": '<path d="M19 5L9 12l10 7z"/><path d="M5 5v14"/>',
    "next": '<path d="M5 5l10 7-10 7z"/><path d="M19 5v14"/>',
    "play": '<path d="M8 5l11 7-11 7z"/>',
    "pause": '<path d="M8 5v14M16 5v14"/>',
    "vol_down": '<path d="M3 9h3l5-4v14l-5-4H3z"/><path d="M15 12h6"/>',
    "vol_up": '<path d="M3 9h3l5-4v14l-5-4H3z"/><path d="M15 12h6M18 9v6"/>',
    "vol_mute": '<path d="M3 9h3l5-4v14l-5-4H3z"/><path d="M15 9l6 6M21 9l-6 6"/>',
    "arrow_left": '<path d="M20 12H5M11 6l-6 6 6 6"/>',
    "arrow_right": '<path d="M4 12h15M13 6l6 6-6 6"/>',
    "power": '<path d="M12 3v9M6.3 6.3a8 8 0 1 0 11.4 0"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    "speaker": '<rect x="5" y="2" width="14" height="20" rx="2"/><circle cx="12" cy="14" r="4"/><path d="M12 6v.5"/>',
    "group": '<rect x="2" y="5" width="9" height="15" rx="1.5"/><rect x="13" y="5" width="9" height="15" rx="1.5"/>'
    '<circle cx="6.5" cy="14" r="2"/><circle cx="17.5" cy="14" r="2"/>',
    "cast": '<path d="M3 8V6a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-5"/><path d="M3 12a8 8 0 0 1 8 8M3 16a4 4 0 0 1 4 4M3 20h.5"/>',
    "search": '<circle cx="10.5" cy="10.5" r="6.5"/><path d="M15.5 15.5L21 21"/>',
    "heart": '<path d="M12 20s-8-4.8-8-10.5A4.5 4.5 0 0 1 12 6.6a4.5 4.5 0 0 1 8 2.9C20 15.2 12 20 12 20z"/>',
    "library": '<path d="M4 4v16M9 4v16M14 5l5 15"/>',
    "folder": '<path d="M3 6h7l2 2h9v11H3z"/>',
    "artist": '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
    "album": '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="2.5"/>',
    "track": '<path d="M9 18V5l11-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="17" cy="16" r="3"/>',
    "playlist": '<path d="M3 6h12M3 12h12M3 18h7"/><path d="M17 18V9l4-1"/><circle cx="15" cy="18" r="2"/>',
    "radio": '<rect x="3" y="8" width="18" height="12" rx="2"/><path d="M7 8l9-5"/><circle cx="15" cy="14" r="2.5"/>',
    "podcast": '<circle cx="12" cy="10" r="3"/><path d="M12 14v7M6 15a8 8 0 1 1 12 0"/>',
    "audiobook": '<path d="M4 5a2 2 0 0 1 2-2h14v16H6a2 2 0 0 0-2 2z"/><path d="M4 21V5"/>',
    "arrow_up": '<path d="M12 20V5M6 11l6-6 6 6"/>',
    "arrow_down": '<path d="M12 4v15M6 13l6 6 6-6"/>',
    "check": '<path d="M4 12l5 5 11-11"/>',
    "disc": '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="2.5"/><path d="M12 3v3"/>',
    "cloud": '<path d="M7 18a4.5 4.5 0 0 1-.5-9 6 6 0 0 1 11.5 1.5A3.8 3.8 0 0 1 17.5 18z"/>',
    "queue": '<path d="M3 6h18M3 12h18M3 18h11"/>',
    "lines": '<path d="M4 6h16M4 12h16M4 18h10"/>',  # a queued track
    "played": '<path d="M5 12l5 5 9-10"/>',  # a played track
    "move": '<path d="M12 3v18M7 8l5-5 5 5M7 16l5 5 5-5"/>',  # pick up / a track being moved
    "queue_empty": '<path d="M3 6h13M3 12h13M3 18h8"/><path d="M17 15l4 3-4 3z"/>',
    "reset": '<path d="M4 12a8 8 0 1 0 2.5-5.8"/><path d="M4 3v5h5"/>',  # Sound: a row back to flat
    "lock": '<rect x="5" y="11" width="14" height="10" rx="1"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
}

FILLED = {("heart", 11)}  # the favorite mark; the 14 px one on the Favorites row is an outline like its neighbours

# (icon, rendered px, stroke width in 24-unit viewBox) as used by the design
SIZES: list[tuple[str, int, float]] = [
    *[(n, 11, 2.182) for n in ("ma", "ma_dashed", "speaker", "cast", "group", "search", "heart", "library", "folder", "artist", "album", "track", "playlist", "radio", "podcast", "audiobook", "headphones", "shuffle", "repeat", "clock", "play")],
    *[(n, 12, 2.0) for n in ("wifi", "wifi_off", "clock", "play")],
    ("check", 12, 3.0),  # key 5 on Players
    ("arrow_right", 12, 3.2),  # key 5: open
    *[(n, 9, 3.6) for n in ("queue", "arrow_right", "move")],  # the badge on key 5: what holding it does
    *[(n, 12, 2.0) for n in ("lines", "played")],  # the Queue's row cells
    ("move", 14, 2.4),
    ("reset", 12, 3.0),  # key 5 on Sound
    ("lock", 22, 1.8),  # Sound needs an admin account
    # icons in the boxed 24 px cell at the start of a list row
    *[(n, 14, 1.8) for n in ("search", "clock", "heart", "disc", "cloud", "folder", "artist", "album", "track",
                              "playlist", "radio", "podcast", "audiobook", "play", "shuffle", "speaker", "cast", "group")],
    *[(n, 24, 1.6) for n in ("search", "cloud", "ma_dashed", "queue_empty")],  # empty and error states
    ("pause", 12, 4.0),
    ("power", 12, 2.5),
    *[(n, 10, 4.8) for n in ("chevron_left", "chevron_right", "chevron_down")],
    *[(n, 20, 2.4) for n in ("prev", "next", "vol_down", "vol_up", "vol_mute", "arrow_left", "arrow_right", "arrow_up", "arrow_down")],
]

TURNTABLE = """<svg xmlns="http://www.w3.org/2000/svg" width="98" height="96" viewBox="0 -8 98 96" fill="none">
<circle cx="45" cy="43" r="41" stroke="#EDEDED" stroke-width="2"/>
<circle cx="45" cy="43" r="35.5" stroke="#2E2E2E" stroke-width="1"/></svg>"""

# The orange 12 o'clock marker, drawn separately so it can spin around the
# platter centre while the art and the arm stay still.
MARKER = """<svg xmlns="http://www.w3.org/2000/svg" width="98" height="96" viewBox="0 -8 98 96" fill="none">
<path d="M45 2v6" stroke="#FF5A00" stroke-width="2" transform="rotate({angle:.2f} 45 43)"/></svg>"""

TURNTABLE_WAITING = """<svg xmlns="http://www.w3.org/2000/svg" width="98" height="96" viewBox="0 -8 98 96" fill="none">
<circle cx="45" cy="43" r="41" stroke="#5A5A5A" stroke-width="2" stroke-dasharray="3 3"/>
<circle cx="45" cy="43" r="2" fill="#5A5A5A"/></svg>"""

ARM = """<svg xmlns="http://www.w3.org/2000/svg" width="98" height="96" viewBox="0 -8 98 96" fill="none">
<g transform="rotate({angle:.2f} 85.9 4.6)">
<g transform="rotate(9.5 85.9 4.6)">
<rect x="83.9" y="-4.2" width="4" height="4" rx="1" stroke="#EDEDED" stroke-width="1"/>
<path d="M85.9 -0.2V1.1" stroke="#EDEDED" stroke-width="1"/></g>
<circle cx="85.9" cy="4.6" r="3.5" stroke="#EDEDED" stroke-width="1"/>
<path d="M85.4 8.1L78.4 49.4L65.4 63.6" stroke="#EDEDED" stroke-width="2" stroke-linejoin="round"/>
<path d="M65.4 63.6L58.8 71.2" stroke="#EDEDED" stroke-width="4"/></g></svg>"""

ARM_PARKED_DEG = -20.0
ARM_PLAYING_DEG = -2.7

LOGIN = """<svg xmlns="http://www.w3.org/2000/svg" width="56" height="56" viewBox="0 0 56 56" fill="none" stroke="{color}" stroke-width="2">
<circle cx="28" cy="28" r="26"{dash}/><circle cx="28" cy="28" r="17" stroke="#2E2E2E"/><circle cx="28" cy="28" r="6"/>
<path d="M28 2v6" stroke="#FF5A00"/></svg>"""

ERROR_CONFIG = """<svg xmlns="http://www.w3.org/2000/svg" width="56" height="56" viewBox="0 0 56 56" fill="none"
 stroke="#FF4560" stroke-width="2"><circle cx="28" cy="28" r="26"/><path d="M28 14v18"/>
<circle cx="28" cy="40" r="1.5" fill="#FF4560"/></svg>"""

ERROR_TOKEN = """<svg xmlns="http://www.w3.org/2000/svg" width="64" height="56" viewBox="0 0 64 56" fill="none" stroke-width="2">
<circle cx="16" cy="28" r="11" stroke="#FF4560"/><circle cx="16" cy="28" r="3" stroke="#FF4560"/>
<path d="M27 28h32M50 28v9M57 28v6" stroke="#FF4560"/><path d="M6 6l52 44" stroke="#EDEDED"/></svg>"""

APP_ICON = """<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" viewBox="0 0 256 256" fill="none">
<rect width="256" height="256" fill="#0E0E0E"/>
<g transform="translate(128 128) scale(1.09) translate(-122.9 -125.9)">
<circle cx="118" cy="138" r="90" fill="#1C1C1C" stroke="#EDEDED" stroke-width="6"/>
<circle cx="118" cy="138" r="78" stroke="#4A4A4A" stroke-width="3"/>
<circle cx="118" cy="138" r="60" stroke="#4A4A4A" stroke-width="3"/>
<circle cx="118" cy="138" r="38" fill="#FF5A00"/>
<circle cx="118" cy="138" r="6" fill="#0E0E0E"/>
<path d="M118 48v14" stroke="#FF5A00" stroke-width="6" stroke-linecap="round"/>
<g transform="rotate(9.5 208.7 52.7)"><rect x="202.2" y="24.7" width="13" height="14" rx="2" stroke="#EDEDED" stroke-width="6"/>
<path d="M208.7 38.7v6" stroke="#EDEDED" stroke-width="6"/></g>
<circle cx="208.7" cy="52.7" r="8" stroke="#EDEDED" stroke-width="6"/>
<path d="M207.4 60.6L192.2 151.6L163.3 183" stroke="#EDEDED" stroke-width="6" stroke-linecap="round" stroke-linejoin="round"/>
<path d="M163.3 183L148.8 199.7" stroke="#EDEDED" stroke-width="12" stroke-linecap="round"/>
</g></svg>"""


def render(svg: str, width: int | None = None, height: int | None = None) -> Image.Image:
    png = cairosvg.svg2png(bytestring=svg.encode(), output_width=width, output_height=height)
    return Image.open(io.BytesIO(png)).convert("RGBA")


def icon_mask(name: str, px: int, stroke: float) -> Image.Image:
    fill = "#FFFFFF" if (name, px) in FILLED else "none"
    join = "round" if name == "heart" else "miter"
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{px}" height="{px}" viewBox="0 0 24 24" fill="{fill}" '
        f'stroke="#FFFFFF" stroke-linejoin="{join}" stroke-width="{stroke}">{ICONS[name]}</svg>'
    )
    return render(svg).getchannel("A")


def art_mask() -> Image.Image:
    """64x64 anti-aliased circle (4x supersampled) for cropping album art."""
    big = Image.new("L", (256, 256), 0)
    ImageDraw.Draw(big).ellipse((0, 0, 255, 255), fill=255)
    return big.resize((64, 64), Image.Resampling.LANCZOS)


def main() -> int:
    (OUT / "icons").mkdir(parents=True, exist_ok=True)
    for name, px, stroke in SIZES:
        icon_mask(name, px, stroke).save(OUT / "icons" / f"{name}_{px}.png", optimize=True)
    render(TURNTABLE).save(OUT / "turntable.png", optimize=True)
    for i in range(MARKER_FRAMES):
        render(MARKER.format(angle=i * 360 / MARKER_FRAMES)).save(OUT / f"marker_{i:02d}.png", optimize=True)
    render(TURNTABLE_WAITING).save(OUT / "turntable_waiting.png", optimize=True)
    for i in range(ARM_FRAMES):
        t = i / (ARM_FRAMES - 1)
        # ease in-out so the arm settles gently on the record
        eased = 0.5 - math.cos(math.pi * t) / 2
        angle = ARM_PARKED_DEG + (ARM_PLAYING_DEG - ARM_PARKED_DEG) * eased
        render(ARM.format(angle=angle)).save(OUT / f"arm_{i:02d}.png", optimize=True)
    art_mask().save(OUT / "art_mask.png", optimize=True)
    render(ERROR_TOKEN).save(OUT / "error_token.png", optimize=True)
    render(ERROR_CONFIG).save(OUT / "error_config.png", optimize=True)
    render(LOGIN.format(color="#EDEDED", dash="")).save(OUT / "login.png", optimize=True)
    render(LOGIN.format(color="#FF4560", dash=' stroke-dasharray="5 4"')).save(OUT / "login_no_server.png", optimize=True)
    render(APP_ICON.format(size=256)).convert("RGB").save(OUT / "icon_256.png", optimize=True)
    # APPLaunch icon: 100x100 RGBA with a transparent background, like the stock apps
    launcher = APP_ICON.replace('<rect width="256" height="256" fill="#0E0E0E"/>', "")
    render(launcher.format(size=100)).save(OUT / "launcher_icon.png", optimize=True)
    print(f"wrote assets to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
