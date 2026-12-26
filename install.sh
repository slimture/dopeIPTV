#!/usr/bin/env bash
# dopeIPTV installer: install what it needs from the distro we're on, build
# the app's own player (player/) and install the app with pipx.
#
#   DOPEPLAYER_DIR=FOLDER   a player already built (packaging/own_player.py),
#                           instead of building it here
set -euo pipefail
cd "$(dirname "$0")"

msg() { printf '\033[1;36m==>\033[0m %s\n' "$1"; }
err() { printf '\033[1;31mError:\033[0m %s\n' "$1" >&2; exit 1; }

if [ -n "${DOPEPLAYER_DIR:-}" ]; then
    for f in libdopeplayer.so dopeplayer.py; do
        [ -f "$DOPEPLAYER_DIR/$f" ] || err "DOPEPLAYER_DIR=$DOPEPLAYER_DIR: no $f there"
    done
fi

# gcc links the player; curl fetches the Rust it is built with.
if command -v apt-get >/dev/null 2>&1; then
    msg "Detected apt (Debian/Ubuntu)"
    sudo apt-get update
    sudo apt-get install -y python3 python3-pip pipx gcc libc6-dev curl
elif command -v dnf >/dev/null 2>&1; then
    msg "Detected dnf (Fedora)"
    sudo dnf install -y python3 python3-pip pipx gcc curl
elif command -v pacman >/dev/null 2>&1; then
    msg "Detected pacman (Arch)"
    sudo pacman -S --needed python python-pipx gcc curl
elif command -v zypper >/dev/null 2>&1; then
    msg "Detected zypper (openSUSE)"
    sudo zypper install -y python3 python3-pipx gcc curl
else
    err "No supported package manager found (apt/dnf/pacman/zypper). Install pipx and Rust (https://rustup.rs), then run: pipx install ."
fi

if [ -z "${DOPEPLAYER_DIR:-}" ]; then
    msg "Building the app's own player (a few minutes)"
    built="$(mktemp -d)"
    trap 'rm -rf "$built"' EXIT
    python3 packaging/own_player.py build "$built" --any-glibc
    DOPEPLAYER_DIR="$(echo "$built"/*)"
fi
export DOPEPLAYER_DIR="$(realpath "$DOPEPLAYER_DIR")"

msg "Installing dopeIPTV with pipx"
pipx ensurepath
pipx install --force .

msg "Adding the desktop entry"
mkdir -p ~/.local/share/applications
cp dopeiptv.desktop ~/.local/share/applications/
command -v update-desktop-database >/dev/null 2>&1 \
    && update-desktop-database ~/.local/share/applications || true

msg "Done. Launch it with:  dopeiptv"
