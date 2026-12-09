# Deploying SpinZero to a CardputerZero

SpinZero ships as a Debian package that puts it in the CardputerZero launcher. It runs as the normal user, never as root.

## What you need

- A CardputerZero on the stock image (Debian Trixie, arm64), on your Wi-Fi, with SSH on.
- Music Assistant with the Sendspin player provider turned on, on the same network.
- Optional: Home Assistant and a long-lived access token (your profile > Security > Long-lived access tokens).

## 1. Install

### On the device (simplest)

```sh
ssh pi@cardputerzero.local
sudo apt-get update && sudo apt-get install -y git python3-pip
git clone https://github.com/K3NGitWork/3x2_SpinZero.git
cd 3x2_SpinZero
./install.sh
```

`install.sh` builds the `.deb`, installs it with apt (which pulls `python3-evdev`, `python3-yaml`, `libportaudio2` and the fonts), adds you to the `input`, `video` and `audio` groups, and creates your config. If it added you to a group, log out and back in (or reboot) once.

### Build on a computer, copy to the device

`packaging/build_deb.sh` downloads prebuilt aarch64 wheels, so it runs on any Linux or macOS machine with Python 3 and `dpkg-deb`:

```sh
packaging/build_deb.sh                       # -> dist/spinzero_0.1.0_arm64.deb
scp dist/spinzero_0.1.0_arm64.deb install.sh pi@cardputerzero.local:
ssh pi@cardputerzero.local './install.sh spinzero_0.1.0_arm64.deb'
```

The package is about 50 MB (about 210 MB installed), mostly the audio decoder (PyAV) and numpy.

## 2. Configure

Edit `~/.config/SpinZero/config.yaml` on the device (it is created on first start, readable only by you):

```yaml
home_assistant:
  url: "http://homeassistant.local:8123"
  token: "eyJ..."          # or set SPINZERO_HA_TOKEN in the environment
  entities:
    - entity_id: light.living_room
      name: "Ceiling"
    - entity_id: scene.movie_time
```

Every option is explained in [config.example.yaml](../config.example.yaml). A mistake in the file shows a CONFIG ERROR screen naming the field.

## 3. First start

1. Open SpinZero from the launcher (Media).
2. It shows "Add this speaker in Music Assistant". In Music Assistant, the Sendspin provider finds it over mDNS as **SpinZero** (rename it with `sendspin.player_name`).
3. If Music Assistant asks for a code, SpinZero shows a 4-digit pairing code. Enter it in Music Assistant.
4. Play something to the SpinZero player. Group it with other Sendspin players for synced multi-room audio.

If mDNS does not work on your network, set `sendspin.mode: connect` and `sendspin.server_url` to your Music Assistant Sendspin address.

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
| "Audio device not found" | Check `aplay -l`; set `sendspin.audio_device` (for example `plughw:CARD=ES8389Audio`). |
| HA screen says TOKEN REJECTED | Create a new long-lived token, put it in the config, press Ctrl+R. |
| Out of sync with other speakers | Adjust `sendspin.output_delay_ms` (or the delay in Music Assistant). |

## Uninstall

```sh
sudo apt-get remove spinzero
rm -rf ~/.config/SpinZero ~/.local/state/SpinZero ~/.local/share/SpinZero   # settings, logs, pairing
```

## Not yet tested on hardware

The build has only run in a cloud container so far. These need a check on a real CardputerZero:

- The keycodes the keyboard driver sends for Fn combinations (Fn+H for help, Fn+Q/W/E for media keys).
- That the launcher hands over the framebuffer and keyboard cleanly, and takes them back on exit.
- Audio through PipeWire to the ES8389 at low latency, and multi-room sync.
- Group permissions on the stock image (`input`, `video`, backlight writes).
