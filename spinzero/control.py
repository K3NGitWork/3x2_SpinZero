"""Transport and volume for the active player.

This device is controlled over Sendspin, as in 1.x. Any other player is
controlled over the Music Assistant API with its player id. Callers say what
to do; this module decides where it goes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .state import AppState, clamp_volume

if TYPE_CHECKING:
    from .services import Remote, Speaker

REPEAT_CYCLE = {"off": "all", "all": "one", "one": "off"}


class ActivePlayer:
    """Routes commands to Sendspin (this device) or the API (another player)."""

    def __init__(self, state: AppState, sendspin: Speaker, remote: Remote) -> None:
        self._state = state
        self._sendspin = sendspin
        self._remote = remote

    def _target(self) -> str | None:
        """The other player's player id, or None for this device."""
        s = self._state
        return None if s.active_is_self else s.active_player_id

    async def play_pause(self) -> None:
        pid = self._target()
        await (self._sendspin.play_pause() if pid is None else self._remote.play_pause(pid))

    async def next_track(self) -> None:
        pid = self._target()
        await (self._sendspin.next_track() if pid is None else self._remote.next_track(pid))

    async def previous_track(self) -> None:
        pid = self._target()
        await (self._sendspin.previous_track() if pid is None else self._remote.previous_track(pid))

    async def change_volume(self, delta: int) -> None:
        pid = self._target()
        if pid is None:
            await self._sendspin.change_volume(delta)
            return
        player = self._state.players[pid]
        await self._remote.set_volume(pid, clamp_volume(player.effective_volume + delta))

    async def toggle_mute(self) -> None:
        pid = self._target()
        if pid is None:
            await self._sendspin.toggle_mute()
            return
        await self._remote.set_mute(pid, not self._state.players[pid].effective_muted)

    async def toggle_shuffle(self) -> None:
        pid = self._target()
        if pid is None:
            await self._sendspin.toggle_shuffle()
            return
        await self._remote.set_shuffle(pid, not self._state.players[pid].shuffle)

    async def cycle_repeat(self) -> None:
        pid = self._target()
        if pid is None:
            await self._sendspin.cycle_repeat()
            return
        await self._remote.set_repeat(pid, REPEAT_CYCLE[self._state.players[pid].repeat])

    async def seek_relative(self, offset_ms: int) -> None:
        pid = self._target()
        if pid is None:
            await self._sendspin.seek_relative(offset_ms)
            return
        player = self._state.players[pid]
        target = player.position_ms() + offset_ms
        if player.duration_ms > 0:
            target = min(target, player.duration_ms - 1000)
        await self._remote.seek(pid, max(0, target))
