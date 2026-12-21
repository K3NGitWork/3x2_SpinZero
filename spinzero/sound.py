"""The Sound screen: bass, treble, balance and loudness for the active player.

The settings live in Music Assistant, in the speaker's DSP chain, so they stay
with the speaker. SpinZero edits only its own parts of that chain (see
:func:`merge_dsp`): the first tone-control filter (bass, treble), the first
balance filter, and a loudness filter it recognises by its bands. Filters set
in the Music Assistant web UI are kept.

A group has no sound settings of its own: a Speaker row picks the member to
edit. Saving can restart the stream for a moment, so changes are saved about
SAVE_DELAY_S after the last key.

Keys (``keymap.SOUND``): 4 / 6 select a row, Left / Right change it, 5 or 0
resets it, Enter switches loudness on or off.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from .services import Remote
    from .state import AppState

logger = logging.getLogger(__name__)

TONE_DB = 10  # bass and treble run from -TONE_DB to +TONE_DB, in 1 dB steps
BALANCE_STEPS = 10  # balance runs from L10 to R10
BALANCE_SCALE = 10  # Music Assistant's balance runs -100 to +100: one step is 10
SAVE_DELAY_S = 0.6
SOUND_ROWS = 4  # rows on screen at once
DSP_CHANGED = "dsp:"  # prefix of the update a remote sends when a player's DSP chain changed (then its player id)
# Loudness: a fixed lift (low shelf at 100 Hz, high shelf at 10 kHz), as (type, Hz, dB)
LOUDNESS_BANDS = (("low_shelf", 100.0, 6.0), ("high_shelf", 10_000.0, 3.0))
LOUDNESS_Q = 0.7

Row = Literal["speaker", "bass", "treble", "balance", "loudness"]
LIMITS: dict[str, int] = {"bass": TONE_DB, "treble": TONE_DB, "balance": BALANCE_STEPS}  # the sliders run -limit to +limit
Problem = Literal["locked", "unsupported", "failed"]
SETTING_ROWS: tuple[Row, ...] = ("bass", "treble", "balance", "loudness")


@dataclass(frozen=True)
class SoundSettings:
    """SpinZero's part of one speaker's DSP chain."""

    bass: int = 0  # dB
    treble: int = 0  # dB
    balance: int = 0  # -BALANCE_STEPS (left) to +BALANCE_STEPS (right)
    loudness: bool = False


@dataclass
class SoundView:
    """What the Sound screen shows: the speaker being edited and its settings."""

    player_id: str | None = None  # the speaker (a group member when the active player is a group)
    settings: SoundSettings | None = None  # None while loading
    selected: int = 0  # index into rows
    top: int = 0
    problem: Problem | None = None
    stale: bool = False
    generation: int = 0
    pending: dict[str, SoundSettings] = field(default_factory=dict)  # speakers with a save waiting, and what it saves

    @property
    def saving(self) -> bool:
        return bool(self.pending)


def format_db(value: int) -> str:
    """``+3 dB``, ``-2 dB``, ``0 dB``."""
    return f"{value:+d} dB" if value else "0 dB"


def format_balance(value: int) -> str:
    """``C``, ``L3``, ``R10``."""
    return "C" if value == 0 else f"{'L' if value < 0 else 'R'}{abs(value)}"


# -- the DSP chain (pure, tested with the real models) --------------------------


def _is_loudness(f: Any) -> bool:
    bands = getattr(f, "bands", None)
    if _type(f) != "parametric_eq" or bands is None or len(bands) != len(LOUDNESS_BANDS):
        return False
    return all(_value(b.type) == t and b.frequency == hz and b.gain == db for b, (t, hz, db) in zip(bands, LOUDNESS_BANDS, strict=True))


def _type(f: Any) -> str:
    return _value(getattr(f, "type", ""))


def _value(v: Any) -> str:
    return str(getattr(v, "value", v))


def _first(filters: list[Any], kind: str) -> Any:
    """SpinZero's filter of a kind: the first one in the chain, on or off (reading and writing use the same one)."""
    return next((f for f in filters if _type(f) == kind), None)


