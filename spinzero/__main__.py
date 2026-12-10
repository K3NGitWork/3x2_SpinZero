import sys

# Put the boot splash on the panel before the slow imports start.
# Only the framebuffer build draws it; the desktop and headless modes skip it.
if not {"--windowed", "--screenshot", "--help", "-h", "--version"} & set(sys.argv[1:]):
    from . import splash

    fb = sys.argv[sys.argv.index("--fb") + 1] if "--fb" in sys.argv[1:-1] else "/dev/fb0"
    splash.start(fb)

from .main import main  # noqa: E402

sys.exit(main())
