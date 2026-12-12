"""Where the Music Assistant login lives between runs.

A login typed on the device becomes a long-lived token, kept with the server
URL in ``~/.local/state/SpinZero/music_assistant.json`` (mode 0600). The
password is never written anywhere.
"""

from __future__ import annotations

import json
import logging
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from .config import STATE_DIR

logger = logging.getLogger(__name__)

TOKEN_FILE = STATE_DIR / "music_assistant.json"
TOKEN_NAME = "SpinZero"


@dataclass
class StoredLogin:
    url: str = ""
    token: str = ""
    username: str = ""


class TokenStore:
    def __init__(self, path: Path = TOKEN_FILE) -> None:
        self.path = path

    def load(self) -> StoredLogin:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return StoredLogin()
        except (OSError, ValueError) as exc:
            logger.warning("Cannot read %s: %s", self.path, exc)
            return StoredLogin()
        if not isinstance(data, dict):
            return StoredLogin()
        return StoredLogin(url=str(data.get("url", "")), token=str(data.get("token", "")), username=str(data.get("username", "")))

    def save(self, login: StoredLogin) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, stat.S_IRUSR | stat.S_IWUSR)
            os.fchmod(fd, stat.S_IRUSR | stat.S_IWUSR)  # O_CREAT keeps the mode of a leftover .tmp
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"url": login.url, "token": login.token, "username": login.username}, fh)
            os.replace(tmp, self.path)
        except OSError as exc:
            logger.warning("Cannot save the Music Assistant login: %s", exc)

    def clear_token(self) -> None:
        login = self.load()
        if login.token:
            login.token = ""
            self.save(login)
