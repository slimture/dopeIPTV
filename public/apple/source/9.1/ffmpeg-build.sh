#!/bin/sh
# Builds FFmpeg's decoders as one dynamic framework for every platform
# the apps and their tests run on, from FFmpeg's official source release:
#
#   Packages/DopePlayer/Frameworks/FFmpeg.xcframework
#
# The build is LGPL 2.1 or later: no --enable-gpl, --enable-nonfree or
# --enable-version3, no external libraries, no encoders, no muxers, no
# network. The conditions are in docs/third-party.md; the version, the
# checksum and the configure line below are recorded there, and a change
# here changes that file too.
#
#   tools/ffmpeg/build.sh            build what is missing
#   tools/ffmpeg/build.sh --force    build again from the source
#
# The output is not committed. FFMPEG_CACHE (default
# ~/Library/Caches/dopeiptv-ffmpeg) keeps the verified source and the
# built framework by version and by this script's checksum, so a second
# checkout, or a build after `git clean`, copies it instead of compiling.
set -eu

VERSION="9.1"
SHA256="1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433"
# FFmpeg's release signing key, "FFmpeg release signing key <ffmpeg-devel@ffmpeg.org>".
SIGNING_KEY="FCF986EA15E6E293A5644F10B4322F04D67658D8"
MIN_IOS="17.0"
MIN_TVOS="17.0"
MIN_MACOS="15.0"

DECODERS="mpeg1video mpeg2video mpegvideo mpeg4 msmpeg4v1 msmpeg4v2 msmpeg4v3 h263 \
wmv1 wmv2 wmv3 vc1 h264 hevc \
mp1float mp2float mp3float ac3 eac3 dca truehd mlp aac aac_latm opus flac \
pcm_s16le pcm_s16be pcm_s24le pcm_s24be pcm_s32le pcm_f32le pcm_u8 \
pcm_alaw pcm_mulaw pcm_bluray pcm_dvd"
DEMUXERS="mpegts mpegps matroska avi mov flv"
PARSERS="mpegvideo mpeg4video h263 vc1 h264 hevc mpegaudio ac3 dca mlp aac aac_latm opus flac"

# The same for every platform; only the compiler and its target differ.
configure_flags() {
  printf '%s ' \
    --disable-everything --disable-autodetect \
    --disable-programs --disable-doc --disable-debug \
    --disable-network --disable-avdevice --disable-avfilter \
    --disable-encoders --disable-muxers --disable-protocols \
    --disable-hwaccels --disable-indevs --disable-outdevs --disable-filters \
    --enable-static --disable-shared --enable-pic
  for name in $DECODERS; do printf '%s ' "--enable-decoder=$name"; done
  for name in $DEMUXERS; do printf '%s ' "--enable-demuxer=$name"; done
  for name in $PARSERS; do printf '%s ' "--enable-parser=$name"; done
}

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
OUTPUT="$ROOT/Packages/DopePlayer/Frameworks/FFmpeg.xcframework"
CACHE="${FFMPEG_CACHE:-$HOME/Library/Caches/dopeiptv-ffmpeg}"
RECIPE="$(shasum -a 256 "$0" | cut -c1-16)"
CACHED="$CACHE/built/$VERSION-$RECIPE/FFmpeg.xcframework"
WORK="${FFMPEG_WORK:-$ROOT/build/ffmpeg}"
TARBALL="$CACHE/ffmpeg-$VERSION.tar.xz"
SOURCE="$WORK/ffmpeg-$VERSION"
JOBS="$(sysctl -n hw.ncpu)"

if [ "${1:-}" = "--print-configure" ]; then
  configure_flags
  echo
  exit 0
fi
if [ "${1:-}" != "--force" ]; then
  if [ -d "$OUTPUT" ] && [ "$(cat "$OUTPUT/.recipe" 2>/dev/null)" = "$VERSION-$RECIPE" ]; then
    echo "FFmpeg $VERSION is built: $OUTPUT"
    exit 0
  fi
  if [ -d "$CACHED" ]; then
    rm -rf "$OUTPUT"
    mkdir -p "$(dirname "$OUTPUT")"
    cp -R "$CACHED" "$OUTPUT"
    echo "FFmpeg $VERSION copied from the cache: $OUTPUT"
    exit 0
  fi
fi

