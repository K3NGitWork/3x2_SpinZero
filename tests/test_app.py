"""End to end: the app in mock mode, driven by simulated key presses."""

import asyncio
from pathlib import Path

from spinzero.config import parse_config
from spinzero.display import ImageDisplay
from spinzero.input import KeyEvent
from spinzero.main import App, render_screenshots


def _press(app: App, *keys: str) -> None:
    for key in keys:
        app.on_key(KeyEvent(key))


async def _run(script):
    cfg = parse_config({"ui": {"dim_after_s": 0}, "logging": {"file": None}})
    display = ImageDisplay()
    app = App(cfg, display, mock=True)
    runner = asyncio.create_task(app.run())
    await asyncio.sleep(0.05)
    app.sendspin._delay = 0  # noqa: SLF001
    await script(app)
    app.stop()
    await asyncio.wait_for(runner, 5)
    return app, display


def test_mock_session():
    async def script(app: App):
        await asyncio.sleep(1.7)  # mock connects after 1.5 s
        s = app.state
        assert s.ma_status == "connected" and s.playback == "playing"
        _press(app, "KEY_5")
        await asyncio.sleep(0.05)
        assert s.playback == "paused"
        _press(app, "KEY_8", "KEY_8")
        await asyncio.sleep(0.05)
        assert s.volume == 70
        _press(app, "KEY_6")
        await asyncio.sleep(0.05)
        assert s.title == "Slow Motion"

    app, display = asyncio.run(_run(script))
    assert display.frame is not None and display.frame.size == (320, 170)
    assert app.ui.frames_pushed > 3


def test_short_esc_on_now_playing_only_hints_and_held_esc_quits():
    from spinzero.input import ESC_HOLD

    async def script(app: App):
        _press(app, "KEY_ESC")
        await asyncio.sleep(0.05)
        assert not app._stop.is_set()  # noqa: SLF001
        assert app.state.toast == "Hold Esc to quit"
        app.state.update(view="queue")
        _press(app, ESC_HOLD)  # quits from any screen
        await asyncio.wait_for(app._stop.wait(), 1)  # noqa: SLF001

    asyncio.run(_run(script))


def test_keyboard_turns_a_held_esc_into_one_quit_event():
    from spinzero.input import ESC_HOLD, EvdevKeyboard

    async def go():
        got = []
        kb = EvdevKeyboard(lambda e: got.append(e.key))
        kb._handle("KEY_ESC", 1)  # noqa: SLF001
        kb._handle("KEY_ESC", 0)  # noqa: SLF001 - short press: Esc on release
        kb._handle("KEY_ESC", 1)  # noqa: SLF001
        await asyncio.sleep(0.7)
        kb._handle("KEY_ESC", 2)  # noqa: SLF001 - auto-repeat changes nothing
        kb._handle("KEY_ESC", 0)  # noqa: SLF001 - release after the hold sends nothing
        return got

    assert asyncio.run(go()) == ["KEY_ESC", ESC_HOLD]


def test_screenshots(tmp_path: Path):
    paths = asyncio.run(render_screenshots(tmp_path))
    assert len(paths) == 37
    assert all(p.stat().st_size > 1000 for p in paths)


def test_esc_on_pairing_cancels_instead_of_quitting():
    async def script(app: App):
        app.state.update(ma_status="pairing", pairing_code="4821")
        _press(app, "KEY_ESC")
        await asyncio.sleep(0.05)
        assert not app._stop.is_set()  # noqa: SLF001
        assert app.state.pairing_code is None and app.state.ma_status == "waiting"

    asyncio.run(_run(script))


def test_crashed_task_restarts_then_app_stops_after_three(monkeypatch):
    import spinzero.main as main_mod

    monkeypatch.setattr(main_mod, "RESTART_DELAY_S", 0.01)
    runs = 0

    async def flaky():
        nonlocal runs
        runs += 1
        raise RuntimeError("boom")

    async def go():
        cfg = parse_config({"ui": {"dim_after_s": 0}, "logging": {"file": None}})
        app = App(cfg, ImageDisplay(), mock=True)
        await asyncio.wait_for(app.run([("flaky", flaky)]), 5)
        return app

    app = asyncio.run(go())
    assert runs == 3
    assert app._stop.is_set()  # noqa: SLF001


def test_shutdown_fits_the_budget():
    import time

    async def script(app: App):
        await asyncio.sleep(0.1)

    start = time.monotonic()
    asyncio.run(_run(script))
    assert time.monotonic() - start < 0.1 + 2.0 + 0.5


def test_platter_spins_up_with_the_arm():
    import time as _t

    from spinzero.mock import MockSendspin
    from spinzero.state import AppState
    from spinzero.ui import ARM_FRAMES, SPIN_RPM, Renderer

    s = AppState()
    MockSendspin(s).load_static(0, playing=True)
    r = Renderer()
    wall = _t.localtime()
    t, angles = 0.0, []
    for _ in range(ARM_FRAMES + 10):
        r.render(s, now=t, wall=wall)
        angles.append(r._anim.spin_deg)  # noqa: SLF001
        t += 0.05
    steps = [(b - a) % 360 for a, b in zip(angles, angles[1:])]
    assert steps[0] < steps[ARM_FRAMES // 2] < steps[-1]  # accelerates while the arm moves in
    assert abs(steps[-1] - SPIN_RPM * 6 * 0.05) < 0.01  # then full speed
    s.update(playback="paused")
    for _ in range(ARM_FRAMES + 2):
        r.render(s, now=t, wall=wall)
        t += 0.05
    before = r._anim.spin_deg  # noqa: SLF001
    r.render(s, now=t + 1, wall=wall)
    assert r._anim.spin_deg == before  # stopped once the arm is parked  # noqa: SLF001


def test_login_screen_typing_and_submit():
    async def script(app: App):
        await asyncio.sleep(0.05)
        s = app.state
        s.update(api_status="login")
        assert s.login_open
        _press(app, "KEY_S", "KEY_E", "KEY_B", "KEY_ENTER")
        assert s.login.username == "seb" and s.login.focus == 2
        app.on_key(KeyEvent("KEY_P", shift=True))
        _press(app, "KEY_1", "KEY_BACKSPACE", "KEY_W")
        assert s.login.password == "Pw"
        submitted = []
        app.remote.submit_login = lambda *a: submitted.append(a)
        _press(app, "KEY_ENTER")
        assert submitted == [("", "seb", "Pw")]
        _press(app, "KEY_ESC")
        assert not s.login_open and not app._stop.is_set()  # noqa: SLF001

    asyncio.run(_run(script))


def test_login_enter_jumps_to_the_empty_field():
    async def script(app: App):
        await asyncio.sleep(0.05)
        s = app.state
        s.update(api_status="login")
        _press(app, "KEY_ENTER")
        assert s.login.focus == 1  # username still empty
        _press(app, "KEY_TAB")
        assert s.login.focus == 2
        _press(app, "KEY_TAB")
        assert s.login.focus == 1  # server row hidden: wraps past it

    asyncio.run(_run(script))


def test_mock_api_connects():
    async def script(app: App):
        await asyncio.sleep(1.2)
        assert app.state.api_status == "connected"

    asyncio.run(_run(script))
