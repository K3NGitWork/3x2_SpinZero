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
from .display import Display, FramebufferDisplay, ImageDisplay, PygameDisplay
from .input import EvdevKeyboard, HeadphoneWatcher, KeyEvent, poll_device_status
from .keymap import REPEATABLE, Action, lookup
from .state import HA_COLUMNS, HA_PAGE_SIZE, VIEWS, AppState
from .ui import UI, Renderer

logger = logging.getLogger("spinzero")

TaskFactory = Callable[[], Awaitable[Any]]
MAX_CRASHES = 3  # crashes within CRASH_WINDOW_S that end the app
CRASH_WINDOW_S = 60
RESTART_DELAY_S = 1.0
SHUTDOWN_BUDGET_S = 2.0


# ---------------------------------------------------------------------------
# arguments and logging


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="spinzero", description="Music Assistant player and Home Assistant remote for the CardputerZero.")
    p.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH, help="config file (default: %(default)s)")
    p.add_argument("--mock", action="store_true", help="demo data instead of Music Assistant and Home Assistant")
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
        self.renderer = Renderer(ha_enabled=mock or config.home_assistant.enabled, seek_step_s=config.ui.seek_step_s)
        self.ui = UI(self.state, display, self.renderer, fps_active=config.ui.fps_active, fps_idle=config.ui.fps_idle)
        self.ma: Any = None
        self.ha: Any = None
        self._stop = asyncio.Event()
        self._tasks: dict[str, list[asyncio.Task[Any]]] = {}
        self._crashes: deque[float] = deque()
        self.ha_enabled = mock or config.home_assistant.enabled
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
            importlib.import_module("spinzero.ha_client")
            importlib.import_module("spinzero.sendspin_client")

    def _make_services(self) -> None:
        if self.mock:
            from .mock import MockHA, MockSendspin

            self.ma = MockSendspin(self.state)
            self.ha = MockHA(self.state)
            return
        from .ha_client import HAClient
        from .sendspin_client import SendspinService

        self.ma = SendspinService(self.config.sendspin, self.state)
        self.ha = HAClient(self.config.home_assistant, self.state)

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
            ("ha", "home-assistant", self.ha.run),
            ("music", "music", self.ma.run),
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
        """Teardown in order, within SHUTDOWN_BUDGET_S: input, UI, Home Assistant, Sendspin, screen.

        Sendspin says goodbye and closes the audio stream before its task is
        cancelled, then the panel is blanked and the backlight restored.
        """
        logger.info("Shutting down")
        deadline = time.monotonic() + SHUTDOWN_BUDGET_S
        for group in ("input", "ui", "ha", "music"):
            if group == "music":
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(self.ma.shutdown(), max(0.1, deadline - time.monotonic() - 0.2))
            tasks = self._tasks.get(group, [])
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.wait(tasks, timeout=max(0.05, deadline - time.monotonic()))
        self.display.close()
        logger.info("Bye")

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
        self._last_input = time.monotonic()
        if self.state.dimmed:
            # The first key only wakes the screen.
            self.state.update(dimmed=False)
            self.display.set_dimmed(False)
            return
        action = lookup(event.key, self.state.view, ctrl=event.ctrl)
        if action is None or (event.repeat and action not in REPEATABLE):
            return
        logger.debug("Key %s -> %s", event.key, action.value)
        asyncio.get_running_loop().create_task(self.dispatch(action))

    def on_window_key(self, key: str, ctrl: bool) -> None:
        self.on_key(KeyEvent(key, ctrl=ctrl))

    async def dispatch(self, action: Action) -> None:  # noqa: C901, PLR0912 - one flat switch reads best
        s, ma, ha = self.state, self.ma, self.ha
        ui = self.config.ui
        try:
            if s.help_open and action not in (Action.HELP, Action.BACK, Action.VOL_UP, Action.VOL_DOWN, Action.MUTE):
                return
            match action:
                case Action.HELP:
                    s.update(help_open=not s.help_open)
                case Action.BACK:
                    if s.help_open:
                        s.update(help_open=False)
                    elif s.ma_status == "pairing" and s.pairing_code:
                        await ma.cancel_pairing()
                    elif s.view != "now":
                        s.update(view="now")
                    else:
                        self.stop()
                case Action.PREV_SCREEN | Action.NEXT_SCREEN:
                    if self.ha_enabled:
                        step = 1 if action is Action.NEXT_SCREEN else -1
                        s.update(view=VIEWS[(VIEWS.index(s.view) + step) % len(VIEWS)])
                case Action.PLAY_PAUSE:
                    await ma.play_pause()
                case Action.NEXT_TRACK:
                    await ma.next_track()
                case Action.PREV_TRACK:
                    await ma.previous_track()
                case Action.VOL_UP:
                    await ma.change_volume(ui.volume_step)
                case Action.VOL_DOWN:
                    await ma.change_volume(-ui.volume_step)
                case Action.MUTE:
                    await ma.toggle_mute()
                case Action.SHUFFLE:
                    await ma.toggle_shuffle()
                case Action.REPEAT:
                    await ma.cycle_repeat()
                case Action.SEEK_BACK:
                    await ma.seek_relative(-ui.seek_step_s * 1000)
                case Action.SEEK_FWD:
                    await ma.seek_relative(ui.seek_step_s * 1000)
                case Action.RECONNECT:
                    ma.reconnect_now()
                    ha.reconnect_now()
                case Action.ENTITY_RUN:
                    entity = s.selected_entity()
                    if entity is not None:
                        await ha.activate(entity)
                case Action.ENTITY_PREV | Action.ENTITY_NEXT | Action.ENTITY_UP | Action.ENTITY_DOWN:
                    self._move_selection(action)
                case Action.PAGE_PREV | Action.PAGE_NEXT:
                    self._change_page(1 if action is Action.PAGE_NEXT else -1)
        except Exception:  # noqa: BLE001 - a failed command must not take the app down
            logger.exception("Action %s failed", action.value)

    def _move_selection(self, action: Action) -> None:
        s = self.state
        n = len(s.ha_entities)
        if n == 0:
            return
        i = s.ha_selected
        if action is Action.ENTITY_NEXT:
            i = (i + 1) % n
        elif action is Action.ENTITY_PREV:
            i = (i - 1) % n
        else:
            # up/down move a row within the 3x3 page
            page_start = s.ha_page * HA_PAGE_SIZE
            page_len = min(HA_PAGE_SIZE, n - page_start)
            local = i - page_start
            local = local + HA_COLUMNS if action is Action.ENTITY_DOWN else local - HA_COLUMNS
            if not 0 <= local < page_len:
                return
            i = page_start + local
        s.update(ha_selected=i)

    def _change_page(self, step: int) -> None:
        s = self.state
        pages = s.ha_pages
        if pages <= 1:
            return
        page = (s.ha_page + step) % pages
        local = s.ha_selected % HA_PAGE_SIZE
        s.update(ha_selected=min(page * HA_PAGE_SIZE + local, len(s.ha_entities) - 1))


