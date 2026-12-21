"""Sound screen: the DSP chain merge, rows, value changes, debounced saves and the admin lock."""

import asyncio

from music_assistant_models.dsp import DSPConfig, GainFilter, ToneControlFilter

from spinzero import sound
from spinzero.keymap import Action, lookup
from spinzero.mock import MOCK_SELF_ID, MockMA, mock_players
from spinzero.sound import SoundScreen, SoundSettings, format_balance, format_db, merge_dsp, settings_from_dsp, speaker_rows
from spinzero.state import AppState


def _screen(active: str | None = "kitchen") -> tuple[AppState, SoundScreen, MockMA]:
    s = AppState()
    s.update(api_status="connected", self_player_id=MOCK_SELF_ID, active_player_id=active, view="sound")
    s.players = mock_players()
    remote = MockMA(s)
    return s, SoundScreen(s, remote), remote


async def _settle(seconds: float = 0.1) -> None:
    await asyncio.sleep(seconds)


def test_keys():
    assert lookup("KEY_5", "sound") is Action.RESET
    assert lookup("KEY_0", "sound") is Action.RESET
    assert lookup("KEY_ENTER", "sound") is Action.LOUDNESS
    assert lookup("KEY_C", "sound") is Action.VALUE_UP
    assert lookup("KEY_LEFT", "sound") is Action.VALUE_DOWN


def test_labels():
    assert (format_db(3), format_db(-2), format_db(0)) == ("+3 dB", "-2 dB", "0 dB")
    assert (format_balance(0), format_balance(-3), format_balance(10)) == ("C", "L3", "R10")


def test_merge_keeps_other_filters_and_round_trips():
    gain = GainFilter(enabled=True, gain=-4.0)
    config = DSPConfig(enabled=False, filters=[gain])
    wanted = SoundSettings(bass=3, treble=-2, balance=-5, loudness=True)
    merged = DSPConfig.from_dict(merge_dsp(config, wanted).to_dict())  # through the wire format
    assert merged.enabled
    assert merged.filters[0] == gain
    assert settings_from_dsp(merged) == wanted
    flat = merge_dsp(merged, SoundSettings())
    assert settings_from_dsp(flat) == SoundSettings()
    assert [f.type.value for f in flat.filters] == ["gain", "tone_control", "balance"]  # loudness removed, others kept at 0


def test_existing_tone_filter_is_reused():
    config = DSPConfig(enabled=True, filters=[ToneControlFilter(enabled=True, bass_level=2.0, mid_level=1.5)])
    merged = merge_dsp(config, SoundSettings(bass=-1))
    tones = [f for f in merged.filters if f.type.value == "tone_control"]
    assert len(tones) == 1 and tones[0].bass_level == -1.0 and tones[0].mid_level == 1.5


def test_group_gets_a_speaker_row():
    s, _, _ = _screen("living")
    speakers, rows = speaker_rows(s)
    assert speakers == ["living", "dining"] and rows[0] == "speaker"
    s, _, _ = _screen("kitchen")
    assert speaker_rows(s) == (["kitchen"], ["bass", "treble", "balance", "loudness"])


def test_change_and_debounced_save(monkeypatch):
    monkeypatch.setattr(sound, "SAVE_DELAY_S", 0.05)

    async def run():
        s, screen, remote = _screen()
        screen.open()
        await _settle()
        assert s.sound.settings == SoundSettings(bass=3, treble=-2, loudness=True)
        screen.change(1)
        screen.change(1)
        assert s.sound.settings.bass == 5 and s.sound.saving
        await _settle(0.15)
        assert remote._sound["kitchen"].bass == 5 and not s.sound.saving
        for _ in range(20):
            screen.change(1)
        assert s.sound.settings.bass == 10  # capped
        screen.reset()
        assert s.sound.settings.bass == 0
        screen.toggle_loudness()
        assert not s.sound.settings.loudness

    asyncio.run(run())


def test_speaker_row_switches_the_member():
    async def run():
        s, screen, _ = _screen("living")
        screen.open()
        await _settle()
        assert s.sound.player_id == "living"
        screen.change(1)
        await _settle()
        assert s.sound.player_id == "dining" and s.sound.settings == SoundSettings()

    asyncio.run(run())


def test_not_an_admin_locks_the_screen():
    async def run():
        s, screen, _ = _screen()
        s.players["office"].available = True
        s.active_player_id = "office"
        screen.open()
        await _settle()
        assert s.sound.problem == "locked"
        screen.change(1)
        assert s.sound.settings is None

    asyncio.run(run())


def test_switching_back_during_a_save_keeps_the_edit(monkeypatch):
    monkeypatch.setattr(sound, "SAVE_DELAY_S", 0.1)

    async def run():
        s, screen, remote = _screen("living")
        screen.open()
        await _settle()
        screen.move(1)  # Bass
        screen.change(1)
        screen.move(-1)  # Speaker
        screen.change(1)  # dining
        await _settle(0.02)
        screen.change(-1)  # back to living before the save landed
        assert s.sound.settings.bass == 1
        await _settle(0.3)
        assert remote._sound["living"].bass == 1 and s.sound.settings.bass == 1

    asyncio.run(run())


def test_turning_dsp_on_keeps_inactive_filters_inactive():
    config = DSPConfig(enabled=False, filters=[GainFilter(enabled=True, gain=-4.0)])
    merged = merge_dsp(config, SoundSettings(bass=2))
    assert merged.enabled and not merged.filters[0].enabled
