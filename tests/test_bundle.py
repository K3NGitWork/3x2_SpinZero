"""packaging/build_deb.sh leaves the MPRIS packages (and Unidecode, GPL-2.0+) out of the .deb.

SpinZero must run without them: import every SpinZero module with them blocked.
"""

import subprocess
import sys

LEFT_OUT = ("aiosendspin_mpris", "mpris_api", "unidecode")

SCRIPT = f"""
import importlib, pkgutil, sys, types
for name in {LEFT_OUT!r}:
    sys.modules[name] = None  # any import of it now raises ImportError
try:
    import sounddevice  # noqa: F401
except OSError:  # no PortAudio on this machine: a stand-in is enough to import
    stub = types.ModuleType("sounddevice")
    stub.__getattr__ = lambda name: type(name, (), {{}})  # any name it asks for
    sys.modules["sounddevice"] = stub
import spinzero
for mod in pkgutil.walk_packages(spinzero.__path__, "spinzero."):
    if not mod.name.endswith("__main__"):  # that one starts the app
        importlib.import_module(mod.name)
import spinzero.sendspin_client, sendspin.audio_connector  # noqa: F401, E401
print("ok")
"""


def test_spinzero_runs_without_the_left_out_packages():
    result = subprocess.run([sys.executable, "-c", SCRIPT], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().endswith("ok")


def test_build_script_leaves_them_out():
    from pathlib import Path

    script = (Path(__file__).resolve().parent.parent / "packaging" / "build_deb.sh").read_text()
    for name in LEFT_OUT:
        assert name in script