# ---------------------------------------------------------------------------
# config error screen


async def show_config_error(display: Display, error: ConfigError, windowed: bool) -> None:
    """Show the error until Esc (or 60 s), then exit."""
    display.show(Renderer().render_config_error(error.field, error.message))
    done = asyncio.Event()

    def on_key(event: KeyEvent) -> None:
        if event.key in ("KEY_ESC", "KEY_ENTER", "KEY_5"):
            done.set()

    if isinstance(display, PygameDisplay):
        task = asyncio.create_task(display.run_events(lambda k, _c: on_key(KeyEvent(k)), done.set))
    elif not windowed:
        task = asyncio.create_task(EvdevKeyboard(on_key).run())
    else:  # pragma: no cover
        task = None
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
    from .mock import MockHA, MockSendspin

    out_dir.mkdir(parents=True, exist_ok=True)
    renderer = Renderer(ha_enabled=True)
    wall = time.strptime("2026-12-09 21:42", "%Y-%m-%d %H:%M")
    written: list[Path] = []

    def base() -> AppState:
        s = AppState()
        s.update(wifi=True, battery_pct=72, headphones=True, ha_status="connected")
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
    MockHA(s)
    s.update(view="ha", ha_selected=2)
    s.ha_pending["light.kitchen"] = time.monotonic()
    shot("07_home_assistant", s)

    s = base()
    MockHA(s)
    s.update(view="ha", ha_selected=9)
    shot("08_home_assistant_p2", s)

    s = base()
    s.update(view="ha", ha_status="auth_failed")
    shot("09_ha_token_rejected", s)

    s = base()
    MockSendspin(s).load_static(0)
    s.update(help_open=True)
    shot("10_help_now", s)

    s = base()
    s.update(help_open=True, view="ha")
    shot("11_help_ha", s)

    s = base()
    s.update(ma_status="offline")
    shot("13_offline", s)

    img = renderer.render_config_error("home_assistant.entities[2].icon", "UNKNOWN ICON", wall=wall)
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
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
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
