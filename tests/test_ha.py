import pytest

from spinzero.config import HAEntityConfig
from spinzero.ha_client import apply_entities_event, build_entities, service_for, websocket_url


def test_websocket_url():
    assert websocket_url("http://ha.local:8123") == "ws://ha.local:8123/api/websocket"
    assert websocket_url("https://ha.example.com") == "wss://ha.example.com/api/websocket"
    assert websocket_url("http://homeassistant.local/") == "ws://homeassistant.local/api/websocket"
    with pytest.raises(ValueError):
        websocket_url("ha.local")


def test_services():
    assert service_for("light", "toggle") == ("light", "toggle")
    assert service_for("scene", "run") == ("scene", "turn_on")
    assert service_for("button", "press") == ("button", "press")
    assert service_for("media_player", "media_play_pause") == ("media_player", "media_play_pause")


def test_defaults_by_domain():
    e = build_entities((HAEntityConfig("scene.movie_time"), HAEntityConfig("light.desk", name="Desk")))
    assert e[0].name == "movie time" and e[0].action == "run" and e[0].icon == "scene"
    assert e[1].name == "Desk" and e[1].action == "toggle" and e[1].icon == "bulb"


def test_compact_diffs():
    cur: dict = {}
    changed = apply_entities_event(cur, {"a": {"light.a": {"s": "off", "a": {"friendly_name": "A"}}}})
    assert changed == {"light.a"} and cur["light.a"]["s"] == "off"
    apply_entities_event(cur, {"c": {"light.a": {"+": {"s": "on", "a": {"brightness": 128}}}}})
    assert cur["light.a"] == {"s": "on", "a": {"friendly_name": "A", "brightness": 128}}
    apply_entities_event(cur, {"c": {"light.a": {"-": {"a": ["brightness"]}}}})
    assert "brightness" not in cur["light.a"]["a"]
    apply_entities_event(cur, {"r": ["light.a"]})
    assert cur["light.a"]["s"] == "unavailable"
