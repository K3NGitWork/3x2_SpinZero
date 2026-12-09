# SpinZero

A Music Assistant speaker and Home Assistant remote for the M5Stack CardputerZero.

SpinZero is a [Sendspin](https://www.sendspin-audio.com/) player, so Music Assistant can stream to it in sync with your other speakers. It shows the track, artwork, position and volume, and drives playback from the keyboard. A second screen runs Home Assistant lights, switches, scenes and scripts.

| Now Playing | Home Assistant |
| --- | --- |
| ![Now Playing](docs/screenshots/03_now_playing.png) | ![Home Assistant](docs/screenshots/07_home_assistant.png) |

## Keys

The keys under the screen match the icons drawn above them.

| Key | Now Playing | Home Assistant |
| --- | --- | --- |
| 3 / 9 | previous / next screen | previous / next screen |
| 4 / 6 | previous / next track | previous / next entity |
| 5 | play / pause | run the selected entity |
| 7 / 8 | volume down / up | volume down / up |
| Z / C | seek -10 s / +10 s | previous / next page |
| F / X | volume up / down | row up / down |
| M, S, R | mute, shuffle, repeat | mute |
| Fn+H | help | help |
| Ctrl+R | reconnect | reconnect |
| Esc | quit | back to Now Playing |

Holding Esc goes back to the launcher, as in every CardputerZero app. Quitting stops playback.

## Install

See [docs/DEPLOY.md](docs/DEPLOY.md). In short, build on a computer and install on the device (building on the device runs out of memory):

```sh
packaging/build_deb.sh
scp dist/spinzero_*_arm64.deb install.sh pi@cardputerzero.local:
ssh pi@cardputerzero.local './install.sh spinzero_0.1.0_arm64.deb'
```

Then set your Home Assistant URL and token in `~/.config/SpinZero/config.yaml` (see [config.example.yaml](config.example.yaml)).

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
| `spinzero/ha_client.py` | Home Assistant WebSocket client |
| `spinzero/ui.py`, `render.py` | screens and drawing |
| `spinzero/display.py` | framebuffer, window and headless displays |
| `spinzero/input.py`, `keymap.py` | keyboard, headphone jack, battery; key bindings |
| `spinzero/mock.py` | demo data for `--mock` |
| `packaging/` | `.desktop`, launcher wrapper, `.deb` build |
