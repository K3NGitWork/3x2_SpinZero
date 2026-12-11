#!/usr/bin/env bash
# Install SpinZero on a CardputerZero straight from this checkout.
#
#   ./install.sh            build the .deb here (needs network) and install it
#   ./install.sh some.deb   install a .deb you already have
#
# Run it on the device as the normal user (pi); it asks for sudo.
set -euo pipefail
cd "$(dirname "$0")"

if [ "$(uname -m)" != "aarch64" ]; then
    echo "This installs on the CardputerZero (aarch64). Use packaging/build_deb.sh to build elsewhere." >&2
    exit 1
fi

DEB="${1:-}"
if [ -z "$DEB" ]; then
    # Fetching ~200 MB of wheels needs more RAM than the CardputerZero has
    # (it runs out and reboots). Build on a computer instead (docs/DEPLOY.md).
    MEM_MB="$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)"
    if [ "$MEM_MB" -lt 1500 ] && [ "${SPINZERO_BUILD_HERE:-}" != "1" ]; then
        echo "Only ${MEM_MB} MB RAM: building here would run out of memory." >&2
        echo "Build the .deb on a computer (packaging/build_deb.sh), copy it over, then run: ./install.sh spinzero_<version>_arm64.deb" >&2
        echo "(Set SPINZERO_BUILD_HERE=1 to try anyway.)" >&2
        exit 1
    fi
    packaging/build_deb.sh
    DEB="$(ls -t dist/spinzero_*_arm64.deb | head -n1)"
fi

sudo apt-get install -y "./${DEB#./}"

# The app reads the keyboard and draws on the framebuffer as the logged-in user.
for group in input video audio; do
    if ! id -nG "$USER" | grep -qw "$group"; then
        sudo usermod -aG "$group" "$USER"
        echo "Added $USER to $group (log out and back in, or reboot)."
    fi
done

CONFIG="$HOME/.config/SpinZero/config.yaml"
if [ ! -f "$CONFIG" ]; then
    mkdir -p "$(dirname "$CONFIG")"
    install -m 0600 /usr/share/doc/spinzero/config.example.yaml "$CONFIG"
    echo "Created $CONFIG. Open SpinZero to log in to Music Assistant, or set the login there."
fi

echo "Done. SpinZero is in the launcher. Try it without servers: spinzero --mock"
