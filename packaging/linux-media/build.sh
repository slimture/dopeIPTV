#!/usr/bin/env bash
# The Linux packages' own mpv and FFmpeg (the AppImage and the .deb).
#
#   packaging/linux-media/build.sh PREFIX WORK
#
# Current releases of FFmpeg, dav1d, libplacebo and mpv, built on the oldest
# system the packages run on (Ubuntu 22.04 for x86_64; release.yml says why),
# so they are as new as a current distribution's and still start on Ubuntu
# 22.04 and Debian 12. They link that system's libraries - libva among them,
# the oldest the packages meet - so the host's own libva, and with it the
# host's GPU driver (dopeiptv/core/host_libs.py), always loads under them:
# hardware decoding, issue #56.
#
# Every source is the one packaging/build-inputs.json names - a tarball by
# its SHA-256 (tools/build_inputs.py fetch), a tree by its tag's commit
# (verify-git) - and the build's own tools come from
# packaging/requirements-media.txt (exact versions and hashes). What it
# builds against is packaging/linux-media/deps.txt, installed beforehand.
#
# Installs into PREFIX (lib/libmpv.so.2, lib/libav*, bin/ffmpeg) with run
# paths of $ORIGIN, so the libraries find each other in the bundle as here,
# then checks what the packages rely on: the hardware decoders, the
# decoders and protocols the app uses, and no libva but this system's.
# WORK holds the sources and the build; PREFIX is what dopeiptv.spec bundles
# (DOPEIPTV_LIBMPV_DIR=PREFIX/lib, DOPEIPTV_FFMPEG=PREFIX/bin/ffmpeg).
set -euo pipefail

if [ "$#" -ne 2 ]; then
  echo "usage: $0 PREFIX WORK" >&2
  exit 2
fi
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
mkdir -p "$1" "$2"
PREFIX=$(cd "$1" && pwd)
WORK=$(cd "$2" && pwd)
PINS="$ROOT/tools/build_inputs.py"
JOBS=$(nproc)

say() { printf '\n=== %s\n' "$*"; }

# A git pin's url and tag from packaging/build-inputs.json (mpv lists several
# tags: the newest is the one built here).
pin() {
  python3 -I - "$ROOT/packaging/build-inputs.json" "$1" "$2" <<'PY'
import json, sys
entry = json.load(open(sys.argv[1], encoding="utf-8"))["git"][sys.argv[2]]
if sys.argv[3] == "url":
    print(entry["url"])
else:
    tags = entry.get("tags") or {entry["tag"]: entry["commit"]}
    def key(t):
        return [int(p) if p.isdigit() else p for p in t.lstrip("vn").replace("-", ".").split(".")]
    print(sorted(tags, key=key)[-1])
PY
}

clone() {   # name folder [extra git clone options]
  local name=$1 dir=$2 tag url
  shift 2
  tag=$(pin "$name" tag)
  url=$(pin "$name" url)
  rm -rf "$dir"
  git -c advice.detachedHead=false clone --quiet --depth 1 --branch "$tag" "$@" "$url" "$dir"
  python3 -I "$PINS" verify-git "$name" "$dir" --tag "$tag"
}

say "build tools (packaging/requirements-media.txt)"
python3 -m venv "$WORK/venv"
"$WORK/venv/bin/python" -m pip install --quiet --disable-pip-version-check \
  --no-deps --require-hashes -r "$ROOT/packaging/requirements-media.txt"
export PATH="$WORK/venv/bin:$PATH"
meson --version
ninja --version

say "sources (packaging/build-inputs.json)"
python3 -I "$PINS" fetch ffmpeg-source "$WORK/ffmpeg.tar.xz"
python3 -I "$PINS" fetch dav1d-source "$WORK/dav1d.tar.xz"
python3 -I "$PINS" fetch libdrm-source "$WORK/libdrm.tar.xz"
rm -rf "$WORK/ffmpeg" "$WORK/dav1d" "$WORK/libdrm"
mkdir -p "$WORK/ffmpeg" "$WORK/dav1d" "$WORK/libdrm"
tar -xJf "$WORK/ffmpeg.tar.xz" -C "$WORK/ffmpeg" --strip-components=1
tar -xJf "$WORK/dav1d.tar.xz" -C "$WORK/dav1d" --strip-components=1
tar -xJf "$WORK/libdrm.tar.xz" -C "$WORK/libdrm" --strip-components=1
clone nv-codec-headers "$WORK/nv-codec-headers"
# libplacebo's submodules come at the commits its tag names (verified above
# through the tag's own commit).
clone libplacebo "$WORK/libplacebo" --recurse-submodules --shallow-submodules
clone mpv "$WORK/mpv"

export PKG_CONFIG_PATH="$PREFIX/lib/pkgconfig:$PREFIX/share/pkgconfig"
export LD_LIBRARY_PATH="$PREFIX/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export CFLAGS="-O2 -fstack-protector-strong -D_FORTIFY_SOURCE=2"
export LDFLAGS="-Wl,-z,relro -Wl,-z,now"
SYSTEM_LIBVA=$(pkg-config --modversion libva)