fetch() {
  mkdir -p "$CACHE"
  if [ ! -f "$TARBALL" ]; then
    curl -fsSL -o "$TARBALL.part" "https://ffmpeg.org/releases/ffmpeg-$VERSION.tar.xz"
    mv "$TARBALL.part" "$TARBALL"
  fi
  if [ "$(shasum -a 256 "$TARBALL" | cut -d' ' -f1)" != "$SHA256" ]; then
    echo "ffmpeg-$VERSION.tar.xz does not have the recorded checksum; removing it" >&2
    rm -f "$TARBALL"
    exit 1
  fi
  # The checksum above is what this repository vouches for; the
  # signature says the release came from FFmpeg, where gpg is at hand.
  if command -v gpg >/dev/null 2>&1; then
    keys="$(mktemp -d)"
    chmod 700 "$keys"
    curl -fsSL -o "$keys/release.asc" "https://ffmpeg.org/releases/ffmpeg-$VERSION.tar.xz.asc"
    curl -fsSL -o "$keys/ffmpeg-devel.asc" "https://ffmpeg.org/ffmpeg-devel.asc"
    gpg --homedir "$keys" --quiet --batch --import "$keys/ffmpeg-devel.asc" 2>/dev/null
    if ! gpg --homedir "$keys" --batch --status-fd 1 --verify "$keys/release.asc" "$TARBALL" \
      2>/dev/null | grep -q "VALIDSIG $SIGNING_KEY"; then
      echo "ffmpeg-$VERSION.tar.xz is not signed by FFmpeg's release key" >&2
      rm -rf "$keys"
      exit 1
    fi
    rm -rf "$keys"
    echo "Signature and checksum verified."
  else
    echo "Checksum verified (gpg not installed: signature not checked)."
  fi
}

# slice <name> <sdk> <clang target> <framework layout: flat|versioned>
slice() {
  name="$1" sdk="$2" target="$3" layout="$4"
  build="$WORK/$name"
  sysroot="$(xcrun --sdk "$sdk" --show-sdk-path)"
  rm -rf "$build"
  mkdir -p "$build/obj"
  # The prefix is a made-up one, and the install goes elsewhere: FFmpeg
  # keeps its configure line in the library, and this Mac's folders
  # have no place there.
  echo "Building $name ..."
  (
    cd "$build/obj"
    # shellcheck disable=SC2046
    "$SOURCE/configure" \
      --prefix=/ffmpeg \
      --enable-cross-compile --target-os=darwin --arch=arm64 \
      --cc="$(xcrun --sdk "$sdk" --find clang)" \
      --sysroot="$sysroot" \
      --extra-cflags="-target $target" \
      --extra-ldflags="-target $target" \
      $(configure_flags) >"$build/configure.log" 2>&1
    licence_check "$build/obj"
    make -j"$JOBS" >"$build/make.log" 2>&1
    make install DESTDIR="$build/install" >>"$build/make.log" 2>&1
  )

  if [ "$layout" = "versioned" ]; then
    framework="$build/FFmpeg.framework"
    content="$framework/Versions/A"
    resources="$content/Resources"
    mkdir -p "$content/Headers" "$content/Modules" "$resources"
    ln -s A "$framework/Versions/Current"
    for entry in FFmpeg Headers Modules Resources; do
      ln -s "Versions/Current/$entry" "$framework/$entry"
    done
  else
    framework="$build/FFmpeg.framework"
    content="$framework"
    resources="$framework"
    mkdir -p "$content/Headers" "$content/Modules"
  fi

  # One dynamic library out of FFmpeg's static ones, so the app links a
  # single framework that can be replaced as a whole.
  xcrun --sdk "$sdk" clang -dynamiclib -target "$target" -isysroot "$sysroot" \
    -install_name "@rpath/FFmpeg.framework/FFmpeg" \
    -Wl,-all_load \
    "$build/install/ffmpeg/lib/libavformat.a" "$build/install/ffmpeg/lib/libavcodec.a" \
    "$build/install/ffmpeg/lib/libavutil.a" "$build/install/ffmpeg/lib/libswresample.a" \
    "$build/install/ffmpeg/lib/libswscale.a" \
    -lm -lpthread -framework CoreFoundation \
    -Wl,-dead_strip_dylibs \
    -o "$content/FFmpeg"
  strip -x "$content/FFmpeg"

  headers "$build/install/ffmpeg/include" "$content/Headers"
  cat >"$content/Modules/module.modulemap" <<EOF
framework module FFmpeg {
  umbrella header "FFmpeg.h"
  export *
}
EOF
  platform="$(echo "$sdk" | sed 's/iphoneos/iPhoneOS/;s/iphonesimulator/iPhoneSimulator/;s/appletvos/AppleTVOS/;s/appletvsimulator/AppleTVSimulator/;s/macosx/MacOSX/')"
  case "$sdk" in
    macosx) minimum="<key>LSMinimumSystemVersion</key><string>$MIN_MACOS</string>" ;;
    appletv*) minimum="<key>MinimumOSVersion</key><string>$MIN_TVOS</string>" ;;
    *) minimum="<key>MinimumOSVersion</key><string>$MIN_IOS</string>" ;;
  esac
  cat >"$resources/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key><string>en</string>
  <key>CFBundleExecutable</key><string>FFmpeg</string>
  <key>CFBundleIdentifier</key><string>se.solecraft.dopeiptv.ffmpeg</string>
  <key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
  <key>CFBundleName</key><string>FFmpeg</string>
  <key>CFBundlePackageType</key><string>FMWK</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>CFBundleSupportedPlatforms</key><array><string>$platform</string></array>
  $minimum