def settings_from_dsp(config: Any) -> SoundSettings:
    """SpinZero's settings in a player's DSP config (flat when DSP or the filter is off)."""
    if not getattr(config, "enabled", False):
        return SoundSettings()
    tone = _first(config.filters, "tone_control")
    balance = _first(config.filters, "balance")
    tone = tone if tone is not None and tone.enabled else None
    balance = balance if balance is not None and balance.enabled else None
    return SoundSettings(
        bass=round(tone.bass_level) if tone else 0,
        treble=round(tone.treble_level) if tone else 0,
        balance=round(balance.balance / BALANCE_SCALE) if balance else 0,
        loudness=any(_is_loudness(f) and f.enabled for f in config.filters),
    )


def merge_dsp(config: Any, settings: SoundSettings) -> Any:
    """``config`` with SpinZero's filters set to ``settings``; every other filter keeps its effect.

    When the chain was off, turning it on would also switch on filters that had
    no effect until now, so those are switched off first.
    """
    from music_assistant_models.dsp import BalanceFilter, ParametricEQBand, ParametricEQBandType, ParametricEQFilter, ToneControlFilter

    filters = list(config.filters)
    if not config.enabled and settings != SoundSettings():
        for f in filters:
            f.enabled = False
    tone = _first(filters, "tone_control")
    if tone is None and (settings.bass or settings.treble):
        tone = ToneControlFilter(enabled=True)
        filters.append(tone)
    if tone is not None:
        tone.enabled, tone.bass_level, tone.treble_level = True, float(settings.bass), float(settings.treble)
    balance = _first(filters, "balance")
    if balance is None and settings.balance:
        balance = BalanceFilter(enabled=True)
        filters.append(balance)
    if balance is not None:
        balance.enabled, balance.balance = True, float(settings.balance * BALANCE_SCALE)
    filters = [f for f in filters if not _is_loudness(f)]
    if settings.loudness:
        bands = [ParametricEQBand(frequency=hz, q=LOUDNESS_Q, gain=db, type=ParametricEQBandType(t)) for t, hz, db in LOUDNESS_BANDS]
        filters.append(ParametricEQFilter(enabled=True, bands=bands))
    config.filters = filters
    if settings != SoundSettings():
        config.enabled = True
    return config


def speaker_rows(s: AppState) -> tuple[list[str], list[Row]]:
    """The players whose sound can be set (the active player, or each member of a group), and the screen's rows."""
    speakers: list[str] = []
    pid = s.active_id if s.api_ready else None
    player = s.players.get(pid) if pid else None
    if player is not None:
        if player.is_group and not s.active_is_self:  # this device stays itself, even while it follows a leader
            speakers = [m for m in player.members if m in s.players] or [player.player_id]
        else:
            speakers = [player.player_id]
    return speakers, (["speaker"] if len(speakers) > 1 else []) + list(SETTING_ROWS)


# -- the screen ------------------------------------------------------------------


