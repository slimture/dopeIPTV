# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller build spec for dopeIPTV on macOS (the .app / .dmg).

Differs from dopeiptv.spec in finishing with a BUNDLE step that produces
dopeIPTV.app with a proper Info.plist - this file is only invoked by the
macos-dmg CI job.
"""

import glob
import os
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_submodules


APP_NAME = "dopeIPTV"
BUNDLE_ID = "io.github.slimture.dopeIPTV"
VERSION = os.environ.get("DOPEIPTV_VERSION", "0.0.0")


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

# Now Playing and the media keys (services/media_macos.py) and AirPlay
# (services/airplay_macos.py: AVFoundation's player, AVKit's route picker) go
# through PyObjC, whose framework wrappers import one another inside
# functions: every module of each is named here. Without them the app still
# builds and runs, only without the system's media controls or AirPlay -
# which --self-check refuses.
for pkg in ("objc", "CoreFoundation", "Foundation", "AppKit", "CoreAudio",
            "CoreMedia", "AVFAudio", "AVFoundation", "MediaPlayer", "Quartz",
            "AVKit"):
    try:
        hiddenimports += collect_submodules(pkg)
    except Exception as e:
        print(f"WARNING: {pkg} not collected ({e}); no media controls.")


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
    upx=False,      # signing/notarising doesn't like UPX-packed binaries.
    console=False,  # LSUIElement=False, but no Terminal window.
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
    upx=False,
    upx_exclude=[],
    name='dopeiptv',
)

# --- .app bundle ----------------------------------------------------------
# The Info.plist keys that actually matter for user perception:
#   CFBundleName / CFBundleDisplayName - the app-menu label (fixes "python").
#   CFBundleShortVersionString / CFBundleVersion - shown in About and Finder.
#   LSMinimumSystemVersion - the oldest macOS this build runs on, so Finder
#     refuses an older one instead of the app failing: release.yml names it
#     per build (DOPEIPTV_MACOS_MIN, its matrix's macos_min - 14.0 for both,
#     which PyQt6's Qt needs); 11.0 for a build made elsewhere, as before.
#   NSHighResolutionCapable - Retina rendering (mandatory on modern macOS).
app = BUNDLE(
    coll,
    name=f'{APP_NAME}.app',
    icon=os.environ.get("DOPEIPTV_ICNS") or None,
    bundle_identifier=BUNDLE_ID,
    version=VERSION,
    info_plist={
        'CFBundleName': APP_NAME,
        'CFBundleDisplayName': APP_NAME,
        'CFBundleShortVersionString': VERSION,
        'CFBundleVersion': VERSION,
        'LSMinimumSystemVersion': os.environ.get("DOPEIPTV_MACOS_MIN", "").strip() or '11.0',
        'NSHighResolutionCapable': True,
        'NSPrincipalClass': 'NSApplication',
        'NSHumanReadableCopyright': 'GPL-3.0-or-later',
        'LSApplicationCategoryType': 'public.app-category.video',
        # dopeiptv:// links open the app (core/commands.py); macOS hands a
        # running app the link as an event (app.py, _watch_link_events).
        # AirPlay: AVFoundation loads an http:// stream (most providers'
        # HLS, and the bridge on this computer) only with this; nothing
        # else in the app goes through App Transport Security.
        'NSAppTransportSecurity': {
            'NSAllowsArbitraryLoadsForMedia': True,
            'NSAllowsLocalNetworking': True,
        },
        # macOS 15 asks before an app reaches the home network (AirPlay's
        # bridge, Chromecast, DLNA, Kodi, boxes); this is what it shows.
        'NSLocalNetworkUsageDescription':
            'dopeIPTV finds and plays on TVs, boxes and media servers on your home network.',
        # Power off when recordings are done (core/power_off.py): System
        # Events shuts the Mac down. Without it a hardened, notarized app's
        # Apple Event may be refused with no question asked.
        'NSAppleEventsUsageDescription':
            'dopeIPTV asks System Events to shut down the Mac when you chose to power off '
            'once the recordings are done.',
        # The Bonjour services AirPlay looks for, declared as macOS 15's
        # local-network rules want: Apple TVs (_airplay) and their sound
        # (_raop).
        'NSBonjourServices': ['_airplay._tcp', '_raop._tcp'],
        'CFBundleURLTypes': [{
            'CFBundleURLName': 'io.github.slimture.dopeIPTV.link',
            'CFBundleURLSchemes': ['dopeiptv'],
        }],
    },
)
