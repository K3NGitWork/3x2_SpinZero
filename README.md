# SpinZero

A Music Assistant speaker and pocket remote for the M5Stack CardputerZero.

SpinZero is a [Sendspin](https://www.sendspin-audio.com/) player, so Music Assistant can stream to it in sync with your other speakers. Version 2 also makes it a remote for every Music Assistant room: pick a room, browse and search the library, edit the queue and set the sound, all from the keyboard. Home Assistant support (version 1) is gone.

| | |
| --- | --- |
| ![Now Playing](docs/screenshots/03_now_playing.png) | ![Library](docs/screenshots/24_library_root.png) |
| ![Queue](docs/screenshots/31_queue.png) | ![Rooms](docs/screenshots/22_rooms.png) |
| ![Sound](docs/screenshots/35_sound.png) | ![Help](docs/screenshots/10_help_now.png) |

## Keys

The keys under the screen match the icons drawn above them.

Five screens sit in a carousel: Now Playing (the start screen), Queue, Sound, Rooms, Library. 9 (or Tab) moves right and 3 left, wrapping around, so Library sits left of Now Playing; Fn+1 to Fn+5 jump straight to Library, Now Playing, Queue, Rooms and Sound (Fn+2 is Now Playing), and "/" opens the Library for search. Now Playing, transport and volume follow the *active room*, shown in the status bar: this device by default, or any Music Assistant player or group picked on Rooms.

| Key | Rooms |
| --- | --- |
| 4 / 6 | select up / down |
| 5, Enter | make the selected room active |
| hold 5 | move the music here (it becomes active) |
| 7 / 8 | volume of the selected row (group volume on a group, the room's own volume on a member) |
| Right / Left | open / close a group |
| Fn+L / Fn+M | page up / down |
| P, M | play/pause, mute the selected room |

| Key | Library |
| --- | --- |
| 4 / 6 | select up / down |
| Fn+L / Fn+M | page up / down |
| 5, Enter | open (folder, artist, album, playlist), play the Play row, shuffle the Shuffle row, play a track now (replaces the queue) |
| hold 5 | add the track to the end of the queue |
| N | play next |
| P | pin / unpin (up to 9, kept on this device) |
| Left / Right | change the type filter (Favorites, Search) |
| / | search, from any screen; type, then Enter or Down for the results |
| Backspace, Esc | one level back (Esc at the top: Now Playing) |

| Key | Queue (the active room's) |
| --- | --- |
| 4 / 6 | select up / down |
| Fn+L / Fn+M | page up / down |
| 5, Enter | play from the selected track |
| N | the selected track plays next |
| Backspace | remove it; U puts it back while the toast shows |
| hold 5 | pick it up, then 4 / 6 move it one place, 5 drops it, Esc puts it back |

Played tracks are dimmed and the current one is orange; only the tracks after it can be moved or removed (a Music Assistant rule).

| Key | Sound (the active room's) |
| --- | --- |
| 4 / 6 | select a row |
| Left / Right (Z / C) | change it: bass and treble -10 to +10 dB, balance L10 to R10, loudness on / off; on a group's Speaker row, the member to set |
| 5, 0 | reset the row (0 dB, centre, off) |
| Enter | loudness on / off |

Sound settings are saved in Music Assistant, in the speaker's DSP chain (about 0.6 s after the last key, since a save can restart the stream briefly). SpinZero changes only its own filters there (one tone control, one balance, its loudness lift) and keeps any others set in the web UI. Changing DSP settings needs a Music Assistant admin account.

| Key | Now Playing |
| --- | --- |
| 4 / 6 | previous / next track |
| 5 | play / pause |
| 7 / 8 | volume down / up |
| Z / C | seek -10 s / +10 s |
| F / X | volume up / down |
| M, S, R | mute, shuffle, repeat |
| Fn+H | help |
| Ctrl+R | reconnect, show the Music Assistant login again |
| Esc | quit (on other screens: back to Now Playing) |

Holding Esc goes back to the launcher, as in every CardputerZero app. Quitting stops playback.

## Install

See [docs/DEPLOY.md](docs/DEPLOY.md). In short, build on a computer and install on the device (building on the device runs out of memory):

```sh
packaging/build_deb.sh
scp dist/spinzero_*_arm64.deb install.sh pi@cardputerzero.local:
ssh pi@cardputerzero.local './install.sh spinzero_2.0.0_arm64.deb'
```

Settings live in `~/.config/SpinZero/config.yaml` (see [config.example.yaml](config.example.yaml)).

Pinned libraries: `sendspin` 9.1.x and `music-assistant-client` 1.10.0 (see `requirements.txt`). Not yet tested against a live Music Assistant server; the client checks the server's schema version and refuses one that is too old.

## Develop

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
python -m spinzero --mock --windowed       # demo data in a desktop window
python -m spinzero --screenshot shots/     # render every screen as PNG
pytest
```

`tools/render_assets.py` regenerates the icons, turntable and tonearm frames in `spinzero/assets/` from the design's SVGs.

| Path | What it is |
| --- | --- |
| `spinzero/main.py` | entry point, key dispatch, dimming, shutdown |
| `spinzero/sendspin_client.py` | Sendspin player and controller (Music Assistant) |
| `spinzero/ma_client.py`, `ma_auth.py` | Music Assistant API: finding the server, login, kept token, rooms, commands for other rooms |
| `spinzero/rooms.py` | Rooms screen: rows, selection and actions |
| `spinzero/library.py`, `pins.py` | Library screen: drill-down, paging, search; pins kept on this device |
| `spinzero/queue.py` | Queue screen: the loaded window around the current track, play, move, remove, undo |
| `spinzero/sound.py` | Sound screen: bass, treble, balance, loudness in Music Assistant's DSP chain |
| `spinzero/control.py` | sends transport and volume to the active room (Sendspin or the API) |
| `spinzero/ui.py`, `render.py` | screens and drawing |
| `spinzero/display.py` | framebuffer, window and headless displays |
| `spinzero/input.py`, `keymap.py` | keyboard, headphone jack, battery; key bindings |
| `spinzero/mock.py` | demo data for `--mock` |
| `packaging/` | `.desktop`, launcher wrapper, `.deb` build |
