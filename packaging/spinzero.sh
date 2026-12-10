#!/bin/sh
# Launcher wrapper: run SpinZero with its bundled dependencies.
export PYTHONPATH="/usr/lib/spinzero/site:/usr/lib/spinzero${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONDONTWRITEBYTECODE=1
exec /usr/bin/python3 -m spinzero "$@"
