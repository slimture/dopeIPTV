#!/bin/sh
# Builds and tests the library for systems other than the computer's own. Described in
# docs/plattformar.md. Does not touch the computer's own Rust: everything ends up in target/verktyg.
#
#   ./plattformar.sh verktyg          fetch compiler, targets and libraries (once)
#   ./plattformar.sh bygg [TARGET...] build the library, ready to use
#   ./plattformar.sh kolla            compile for Apple and Android without linking
#   ./plattformar.sh windows [-v]     all tests under wine
#   ./plattformar.sh arm [-v]         all tests for aarch64 under qemu
set -e
cd "$(dirname "$0")"
here=$PWD
tools=$here/target/verktyg
version=1.98.0
windows="x86_64-pc-windows-gnullvm aarch64-pc-windows-gnullvm"
arm=aarch64-unknown-linux-gnu
others="aarch64-apple-darwin x86_64-apple-darwin aarch64-apple-ios aarch64-apple-ios-sim aarch64-apple-tvos
aarch64-apple-tvos-sim aarch64-linux-android armv7-linux-androideabi x86_64-linux-android x86_64-pc-windows-msvc aarch64-pc-windows-msvc"

export RUSTUP_HOME="$tools/rustup" CARGO_HOME="$tools/cargo" RUSTUP_TOOLCHAIN=$version
static="-C link-self-contained=yes -C target-feature=+crt-static"
export CARGO_TARGET_X86_64_PC_WINDOWS_GNULLVM_LINKER=rust-lld CARGO_TARGET_X86_64_PC_WINDOWS_GNULLVM_RUSTFLAGS="$static"
export CARGO_TARGET_AARCH64_PC_WINDOWS_GNULLVM_LINKER=rust-lld CARGO_TARGET_AARCH64_PC_WINDOWS_GNULLVM_RUSTFLAGS="$static"
export CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_LINKER="$here/tests/ombud/lank-arm.sh"

tools() {
    mkdir -p "$tools/hamtat"
    rustup set auto-self-update disable
    rustup toolchain install $version --profile minimal --no-self-update
    # shellcheck disable=SC2086
    rustup target add $windows $others $arm
    # The small part of mingw-w64 needed for linking, which Rust itself distributes.
    for target in $windows; do
        name=rust-mingw-$version-$target
        curl -sfL "https://static.rust-lang.org/dist/$name.tar.xz" | tar xJ -C "$tools/hamtat"
        cp -r "$tools/hamtat/$name/rust-mingw/lib/." "$(rustc --print sysroot)/lib/"
    done
    python3 "$here/tests/ombud/hamta-arm.py" "$tools/arm"
}

build() {
    for target in "$@"; do
        cargo build --release --lib --no-default-features --target "$target"
        find "target/$target/release" -maxdepth 1 -name '*dopeplayer.*' ! -name '*.d' -exec ls -l {} +
    done
}

case $1 in
verktyg) tools ;;
bygg)
    shift
    # shellcheck disable=SC2086
    [ $# -gt 0 ] || set -- $windows $arm
    build "$@"
    ;;
kolla)
    for target in $windows $arm $others; do
        # H.264 has no SIMD there, so the helpers for it are left over.
        case $target in armv7*) export RUSTFLAGS="-A dead-code -A unused-imports" ;; *) export RUSTFLAGS="-D warnings" ;; esac
        cargo check -q --lib --no-default-features --target "$target" && echo "$target: kompilerar"
    done
    ;;
windows)
    export WINEPREFIX="$tools/wine" WINEDEBUG=-all WINEDLLOVERRIDES="mscoree,mshtml,winemenubuilder.exe="
    mkdir -p "$tools/ombud"
    # Wine only asks for TLS 1.3 when GnuTLS itself may choose, which a file of our own gives.
    : >"$tools/gnutls"
    export GNUTLS_SYSTEM_PRIORITY_FILE="$tools/gnutls"
    rustc --edition 2024 --target x86_64-pc-windows-gnullvm -C linker=rust-lld -C link-self-contained=yes \
        -C target-feature=+crt-static -O tests/ombud/ombud.rs -o "$tools/ombud/ffmpeg.exe"
    for name in ffprobe openssl python3 cc vpxdec aomenc aomdec dav1d rav1e SvtAv1EncApp kor; do ln -f "$tools/ombud/ffmpeg.exe" "$tools/ombud/$name.exe"; done
    export WINEPATH="Z:$tools/ombud"
    # Direct3D and the windows need a screen: one of our own that is not seen, drawn by the processor.
    if command -v Xvnc >/dev/null; then
        export __GLX_VENDOR_LIBRARY_NAME=mesa __EGL_VENDOR_LIBRARY_FILENAMES=/usr/share/glvnd/egl_vendor.d/50_mesa.json LIBGL_ALWAYS_SOFTWARE=1
        export DISPLAY=:$((RANDOM % 200 + 100))
        Xvnc "$DISPLAY" -SecurityTypes None -localhost -rfbport $((RANDOM % 2000 + 20000)) -geometry 1280x720 -depth 24 >/dev/null 2>&1 &
        screen=$!
        trap 'kill $screen' EXIT
        sleep 1
    else
        echo "Xvnc saknas: proven av Direct3D faller"
    fi
    PROVA_TRADAR=4 PROVA_MED=wine PROVA_FLAGGOR="--no-default-features --target x86_64-pc-windows-gnullvm" \
        python3 tests/ombud/ombud.py ./prova.sh "$2"
    ;;
arm)
    # With more pace tests at the same time the emulated computer cannot keep up.
    PROVA_TRADAR=2 PROVA_LANGSAM=10 PROVA_MED="qemu-aarch64 -L $tools/arm" PROVA_FLAGGOR="--no-default-features --target $arm" ./prova.sh "$2"
    ;;
*) sed -n '2,/^set/s/^# \{0,1\}//p' "$0" ;;
esac