say "nv-codec-headers (NVIDIA's decoder, headers alone)"
make -C "$WORK/nv-codec-headers" PREFIX="$PREFIX" install >/dev/null

say "dav1d"
meson setup "$WORK/dav1d/build" "$WORK/dav1d" --prefix="$PREFIX" --libdir=lib \
  --buildtype=release --default-library=shared \
  -Denable_tools=false -Denable_tests=false -Denable_examples=false
ninja -C "$WORK/dav1d/build" install >/dev/null

say "FFmpeg"
(
  cd "$WORK/ffmpeg"
  # GPL for x264 (a cast's H.264), version 3 for nothing it adds but leave
  # room; GnuTLS for https, as Ubuntu's FFmpeg. No Vulkan: 22.04's headers
  # are older than FFmpeg's Vulkan decoders ask, and nothing here draws with
  # it. No ffplay: the app plays through libmpv.
  ./configure --prefix="$PREFIX" --libdir="$PREFIX/lib" \
    --enable-shared --disable-static --enable-pic \
    --enable-gpl --enable-version3 \
    --disable-doc --disable-debug --disable-ffplay \
    --enable-gnutls --enable-libxml2 --enable-libsrt --enable-zlib \
    --enable-libdav1d --enable-libzvbi --enable-libx264 \
    --enable-libass --enable-libfreetype --enable-libfribidi \
    --enable-libharfbuzz --enable-libfontconfig \
    --enable-vaapi --enable-vdpau --enable-libdrm \
    --enable-ffnvcodec --enable-nvdec --enable-cuvid \
    --disable-vulkan \
    --extra-cflags="$CFLAGS" --extra-ldflags="$LDFLAGS" \
    > "$WORK/ffmpeg-configure.log" || { tail -40 ffbuild/config.log; exit 1; }
  make -j"$JOBS" >/dev/null
  make install >/dev/null
)

say "libplacebo"
meson setup "$WORK/libplacebo/build" "$WORK/libplacebo" --prefix="$PREFIX" --libdir=lib \
  --buildtype=release --default-library=shared \
  -Dvulkan=disabled -Dopengl=enabled -Dd3d11=disabled \
  -Dglslang=disabled -Dshaderc=disabled -Dlcms=enabled \
  -Ddovi=disabled -Dlibdovi=disabled -Dunwind=disabled -Dxxhash=disabled \
  -Ddemos=false -Dtests=false -Dbench=false -Dfuzz=false
ninja -C "$WORK/libplacebo/build" install >/dev/null

say "libdrm's headers (for mpv alone, never bundled)"
# mpv's zero-copy path - VA-API's frames handed to OpenGL as DMA-BUFs, no
# copy through memory (dmabuf-interop-gl) - and VA-API on a DRM render node
# need libdrm 2.4.114's headers; this system has 2.4.113. Built into a
# folder of their own, the library itself deleted: mpv takes only
# drm_fourcc.h from it (meson's partial_dependency), links no libdrm, and the
# host's libdrm is the one any process runs with.
DRM_HEADERS="$WORK/drm-headers"
rm -rf "$DRM_HEADERS"
meson setup "$WORK/libdrm/build" "$WORK/libdrm" --prefix="$DRM_HEADERS" --libdir=lib \
  --buildtype=release -Dintel=disabled -Dradeon=disabled -Damdgpu=disabled \
  -Dnouveau=disabled -Dvmwgfx=disabled -Domap=disabled -Dexynos=disabled \
  -Dfreedreno=disabled -Dtegra=disabled -Dvc4=disabled -Detnaviv=disabled \
  -Dcairo-tests=disabled -Dman-pages=disabled -Dvalgrind=disabled \
  -Dtests=false -Dudev=false >/dev/null
ninja -C "$WORK/libdrm/build" install >/dev/null
rm -f "$DRM_HEADERS"/lib/libdrm*.so*

say "mpv (libmpv alone)"
# VA-API on a DRM render node (the app hands mpv its GPU's node, so VA-API
# needs no X11 or Wayland of its own) asks upstream for the whole DRM output
# - libdisplay-info as well - though it uses neither: one line asks for
# libdrm's headers alone (packaging/linux-media/mpv-vaapi-drm.patch; the
# Flatpak takes the same patch).
git -C "$WORK/mpv" apply "$ROOT/packaging/linux-media/mpv-vaapi-drm.patch"
# Converted Swedish subtitles can carry an explicit RTL embedding.
# Keep mpv's local-change marker in its version for this source patch.
git -C "$WORK/mpv" apply "$ROOT/packaging/linux-media/mpv-swedish-subs.patch"
PKG_CONFIG_PATH="$PKG_CONFIG_PATH:$DRM_HEADERS/lib/pkgconfig" \
meson setup "$WORK/mpv/build" "$WORK/mpv" --prefix="$PREFIX" --libdir=lib \
  --buildtype=release --default-library=shared \
  -Dlibmpv=true -Dcplayer=false -Dtests=false -Dfuzzers=false \
  -Dmanpage-build=disabled -Dhtml-build=disabled -Dpdf-build=disabled \
  -Dlua=lua5.2 -Djavascript=disabled -Dlibarchive=disabled -Drubberband=disabled \
  -Dvulkan=disabled -Dshaderc=disabled -Dspirv-cross=disabled \
  -Dsdl2-audio=disabled -Dsdl2-video=disabled -Dsdl2-gamepad=disabled \
  -Djack=disabled -Dopenal=disabled \
  -Dgl=enabled -Degl=enabled -Dx11=enabled -Dlcms2=enabled -Dzimg=enabled \
  -Dvaapi=enabled -Dvaapi-x11=enabled -Dvaapi-drm=enabled -Dvdpau=enabled \
  -Dcuda-hwaccel=enabled -Dcuda-interop=enabled \
  -Dlibbluray=enabled -Ddvdnav=enabled -Dcdda=enabled -Duchardet=enabled \
  -Dlibavdevice=enabled -Dpulse=enabled -Dalsa=enabled
