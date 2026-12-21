#!/usr/bin/env bash
# Build spinzero_<version>_arm64.deb for the CardputerZero (Debian Trixie, Python 3.13).
#
# Works on any machine: dependencies are fetched as prebuilt aarch64 wheels,
# so it does not need to run on the device. Output goes to dist/.
set -euo pipefail

cd "$(dirname "$0")/.."
VERSION="$(python3 -c 'import re,sys;print(re.search(r"__version__ = \"(.+)\"", open("spinzero/__init__.py").read())[1])')"
ARCH="${ARCH:-arm64}"
PYVER="${PYVER:-3.13}"
PLATFORM="${PLATFORM:-manylinux_2_28_aarch64}"
PURE_SDISTS="mpris-api==1.3.0 tunit==1.7.2"
STAGE="build/deb/spinzero_${VERSION}_${ARCH}"

rm -rf "$STAGE"
mkdir -p "$STAGE/DEBIAN" "$STAGE/usr/lib/spinzero/site" "$STAGE/usr/bin" \
         "$STAGE/usr/share/APPLaunch/applications" "$STAGE/usr/share/APPLaunch/share/images" \
         "$STAGE/usr/share/doc/spinzero"

# A few pure-Python dependencies ship only as source; build them into
# platform-independent wheels first so the cross-platform install can use them.
WHEELS="build/wheels"
mkdir -p "$WHEELS"
python3 -m pip wheel --quiet --no-deps -w "$WHEELS" $PURE_SDISTS

echo "==> Fetching dependencies for $PLATFORM / Python $PYVER"
python3 -m pip install --quiet --no-compile --target "$STAGE/usr/lib/spinzero/site" \
    --find-links "$WHEELS" \
    --platform "$PLATFORM" --platform manylinux_2_17_aarch64 --platform linux_aarch64 \
    --implementation cp --python-version "$PYVER" --only-binary=:all: \
    -r packaging/bundle-requirements.txt
# The launcher draws the UI; the TUI-only extras of the sendspin CLI are not needed at runtime.
rm -rf "$STAGE/usr/lib/spinzero/site/bin"
# Desktop media controls (MPRIS): only the sendspin CLI daemon and TUI load them, never
# SpinZero. Leaving them out also leaves out Unidecode (GPL-2.0+), which mpris-api needs.
# tests/test_bundle.py fails if SpinZero ever starts importing any of these.
for pkg in aiosendspin_mpris mpris_api unidecode; do
    rm -rf "$STAGE/usr/lib/spinzero/site/$pkg"
    find "$STAGE/usr/lib/spinzero/site" -maxdepth 1 -iname "${pkg}-*.dist-info" -exec rm -rf {} +
done

echo "==> Copying app"
cp -r spinzero "$STAGE/usr/lib/spinzero/"
find "$STAGE/usr/lib/spinzero" -name '__pycache__' -prune -exec rm -rf {} +
install -m 0755 packaging/spinzero.sh "$STAGE/usr/bin/spinzero"
install -m 0644 packaging/spinzero.desktop "$STAGE/usr/share/APPLaunch/applications/spinzero.desktop"
# APPLaunch resolves Icon= relative to /usr/share/APPLaunch; stock apps use 100x100 RGBA PNGs there.
install -m 0644 spinzero/assets/launcher_icon.png "$STAGE/usr/share/APPLaunch/share/images/spinzero.png"
install -m 0644 spinzero/config.example.yaml "$STAGE/usr/share/doc/spinzero/config.example.yaml"
install -m 0644 LICENSE "$STAGE/usr/share/doc/spinzero/copyright"

SIZE_KB="$(du -sk "$STAGE/usr" | cut -f1)"
cat > "$STAGE/DEBIAN/control" <<CONTROL
Package: spinzero
Version: ${VERSION}
Architecture: ${ARCH}
Maintainer: K3NGitWork <noreply@github.com>
Installed-Size: ${SIZE_KB}
Depends: python3 (>= 3.12), python3-evdev, python3-yaml, libportaudio2, pipewire-alsa | libasound2-plugins, fonts-jetbrains-mono, fonts-dejavu-core
Recommends: pipewire-pulse | pulseaudio
Section: sound
Priority: optional
Homepage: https://github.com/K3NGitWork/3x2_SpinZero
Description: Music Assistant speaker and remote for the CardputerZero
 SpinZero turns the M5Stack CardputerZero into a Sendspin player for Music
 Assistant (in sync with your other players and groups, track info, artwork, controls) and a
 pocket remote for every player and group: library, search, queue, players and sound.
CONTROL

install -m 0755 packaging/postinst "$STAGE/DEBIAN/postinst"
cat > "$STAGE/DEBIAN/prerm" <<'PRERM'
#!/bin/sh
set -e
find /usr/lib/spinzero -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
exit 0
PRERM
chmod 0755 "$STAGE/DEBIAN/postinst" "$STAGE/DEBIAN/prerm"

mkdir -p dist
dpkg-deb --root-owner-group --build "$STAGE" "dist/spinzero_${VERSION}_${ARCH}.deb"
echo "==> dist/spinzero_${VERSION}_${ARCH}.deb"
