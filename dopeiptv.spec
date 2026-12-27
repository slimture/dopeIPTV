# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller build spec for dopeIPTV (used for the AppImage / onedir bundle).

The app's own player is loaded through ctypes at run time, so PyInstaller's
import analysis never sees its library: packaging/own_player.py names it.
"""

import glob
import os
import sys

from PyInstaller.utils.hooks import collect_data_files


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


sys.path.insert(0, os.path.join(SPECPATH, "packaging"))
import own_player  # noqa: E402  (packaging/own_player.py: DOPEPLAYER_DIR)

OWN = own_player.for_spec()
WHISPER_BINARIES, WHISPER_DATAS = _find_whisper()
binaries = OWN["binaries"] + _find_wireguard() + WHISPER_BINARIES
datas = list(WHISPER_DATAS)
# The licences go with every package (docs/THIRD-PARTY-LICENSES.md).
datas += [('LICENSE', '.'), ('docs/THIRD-PARTY-LICENSES.md', '.')]
# Our own package data: the add-on locale JSONs (i18n loads them at import).
datas += collect_data_files('dopeiptv')
# Belt-and-suspenders: add the locale JSONs explicitly too, so the languages
# ship even if collect_data_files misses them. Without these the picker
# silently collapses to English-only in the frozen app.
datas += [(f, 'dopeiptv/locale') for f in glob.glob('dopeiptv/locale/*.json')]
datas += [(f, 'dopeiptv/assets/flags') for f in glob.glob('dopeiptv/assets/flags/*')]
datas += [(f, 'dopeiptv/assets') for f in glob.glob('dopeiptv/assets/*.svg')]
hiddenimports = OWN["hiddenimports"]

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
    runtime_hooks=[],
    excludes=[],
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
# Wayland's libraries come from the host as well: new host Mesa/EGL can require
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