class SoundScreen:
    """The Sound screen's actions (``remote``: MAService or MockMA)."""

    def __init__(self, state: AppState, remote: Remote) -> None:
        self._state = state
        self._remote = remote
        self._tasks: dict[str, asyncio.Task[None]] = {}  # pending saves, by speaker
        self._loads: set[asyncio.Task[None]] = set()

    @property
    def v(self) -> SoundView:
        return self._state.sound

    def speakers(self) -> list[str]:
        return speaker_rows(self._state)[0]

    def rows(self) -> list[Row]:
        return speaker_rows(self._state)[1]

    def selected_row(self) -> Row:
        rows = self.rows()
        return rows[min(self.v.selected, len(rows) - 1)]

    # -- loading -----------------------------------------------------------

    def open(self) -> None:
        """The screen comes into view: read the settings again (they may have changed in the web UI)."""
        self.v.stale = True
        self.sync()

    def sync(self, changed: str | None = None) -> None:
        """Load what the screen needs. Called after keys and on every Music Assistant update.

        ``changed``: ``dsp:<player id>`` when that player's DSP chain changed.
        """
        s, v = self._state, self.v
        if changed is not None and changed == f"{DSP_CHANGED}{v.player_id}":
            v.stale = True
        if s.view != "sound":
            return
        speakers, rows = speaker_rows(s)
        if v.selected >= len(rows) or v.top > v.selected:  # the Speaker row came or went
            v.selected = v.top = 0
        if not speakers:
            if v.player_id is not None:
                v.player_id, v.settings, v.problem = None, None, None
                s.touch()
            return
        if v.player_id not in speakers:
            v.player_id, v.selected, v.top = speakers[0], 0, 0
            self._load()
        elif v.stale and v.player_id not in v.pending:
            self._load()

    def _load(self) -> None:
        """Read the speaker's settings; while a save for it waits, what it will save is what the speaker has."""
        v = self.v
        v.stale, v.problem = False, None
        v.generation += 1
        if v.player_id in v.pending:
            v.settings = v.pending[v.player_id]
            self._state.touch()
            return
        v.settings = None
        self._state.touch()
        task = asyncio.get_running_loop().create_task(self._fetch(v.player_id, v.generation))
        self._loads.add(task)
        task.add_done_callback(self._loads.discard)

    async def _fetch(self, player_id: str | None, gen: int) -> None:
        """The settings, or why there are none (locked, unsupported, failed)."""
        v = self.v
        problem: Problem | None = None
        settings = None
        try:
            settings = await self._remote.sound_get(player_id)
        except PermissionError:
            problem = "locked"
        except NotImplementedError:
            problem = "unsupported"
        except Exception as exc:  # noqa: BLE001 - shown on the screen
            logger.warning("Loading the sound settings failed: %s", exc)
            problem = "failed"
        if v.generation != gen or v.player_id != player_id:
            return
        v.settings, v.problem = settings, problem
        self._state.touch()

    # -- keys ------------------------------------------------------------------

    def move(self, step: int) -> None:
        """4 / 6: the row above or below."""
        v = self.v
        if v.settings is None:
            return
        v.selected = max(0, min(len(self.rows()) - 1, v.selected + step))
        if v.selected < v.top:
            v.top = v.selected
        elif v.selected >= v.top + SOUND_ROWS:
            v.top = v.selected - SOUND_ROWS + 1
        self._state.touch()

    def change(self, step: int) -> None:
        """Left / Right: the selected value one step down or up (on the Speaker row: the other speaker)."""
        v = self.v
        row = self.selected_row()
        if row == "speaker":
            speakers = self.speakers()
            if v.player_id in speakers:
                v.player_id = speakers[(speakers.index(v.player_id) + step) % len(speakers)]
                self._load()
            return
        if v.settings is None or v.problem is not None:
            return
        cur = v.settings
        if row == "loudness":
            self._set(replace(cur, loudness=step > 0))
        else:
            limit = LIMITS[row]
            self._set(replace(cur, **{row: max(-limit, min(limit, getattr(cur, row) + step))}))

    def reset(self) -> None:
        """5 / 0: the selected row back to flat (0 dB, centre, loudness off)."""
        v = self.v
        row = self.selected_row()
        if v.settings is None or v.problem is not None or row == "speaker":
            return
        self._set(replace(v.settings, **{row: False if row == "loudness" else 0}))

    def toggle_loudness(self) -> None:
        """Enter: loudness on or off, on any row."""
        v = self.v
        if v.settings is not None and v.problem is None:
            self._set(replace(v.settings, loudness=not v.settings.loudness))

    # -- saving ------------------------------------------------------------------

    def _set(self, settings: SoundSettings) -> None:
        """Show the new settings at once; save them SAVE_DELAY_S after the last change."""
        v = self.v
        if settings == v.settings or v.player_id is None:
            return
        v.settings = settings
        pid = v.player_id
        old = self._tasks.get(pid)
        if old is not None:
            old.cancel()
        v.pending[pid] = settings
        self._tasks[pid] = asyncio.get_running_loop().create_task(self._save(pid, settings))
        self._state.touch()

    async def _save(self, player_id: str, settings: SoundSettings) -> None:
        """One debounced save; a refusal locks the screen (or is toasted for a speaker no longer shown)."""
        await asyncio.sleep(SAVE_DELAY_S)
        v, s = self.v, self._state
        shown = v.player_id == player_id
        try:
            await self._remote.sound_save(player_id, settings)
        except PermissionError:
            logger.warning("Saving the sound settings for %s needs an admin account", player_id)
            if shown:
                v.problem = "locked"
            else:
                s.show_toast("Sound settings need an admin account", problem=True)
        except Exception as exc:  # noqa: BLE001 - a failed save is toasted, the screen reloads
            logger.warning("Saving the sound settings failed: %s", exc)
            s.show_toast("Sound settings not saved", problem=True)
            if shown:
                v.stale = True
        finally:
            if self._tasks.get(player_id) is asyncio.current_task():
                del self._tasks[player_id]
                v.pending.pop(player_id, None)
            s.touch()
        self.sync()
