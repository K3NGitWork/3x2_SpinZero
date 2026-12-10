import time

from spinzero import splash


def test_splash_plays_into_a_framebuffer_file(tmp_path, monkeypatch):
    fb = tmp_path / "fb0"
    fb.write_bytes(bytes(splash.FRAME_BYTES))
    monkeypatch.setattr(splash, "_thread", None)
    splash._stop.clear()  # noqa: SLF001
    assert splash.start(str(fb))
    time.sleep(0.2)
    splash.stop()
    data = fb.read_bytes()
    assert len(data) == splash.FRAME_BYTES and any(data)


def test_splash_without_a_framebuffer_does_nothing(monkeypatch):
    monkeypatch.setattr(splash, "_thread", None)
    assert not splash.start("/nonexistent/fb9")


def test_splash_shows_the_current_version():
    # The version is baked into splash.bin; re-render it after a version bump:
    #   python tools/render_splash.py
    from spinzero import __version__

    assert splash.SPLASH_VERSION_FILE.read_text().strip() == __version__
