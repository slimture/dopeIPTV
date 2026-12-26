# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller build spec for dopeIPTV (used for the AppImage / onedir bundle).

python-mpv loads libmpv through ctypes at runtime, so PyInstaller's import
analysis never sees it - we have to locate the shared library ourselves and
add it to the bundle, otherwise the embedded player is dead on any machine
that doesn't already have libmpv installed.
"""

import ctypes.util
import glob
import os
import shutil
import sys
import tempfile

from PyInstaller.utils.hooks import collect_data_files

# VA-API's and VDPAU's libraries come from the host: libva loads the GPU's
# driver from a folder it was built to know (/usr/lib64/dri on Fedora,
# /usr/lib/x86_64-linux-gnu/dri on Debian), and an older libva cannot start
# a driver built for a newer one - ours, the build host's, sent hardware
# decoding back to the CPU everywhere but the build's own distribution
# (issue #56). Our copies go to VA_FALLBACK_DIR, off the loader's path;
# dopeiptv/core/host_libs.py loads one only where the host has none, so
# libmpv - whose FFmpeg links them - still loads on a system without libva.
HOST_VA = ("libva.so", "libva-drm.so", "libva-x11.so", "libva-wayland.so",
           "libva-glx.so", "libvdpau.so")
VA_FALLBACK_DIR = "libva-fallback"


WG_NAMES = ("dopeiptv-wg",)

def _find_wireguard():
    """dopeiptv-wg beside the app (core/wireguard.py looks for it there):
    DOPEIPTV_WG_BIN, the one release.yml's wireguard job built from
    packaging/wireguard/. A build that names one and has none stops; a local
    build without it ships none, and WireGuard is then not offered."""
    named = os.environ.get("DOPEIPTV_WG_BIN")
    if not named:
        print("NOTE: no dopeiptv-wg; WireGuard will not be offered.")
        return []
    if not os.path.isfile(named) or os.path.basename(named) not in WG_NAMES:
        raise SystemExit(f"DOPEIPTV_WG_BIN={named}: no dopeiptv-wg there")
    return [(named, ".")]


def _find_whisper():
    """whisper.cpp's whisper-cli with its libraries beside the app
    (core/whisper.py looks for it there; ggml loads its processor variants
    from the program's own folder): DOPEIPTV_WHISPER_DIR, what release.yml
    built from the source packaging/build-inputs.json pins
    (packaging/whisper/build.sh). A build that names one and has none
    stops; a local build without it ships none, and subtitles from the
    sound are then not offered. (binaries, datas): its licence is data."""
    folder = os.environ.get("DOPEIPTV_WHISPER_DIR")
    if not folder:
        print("NOTE: no whisper-cli; subtitles from the sound will not be offered.")
        return [], []
    names = sorted(os.listdir(folder)) if os.path.isdir(folder) else []
    if not {"whisper-cli", "whisper-cli.exe"} & set(names):
        raise SystemExit(f"DOPEIPTV_WHISPER_DIR={folder}: no whisper-cli there")
    files = [os.path.join(folder, n) for n in names if os.path.isfile(os.path.join(folder, n))]
    return ([(f, ".") for f in files if not f.endswith(".txt")],
            [(f, ".") for f in files if f.endswith(".txt")])


def _find_ffmpeg():
    """Bundle the ffmpeg binary so recording works without a system install.
    DOPEIPTV_FFMPEG names the one to take: the Linux packages' own build
    (packaging/linux-media/build.sh), never the build host's."""
    exe = os.environ.get("DOPEIPTV_FFMPEG") or shutil.which("ffmpeg")
    if os.environ.get("DOPEIPTV_FFMPEG") and not os.path.isfile(exe):
        raise SystemExit(f"DOPEIPTV_FFMPEG={exe}: no such file")
    if exe:
        return [(exe, ".")]
    print("WARNING: ffmpeg not found; recording will need a system ffmpeg.")
    return []


def _find_libmpv():
    """Bundle libmpv under the exact soname python-mpv dlopen()s.

    python-mpv loads the library by a versioned soname (libmpv.so.2 on
    Linux, libmpv.2.dylib on macOS). Two things have to be right or the
    embedded player is dead in the packaged app:

      * we must actually find it - on Apple Silicon Homebrew installs to
        /opt/homebrew/lib, which the old probe missed, so the .dmg
        shipped with no libmpv at all;
      * we must bundle it under that versioned soname, not the bare
        libmpv.so dev symlink - PyInstaller names the bundled file after
        the source basename, and a bundle with only "libmpv.so" fails a
        CDLL("libmpv.so.2") lookup at runtime.

    So we locate the library, resolve any symlink to the real file, and
    stage a copy named after the primary soname before handing it to
    PyInstaller (which then also pulls in its transitive deps)."""
    if sys.platform == "darwin":
        primary = "libmpv.2.dylib"
        prefer = ("libmpv.2.dylib", "libmpv.dylib")
        patterns = [
            "/opt/homebrew/lib/libmpv*.dylib",
            "/usr/local/lib/libmpv*.dylib",
            "/opt/homebrew/Cellar/mpv/*/lib/libmpv*.dylib",
            "/usr/local/Cellar/mpv/*/lib/libmpv*.dylib",
            "/opt/local/lib/libmpv*.dylib",
        ]
    elif os.environ.get("DOPEIPTV_LIBMPV_DIR"):
        # The Linux packages' own libmpv (packaging/linux-media/build.sh):
        # that one alone - never a build host's that happens to be there.
        primary = "libmpv.so.2"
        prefer = ("libmpv.so.2",)
        patterns = [os.path.join(os.environ["DOPEIPTV_LIBMPV_DIR"], "libmpv.so.2")]
        if not os.path.isfile(patterns[0]):
            raise SystemExit(f"DOPEIPTV_LIBMPV_DIR: no libmpv.so.2 in {patterns[0]}")
    else:
        primary = "libmpv.so.2"
        prefer = ("libmpv.so.2", "libmpv.so.1", "libmpv.so")
        patterns = [
            "/usr/lib/x86_64-linux-gnu/libmpv.so*",
            "/lib/x86_64-linux-gnu/libmpv.so*",
            "/usr/lib/aarch64-linux-gnu/libmpv.so*",
            "/usr/lib/libmpv.so*",
            "/usr/lib64/libmpv.so*",
            "/usr/local/lib/libmpv.so*",
        ]
    matches: list[str] = []
    for pat in patterns:
        matches += glob.glob(pat)
    chosen = None
    for name in prefer:                       # prefer the versioned soname
        for m in matches:
            if os.path.basename(m) == name:
                chosen = m
                break
        if chosen:
            break
    if not chosen and matches:
        chosen = matches[0]
    if not chosen:                            # last resort: the linker
        name = ctypes.util.find_library("mpv")
        if name and os.path.exists(name):
            chosen = name
    if not chosen:
        print("WARNING: libmpv not found; the embedded player will not work "
              "in this build. Install mpv/libmpv before running PyInstaller.")
        return []
    real = os.path.realpath(chosen)
    staged = os.path.join(
        tempfile.mkdtemp(prefix="dopeiptv-libmpv-"), primary)
    shutil.copy2(real, staged)
    print(f"Bundling libmpv: {real} -> {primary}")
    result = [(staged, ".")]
    if sys.platform != "darwin":
        result += _libmpv_dep_binaries(real)
    return result


def _libmpv_dep_binaries(libmpv_path):
    """Bundle the shared libraries libmpv itself needs (Linux).

    python-mpv dlopen()s libmpv at runtime, so PyInstaller never analyses it
    and never pulls in libmpv's own dependencies - ffmpeg's libav*, libass,
    libplacebo and a long tail of codec libraries. They happen to be present
    on the build host and on a full desktop, so it "works on my machine", but
    a leaner box - or simply a newer Ubuntu whose ffmpeg soname differs from
    the one our libmpv was built against (24.04's libav*.so.60 vs 22.04's
    libav*.so.58) - can't load libmpv at all ("Failed to load dynlib") and the
    embedded player is dead. Walk ldd and bundle everything that isn't a core
    system / GL / X / Wayland / audio library (those must come from the host
    to match its kernel, driver, display server and sound server), so the
    player is genuinely self-contained on any machine."""
    import subprocess
    deny = (
        # C runtime + loader - must be the host's
        "linux-vdso", "ld-linux", "libc.so", "libm.so", "libdl.so",
        "libpthread.so", "librt.so", "libresolv.so", "libutil.so",
        "libgcc_s.so", "libstdc++.so", "libmvec.so", "libanl.so",
        # GL / Mesa / DRM / Vulkan - host's, matches its GPU driver
        "libGL", "libGLX", "libEGL", "libGLdispatch", "libOpenGL",
        "libglapi", "libgbm", "libdrm", "libgallium", "libLLVM", "libvulkan",
        # Wayland must match the host EGL/Mesa stack, even when libmpv uses
        # vo=libmpv: SDL2/libdecor load it into the same process as Qt.
        "libwayland-client.so", "libwayland-cursor.so",
        "libwayland-egl.so", "libwayland-server.so",
        # X / input - host's, matches its display server.
        "libX11", "libxcb", "libXext", "libXfixes", "libXrandr", "libXi",
        "libXrender", "libXau", "libXdmcp", "libxkbcommon",
        "libxshmfence",
        # audio - host's, matches its sound server
        "libpulse", "libasound", "libpipewire", "libjack",
        # font stack + ubiquitous base libs present on every desktop
        "libfontconfig", "libfreetype", "libharfbuzz.so", "libexpat.so",
        "libz.so", "libzstd", "liblzma",
        "libbz2", "libudev", "libsystemd", "libdbus", "libcap", "libffi",
        "libpcre", "libselinux", "libmount", "libblkid",
    )
    try:
        out = subprocess.check_output(["ldd", libmpv_path], text=True)
    except Exception as e:
        print(f"WARNING: ldd on libmpv failed ({e}); not bundling its deps. "
              "The embedded player may fail on machines missing ffmpeg/libass.")
        return []
    stage_dir = tempfile.mkdtemp(prefix="dopeiptv-mpvdeps-")
    deps = []
    seen = set()
    for line in out.splitlines():
        if "=>" not in line:
            continue
        path = line.split("=>", 1)[1].strip().split(" ", 1)[0]
        if not path or not os.path.exists(path):
            continue
        base = os.path.basename(path)          # the soname, e.g. libavcodec.so.58
        if base in seen or any(base.startswith(p) for p in deny):
            continue
        seen.add(base)
        # Bundle under the SONAME libmpv actually references (DT_NEEDED), not
        # the fully-versioned real filename. ldd resolves "libavcodec.so.58" to
        # the file "libavcodec.so.58.134.100"; if we bundle it under the latter
        # name, libmpv's runtime lookup for "libavcodec.so.58" misses it and
        # libmpv fails to load ("Failed to load dynlib"). Stage a copy named
        # after the soname so the lookup resolves.
        staged = os.path.join(stage_dir, base)
        shutil.copy2(os.path.realpath(path), staged)
        deps.append((staged, VA_FALLBACK_DIR if base.startswith(HOST_VA) else "."))
    if deps:
        print(f"Bundling {len(deps)} libmpv dependencies: "
              + ", ".join(sorted(os.path.basename(s) for s, _ in deps)))
    return deps


sys.path.insert(0, os.path.join(SPECPATH, "packaging"))
import own_player  # noqa: E402  (packaging/own_player.py: DOPEPLAYER_DIR, DOPE_WITHOUT_MPV)

OWN = own_player.for_spec()
WHISPER_BINARIES, WHISPER_DATAS = _find_whisper()
binaries = OWN["binaries"] + _find_wireguard() + WHISPER_BINARIES
if not own_player.without_mpv():
    binaries += _find_libmpv() + _find_ffmpeg()
datas = list(WHISPER_DATAS)
# Our own package data: the add-on locale JSONs (i18n loads them at import).
datas += collect_data_files('dopeiptv')
# Belt-and-suspenders: add the locale JSONs explicitly too, so the languages
# ship even if collect_data_files misses them. Without these the picker
# silently collapses to English-only in the frozen app.
datas += [(f, 'dopeiptv/locale') for f in glob.glob('dopeiptv/locale/*.json')]
datas += [(f, 'dopeiptv/assets/flags') for f in glob.glob('dopeiptv/assets/flags/*')]
datas += [(f, 'dopeiptv/assets') for f in glob.glob('dopeiptv/assets/*.svg')]
hiddenimports = OWN["hiddenimports"] + ([] if own_player.without_mpv() else ["mpv"])

# Qt submodules loaded dynamically (not always seen by the analysis).
hiddenimports += [
    "PyQt6.QtDBus",
    "PyQt6.QtOpenGLWidgets",
    "PyQt6.QtNetwork",
]

# The home server's API makes its key and certificate with cryptography,
# imported where they are made (core/server_identity.py): named here so
# the bundle carries it whatever the analysis sees (its own hook, in
# pyinstaller-hooks-contrib, brings its Rust bindings) - only where it is
# installed: the Intel Mac has no wheel of it (requirements.txt), and its
# build goes on without it, the API off there.
import importlib.util as _iu
if _iu.find_spec("cryptography") is not None:
    hiddenimports += [
        "cryptography.x509",
        "cryptography.x509.oid",
        "cryptography.hazmat.primitives.hashes",
        "cryptography.hazmat.primitives.serialization",
        "cryptography.hazmat.primitives.asymmetric.ec",
    ]

# Optional built-in TMDB key module (git-ignored, written by CI from a
# secret). It's imported dynamically inside a try/except, so name it here
# so PyInstaller bundles it when the release build has baked one.
import os as _os
if _os.path.exists(_os.path.join("dopeiptv", "_tmdb_key.py")):
    hiddenimports += ["dopeiptv._tmdb_key"]
if _os.path.exists(_os.path.join("dopeiptv", "_opensubtitles_key.py")):
    hiddenimports += ["dopeiptv._opensubtitles_key"]
if _os.path.exists(_os.path.join("dopeiptv", "_simkl_key.py")):
    hiddenimports += ["dopeiptv._simkl_key"]


a = Analysis(
    ['dopeiptv.py'],
    pathex=OWN["pathex"],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=OWN["runtime_hooks"],
    excludes=OWN["excludes"],
    noarchive=False,
    optimize=0,
)
# The C++ runtime comes from the host, never from the bundle. The GL driver
# does too (PyInstaller does not collect Mesa), and on a distro newer than
# the build host that driver's LLVM needs a newer libstdc++ than ours - with
# our copy already loaded, Mesa fails to load, X11 has no GL config left and
# Qt aborts at start ("Could not initialize GLX"; Ubuntu 24.04 is enough).
# The host's copy is always at least as new as what we need: the bundle asks
# for GLIBCXX_3.4.29 at most, and the glibc 2.35 floor means GCC 12's 3.4.30.
_HOST_CXX_RUNTIME = ("libstdc++.so.6", "libgcc_s.so.1")
a.binaries = [b for b in a.binaries
              if os.path.basename(b[0]) not in _HOST_CXX_RUNTIME]
# Analysis also collects transitive dependencies, so the libmpv deny list
# alone cannot keep old Wayland libraries out. New host Mesa/EGL can require
# symbols absent from the build host's copy (Debian 13 requires
# wl_display_create_queue_with_name), leaving a live process with no window.
# Keep the whole family on the host, including versioned files and symlinks.
_HOST_WAYLAND = (
    "libwayland-client.so", "libwayland-cursor.so",
    "libwayland-egl.so", "libwayland-server.so",
)
# The font stack and Mesa's GBM come from the host as well, as the AppImage
# project's excludelist has them. Our fontconfig was the build host's, older
# than the configuration a current distro ships: on Arch it printed a page of
# "Fontconfig error: ... invalid attribute 'xsi:nil'" at every start and
# matched fonts without those rules. freetype, harfbuzz and expat go with it,
# so the host's fontconfig never meets an older copy of what it links. Our
# libgbm was the build host's Mesa, which the host's EGL loaded ahead of its
# own and which could not drive the newer driver ("did not find extension
# DRI_Mesa version 1").
_HOST_FONTS_GBM = (
    "libfontconfig.so", "libfreetype.so", "libharfbuzz.so", "libexpat.so",
    "libgbm.so",
)
if sys.platform.startswith("linux"):
    a.binaries = [b for b in a.binaries
                  if not os.path.basename(b[0]).startswith(
                      _HOST_WAYLAND + _HOST_FONTS_GBM)]
    # Analysis finds libva again as a dependency of FFmpeg's libraries and
    # of ffmpeg itself, and puts it beside them: only the fallback folder's
    # copies stay (HOST_VA, above).
    a.binaries = [b for b in a.binaries
                  if not (os.path.basename(b[0]).startswith(HOST_VA)
                          and os.path.dirname(b[0]) != VA_FALLBACK_DIR)]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='dopeiptv',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='dopeiptv',
)