ninja -C "$WORK/mpv/build" install >/dev/null

say "run paths: the libraries find each other beside them"
for f in "$PREFIX"/lib/*.so*; do
  [ -L "$f" ] && continue
  patchelf --set-rpath '$ORIGIN' "$f"
done
patchelf --set-rpath '$ORIGIN:$ORIGIN/../lib' "$PREFIX/bin/ffmpeg"

say "checks"
# Each tool's whole output first, then looked through: "grep -q" stops at its
# first match and, under pipefail, the tool cut off would read as a failure -
# or a "not found" as none.
fail() { echo "::error::$*" >&2; exit 1; }
has() { printf '%s\n' "$1" | grep -E -- "$2" >/dev/null; }
LIBMPV="$PREFIX/lib/libmpv.so.2"
FF="$PREFIX/bin/ffmpeg"
[ -f "$LIBMPV" ] || fail "no libmpv.so.2 in $PREFIX/lib"
"$FF" -hide_banner -version | sed -n 1p
# Every library libmpv and ffmpeg need, found (this system's or ours).
for b in "$LIBMPV" "$FF"; do
  deps=$(ldd "$b")
  if has "$deps" "not found"; then
    printf '%s\n' "$deps" | grep "not found"
    fail "$(basename "$b") needs a library that is not here"
  fi
done
# Their libva is this system's: FFmpeg was built against the oldest libva
# the packages meet, and must ask nothing more of a host's.
[ "$(pkg-config --modversion libva)" = "$SYSTEM_LIBVA" ] || fail "libva changed during the build"
if ls "$PREFIX"/lib/libva*.so* >/dev/null 2>&1; then
  fail "a libva was built into PREFIX: the packages must take the host's"
fi
# The hardware decoders "On - safe" picks from.
hw=$("$FF" -hide_banner -hwaccels)
for h in vaapi vdpau cuda; do
  has "$hw" "^$h\$" || fail "ffmpeg has no $h"
done
# What the app reads and writes: AV1 through dav1d, teletext, H.264 for a
# cast, https, SRT, RTMP and multicast streams, HLS, DASH and MPEG-TS.
decoders=$("$FF" -hide_banner -decoders)
encoders=$("$FF" -hide_banner -encoders)
protocols=$("$FF" -hide_banner -protocols)
demuxers=$("$FF" -hide_banner -demuxers)
has "$decoders" " libdav1d " || fail "no libdav1d decoder"
has "$decoders" " libzvbi_teletextdec " || fail "no teletext decoder"
has "$encoders" " libx264 " || fail "no libx264 encoder"
for proto in https tls srt rtmp udp rtp; do
  has "$protocols" "^ *$proto\$" || fail "ffmpeg has no $proto protocol"
done
for demuxer in hls dash mpegts; do
  has "$demuxers" " $demuxer " || fail "no $demuxer demuxer"
done
# libmpv was built with the hardware decoding it offers - zero-copy's
# DMA-BUF interop and VA-API on a render node among it.
conf=$(cat "$WORK/mpv/build/config.h")
for sym in VAAPI VAAPI_DRM DMABUF_INTEROP_GL VDPAU CUDA_HWACCEL CUDA_INTEROP; do
  has "$conf" "#define HAVE_$sym 1" || fail "libmpv was built without $sym"
done
# ...and links no libdrm of its own: the headers were all it took.
needed=$(readelf -d "$LIBMPV")
if has "$needed" "libdrm"; then
  fail "libmpv links libdrm: it was to take its headers alone"
fi
if ls "$PREFIX"/lib/libdrm*.so* >/dev/null 2>&1; then
  fail "a libdrm was built into PREFIX: the packages must take the host's"
fi
echo "built: $(basename "$LIBMPV") (mpv $(sed -n 's/.*VERSION "\(.*\)".*/\1/p' "$WORK/mpv/build/common/version.h"), client API $(pkg-config --modversion mpv)), FFmpeg $("$FF" -hide_banner -version | sed -n '1s/ffmpeg version \([^ ]*\).*/\1/p'), against this system's libva (VA-API $SYSTEM_LIBVA)"
