"""Pinned Library items, kept on this device (Music Assistant has no pinning).

Up to :data:`MAX_PINS` items in pin order, in ``~/.local/state/SpinZero/pins.json``.
Only what a row needs is stored (title, subtitle, type, uri, cover URL); the
full item is looked up by its uri when a pin is opened.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from .config import STATE_DIR

logger = logging.getLogger(__name__)

PINS_FILE = STATE_DIR / "pins.json"
MAX_PINS = 9


class PinStore:
    def __init__(self, path: Path = PINS_FILE) -> None:
        self.path = path

    def load(self) -> list[dict[str, str]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as exc:
            logger.warning("Cannot read %s: %s", self.path, exc)
            return []
        if not isinstance(data, list):
            return []
        return [_clean(d) for d in data if isinstance(d, dict) and d.get("uri")][:MAX_PINS]

    def save(self, pins: list[dict[str, str]]) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(pins[:MAX_PINS], ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:
            logger.warning("Cannot save pins: %s", exc)


def _clean(d: dict[str, Any]) -> dict[str, str]:
    return {k: str(d.get(k) or "") for k in ("title", "subtitle", "media_type", "uri", "image_url")}
