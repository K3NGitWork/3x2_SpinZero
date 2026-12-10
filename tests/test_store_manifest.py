"""app-builder.json: the CardputerZero AppStore listing stays valid and in step with the app."""

import json
from pathlib import Path

from PIL import Image

import spinzero

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = json.loads((ROOT / "app-builder.json").read_text())
STORE = MANIFEST["store"]


def test_version_matches_app():
    assert MANIFEST["version"] == spinzero.__version__


def test_required_fields():
    for key in ("package_name", "app_name", "bin_name"):
        assert MANIFEST[key]
    assert 0 < len(STORE["summary"]) <= 80
    assert 1 <= len(STORE["categories"]) <= 2
    assert STORE["license"] == "Apache-2.0"
    assert STORE["author"]["display_name"] == "K3NGitWork"
    assert len(STORE["share_code"]) == 4 and STORE["share_code"].isalnum()
    assert sorted(STORE["permissions"]) == sorted([
        "camera", "microphone", "imu", "network",
        "additional_hardware", "background_service", "external_display",
    ])


def test_images():
    assert 1 <= len(STORE["screenshots"]) <= 6
    for shot in STORE["screenshots"]:
        assert Image.open(ROOT / shot).size == (320, 170), shot
    w, h = Image.open(ROOT / STORE["icon"]).size
    assert w == h and 128 <= w <= 512
