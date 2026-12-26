"""SpinZero entry point: wiring, key dispatch, dimming and clean shutdown."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import importlib
import logging
import logging.handlers
import signal
import sys
import time
from collections import deque
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from . import __version__, splash
from .config import DEFAULT_CONFIG_PATH, Config, ConfigError, load_config
from .control import ActivePlayer
from .display import Display, FramebufferDisplay, PygameDisplay
from .favorites import FavoriteKey, delete_old_pins
from .input import ESC_HOLD, EvdevKeyboard, HeadphoneWatcher, KeyEvent, poll_device_status
from .keymap import GO_VIEW, REPEATABLE, Action, hold_action, key_char, lookup
from .library import LibItem, LibraryScreen, ListPage, album_actions, detail_header, root_page, with_headings
from .players import VISIBLE_ROWS, PlayersScreen
from .queue import QueueScreen
from .services import Remote, Speaker
from .sound import SoundScreen, SoundSettings
from .state import AppState, view_step
from .ui import UI, Renderer

logger = logging.getLogger("spinzero")

TaskFactory = Callable[[], Awaitable[Any]]
MAX_CRASHES = 3  # crashes within CRASH_WINDOW_S that end the app
CRASH_WINDOW_S = 60
RESTART_DELAY_S = 1.0
SHUTDOWN_BUDGET_S = 2.0
SENDSPIN_RESERVE_S = 1.0  # kept for Sendspin to release the audio device
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
MAX_FIELD_CHARS = 128
# Actions that still work while the help overlay is open: volume and mute, whichever screen maps them.
HELP_KEEPS = frozenset({
    Action.HELP, Action.BACK, Action.VOL_UP, Action.VOL_DOWN, Action.MUTE,
    Action.ROW_VOL_UP, Action.ROW_VOL_DOWN, Action.ROW_MUTE,
})


# ---------------------------------------------------------------------------
# arguments and logging


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="spinzero", description="Music Assistant player and remote for the CardputerZero.")
    p.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH, help="config file (default: %(default)s)")
    p.add_argument("--mock", action="store_true", help="demo data instead of Music Assistant")
    p.add_argument("--windowed", action="store_true", help="draw in a desktop window (needs pygame)")
    p.add_argument("--screenshot", type=Path, metavar="DIR", help="render every screen as PNG into DIR and exit (uses mock data)")
    p.add_argument("--fb", default="/dev/fb0", help="framebuffer device (default: %(default)s)")
    p.add_argument("--log-level", help="override the config's log level (DEBUG, INFO, ...)")
    p.add_argument("--version", action="version", version=f"SpinZero {__version__}")
    return p.parse_args(argv)


def setup_logging(level: str, file: str | None) -> None:
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(level.upper())
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    stderr = logging.StreamHandler()
    stderr.setFormatter(fmt)
    root.addHandler(stderr)
    if file:
        path = Path(file).expanduser()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handler = logging.handlers.RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3)
        except OSError as exc:
            logger.warning("Cannot write log file %s: %s", path, exc)
        else:
            handler.setFormatter(fmt)
            root.addHandler(handler)
    # chatty libraries
    for name in ("aiosendspin", "sendspin", "zeroconf", "aiohttp.access"):
        logging.getLogger(name).setLevel(max(root.level, logging.INFO))


# ---------------------------------------------------------------------------
# the app


class App:
    """Owns the state, the services and the tasks."""

    def __init__(self, config: Config, display: Display, *, mock: bool) -> None:
        self.config = config
        self.display = display
        self.state = AppState()
        self.mock = mock
        self.renderer = Renderer(seek_step_s=config.ui.seek_step_s)
        self.ui = UI(self.state, display, self.renderer, fps_active=config.ui.fps_active, fps_idle=config.ui.fps_idle)
        # Set by _make_services when run() starts:
        self.sendspin: Speaker  # Sendspin: this device as a speaker
        self.remote: Remote  # Music Assistant API: login, players, library, queue, sound
        self.player: ActivePlayer  # routes transport and volume to the active player
        self.players: PlayersScreen  # the Players screen's actions
        self.library: LibraryScreen  # the Library screen's actions
        self.queue: QueueScreen  # the Queue screen's actions
        self.sound: SoundScreen  # the Sound screen's actions
        self._hold: tuple[str, asyncio.TimerHandle] | None = None  # key 5 is down: (screen, hold timer)
        self._stop = asyncio.Event()
        self._tasks: dict[str, list[asyncio.Task[Any]]] = {}
        self._crashes: deque[float] = deque()
        self._last_input = time.monotonic()

    # -- lifecycle -------------------------------------------------------

    def _import_services(self) -> None:
        """Import the network stack (aiosendspin, numpy, PyAV, aiohttp...).

        This takes many seconds on the CardputerZero, so it runs in a worker
        thread while the boot splash keeps animating.
        """
        if self.mock:
            importlib.import_module("spinzero.mock")
        else:
            importlib.import_module("spinzero.sendspin_client")
            importlib.import_module("spinzero.ma_client")
            importlib.import_module("music_assistant_client")

    def _make_services(self) -> None:
        if self.mock:
            from .mock import MockMA, MockSendspin

            self.sendspin = MockSendspin(self.state)
            self.remote = MockMA(self.state)
        else:
            from .ma_client import MAService
            from .sendspin_client import SendspinService

            delete_old_pins()
            self.sendspin = SendspinService(self.config.sendspin, self.state)
            self.remote = MAService(self.config.music_assistant, self.state)
        self.player = ActivePlayer(self.state, self.sendspin, self.remote)
        self.players = PlayersScreen(self.state, self.sendspin, self.remote)
        self.library = LibraryScreen(self.state, self.remote)
        self.favorite_key = FavoriteKey(self.state, self.remote)
        # the Queue and Sound screens follow Music Assistant's updates
        self.queue = QueueScreen(self.state, self.remote)
        self.sound = SoundScreen(self.state, self.remote)
        self.remote.on_update = self._on_remote_update

    def _on_remote_update(self, changed: str | None) -> None:
        self.queue.sync(changed)
        self.sound.sync(changed)
        self.library.sync(changed)

    def stop(self) -> None:
        self._stop.set()

    async def run(self, extra: list[tuple[str, TaskFactory]] | None = None) -> None:
        self.state.bind_loop()
        started = time.monotonic()
        await asyncio.to_thread(self._import_services)
        logger.info("Loaded the audio and network stack in %.1f s", time.monotonic() - started)
        self._make_services()
        # (group, name, factory). Groups are torn down in this order on exit.
        specs: list[tuple[str, str, TaskFactory]] = [("input", "dimmer", self._dimmer)]
        if not isinstance(self.display, PygameDisplay):
            specs += [
                ("input", "keyboard", EvdevKeyboard(self.on_key).run),
                ("input", "headphones", HeadphoneWatcher(self.state).run),
                ("input", "device-status", lambda: poll_device_status(self.state)),
            ]
        specs += [("input", name, factory) for name, factory in extra or []]
        specs += [
            ("ui", "ui", self.ui.run),
            ("remote", "music-assistant-api", self.remote.run),
            ("music", "music", self.sendspin.run),
        ]
        for group, name, factory in specs:
            task = asyncio.create_task(self._supervise(name, factory), name=name)
            self._tasks.setdefault(group, []).append(task)
        await self._stop.wait()
        await self.shutdown()

    async def _supervise(self, name: str, factory: TaskFactory) -> None:
        """Run a task; restart it after a crash. Too many crashes end the app cleanly."""
        while True:
            try:
                await factory()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - logged, then restarted or the app stops
                logger.exception("Task %s crashed", name)
            else:
                logger.debug("Task %s finished", name)
                return
            now = time.monotonic()
            self._crashes.append(now)
            while self._crashes and now - self._crashes[0] > CRASH_WINDOW_S:
                self._crashes.popleft()
            if len(self._crashes) >= MAX_CRASHES:
                logger.critical("%d crashes in %d s, quitting", len(self._crashes), CRASH_WINDOW_S)
                self.stop()
                return
            await asyncio.sleep(RESTART_DELAY_S)
            logger.info("Restarting task %s", name)

    async def shutdown(self) -> None:
        """Teardown in order, within SHUTDOWN_BUDGET_S: input, UI, Music Assistant API, Sendspin, screen.

        Sendspin says goodbye and closes the audio stream before its task is
        cancelled, then the panel is blanked and the backlight restored. The
        groups before it may use only what is left after SENDSPIN_RESERVE_S, so
        a slow input, UI or API teardown cannot starve the audio release.
        """
        logger.info("Shutting down")
        deadline = time.monotonic() + SHUTDOWN_BUDGET_S

        def left(reserve: float = 0.0, floor: float = 0.05) -> float:
            return max(floor, deadline - reserve - time.monotonic())

        for group in ("input", "ui", "remote", "music"):
            if group == "remote":
                await self._shutdown_step("Music Assistant API", lambda: self.remote.shutdown(), min(0.5, left(SENDSPIN_RESERVE_S)))
            if group == "music":
                await self._shutdown_step("Sendspin", lambda: self.sendspin.shutdown(), left(0.2, floor=SENDSPIN_RESERVE_S - 0.2))
            tasks = self._tasks.get(group, [])
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.wait(tasks, timeout=left(0.0 if group == "music" else SENDSPIN_RESERVE_S))
        self.display.close()
        logger.info("Bye")

    @staticmethod
    async def _shutdown_step(name: str, step: TaskFactory, timeout: float) -> None:
        """Run one teardown step; a failure or timeout is logged and the next step still runs."""
        try:
            await asyncio.wait_for(step(), timeout)
        except TimeoutError:
            logger.warning("%s shutdown took longer than %.2f s", name, timeout)
        except Exception:  # the remaining teardown must still run
            logger.exception("%s shutdown failed", name)

    # -- dimming ---------------------------------------------------------

    async def _dimmer(self) -> None:
        after = self.config.ui.dim_after_s
        if after <= 0:
            return
        while True:
            idle = time.monotonic() - self._last_input
            if not self.state.dimmed and idle >= after:
                self.state.update(dimmed=True)
                self.display.set_dimmed(True)
            await asyncio.sleep(max(0.5, after - idle) if not self.state.dimmed else 1)

    # -- input -----------------------------------------------------------

    def on_key(self, event: KeyEvent) -> None:
        if event.up:
            if event.key == "KEY_5":
                self._key5_released()
            return
        self._last_input = time.monotonic()
        if event.key == ESC_HOLD:  # Esc held: quit from anywhere, even a dimmed screen or a text field
            logger.info("Esc held: quitting")
            self.stop()
            return
        if self.state.dimmed:
            # The first key only wakes the screen.
            self.state.update(dimmed=False)
            self.display.set_dimmed(False)
            return
        if self.state.login_open and not self.state.help_open and not event.ctrl:
            if self._login_key(event):
                return
        s = self.state
        if s.view == "library" and s.search_focus and not s.help_open and not event.ctrl and not s.login_open:
            if self._search_key(event):
                return
        if event.key == "KEY_5" and not event.ctrl and not s.help_open and hold_action(s.view) is not None:
            # Acts on release: a short press is the main action, holding is the second one.
            if event.repeat:
                return  # the timer decides; auto-repeat changes nothing
            self._cancel_hold()  # a lost release: start over
            self._hold = (s.view, asyncio.get_running_loop().call_later(self.config.ui.hold_ms / 1000, self._key5_held))
            return
        action = lookup(event.key, s.view, ctrl=event.ctrl)
        if action is None or (event.repeat and action not in REPEATABLE):
            return
        self._run(action)

    def _run(self, action: Action) -> None:
        logger.debug("Action %s", action.value)
        asyncio.get_running_loop().create_task(self.dispatch(action))

    def _cancel_hold(self) -> None:
        if self._hold is not None:
            self._hold[1].cancel()
            self._hold = None

    def _key5_held(self) -> None:
        """Key 5 is still down after ``ui.hold_ms``: the second action fires once, before release."""
        assert self._hold is not None
        view, self._hold = self._hold[0], None
        action = hold_action(view)
        if action is not None and self.state.view == view:
            self._run(action)

    def _key5_released(self) -> None:
        """A short press: the main action of the screen where 5 went down."""
        if self._hold is None:
            return  # the hold action already fired, or 5 acted on press
        view = self._hold[0]
        self._cancel_hold()
        action = lookup("KEY_5", view)
        if action is not None and self.state.view == view:
            self._run(action)

    def on_window_key(self, key: str, ctrl: bool, shift: bool = False, up: bool = False) -> None:
        self.on_key(KeyEvent(key, ctrl=ctrl, shift=shift, up=up))

    def _search_key(self, event: KeyEvent) -> bool:
        """Typing in the Library search field. False for keys that keep their meaning (media keys)."""
        lib, key = self.library, event.key
        if key == "KEY_ESC":
            if not lib.back():
                self.state.update(view="now")
        elif key in ("KEY_ENTER", "KEY_DOWN", "KEY_TAB"):
            lib.leave_field()
        elif key == "KEY_BACKSPACE":
            lib.delete_char()
        elif key == "KEY_UP":
            pass
        else:
            char = key_char(key, shift=event.shift)
            if char is None:
                return False
            lib.type_char(char)
        return True

    def _login_key(self, event: KeyEvent) -> bool:
        """Typing on the login screen. Returns False for keys that keep their usual meaning (media keys)."""
        form = self.state.login
        key = event.key
        if key == "KEY_ESC":
            form.dismissed = True
        elif form.busy:
            pass
        elif key in ("KEY_TAB", "KEY_DOWN"):
            form.move_focus(1)
        elif key == "KEY_UP":
            form.move_focus(-1)
        elif key == "KEY_BACKSPACE":
            form.set_value(form.focus, form.value(form.focus)[:-1])
            form.error = None
        elif key == "KEY_ENTER":
            missing = form.first_empty()
            if form.focus < form.LAST and form.value(form.focus).strip():
                form.focus += 1
            elif missing is not None:
                form.focus = missing
            else:
                self.remote.submit_login(form.server if form.ask_server else "", form.username.strip(), form.password)
        else:
            char = key_char(key, shift=event.shift)
            if char is None:
                return False
            if len(form.value(form.focus)) < MAX_FIELD_CHARS:
                form.set_value(form.focus, form.value(form.focus) + char)
                form.error = None
        self.state.touch()
        return True

    async def dispatch(self, action: Action) -> None:
        """Run one action; when it changes the screen, Queue or Sound opens (Queue lets go of a picked-up track)."""
        s = self.state
        before = s.view
        await self._dispatch(action)
        if s.view == before:
            return
        if before == "queue":
            self.queue.cancel_move()
        if s.view == "queue":
            self.queue.open()
        if s.view == "sound":
            self.sound.open()

    async def _dispatch(self, action: Action) -> None:  # noqa: C901, PLR0912 - one flat switch reads best
        s, player = self.state, self.player
        ui = self.config.ui
        try:
            if s.help_open and action not in HELP_KEEPS:
                return
            match action:
                case Action.HELP:
                    s.update(help_open=not s.help_open)
                case Action.BACK:
                    if s.help_open:
                        s.update(help_open=False)
                    elif s.pairing_open:
                        await self.sendspin.cancel_pairing()
                    elif s.view == "library" and self.library.back():
                        pass  # one level up
                    elif s.view == "queue" and self.queue.cancel_move():
                        pass  # the picked-up track goes back
                    elif s.view != "now":
                        s.update(view="now")
                    else:
                        s.show_toast("Hold Esc to quit")
                case Action.PREV_SCREEN | Action.NEXT_SCREEN:
                    s.update(view=view_step(s.view, 1 if action is Action.NEXT_SCREEN else -1))
                case _ if action in GO_VIEW:
                    s.update(view=GO_VIEW[action])
                case Action.SEARCH:
                    self.library.open_search()
                case Action.PLAY_PAUSE:
                    await player.play_pause()
                case Action.NEXT_TRACK:
                    await player.next_track()
                case Action.PREV_TRACK:
                    await player.previous_track()
                case Action.VOL_UP:
                    await player.change_volume(ui.volume_step)
                case Action.VOL_DOWN:
                    await player.change_volume(-ui.volume_step)
                case Action.MUTE:
                    await player.toggle_mute()
                case Action.SHUFFLE:
                    await player.toggle_shuffle()
                case Action.REPEAT:
                    await player.cycle_repeat()
                case Action.SEEK_BACK:
                    await player.seek_relative(-ui.seek_step_s * 1000)
                case Action.SEEK_FWD:
                    await player.seek_relative(ui.seek_step_s * 1000)
                case Action.RECONNECT:
                    self.sendspin.reconnect_now()
                    self.remote.reconnect_now()
                    s.login.dismissed = False
                    s.touch()
                case Action.SELECT_UP | Action.SELECT_DOWN if s.view == "players":
                    self.players.move(-1 if action is Action.SELECT_UP else 1)
                case Action.PAGE_UP | Action.PAGE_DOWN if s.view == "players":
                    self.players.move(-VISIBLE_ROWS if action is Action.PAGE_UP else VISIBLE_ROWS)
                case Action.PAGE_UP | Action.PAGE_DOWN if s.view == "library":
                    self.library.page_move(-1 if action is Action.PAGE_UP else 1)
                case Action.MAKE_ACTIVE:
                    self.players.make_active()
                case Action.MOVE_HERE:
                    await self.players.move_here()
                case Action.ROW_PLAY_PAUSE:
                    await self.players.play_pause()
                case Action.ROW_MUTE:
                    await self.players.toggle_mute()
                case Action.ROW_VOL_UP | Action.ROW_VOL_DOWN:
                    await self.players.change_volume(ui.volume_step if action is Action.ROW_VOL_UP else -ui.volume_step)
                case Action.EXPAND | Action.COLLAPSE:
                    self.players.expand(action is Action.EXPAND)
                case Action.SELECT_UP | Action.SELECT_DOWN if s.view == "library":
                    self.library.move(-1 if action is Action.SELECT_UP else 1)
                case Action.SELECT if s.view == "library":
                    await self.library.select()
                case Action.ADD_TO_QUEUE:
                    await self.library.add_to_queue()
                case Action.PLAY_NEXT if s.view == "library":
                    await self.library.play_next()
                case Action.FAVORITE if s.view == "library":
                    await self.library.toggle_favorite()
                case Action.FAVORITE:
                    if s.now_playing().title:
                        await self.favorite_key.toggle(s.now_playing().uri)
                case Action.LEVEL_UP:
                    self.library.back()
                case Action.FILTER_PREV | Action.FILTER_NEXT:
                    self.library.change_filter(-1 if action is Action.FILTER_PREV else 1)
                case Action.SELECT_UP | Action.SELECT_DOWN if s.view == "queue":
                    self.queue.move(-1 if action is Action.SELECT_UP else 1)
                case Action.PAGE_UP | Action.PAGE_DOWN if s.view == "queue":
                    self.queue.page_move(-1 if action is Action.PAGE_UP else 1)
                case Action.SELECT if s.view == "queue":
                    await self.queue.select()
                case Action.PICK_UP:
                    await self.queue.pick_up()
                case Action.PLAY_NEXT if s.view == "queue":
                    await self.queue.play_next()
                case Action.REMOVE:
                    await self.queue.remove()
                case Action.UNDO:
                    await self.queue.undo()
                case Action.SELECT_UP | Action.SELECT_DOWN if s.view == "sound":
                    self.sound.move(-1 if action is Action.SELECT_UP else 1)
                case Action.VALUE_DOWN | Action.VALUE_UP:
                    self.sound.change(-1 if action is Action.VALUE_DOWN else 1)
                case Action.RESET:
                    self.sound.reset()
                case Action.LOUDNESS:
                    self.sound.toggle_loudness()
        except Exception:  # noqa: BLE001 - a failed command must not take the app down
            logger.exception("Action %s failed", action.value)


# ---------------------------------------------------------------------------
# config error screen


async def show_config_error(display: Display, error: ConfigError, windowed: bool) -> None:
    """Show the error until Esc, SIGINT/SIGTERM/SIGHUP (or 60 s), then blank the panel and exit."""
    display.show(Renderer().render_config_error(error.field, error.message))
    done = asyncio.Event()

    def on_key(event: KeyEvent) -> None:
        if event.key in ("KEY_ESC", "KEY_ENTER", "KEY_5"):
            done.set()

    if isinstance(display, PygameDisplay):
        task = asyncio.create_task(display.run_events(lambda k, _c, _s, up: None if up else on_key(KeyEvent(k)), done.set))
    elif not windowed:
        task = asyncio.create_task(EvdevKeyboard(on_key).run())
    else:  # pragma: no cover
        task = None
    loop = asyncio.get_running_loop()
    for sig in STOP_SIGNALS:
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, done.set)
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(done.wait(), 60)
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    display.close()


# ---------------------------------------------------------------------------
# screenshots


async def render_screenshots(out_dir: Path) -> list[Path]:
    """Render every screen with mock data into ``out_dir``."""
    from .mock import KITCHEN_CURRENT, MOCK_FAVORITES, MOCK_SELF_ID, MockSendspin, load_mock_covers, mock_library, mock_players, mock_queue

    out_dir.mkdir(parents=True, exist_ok=True)
    renderer = Renderer()
    wall = time.strptime("2026-12-09 21:42", "%Y-%m-%d %H:%M")
    written: list[Path] = []

    def base() -> AppState:
        s = AppState()
        s.update(wifi=True, battery_pct=72, headphones=True)
        return s

    def shot(name: str, s: AppState, now: float | None = None) -> None:
        t = now if now is not None else time.monotonic() + 10
        for _ in range(20):  # let the tonearm settle
            img = renderer.render(s, now=t, wall=wall)
        path = out_dir / f"{name}.png"
        img.save(path)
        written.append(path)

    s = base()
    s.update(ma_status="waiting")
    shot("01_waiting", s)

    s = base()
    s.update(ma_status="pairing", pairing_code="4821")
    shot("02_pairing", s)

    s = base()
    MockSendspin(s).load_static(0, playing=True)
    s.update(shuffle=True, repeat="all")
    s.self_track = (s.title, MOCK_FAVORITES[0])
    s.favorites.put(MOCK_FAVORITES, True)
    shot("03_now_playing", s)

    s = base()
    MockSendspin(s).load_static(1, playing=False, position_ms=245_000)
    s.update(muted=True)
    shot("04_paused_muted", s)

    s = base()
    s.update(ma_status="connected", last_track="Velvet · Tessa Marlow")
    shot("05_idle", s)

    s = base()
    MockSendspin(s).load_static(2, playing=True)
    s.update(ma_status="offline")
    shot("06_reconnecting", s)

    s = base()
    MockSendspin(s).load_static(0)
    s.update(help_open=True)
    shot("10_help_now", s)

    s = base()
    s.update(ma_status="offline")
    shot("13_offline", s)

    s = base()
    MockSendspin(s).load_static(0)
    s.update(api_status="login", server_host="192.168.1.20")
    s.login.username, s.login.password, s.login.focus = "sebastian", "secret", 2
    shot("14_login", s)

    s = base()
    MockSendspin(s).load_static(0)
    s.update(api_status="login")
    s.login.ask_server, s.login.focus = True, 0
    s.login.server, s.login.username = "192.168.1.99", "sebastian"
    s.login.error = "SERVER NOT FOUND"
    shot("15_login_error", s)

    def remote_base(active: str | None) -> AppState:
        s = base()
        MockSendspin(s).load_static(0)
        s.update(api_status="connected", self_player_id=MOCK_SELF_ID, active_player_id=active)
        s.players = mock_players()
        load_mock_covers(s)
        s.favorites.put(MOCK_FAVORITES, True)
        return s

    s = remote_base("kitchen")
    shot("16_remote_kitchen", s)

    s = remote_base("living")
    shot("17_remote_group_paused", s)

    s = remote_base("bedroom")
    shot("18_remote_idle", s)

    s = remote_base("kitchen")
    s.update(view="library")
    shot("19_list_frame", s)

    s = remote_base(None)
    s.update(view="players", players_cursor="kitchen")
    shot("22_players", s)

    s = remote_base("kitchen")
    s.players_expanded.add("living")
    s.update(view="players", players_cursor="living/dining", players_top=1)
    shot("23_players_group_open", s)

    s = remote_base("kitchen")
    s.update(view="library")
    s.library_stack[:] = [root_page()]
    s.library_stack[0].selected = 1
    shot("24_library_root", s)

    s = remote_base(None)
    lib = mock_library()
    album = lib["album"][2]
    tracks = [t for t in lib["track"] if t.subtitle.endswith(album.title)]
    page = ListPage(album.title, "item", parent=album, items=[detail_header(album), *album_actions(), *tracks], done=True)
    page.selected, page.top = 3, 0
    s.favorites.put([album.uri, tracks[1].uri], True)
    s.library_stack[:] = [root_page(), ListPage("ALBUMS", "lib:album", items=lib["album"], done=True), page]
    s.update(view="library")
    shot("25_library_album", s)

    s = remote_base(None)
    found = [i for t in ("artist", "album", "track") for i in lib[t] if "aino" in f"{i.title} {i.subtitle}".lower()]
    s.library_stack[:] = [root_page(), ListPage("SEARCH", "search", items=with_headings(found), selected=1, done=True)]
    s.update(view="library", search_text="aino", search_focus=True)
    shot("26_library_search", s, now=0.0)

    s = remote_base(None)
    s.library_stack[:] = [root_page(), ListPage("FAVORITES", "favorites", loading=True)]
    s.update(view="library")
    shot("27_library_loading", s)

    s = remote_base(None)
    s.library_stack[:] = [root_page(), ListPage("SEARCH", "search", done=True)]
    s.update(view="library", search_text="zqxv", search_focus=True)
    shot("28_library_no_results", s, now=0.0)

    s = remote_base(None)
    tidal = LibItem("Tidal", kind="folder", media_type="folder", source="browse:tidal://", icon="folder")
    s.library_stack[:] = [root_page(), ListPage("SERVICES", "services", done=True), ListPage("Tidal", "browse:tidal://", parent=tidal, done=True, error="TIDAL IS UNAVAILABLE")]
    s.update(view="library")
    shot("29_library_unavailable", s)

    s = remote_base("kitchen")
    s.update(view="library")
    s.library_stack[:] = [root_page()]
    s.library_stack[0].selected = 1
    s.show_toast("Plays next · Kitchen", seconds=3600)
    shot("30_toast_plays_next", s)

    def queue_base() -> AppState:
        s = remote_base("kitchen")
        s.update(view="queue")
        q = s.queue
        q.queue_id, q.rows, q.done = "kitchen", mock_queue("kitchen"), True
        q.center(KITCHEN_CURRENT)
        return s

    s = queue_base()
    shot("31_queue", s)

    s = queue_base()
    q = s.queue
    q.top, q.moving_from = KITCHEN_CURRENT, KITCHEN_CURRENT + 1
    q.shift(KITCHEN_CURRENT + 1, KITCHEN_CURRENT + 2)
    q.selected = KITCHEN_CURRENT + 2
    shot("32_queue_moving", s)

    s = remote_base(MOCK_SELF_ID)
    s.update(view="queue")
    s.queue.queue_id, s.queue.done = MOCK_SELF_ID, True
    shot("33_queue_empty", s)

    s = queue_base()
    q = s.queue
    removed = q.selected_row
    assert removed is not None
    del q.rows[q.selected - q.offset]
    s.players["kitchen"].queue_size -= 1
    q.top = KITCHEN_CURRENT
    s.show_toast(f"Removed · {removed.title}", seconds=3600, key=("U", "UNDO"))
    shot("34_toast_removed", s)

    s = remote_base(None)
    s.update(view="sound")
    s.sound.player_id, s.sound.settings = MOCK_SELF_ID, SoundSettings(bass=3, treble=-2, loudness=True)
    shot("35_sound", s)

    s = remote_base("living")
    s.update(view="sound")
    s.sound.player_id, s.sound.settings, s.sound.selected = "dining", SoundSettings(bass=5, treble=1, balance=-3), 2
    shot("36_sound_group", s)

    s = remote_base("kitchen")
    s.update(view="sound")
    s.sound.player_id, s.sound.settings, s.sound.problem = "kitchen", SoundSettings(), "locked"
    shot("37_sound_locked", s)

    for name, view in (("38_help_library", "library"), ("39_help_queue", "queue"), ("40_help_players", "players"), ("41_help_sound", "sound")):
        s = queue_base()
        s.library_stack[:] = [root_page()]
        s.sound.player_id, s.sound.settings = "kitchen", SoundSettings()
        s.update(view=view, help_open=True, players_cursor="kitchen")
        shot(name, s)

    s = base()
    s.update(view="queue", api_status="offline")
    shot("20_list_not_connected", s)

    s = remote_base(None)
    s.show_toast("Kitchen offline · now on SpinZero", seconds=3600, problem=True)
    shot("21_toast", s)

    img = renderer.render_config_error("sendspin.listen_port", "MUST BE 1 TO 65535", wall=wall)
    path = out_dir / "12_config_error.png"
    img.save(path)
    written.append(path)
    return written


# ---------------------------------------------------------------------------
# main


def _make_display(args: argparse.Namespace, dim_level: int) -> Display:
    if args.windowed:
        return PygameDisplay()
    return FramebufferDisplay(args.fb, dim_level=dim_level)


async def _amain(args: argparse.Namespace) -> int:
    if args.screenshot:
        for path in await render_screenshots(args.screenshot):
            print(path)
        return 0

    try:
        config = load_config(args.config)
    except ConfigError as exc:
        setup_logging(args.log_level or "INFO", None)
        logger.error("Config error in %s: %s", args.config, exc)
        await show_config_error(_make_display(args, 15), exc, args.windowed)
        return 2

    setup_logging(args.log_level or config.logging.level, config.logging.file)
    logger.info("SpinZero %s starting%s", __version__, " (mock)" if args.mock else "")
    display = _make_display(args, config.ui.dim_level)
    app = App(config, display, mock=args.mock)

    loop = asyncio.get_running_loop()
    for sig in STOP_SIGNALS:
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, app.stop)

    extra = []
    if isinstance(display, PygameDisplay):
        extra.append(("window", lambda: display.run_events(app.on_window_key, app.stop)))
    await app.run(extra)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        return asyncio.run(_amain(args))
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError) as exc:
        logging.getLogger("spinzero").critical("Cannot start: %s", exc)
        print(f"spinzero: {exc}", file=sys.stderr)
        return 1
    finally:
        splash.stop()


if __name__ == "__main__":
    sys.exit(main())
