"""The Rooms screen: every Music Assistant player and group, and what you can do with them.

Rows come from ``AppState.rooms``. A player that follows another (synced to a
leader) is listed under its leader; a group row (a dedicated group player, or a
leader with followers) expands to its members. This device is always the
first row, even before Music Assistant has listed it or while it follows
another room.

Actions on the selected row (keys in ``keymap.ROOMS``): make it the active
room (5 / Enter), move the music here (hold 5), play/pause it (P), mute it
(M), its volume (7 / 8: group volume on a group row, the room's own volume on
a member row), expand / collapse a group (Right / Left).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .library import window
from .state import AppState, Room, clamp_volume

if TYPE_CHECKING:
    from .services import Remote, Speaker

VISIBLE_ROWS = 4  # 28 px rows between the status bar and the bottom bar


@dataclass(frozen=True)
class RoomRow:
    room: Room
    key: str  # stable across updates: "<player_id>", or "<group_id>/<member_id>" for a member row
    depth: int = 0  # 1 = a member shown under its group
    parent: str | None = None  # the group a member row sits under
    is_self: bool = False
    expandable: bool = False
    expanded: bool = False

    @property
    def uses_group_volume(self) -> bool:
        return self.depth == 0 and self.room.uses_group_volume

    @property
    def usable(self) -> bool:
        return self.is_self or self.room.available

    @property
    def off(self) -> bool:
        return self.room.powered is False

    def volume(self, s: AppState) -> tuple[int | None, bool]:
        """(volume, muted) this row shows and sets: group volume on a group row, else the room's own.

        This device's own volume comes from Sendspin, which knows best.
        """
        room = self.room
        if self.uses_group_volume:
            return room.group_volume, room.group_muted
        if self.is_self:
            return s.volume, s.muted
        return room.volume, room.muted

    def playing(self, s: AppState) -> tuple[str, str | None]:
        """(playback, title) for the state line."""
        return (s.playback, s.title) if self.is_self else (self.room.playback, self.room.title)

    def is_active(self, s: AppState) -> bool:
        if self.parent is not None and self.parent == self.room.player_id:
            return False  # a leader listed again as a member: its group row carries the mark
        if s.active_is_self:
            return self.is_self
        return self.room.player_id == s.active_player_id


def build_rows(s: AppState) -> list[RoomRow]:
    rooms = s.rooms
    self_id = s.self_room_id
    # This device always gets its own row, even while it follows another room.
    top = [r for r in rooms.values() if r.player_id == self_id or not (r.synced_to and r.synced_to in rooms)]
    if self_id not in rooms:
        # Music Assistant has not listed this device (yet): show it from Sendspin.
        top.append(Room(self_id or "self", s.player_name, volume=s.volume, muted=s.muted, playback=s.playback, title=s.title))
        self_id = self_id or "self"
    top.sort(key=lambda r: (r.player_id != self_id, not r.available, not r.is_group, r.name.lower()))
    rows: list[RoomRow] = []
    for room in top:
        members = [m for m in room.members if m != room.player_id and m in rooms]
        expanded = bool(members) and room.player_id in s.rooms_expanded
        rows.append(RoomRow(room, room.player_id, is_self=room.player_id == self_id, expandable=bool(members), expanded=expanded))
        if expanded:
            # A leader is a speaker too: list it first, so its own volume can be set.
            shown = members if room.is_group_player else [room.player_id, *members]
            pid = room.player_id
            rows += [RoomRow(rooms[m], f"{pid}/{m}", 1, pid, is_self=m == self_id) for m in shown]
    return rows


def group_label(s: AppState, row: RoomRow) -> str:
    """``Living room + Kitchen`` for a leader with followers; a group player keeps its own name."""
    room = row.room
    if row.depth or room.is_group_player:
        return room.name
    others = [s.rooms[m].name for m in room.members if m != room.player_id and m in s.rooms]
    return " + ".join([room.name, *others])


def selected_index(s: AppState, rows: list[RoomRow]) -> int:
    for i, row in enumerate(rows):
        if row.key == s.rooms_cursor:
            return i
    return 0


def visible_top(s: AppState, rows: list[RoomRow]) -> int:
    """First row on screen: keeps the selection in view and moves as little as possible."""
    return window(selected_index(s, rows), s.rooms_top, len(rows), VISIBLE_ROWS)


class RoomsScreen:
    """Key actions of the Rooms screen. Commands go to Sendspin for this device, else the API."""

    def __init__(self, state: AppState, sendspin: Speaker, remote: Remote) -> None:
        self._state = state
        self._sendspin = sendspin
        self._remote = remote

    def _rows(self) -> tuple[list[RoomRow], RoomRow | None]:
        rows = build_rows(self._state)
        return rows, rows[selected_index(self._state, rows)] if rows else None

    def move(self, step: int) -> None:
        s = self._state
        rows, _ = self._rows()
        if not rows:
            return
        index = max(0, min(len(rows) - 1, selected_index(s, rows) + step))
        s.update(rooms_cursor=rows[index].key)
        s.update(rooms_top=visible_top(s, rows))

    def expand(self, open_: bool) -> None:
        s = self._state
        rows, row = self._rows()
        if row is None:
            return
        if row.parent is not None and not open_:
            # Left on a member: back to its group, closed.
            s.rooms_expanded.discard(row.parent)
            s.update(rooms_cursor=row.parent)
        elif row.expandable:
            (s.rooms_expanded.add if open_ else s.rooms_expanded.discard)(row.room.player_id)
        s.update(rooms_top=visible_top(s, build_rows(s)))
        s.touch()  # rooms_expanded changed in place

    def make_active(self) -> None:
        s = self._state
        _, row = self._rows()
        if row is None:
            return
        if not row.usable:
            s.show_toast(f"{row.room.name} is unavailable", problem=True)
            return
        s.update(active_player_id=None if row.is_self else row.room.player_id)

    async def move_here(self) -> None:
        """The active room's queue and position move to the selected room, which becomes active."""
        s = self._state
        _, row = self._rows()
        if row is None:
            return
        if not row.usable:
            s.show_toast(f"{row.room.name} is unavailable", problem=True)
            return
        self_id = s.self_room_id if s.self_room_id in s.rooms else None
        target = self_id if row.is_self else row.room.player_id
        source = self_id if s.active_is_self else s.active_player_id
        if target is None or source is None:
            s.show_toast(f"{s.player_name} is not in Music Assistant yet", problem=True)
            return
        if await self._remote.transfer(source, target):
            s.update(active_player_id=None if row.is_self else target)
            s.show_toast(f"Moved to {group_label(s, row)}")

    async def play_pause(self) -> None:
        _, row = self._rows()
        if row is None:
            return
        if row.is_self:
            await self._sendspin.play_pause()
        elif row.usable:
            await self._remote.play_pause(row.room.player_id)

    async def toggle_mute(self) -> None:
        _, row = self._rows()
        if row is None or not row.usable:
            return
        if row.is_self and not row.uses_group_volume:
            await self._sendspin.toggle_mute()
            return
        _, muted = row.volume(self._state)
        await self._remote.set_mute(row.room.player_id, not muted, group=row.uses_group_volume)

    async def change_volume(self, delta: int) -> None:
        _, row = self._rows()
        if row is None or not row.usable:
            return
        if row.is_self and not row.uses_group_volume:
            await self._sendspin.change_volume(delta)
            return
        current, _ = row.volume(self._state)
        if current is None:
            return  # the room does not report a volume: nothing to step from
        await self._remote.set_volume(row.room.player_id, clamp_volume(current + delta), group=row.uses_group_volume)