</dict>
</plist>
EOF
  cp "$SOURCE/COPYING.LGPLv2.1" "$resources/COPYING.LGPLv2.1"
  FRAMEWORKS="$FRAMEWORKS -framework $framework"
}

# The public headers the app's code uses and the ones they include, as
# installed, with one change: a header that names another library's by
# "libavutil/x.h" finds it through the search path of a normal install,
# which a framework does not have, so the name is made relative to the
# file.
UMBRELLA="libavutil/avutil.h libavutil/channel_layout.h libavutil/error.h libavutil/frame.h \
libavutil/imgutils.h libavutil/mathematics.h libavutil/mem.h libavutil/pixdesc.h \
libavutil/samplefmt.h libavcodec/avcodec.h libavformat/avformat.h libavformat/avio.h \
libswresample/swresample.h libswscale/swscale.h"

headers() {
  from="$1" to="$2"
  : >"$to/FFmpeg.h"
  : >"$build/umbrella.h"
  for header in $UMBRELLA; do
    echo "#include <FFmpeg/$header>" >>"$to/FFmpeg.h"
    echo "#include \"$header\"" >>"$build/umbrella.h"
  done
  xcrun --sdk "$sdk" clang -target "$target" -isysroot "$sysroot" -I "$from" -MM \
    "$build/umbrella.h" | tr ' ' '\n' | grep "^$from/lib" | sort -u |
    while read -r header; do
      name="${header#"$from"/}"
      mkdir -p "$to/$(dirname "$name")"
      sed -E 's|#include "(lib[a-z]+/[^"]+)"|#include "../\1"|' "$header" >"$to/$name"
    done
}

# Stops the build if the configuration is anything but LGPL 2.1 or later
# with decoders only.
licence_check() {
  config="$1/config.h"
  components="$1/config_components.h"
  [ -f "$components" ] || components="$config"
  grep -q '^#define CONFIG_GPL 0' "$config" || fail "GPL is enabled"
  grep -q '^#define CONFIG_NONFREE 0' "$config" || fail "nonfree is enabled"
  grep -q '^#define CONFIG_VERSION3 0' "$config" || fail "version 3 is enabled"
  grep -q '^#define FFMPEG_LICENSE "LGPL version 2.1 or later"' "$config" \
    || fail "the licence is not LGPL 2.1 or later"
  if grep -E '^#define CONFIG_[A-Z0-9_]+_(ENCODER|MUXER|PROTOCOL|FILTER|HWACCEL|INDEV|OUTDEV) 1' \
    "$components" >/dev/null; then
    fail "an encoder, muxer, protocol, filter, hardware decoder or device is enabled"
  fi
  if grep -E '^#define CONFIG_(LIB[A-Z0-9_]+|NETWORK|AVDEVICE|AVFILTER|POSTPROC|OPENSSL|GNUTLS|SECURETRANSPORT) 1' \
    "$config" >/dev/null; then
    fail "an external library, the network or a library that is not wanted is enabled"
  fi
}

fail() {
  echo "FFmpeg configuration refused: $1" >&2
  exit 1
}

fetch
rm -rf "$SOURCE"
mkdir -p "$WORK"
tar -xf "$TARBALL" -C "$WORK"

FRAMEWORKS=""
slice ios iphoneos "arm64-apple-ios$MIN_IOS" flat
slice ios-simulator iphonesimulator "arm64-apple-ios$MIN_IOS-simulator" flat
slice tvos appletvos "arm64-apple-tvos$MIN_TVOS" flat
slice tvos-simulator appletvsimulator "arm64-apple-tvos$MIN_TVOS-simulator" flat
# For `swift test` on the Mac only; no app for the Mac is shipped.
slice macos macosx "arm64-apple-macos$MIN_MACOS" versioned

rm -rf "$OUTPUT"
mkdir -p "$(dirname "$OUTPUT")"
# shellcheck disable=SC2086
xcodebuild -create-xcframework $FRAMEWORKS -output "$OUTPUT" >/dev/null
echo "$VERSION-$RECIPE" >"$OUTPUT/.recipe"
cp "$WORK/ios/obj/config.h" "$OUTPUT/config.h"
[ -f "$WORK/ios/obj/config_components.h" ] \
  && cp "$WORK/ios/obj/config_components.h" "$OUTPUT/config_components.h"

rm -rf "$CACHED"
mkdir -p "$(dirname "$CACHED")"
cp -R "$OUTPUT" "$CACHED"
echo "Built $OUTPUT"
du -sh "$OUTPUT"/*/FFmpeg.framework | sed "s|$OUTPUT/||"
