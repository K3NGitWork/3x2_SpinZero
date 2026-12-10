import asyncio
from types import SimpleNamespace

import spinzero.sendspin_client as sc
from spinzero.config import SendspinConfig
from spinzero.state import AppState


def test_missing_audio_device_is_retried(monkeypatch, tmp_path):
    monkeypatch.setattr(sc, "PLAYER_STATE_FILE", tmp_path / "player.json")
    monkeypatch.setattr(sc, "AUDIO_RETRY_S", (0.01,))
    calls = 0

    def resolve(_arg):
        nonlocal calls
        calls += 1
        if calls < 3:
            raise ValueError("Default audio device not found.")
        return SimpleNamespace(name="ES8389")

    monkeypatch.setattr(sc, "resolve_audio_device", resolve)

    async def go():
        state = AppState()
        state.bind_loop()
        service = sc.SendspinService(SendspinConfig(), state)
        device = await asyncio.wait_for(service._wait_for_audio_device(), 2)  # noqa: SLF001
        return state, device

    state, device = asyncio.run(go())
    assert device.name == "ES8389" and calls == 3
    assert state.ma_error is None and state.ma_status == "starting"


def test_disconnect_shows_offline(monkeypatch, tmp_path):
    monkeypatch.setattr(sc, "PLAYER_STATE_FILE", tmp_path / "player.json")

    async def go():
        state = AppState()
        state.bind_loop()
        service = sc.SendspinService(SendspinConfig(mode="listen"), state)
        state.update(ma_status="connected", playback="playing")
        service._on_disconnect()  # noqa: SLF001
        return state

    state = asyncio.run(go())
    assert state.ma_status == "offline" and state.playback == "stopped"


def test_pairing_done_returns_to_connected(monkeypatch, tmp_path):
    monkeypatch.setattr(sc, "PLAYER_STATE_FILE", tmp_path / "player.json")

    async def go():
        state = AppState()
        state.bind_loop()
        service = sc.SendspinService(SendspinConfig(), state)
        service._client = SimpleNamespace(connected=True)  # noqa: SLF001
        await service._show_pairing_code("4821", grouped="4821")  # noqa: SLF001
        assert state.ma_status == "pairing"
        await service._show_pairing_code(None, grouped=None)  # noqa: SLF001
        return state

    state = asyncio.run(go())
    assert state.ma_status == "connected" and state.pairing_code is None
