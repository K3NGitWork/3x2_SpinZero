# SpinZero

A Music Assistant speaker and pocket remote for the M5Stack CardputerZero.

SpinZero is a [Sendspin](https://www.sendspin-audio.com/) player, so Music Assistant can stream to it in sync with your other speakers. Version 2 also makes it a remote for every Music Assistant player and group: pick a player, browse and search the library, edit the queue and set the sound, all from the keyboard. Home Assistant support (version 1) is gone.

| | |
| --- | --- |
| ![Now Playing](docs/screenshots/03_now_playing.png) | ![Library](docs/screenshots/24_library_root.png) |
| ![Queue](docs/screenshots/31_queue.png) | ![Players](docs/screenshots/22_players.png) |
| ![Sound](docs/screenshots/35_sound.png) | ![Help](docs/screenshots/10_help_now.png) |

## Keys

The keys under the screen match the icons drawn above them.

Five screens sit in a carousel: Now Playing (the start screen), Queue, Sound, Players, Library. 9 (or Tab) moves right and 3 left, wrapping around, so Library sits left of Now Playing; Fn+1 to Fn+5 jump straight to Library, Now Playing, Queue, Players and Sound (Fn+2 is Now Playing), and "/" opens the Library for search. Now Playing, transport and volume follow the *active player*, shown in the status bar: this device by default, or any Music Assistant player or group picked on Players.

A small tag at the end of a library row, a queue row and the artist line on Now Playing says where the music comes from: LOCAL for your own files, or the service (PLEX, SPOT, TIDAL, QOBZ, YT and so on). When a track is in several places, local files and media servers win; in the queue it is the stream Music Assistant picked.

| Key | Players |
| --- | --- |
| 4 / 6 | select up / down |
| 5, Enter | make the selected player active |
| hold 5 | move the music here (it becomes active) |
| 7 / 8 | volume of the selected row (group volume on a group, the player's own volume on a member) |
| Right / Left | open / close a group |
| Fn+L / Fn+M | page up / down |
| P, M | play/pause, mute the selected player |

| Key | Library |
| --- | --- |
| 4 / 6 | select up / down |
| Fn+L / Fn+M | page up / down |
| 5, Enter | open (folder, artist, album, playlist), play the Play row, shuffle the Shuffle row, play a track now (replaces the queue) |
| hold 5 | add the track to the end of the queue |
| N | play next |
| L | add to the Music Assistant favorites / remove (an orange heart marks favorites) |
| Left / Right | change the type filter (Favorites, Search) |
| / | search, from any screen; type, then Enter or Down for the results |
| Backspace, Esc | one level back (Esc at the top: Now Playing) |

| Key | Queue (the active player's) |
| --- | --- |
| 4 / 6 | select up / down |
| Fn+L / Fn+M | page up / down |
| 5, Enter | play from the selected track |
| N | the selected track plays next |
| Backspace | remove it; U puts it back while the toast shows |
| hold 5 | pick it up, then 4 / 6 move it one place, 5 drops it, Esc puts it back |

Played tracks are dimmed and the current one is orange; only the tracks after it can be moved or removed (a Music Assistant rule).

| Key | Sound (the active player's) |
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
| L | add the playing track to the favorites / remove it (a white heart left of shuffle shows it is one) |
| Fn+H | help |
| Ctrl+R | reconnect, show the Music Assistant login again |
| Esc | back (on other screens: back to Now Playing) |
| hold Esc | quit SpinZero, from any screen |

Hold Esc for about half a second to quit and go back to the launcher. Quitting stops playback. A short Esc never quits.

## Install

The examples use the default user and host, `pi@cardputerzero.local`. Use your own if they differ. Run the `scp` and `ssh` lines on your computer.

### Install by hand

1. Get `spinzero_2.0.3_arm64.deb`, either from the [Releases page](https://github.com/K3NGitWork/3x2_SpinZero/releases) or built yourself (see below).
2. Copy it to the CardputerZero:

   ```sh
   scp spinzero_2.0.3_arm64.deb pi@cardputerzero.local:
   ```

3. Install it on the device. Use `apt`, not `dpkg -i`, because apt also installs what the package depends on (PortAudio, PipeWire ALSA, evdev, fonts):

   ```sh
   ssh pi@cardputerzero.local
   sudo apt update
   sudo apt install ./spinzero_2.0.3_arm64.deb
   ```

4. The first install adds `pi` to the `input`, `video` and `audio` groups. Restart the CardputerZero once (`sudo reboot`) so this takes effect.
5. Open **SpinZero** from the launcher (Media). To try it without a server first, run `spinzero --mock` over SSH.

To update, install the newer `.deb` the same way. Your settings and login are kept. To remove SpinZero, run `sudo apt remove spinzero`.

### Build the .deb yourself

Build on a computer. Building on the device runs out of memory. You need Python 3 with pip and `dpkg-deb`, and the build fetches prebuilt aarch64 wheels from PyPI:

```sh
packaging/build_deb.sh            # writes dist/spinzero_2.0.3_arm64.deb
```

`install.sh` does steps 3 and 4 in one go, and also creates the config: `scp dist/spinzero_*_arm64.deb install.sh pi@cardputerzero.local:`, then `ssh pi@cardputerzero.local './install.sh spinzero_2.0.3_arm64.deb'`. [docs/DEPLOY.md](docs/DEPLOY.md) has the details: audio levels, first start, troubleshooting.

## Change the config over SSH

SpinZero works without a config file: it asks for the Music Assistant login on the screen. Settings live in `~/.config/SpinZero/config.yaml` on the device. SpinZero writes it on first start, and [config.example.yaml](config.example.yaml) explains every option.

**Download, edit, upload.** Run these on your computer:

```sh
# 1. download
scp pi@cardputerzero.local:.config/SpinZero/config.yaml .

# 2. edit config.yaml in any editor

# 3. upload, and keep it readable only by you (it can hold a token or password)
scp config.yaml pi@cardputerzero.local:.config/SpinZero/config.yaml
ssh pi@cardputerzero.local 'chmod 600 ~/.config/SpinZero/config.yaml'
```

If the download says the file doesn't exist, SpinZero hasn't started yet. Start it once, or copy the example into place first:

```sh
ssh pi@cardputerzero.local 'mkdir -p ~/.config/SpinZero && install -m 600 /usr/share/doc/spinzero/config.example.yaml ~/.config/SpinZero/config.yaml'
```

**Or edit it on the device:** `ssh -t pi@cardputerzero.local nano ~/.config/SpinZero/config.yaml` (Ctrl+O saves, Ctrl+X quits).

**Apply it:** SpinZero reads the file when it starts. Quit it (hold Esc) and open it again from the launcher. If a value is wrong, SpinZero shows a CONFIG ERROR screen naming the field. Fix it and start again. To see what happened, read the log:

```sh
ssh pi@cardputerzero.local 'tail -n 30 ~/.local/state/SpinZero/spinzero.log'
```

Pinned libraries: `sendspin` 9.1.x and `music-assistant-client` 1.10.0 (see `requirements.txt`). SpinZero hasn't been tested against a live Music Assistant server yet. The client checks the server's schema version and refuses one that is too old.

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
| `spinzero/ma_client.py`, `ma_auth.py` | Music Assistant API: finding the server, login, kept token, players, commands for other players |
| `spinzero/players.py` | Players screen: rows, selection and actions |
| `spinzero/library.py` | Library screen: drill-down, paging, search |
| `spinzero/favorites.py` | Music Assistant favorites: what is known of them, and the L key |
| `spinzero/queue.py` | Queue screen: the loaded window around the current track, play, move, remove, undo |
| `spinzero/sound.py` | Sound screen: bass, treble, balance, loudness in Music Assistant's DSP chain |
| `spinzero/control.py` | sends transport and volume to the active player (Sendspin or the API) |
| `spinzero/ui.py`, `render.py` | screens and drawing |
| `spinzero/display.py` | framebuffer, window and headless displays |
| `spinzero/input.py`, `keymap.py` | keyboard, headphone jack, battery; key bindings |
| `spinzero/mock.py` | demo data for `--mock` |
| `packaging/` | `.desktop`, launcher wrapper, `.deb` build |
