#!/usr/bin/env bash
# whisper.cpp's whisper-cli for the packages: subtitles made from a file's
# sound on this computer (dopeiptv/core/whisper.py).
#
#   packaging/whisper/build.sh PREFIX WORK
#
# The source is the tree packaging/build-inputs.json names - whisper.cpp's
# tag, checked against the commit it must be (tools/build_inputs.py
# verify-git), as mpv's is. Built for the processor alone: no CUDA, no
# Vulkan, nothing that reaches the network (no libcurl, no server), no SDL,
# no tests. Never for the build host's own processor (GGML_NATIVE=OFF): on
# Linux and on Windows x64 every instruction set ggml has a variant for is
# built and the best one the computer has is picked as the program starts
# (GGML_BACKEND_DL, GGML_CPU_ALL_VARIANTS), so one build runs on an old
# Celeron as on a new desktop; on macOS one program of its own with Metal
# (its shaders built in) and Accelerate.
#
# Installs into PREFIX, flat - what dopeiptv.spec, dopeiptv-mac.spec and
# dopeiptv-win.spec bundle beside the app (DOPEIPTV_WHISPER_DIR=PREFIX):
# whisper-cli (whisper-cli.exe) and, on Linux and Windows, the libraries it
# loads, with a run path of $ORIGIN so they find each other there. ggml
# looks for its processor variants beside the program (and in the folder it
# is started from, which the app makes that same folder). WORK holds the
# source and the build.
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
PY=$(command -v python3 || command -v python)
# As many compilers at once as there are cores, never "as many as make
# likes": a processor variant's file each takes a few hundred MB.
JOBS=${WHISPER_JOBS:-$(nproc 2>/dev/null || sysctl -n hw.ncpu 2>/dev/null || echo 2)}

say() { printf '\n=== %s\n' "$*"; }
fail() { echo "::error::$*" >&2; exit 1; }

case "$(uname -s)" in
  Linux) SYSTEM=linux ;;
  Darwin) SYSTEM=macos ;;
  MINGW*|MSYS*|CYGWIN*) SYSTEM=windows ;;
  *) fail "whisper.cpp is built for Linux, macOS and Windows alone" ;;
esac
MACHINE=$(uname -m)

say "source (packaging/build-inputs.json)"
read -r URL TAG < <("$PY" -I - "$ROOT/packaging/build-inputs.json" <<'PY'
import json, sys
entry = json.load(open(sys.argv[1], encoding="utf-8"))["git"]["whisper-cpp"]
print(entry["url"], entry["tag"])
PY
)
# Python ends its line with a carriage return on Windows, which read keeps:
# the tag was then one no repository has.
TAG=${TAG%$'\r'}
SRC="$WORK/whisper.cpp"
rm -rf "$SRC" "$WORK/build" "$WORK/install"
git -c advice.detachedHead=false clone --quiet --depth 1 --branch "$TAG" "$URL" "$SRC"
"$PY" -I "$PINS" verify-git whisper-cpp "$SRC" --tag "$TAG"

# The two processor variants with SME want a newer compiler (GCC 14) than the
# system the packages are built on for old computers' sake: left out there, and
# such a processor takes the next best one.
if [ "$SYSTEM" = linux ] && [ "$MACHINE" = aarch64 ] \
   && ! printf 'int x;\n' | "${CC:-cc}" -march=armv9.2-a+sve2+sme -x c -c -o /dev/null - 2>/dev/null; then
  echo "this compiler knows no SME: ggml's armv9.2 variants left out"
  sed -i '/^ *ggml_add_cpu_backend_variant(armv9\.2_[0-9]* .* SME)$/d' "$SRC/ggml/src/CMakeLists.txt"
fi

