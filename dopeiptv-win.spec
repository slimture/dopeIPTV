# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller build spec for dopeIPTV on Windows (onedir bundle).

python-mpv loads libmpv (``mpv-2.dll``) through ctypes at runtime, so
PyInstaller's import analysis never sees it - we locate the DLL ourselves and
put it next to the exe so ``CDLL("mpv-2.dll")`` (and ``platform_windows.
find_libmpv``) resolve it. The Windows libmpv build (e.g. shinchiro's
``mpv-dev``) statically bundles ffmpeg, so no separate av* libraries are needed.

One thing it does NOT bundle: ``vulkan-1.dll``, the Vulkan loader, which it
hard-links and which Windows itself does not ship (graphics drivers install
it). CI builds the loader and drops it in ``libmpv/`` beside ``mpv-2.dll``;
every DLL in that directory is shipped, so it lands in ``_internal`` where
the DLL search order finds it first, on every PC (issue #19).
"""

import glob
import os
import shutil
import sys
import tempfile

from PyInstaller.utils.hooks import collect_data_files


def _find_libmpv_win():
    """Bundle mpv-2.dll (or libmpv-2.dll) next to the exe.

    Search order: $LIBMPV_DIR, a ./libmpv dir, then PATH. CI drops the DLL from
    the mpv-dev archive into ./libmpv before building.
    """
    names = ("mpv-2.dll", "libmpv-2.dll", "mpv-1.dll")
    dirs = [os.environ.get("LIBMPV_DIR", ""), os.path.join(os.getcwd(), "libmpv")]
    dirs += os.environ.get("PATH", "").split(os.pathsep)
    for d in dirs:
        if not d or not os.path.isdir(d):
            continue
        for n in names:
            p = os.path.join(d, n)
            if os.path.isfile(p):
                # Stage under the canonical name python-mpv dlopen()s.
                staged = os.path.join(tempfile.mkdtemp(prefix="dope-mpv-"), "mpv-2.dll")
                shutil.copy2(p, staged)
                print(f"Bundling libmpv: {p} -> mpv-2.dll")
                extra = [(staged, ".")]
                # Ship every sibling DLL: the Vulkan loader CI builds
                # (vulkan-1.dll), plus anything a libmpv build splits out.
                skip = {n.lower() for n in names}
                for dep in glob.glob(os.path.join(d, "*.dll")):
                    if os.path.basename(dep).lower() not in skip:
                        print(f"Bundling {os.path.basename(dep)} beside it")
                        extra.append((dep, "."))
                return extra
    print("WARNING: mpv-2.dll not found; the embedded player will not work in "
          "this build. Put mpv-2.dll in ./libmpv or set LIBMPV_DIR.")
    return []


def _libmpv_licenses():
    """Licence texts CI drops beside the DLLs (the Vulkan loader is
    Apache-2.0, which asks that its notice travel with the binary)."""
    out = []
    for d in (os.environ.get("LIBMPV_DIR", ""), os.path.join(os.getcwd(), "libmpv")):
        if d and os.path.isdir(d):
            out += [(p, ".") for p in glob.glob(os.path.join(d, "LICENSE*"))]
    return out


WG_NAMES = ("dopeiptv-wg.exe",)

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


def _find_ffmpeg_win():
    """ffmpeg.exe beside the app: DOPEIPTV_FFMPEG, the one packaging/
    build-inputs.json names (release.yml fetches it by its SHA-256) - it
    records, decrypts a ClearKey channel into the rewind buffer, converts
    for a TV. A build that names one and has none stops; a local build
    without one takes the PATH's, or ships none."""
    named = os.environ.get("DOPEIPTV_FFMPEG")
    if named:
        if not os.path.isfile(named):
            raise SystemExit(f"DOPEIPTV_FFMPEG={named}: no such file")
        return [(named, ".")]
    exe = shutil.which("ffmpeg") or shutil.which("ffmpeg.exe")
    if exe:
        return [(exe, ".")]
    print("NOTE: ffmpeg.exe not found; recording falls back to mpv stream-record.")
    return []


sys.path.insert(0, os.path.join(SPECPATH, "packaging"))
import own_player  # noqa: E402  (packaging/own_player.py: DOPEPLAYER_DIR, DOPE_WITHOUT_MPV)

OWN = own_player.for_spec()
WHISPER_BINARIES, WHISPER_DATAS = _find_whisper()
binaries = OWN["binaries"] + _find_wireguard() + WHISPER_BINARIES
if not own_player.without_mpv():
    binaries += _find_libmpv_win() + _find_ffmpeg_win()
datas = WHISPER_DATAS + ([] if own_player.without_mpv() else _libmpv_licenses())
# Our own package data: the add-on locale JSONs (i18n loads them at import).
datas += collect_data_files('dopeiptv')
# Belt-and-suspenders: add the locale JSONs explicitly too, so the languages
# ship even if collect_data_files misses them. Without these the picker
# silently collapses to English-only in the frozen app.
datas += [(f, 'dopeiptv/locale') for f in glob.glob('dopeiptv/locale/*.json')]
datas += [(f, 'dopeiptv/assets/flags') for f in glob.glob('dopeiptv/assets/flags/*')]
datas += [(f, 'dopeiptv/assets') for f in glob.glob('dopeiptv/assets/*.svg')]
hiddenimports = OWN["hiddenimports"] + ([] if own_player.without_mpv() else ["mpv"])

hiddenimports += [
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

# The System Media Transport Controls (services/media_windows.py) go through
# PyWinRT, where every namespace is a module plus a table it reads from
# beside itself. winrt-runtime brings a PyInstaller hook that collects both;
# the namespaces the app uses are named here again in case it does not run.
# Without them the app still builds and runs, only without the system's
# media controls - which --self-check refuses.
hiddenimports += ["winrt.runtime", "winrt.system"]
for ns in ("winrt.windows.foundation", "winrt.windows.foundation.collections",
           "winrt.windows.media", "winrt.windows.media.playback",
           "winrt.windows.storage.streams"):
    try:
        datas += collect_data_files(ns, includes=["_table.pywinrt"])
        hiddenimports.append(ns)
    except Exception as e:
        print(f"WARNING: {ns} not collected ({e}); no media controls.")

if os.path.exists(os.path.join("dopeiptv", "_tmdb_key.py")):
    hiddenimports += ["dopeiptv._tmdb_key"]
if os.path.exists(os.path.join("dopeiptv", "_opensubtitles_key.py")):
    hiddenimports += ["dopeiptv._opensubtitles_key"]
if os.path.exists(os.path.join("dopeiptv", "_simkl_key.py")):
    hiddenimports += ["dopeiptv._simkl_key"]

_icon = os.path.join("packaging", "dopeIPTV.ico")
icon = (_icon if os.path.exists(_icon)
        else os.path.join("packaging", "icons", "windows-256.png"))


def _version_file():
    """Write a Windows VERSIONINFO resource and return its path.

    An .exe with NO version resource - no company, no product, no
    description - is one of the things Defender's heuristics weigh, and a
    PyInstaller binary already starts from a bad reputation. Every real
    Windows program carries this block; ours carried nothing.

    It is not a cure on its own (see WINDOWS-README.txt: the actual fix is
    an authenticode signature), but it is free and it is the one part of
    the problem that lives in the build rather than in a certificate."""
    import re
    src = open(os.path.join("dopeiptv", "__init__.py"), encoding="utf-8").read()
    m = re.search(r'^__version__ = "([^"]+)"', src, re.M)
    ver = m.group(1) if m else "0.0.0"
    parts = [int(x) for x in re.findall(r"\d+", ver)][:4]
    parts += [0] * (4 - len(parts))
    quad = ", ".join(str(p) for p in parts)
    body = f"""VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=({quad}), prodvers=({quad}),
    mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0,
    date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'dopeIPTV'),
      StringStruct('FileDescription', 'dopeIPTV - IPTV player'),
      StringStruct('FileVersion', '{ver}'),
      StringStruct('InternalName', 'dopeiptv'),
      StringStruct('LegalCopyright', 'GPL-3.0-or-later'),
      StringStruct('OriginalFilename', 'dopeiptv.exe'),
      StringStruct('ProductName', 'dopeIPTV'),
      StringStruct('ProductVersion', '{ver}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""
    path = os.path.join(tempfile.mkdtemp(prefix="dope-ver-"), "version_info.txt")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(body)
    print(f"Windows version resource: {ver}")
    return path


version_file = _version_file()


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
    upx=False,
    # GUI app: no console window. (During bring-up this was True to surface
    # Qt/mpv/GL errors; playback is stable now, so hide the terminal.)
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=icon,
    version=version_file,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='dopeiptv',
)
