# Deploying SpinZero to a CardputerZero

SpinZero ships as a Debian package that puts it in the CardputerZero launcher. It runs as the normal user, never as root.

## What you need

- A CardputerZero on the stock image (Debian Trixie, arm64), on your Wi-Fi, with SSH on.
- Music Assistant with the Sendspin player provider turned on, on the same network.

## 1. Install

### Build on a computer, copy to the device

Build the package on a computer, not on the device: fetching the dependencies needs more memory than the CardputerZero has free, and it runs out and reboots. `packaging/build_deb.sh` downloads prebuilt aarch64 wheels, so it runs on any Linux machine with Python 3 and `dpkg-deb` (on macOS: `brew install dpkg`, or use a Debian container):

```sh
packaging/build_deb.sh                       # -> dist/spinzero_2.0.3_arm64.deb
scp dist/spinzero_2.0.3_arm64.deb install.sh pi@cardputerzero.local:
ssh pi@cardputerzero.local './install.sh spinzero_2.0.3_arm64.deb'
```

`install.sh` installs the `.deb` with apt (which pulls `python3-evdev`, `python3-yaml`, `libportaudio2` and the fonts) and creates your config. The package itself adds the device user (`pi`) to the `input`, `video` and `audio` groups, so an install from the CardputerZero AppStore gets them too. If it added you to a group, restart the CardputerZero once. Use your own username and host in place of `pi@cardputerzero.local`.

The package is about 50 to 70 MB (about 210 MB installed), mostly the audio decoder (PyAV) and numpy.

## 2. Configure

SpinZero works without editing anything. Its settings are in `~/.config/SpinZero/config.yaml` on the device (created on first start, readable only by you).

Every option is explained in [config.example.yaml](../config.example.yaml). A mistake in the file shows a CONFIG ERROR screen naming the field.

### Audio levels (ES8389)

Music Assistant sets SpinZero's volume in software, so set the hardware levels once and leave them. Over SSH on the device:

1. Find the codec: `aplay -l` lists the ES8389 card and its number.
2. Set the PipeWire output: `wpctl status` shows the sinks; `wpctl set-default <id>` picks the ES8389 one, and `wpctl set-volume @DEFAULT_AUDIO_SINK@ 100%` leaves the volume to Music Assistant.
3. Set the codec mixer: `alsamixer -c <card>` (or `amixer -c <card> scontrols` to list the controls). Raise the DAC, speaker and headphone controls to about 80 % and unmute them (M in alsamixer). Leave the microphone controls as they are.
4. Test: `speaker-test -D default -c 2 -t sine -l 1` plays a tone on the speaker, or on headphones when they are plugged in.
5. Keep the levels across reboots: `sudo alsactl store`.

The mixer control names are not yet checked on a CardputerZero. If the sound distorts at full volume in Music Assistant, lower the codec level in step 3 rather than the PipeWire volume.

## 3. First start

1. Open SpinZero from the launcher (Media).
2. It shows "Add this speaker in Music Assistant". In Music Assistant, the Sendspin provider finds it over mDNS as **SpinZero** (rename it with `sendspin.player_name`).
3. If Music Assistant asks for a code, SpinZero shows a 4-digit pairing code. Enter it in Music Assistant.
4. Play something to the SpinZero player. Group it with other Sendspin players for synced multi-room audio.

If mDNS does not work on your network, set `sendspin.mode: connect` and `sendspin.server_url` to your Music Assistant Sendspin address.

5. SpinZero also connects to the Music Assistant API (to act as a remote). It finds the server from the Sendspin connection, then shows a **Music Assistant login**: type your username and password (Tab or Enter moves between fields, Esc for later, Ctrl+R to show it again). Only a token is kept, in `~/.local/state/SpinZero/music_assistant.json`; the password is never saved. If the server isn't found within 15 s, the login asks for its address too.

To skip the screen, set `music_assistant.token` (a Music Assistant access token: open Music Assistant itself at `http://<server>:8095`, not the Home Assistant sidebar, then Settings > Users > ... > Access tokens > New token; a Home Assistant token is rejected) or `music_assistant.username` and `password` in the config. The token can also come from the `SPINZERO_MA_TOKEN` environment variable; a value in the file wins. Playback never depends on this connection.

## 4. Check it

- Try the UI without any server: `spinzero --mock` over SSH shows demo data on the screen.
- Logs: `~/.local/state/SpinZero/spinzero.log` (`logging.level: DEBUG` for more).
- Run from SSH to watch the log live: `spinzero --log-level DEBUG`. Stop it with Ctrl+C; it restores the screen and backlight.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| Keys do nothing | You are not in the `input` group yet: log out and back in. |
| `Cannot start: /dev/fb0` | Not in the `video` group, or not running on the device. |
| Waiting screen stays, MA icon red | Music Assistant cannot reach port 8928. Check the network, or use `mode: connect`. |
| "Audio device not found" | Install `pipewire-alsa` (the .deb depends on it) so the `default` output exists. Otherwise check `aplay -l` and set `sendspin.audio_device`. |
| Out of sync with other speakers | Adjust `sendspin.output_delay_ms` (or the delay in Music Assistant). |

## Uninstall

```sh
sudo apt-get remove spinzero
rm -rf ~/.config/SpinZero ~/.local/state/SpinZero ~/.local/share/SpinZero   # settings, logs, pairing
```

## New version

1. Set `__version__` in `spinzero/__init__.py` and `version` in `app-builder.json` to the new version.
2. Run `python tools/render_splash.py`: the start screen shows the version, drawn into `spinzero/assets/splash.bin`.
3. Run `pytest` (it checks both steps), then build with `packaging/build_deb.sh`.

## Not yet tested on hardware

The build has only run in a cloud container so far. These need a check on a real CardputerZero:

- The keycodes the keyboard driver sends for Fn combinations (Fn+H for help, Fn+Q/W/E for media keys, Fn+1 to Fn+5 assumed to be F1 to F5, Fn+L / Fn+M assumed to be Page Up / Page Down).
- DejaVu Sans Bold (`DejaVuSans-Bold.ttf`, in `fonts-dejavu-core`) for the album header title; without it the regular weight is used.
- Whether key 5 sends a release event (hold 5 on list screens needs it), and how holding 5 for `ui.hold_ms` feels.
- That the launcher hands over the framebuffer and keyboard cleanly, and takes them back on exit.
- Audio through PipeWire to the ES8389 at low latency, the codec mixer control names (see "Audio levels" above), and multi-room sync.
- Group permissions on the stock image (`input`, `video`, backlight writes).
- The Music Assistant API against a real server: `music-assistant-client` 1.10.0 is pinned and has not yet been tried against a live server, so check login, players, library, queue edits and sound with your server version.
- Favorites: that L and the heart follow your server, also for a change made in Music Assistant itself (favorites are per user from server 2.11 on; older servers share them).
- Sound: whether a non-admin Music Assistant account may change DSP settings (otherwise the screen shows "Needs a Music Assistant admin account"), and how long the stream drops out when a setting is saved.
- Long queues and libraries (a 1,000-track playlist) on the CardputerZero's CPU.
- Titles in Japanese, Chinese or Korean: the app draws with DejaVu Sans, which has no CJK glyphs, so such titles show boxes until a CJK font fallback is added.