# Every build the same: no network, no GPU vendor's runtime, no OpenMP (its
# runtime would be one more library to carry; ggml's own threads instead),
# nothing of this computer's own processor.
OPTS=(
  -DCMAKE_BUILD_TYPE=Release
  -DWHISPER_BUILD_EXAMPLES=ON -DWHISPER_BUILD_TESTS=OFF -DWHISPER_BUILD_SERVER=OFF
  -DWHISPER_CURL=OFF -DWHISPER_SDL2=OFF -DWHISPER_COREML=OFF -DWHISPER_OPENVINO=OFF
  -DWHISPER_ALL_WARNINGS=OFF -DWHISPER_BUILD_IS_DEV=OFF
  -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF -DGGML_CCACHE=OFF
  -DGGML_CUDA=OFF -DGGML_VULKAN=OFF -DGGML_HIP=OFF -DGGML_SYCL=OFF
  -DGGML_OPENCL=OFF -DGGML_RPC=OFF -DGGML_MUSA=OFF
)
case "$SYSTEM" in
  macos)
    # One program, nothing to find at run time: Metal with its library
    # built in, Accelerate (the system's own) for the rest.
    OPTS+=(-DBUILD_SHARED_LIBS=OFF -DGGML_METAL=ON -DGGML_METAL_EMBED_LIBRARY=ON
           -DGGML_BLAS=ON -DCMAKE_OSX_DEPLOYMENT_TARGET="${MACOSX_DEPLOYMENT_TARGET:-11.0}") ;;
  linux)
    OPTS+=(-DBUILD_SHARED_LIBS=ON -DGGML_BACKEND_DL=ON -DGGML_CPU_ALL_VARIANTS=ON
           -DGGML_METAL=OFF -DGGML_BLAS=OFF
           "-DCMAKE_INSTALL_RPATH=\$ORIGIN" -DCMAKE_INSTALL_LIBDIR=lib) ;;
  windows)
    # ggml has processor variants for x64 alone on Windows; ARM64 takes
    # the plain build (Armv8, which every Windows on ARM computer has), by
    # Visual Studio's clang: ggml refuses its own compiler there.
    OPTS+=(-DBUILD_SHARED_LIBS=ON -DGGML_METAL=OFF -DGGML_BLAS=OFF)
    if [ -n "${WHISPER_CMAKE_ARCH:-}" ]; then
      OPTS+=(-A "$WHISPER_CMAKE_ARCH")
    fi
    if [ "${WHISPER_CMAKE_ARCH:-x64}" = x64 ]; then
      OPTS+=(-DGGML_BACKEND_DL=ON -DGGML_CPU_ALL_VARIANTS=ON)
    else
      OPTS+=(-T ClangCL)
    fi ;;
esac

say "whisper.cpp $TAG ($SYSTEM $MACHINE)"
cmake -S "$SRC" -B "$WORK/build" "${OPTS[@]}" > "$WORK/cmake-configure.log" \
  || { tail -40 "$WORK/cmake-configure.log"; exit 1; }
cmake --build "$WORK/build" --config Release --parallel "$JOBS" > "$WORK/cmake-build.log" \
  || { tail -60 "$WORK/cmake-build.log"; exit 1; }
cmake --install "$WORK/build" --config Release --prefix "$WORK/install" > /dev/null

say "into $PREFIX"
EXE=whisper-cli
[ "$SYSTEM" = windows ] && EXE=whisper-cli.exe
CLI=$(find "$WORK/install" "$WORK/build" -name "$EXE" -type f | head -1)
[ -n "$CLI" ] || fail "whisper.cpp built no $EXE"
cp "$CLI" "$PREFIX/$EXE"
case "$SYSTEM" in
  linux)
    # Each library under the name it is loaded by (its soname), not a link.
    while IFS= read -r lib; do
      name=$(basename "$lib")
      # Parakeet's library: another program's, whisper-cli loads none of it.
      case "$name" in libparakeet*) continue ;; esac
      soname=$(objdump -p "$lib" 2>/dev/null | sed -n 's/^ *SONAME *//p')
      cp -L "$lib" "$PREFIX/${soname:-$name}"
    done < <(find "$WORK/install" -name '*.so*' \( -type f -o -type l \) | sort -u)
    ;;
  windows)
    find "$WORK/install" "$WORK/build" -iname '*.dll' ! -iname '*parakeet*' -type f \
      -exec cp {} "$PREFIX/" \;
    ;;
esac
cp "$SRC/LICENSE" "$PREFIX/LICENSE-whisper.cpp.txt"

say "checks"
has() { printf '%s\n' "$1" | grep -E -- "$2" >/dev/null; }
help=$("$PREFIX/$EXE" --help 2>&1 || true)
for opt in "--output-srt" "--output-file" "--language" "--translate" "--threads" "--model" "--print-progress"; do
  has "$help" "$opt" || fail "$EXE has no $opt"
done
if [ "$SYSTEM" = linux ]; then
  deps=$(ldd "$PREFIX/$EXE")
  if has "$deps" "not found"; then
    printf '%s\n' "$deps" | grep "not found"
    fail "$EXE needs a library that is not here"
  fi
  # Nothing that reaches the network, no GPU vendor's runtime, no OpenMP.
  for never in libcurl libcuda libvulkan libgomp; do
    if has "$deps" "$never"; then fail "$EXE links $never"; fi
  done
  ls "$PREFIX"/libggml-cpu-*.so >/dev/null 2>&1 || fail "no processor variants of ggml were built"
fi
if [ "$SYSTEM" = macos ]; then
  deps=$(otool -L "$PREFIX/$EXE")
  # Only the system's own: one program, nothing beside it.
  if printf '%s\n' "$deps" | tail -n +2 | grep -vE '^[[:space:]]*(/usr/lib/|/System/Library/)' | grep . ; then
    fail "$EXE links a library that is not the system's"
  fi
fi
echo "built: $EXE from whisper.cpp $TAG ($(ls "$PREFIX" | wc -l | tr -d ' ') files in $PREFIX)"
