"""Application entry point: icon generation, desktop integration, main()."""

from __future__ import annotations

import os
import sys

from PyQt6.QtCore import QSettings, Qt, QTimer
from PyQt6.QtWidgets import (
    QApplication, QProxyStyle, QPushButton, QStyle,
)


class _NoButtonIconsStyle(QProxyStyle):
    """Clean, text-only dialog buttons everywhere. Two platform-theme defaults
    are overridden: the icons Qt puts on OK / Cancel / Save buttons (a green
    tick, a red cross, ...), and the mnemonic underline drawn under a button
    letter (the 'O' in OK, the 'C' in Cancel). The underline override is scoped
    to push buttons, so menus keep their accelerator underlines; everything else
    defers to the real platform style, so nothing else changes on any OS."""

    def styleHint(self, hint, option=None, widget=None, returnData=None):
        if hint == QStyle.StyleHint.SH_DialogButtonBox_ButtonsHaveIcons:
            return 0
        if (hint == QStyle.StyleHint.SH_UnderlineShortcut
                and isinstance(widget, QPushButton)):
            return 0
        return super().styleHint(hint, option, widget, returnData)

from . import APP_NAME, BUILD_VERSION, ORG
from .core.log import configure_logging, log
from .providers.client import OfflineClient, make_client, wrong_login
from .ui.main_window import MainWindow
from .media.players import _libmpv, _libmpv_error, embedded_playback_reason

_SUPPRESSED_QT_WARNINGS = (
    b"Failed to register with host portal",
    b"Got leave event for surface",
    # Wayland, on every focus change while no text field has focus: Qt's
    # text-input-v3 bookkeeping, dozens a minute and nothing the app can act on.
    b"QWaylandTextInputv3::disableSurface",
    # macOS, on drawing the Hindi name in the language list: the system
    # font has no OpenType tables for Devanagari and Qt shapes it without.
    b"OpenType support missing for",
    # Channel logos and posters from providers are often PNGs with a chunk
    # out of place or twice ("eXIf: duplicate", "iCCP: out of place"). They
    # load and show fine; libpng only says so, a line per image.
    b"libpng warning:",
)
_original_msg_handler = None
#: Where the native crash handler writes this run (_install_crash_hooks):
#: the crash file the next start offers to send, or the terminal.
_crash_target = None
#: Qt's last few warnings: the reason a fatal error gives is often in the
#: line before it ("qt.qpa.xcb: could not connect to display").
_QT_LAST_WORDS: list[str] = []
_QT_LAST_KEPT = 6

# Every Qt module the app imports (tests/test_flatpak_manifest.py keeps the
# list whole), QtDBus on Linux alone. The self-check loads each: a package
# whose Qt cannot load one - a library it links that the package lacks, as
# the Flatpak's network library lacked Kerberos' (#36) - fails its build,
# not its users' start.
QT_MODULES = ("QtCore", "QtGui", "QtWidgets", "QtNetwork", "QtOpenGL",
              "QtOpenGLWidgets")
QT_MODULES_LINUX = ("QtDBus",)
#: The global QPixmapCache's limit, in KB: the lists' scaled logos.
PIXMAP_CACHE_KB = 32 * 1024


def _qt_modules_missing() -> list[str]:
    """The Qt modules of QT_MODULES this package cannot load, with why."""
    import importlib
    names = QT_MODULES + (QT_MODULES_LINUX if sys.platform.startswith("linux") else ())
    missing = []
    for name in names:
        try:
            importlib.import_module("PyQt6." + name)
        except (ImportError, OSError) as e:
            missing.append(f"{name} ({e})")
    return missing


def _authorities_missing() -> str:
    """Why this package cannot check a certificate, "" when it can: the list
    of authorities it carries (certifi's) - all a packaged Python has, which
    does not find the system's."""
    import ssl

    from .core import nerd
    path = nerd.ca_file()
    if not path:
        return "this package has no list of certificate authorities"
    try:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.load_verify_locations(cafile=path)
    except (OSError, ssl.SSLError) as e:
        return f"the list of certificate authorities could not be read ({e})"
    found = ctx.cert_store_stats()["x509_ca"]
    return "" if found >= 50 else f"the list of certificate authorities holds only {found}"


def _media_readers_missing() -> str:
    """Why this package's player or ffmpeg cannot read every kind of stream
    the app opens (core/media_check.py), "" when both can. A package's own
    ffmpeg - the frozen builds' and the Flatpak's - must be there: Windows
    shipped none and Apple Silicon one without DASH (Homebrew's), and each
    played less than the rest without a word."""
    from .core import media_check
    from .core.recording import RecordingManager
    from .media.players import throwaway_mpv
    problems = []
    core = throwaway_mpv()
    if core is not None:
        try:
            names = media_check.player_names(core)
        except Exception as e:
            names = frozenset()
            problems.append(f"the player's readers could not be read ({e})")
        finally:
            core.terminate()
        missing = media_check.mpv_lacks(names) if names else []
        if missing:
            problems.append("the player cannot read " + ", ".join(missing))
    packaged = getattr(sys, "frozen", False) or bool(os.environ.get("FLATPAK_ID"))
    exe = RecordingManager.ffmpeg()
    if exe is None:
        if packaged:
            problems.append("this package has no ffmpeg")
    else:
        lacks = media_check.ffmpeg_lacks(exe)
        if lacks:
            problems.append(f"its ffmpeg ({exe}) has no " + ", ".join(lacks))
    return "; ".join(problems)


def _qt_message_filter(msg_type, context, message):
    msg_bytes = message.encode("utf-8", "replace") if isinstance(message, str) else message
    for pattern in _SUPPRESSED_QT_WARNINGS:
        if pattern in msg_bytes:
            return
    _keep_qt_words(msg_type, context, message)
    if _original_msg_handler is not None:
        _original_msg_handler(msg_type, context, message)
        return
    # PyQt answers None for Qt's own default handler, so there was nothing to
    # hand the message on to and every Qt warning was dropped - including
    # the one line a fatal error prints before Qt aborts, which is how a
    # start-up crash came to say nothing at all ("Fatal Python error:
    # Aborted", and no reason). They go to the log now.
    from PyQt6.QtCore import QtMsgType
    text = (message if isinstance(message, str)
            else bytes(message).decode("utf-8", "replace"))
    if msg_type == QtMsgType.QtDebugMsg:
        log.debug("qt: %s", text)
    elif msg_type == QtMsgType.QtInfoMsg:
        log.info("qt: %s", text)
    elif msg_type == QtMsgType.QtWarningMsg:
        log.warning("qt: %s", text)
    else:
        log.error("qt: %s", text)


from .core.stores import PlaylistStore
from .ui.theme import apply_theme, build_style


# The icon is drawn in ui/app_icon.py (the blue one and the others to pick);
# the names stay importable from here for packaging/gen_icon*.py.
from .ui.app_icon import (  # noqa: F401
    ICON_SAFE_INSET, install_icon, make_app_icon,
)


def _close_on_interrupt(window) -> bool:
    """Ctrl+C in the terminal the app was started from closes the window
    as its close button does - the player, recordings and settings let go
    in order, without the window's question about recordings due (it was
    asked from the terminal) - instead of a KeyboardInterrupt raised inside
    whatever Qt callback ran then, which read as a crash. SIGTERM - the
    session ending, ``kill`` - and SIGHUP, the terminal closing (left alone
    where ``nohup`` ignores it), close it the same way: they ended the
    process at once, the rewind buffer's files left on the disk. The same
    signal a second time ends the process at once; the other one does not,
    since a session that ends sends both. Python only sees a signal while
    it runs, so a light tick keeps it looking."""
    import signal

    asked: list[int] = []

    def ask(sig, _frame) -> None:
        signal.signal(sig, signal.SIG_DFL)
        asked.append(sig)
        if len(asked) > 1:
            return
        log.info("%s: closing the window",
                 "Ctrl+C" if sig == signal.SIGINT else signal.Signals(sig).name)
        # Asked from outside: no question in the window on the way
        # (ui/mw_rec_close.py) - a server that runs carries recordings on.
        window._close_forced = True
        QTimer.singleShot(0, window.close)

    try:
        signal.signal(signal.SIGINT, ask)
        signal.signal(signal.SIGTERM, ask)
        hup = getattr(signal, "SIGHUP", None)
        if hup is not None and signal.getsignal(hup) is not signal.SIG_IGN:
            signal.signal(hup, ask)
    except (ValueError, OSError):       # not the main thread, or no SIGINT
        return False
    tick = QTimer(window)
    tick.timeout.connect(lambda: None)
    tick.start(500)
    window._interrupt_tick = tick
    return True


def _keep_qt_words(msg_type, context, message) -> None:
    """Qt's last words before it aborts, in the crash file: a fatal error at
    start - no display to connect to, no platform plugin - wrote only
    "Fatal Python error: Aborted" there, its reason went to a terminal
    nobody had open. The last few warnings are kept so the line that says
    why goes with it; the words are masked as the log masks them."""
    try:
        from PyQt6.QtCore import QtMsgType
        text = (message if isinstance(message, str)
                else bytes(message).decode("utf-8", "replace")).strip()
        category = getattr(context, "category", None) or ""
        if category and category != "default":
            text = f"{category}: {text}"
        if msg_type != QtMsgType.QtFatalMsg:
            if msg_type in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg):
                _QT_LAST_WORDS.append(text[:500])
                del _QT_LAST_WORDS[:-_QT_LAST_KEPT]
            return
        target = _crash_target
        if target is None or target is sys.stderr:
            return                      # a terminal shows Qt's own words
        from .core.log import redact_text
        lines = [*_QT_LAST_WORDS, text[:2000]]
        target.write("".join(f"Qt: {redact_text(ln)}\n" for ln in lines))
        target.flush()
    except Exception:
        pass


def _install_crash_hooks() -> None:
    """Print genuinely-uncaught Python exceptions to stderr with an
    explicit flush. Newer PyQt6 turns unhandled slot exceptions into
    qFatal -> SIGABRT before Python's default excepthook manages to
    flush its buffered stderr traceback, so we lose the diagnostic
    just when we most need it. Routine network / DNS failures are
    filtered out - the app handles them and there's no signal in
    printing them."""
    import faulthandler
    import io
    import socket
    import threading
    import traceback

    _QUIET_EXC_NAMES = {
        "requests.exceptions.ConnectionError",
        "requests.exceptions.ConnectTimeout",
        "requests.exceptions.ReadTimeout",
        "requests.exceptions.SSLError",
        "urllib3.exceptions.MaxRetryError",
        "urllib3.exceptions.NewConnectionError",
        "urllib3.exceptions.NameResolutionError",
        "urllib3.exceptions.ConnectTimeoutError",
        # A Chromecast let go of while its own thread was still connecting:
        # the app's doing, and the thread ends as it should.
        "pychromecast.error.PyChromecastStopped",
    }

    # A connection cut, refused or timed out, a name not found - by class:
    # a built-in's name is "builtins.<name>", so a list of names missed
    # them. Never OSError itself: a full disk or a file that may not be
    # read is a fault to hear about.
    routine = (ConnectionError, TimeoutError, socket.gaierror)

    def _is_quiet(exc_type) -> bool:
        if isinstance(exc_type, type) and issubclass(exc_type, routine):
            return True
        try:
            name = f"{exc_type.__module__}.{exc_type.__name__}"
        except Exception:
            return False
        return name in _QUIET_EXC_NAMES

    def _hook(exc_type, exc_value, exc_tb):
        if _is_quiet(exc_type):
            log.debug("uncaught, and routine: %s: %s", getattr(exc_type, "__name__", exc_type), exc_value)
            return
        if isinstance(exc_type, type) and issubclass(exc_type, KeyboardInterrupt):
            # Ctrl+C in the terminal, raised in whatever Qt callback ran
            # then: the person's wish to stop, never a crash to report.
            log.info("interrupted (Ctrl+C)")
            return
        buf = io.StringIO()
        traceback.print_exception(exc_type, exc_value, exc_tb, file=buf)
        # Through the logger, so the traceback also lands in the log file
        # (DOPEIPTV_LOG_FILE) that gets attached to bug reports, redacted
        # like every other line; its stderr handler flushes each record.
        text = buf.getvalue()
        try:
            log.error("CRASH: uncaught exception\n%s", text.rstrip())
        except Exception:
            try:
                sys.stderr.write("\n[dopeIPTV] CRASH: uncaught exception\n" + text)
                sys.stderr.flush()
            except Exception:
                pass
        # A report is optional. Preserve the diagnostic first, even on exit.
        try:
            from .core import report
            report.notify_error(text)
        except Exception:
            pass

    def _thread_hook(args):
        _hook(args.exc_type, args.exc_value, args.exc_traceback)

    def _unraisable_hook(args):
        # PyQt on newer Python routes exceptions from queued slot
        # delivery through sys.unraisablehook. Same filter applies.
        _hook(args.exc_type, args.exc_value, args.exc_traceback)

    sys.excepthook = _hook
    threading.excepthook = _thread_hook
    sys.unraisablehook = _unraisable_hook
    # C-level crashes (segfault before qFatal, mpv, GL) - dump a
    # native backtrace to stderr.
    #
    # NOT on Windows: libmpv/ffmpeg raise benign first-chance SEH exceptions
    # (code 0xe24c4a02) as part of normal playback, and faulthandler's
    # all-threads stack walk in response to each one itself access-violates,
    # turning harmless exceptions into a hard crash the moment you play a
    # stream. Linux/macOS never raise those SEH exceptions, so faulthandler is
    # kept there unchanged.
    if sys.platform != "win32":
        # From a terminal, to it; otherwise to a file in the log folder,
        # which the next start reads and offers to send (Help > reports).
        target = sys.stderr
        try:
            from .core import report
            from .core.log import log_dir
            report.set_pending_crash(report.take_last_crash(log_dir()))
            if not (sys.stderr and sys.stderr.isatty()):
                target = report.open_crash_file(log_dir())
        except Exception:
            target = sys.stderr
        try:
            faulthandler.enable(file=target, all_threads=True)
        except Exception:
            pass
        global _crash_target
        _crash_target = target


#: How long the window's thread may go without answering before the debug
#: log says where it is (_watch_stalls), and how often that is looked at.
STALL_S = 3.0
STALL_LOOK_S = 1.0


def _watch_stalls(app, stall_s: float = STALL_S, every: float = STALL_LOOK_S) -> bool:
    """With DOPEIPTV_LOG=debug only: when the window's thread has not
    answered for *stall_s* (GNOME's spinning pointer, a window that takes no
    clicks), the log says where that thread is - its stack, code lines
    only, no values - once per stall. A daemon thread that only reads; off
    unless debugging. Whether it was started."""
    import logging
    if not log.isEnabledFor(logging.DEBUG):
        return False
    import threading
    import time
    import traceback
    beat = [time.monotonic()]
    timer = QTimer(app)
    timer.setInterval(max(50, int(every * 500)))
    timer.timeout.connect(lambda: beat.__setitem__(0, time.monotonic()))
    timer.start()
    app._dopeiptv_stall_timer = timer          # kept alive with the app
    main_id = threading.main_thread().ident

    def watch() -> None:
        told = 0.0
        while True:
            time.sleep(every)
            try:
                last = beat[0]
                gap = time.monotonic() - last
                if gap < stall_s or last == told:
                    continue
                told = last
                frame = sys._current_frames().get(main_id) if main_id else None
                stack = "".join(traceback.format_stack(frame)) if frame is not None else "?"
                log.debug("stall: the window's thread has not answered for %.1f s, at:\n%s",
                          gap, stack)
            except Exception:
                pass                    # a diagnosis never stands in the way

    threading.Thread(target=watch, name="dopeiptv-stall-watch", daemon=True).start()
    return True


def _watch_link_events(app, window) -> None:
    """macOS hands a dopeiptv:// link to a running app as an event, not on
    the command line. Elsewhere no such event ever comes, and a filter on
    the whole application is a call into Python for every event the app
    has: none there."""
    if sys.platform != "darwin":
        return
    from PyQt6.QtCore import QObject
    from PyQt6.QtGui import QFileOpenEvent

    from .core.commands import parse_link

    class _Links(QObject):
        def eventFilter(self, obj, event):  # noqa: N802 - Qt's name
            if isinstance(event, QFileOpenEvent):
                url = event.url().toString() if event.url().isValid() else event.file()
                cmd = parse_link(url) if url.lower().startswith("dopeiptv://") else None
                if cmd is not None:
                    window.handle_command(cmd)
                    return True
            return False
    window._link_filter = _Links(window)
    app.installEventFilter(window._link_filter)


def _finish_reset() -> None:
    """The second half of Settings -> Reset all (core/reset.finish): the
    cache, the logs and the app's yt-dlp emptied again before anything opens
    them. Never in the way of starting."""
    try:
        from .core import backup, reset
        reset.finish(os.path.dirname(backup.pending_path()))
    except Exception as e:
        log.warning("reset: folders not emptied: %s", e)


def _put_restore_in_place() -> bool | None:
    """A backup staged in Settings put in place (core/backup.apply_pending):
    None when none waited, else whether it went in. Never in the way of
    starting. Once it went in, sync joins again as a newcomer
    (core/sync.rejoin): the older backup never removes or overwrites the
    other computers' newer data."""
    try:
        from .core import backup
        return backup.put_back_waiting()
    except Exception as e:
        log.warning("restore: not put in place: %s", e)
        return None


def _move_m3u_ids(settings, store) -> None:
    """M3U sources onto stable channel ids before any store or client reads
    them (core/m3u_ids.start). Never in the way of starting."""
    try:
        from .core import m3u_ids
        from .providers.epg import _epg_cache_dir
        m3u_ids.start(settings.raw(), store.playlists(), str(_epg_cache_dir()))
    except Exception as e:
        log.warning("m3u ids: not moved: %s", e)


def _settings_at_start():
    """The settings as this start reads them, an older app's carried over -
    the steps main() takes before the window (tests/test_upgrade.py starts
    today's app on what each older release left by these same steps)."""
    # The settings as the profile in use sees them (core/profiles.py): its
    # own favorites, history, look... under its name, the household's as
    # they are.
    from .core import profiles
    settings = profiles.ProfileSettings(ORG, ORG)
    # The supporter key and its icon switch are gone (1.6.11): what an older
    # app kept of them is removed from the settings file; 1.6.10's heart
    # switch, turned on by hand, is the picker's heart (app_icon.carry_over).
    from .ui import app_icon as _icon
    _icon.carry_over(settings)
    for gone in ("supporter_key", "supporter_icon"):
        try:
            if settings.contains(gone):
                settings.remove(gone)
        except Exception as e:
            log.warning("settings: %s not removed: %s", gone, e)
    return settings


def _profiles_at_start(settings, first_name: str) -> None:
    """The first start with profiles makes everything so far the first
    profile's (copied - the old keys stay for a downgrade); then the one
    used last is the one in use, before anything reads its settings.
    *first_name*: that profile's name, in the app's language."""
    from . import __version__
    from .core import profiles
    profiles.start(settings, _profile_files(), first_name, __version__)


def _sources_at_start(settings) -> PlaylistStore:
    """The sources, an M3U source's channels on stable ids before any store
    or client reads them, and this install's id at the media servers; a
    source an older release named by its address with the login in it
    named by its host (PlaylistStore.rename_login_names)."""
    store = PlaylistStore(settings)
    try:
        store.rename_login_names()
    except Exception as e:          # a name is never worth a failed start
        log.warning("sources: not renamed: %s", e)
    _move_m3u_ids(settings, store)
    # This install's id at Jellyfin, Emby and Plex, before the first client.
    from .providers import mediaserver
    mediaserver.install_device_store(settings)
    return store


def _profile_files() -> list:
    """The three files beside the app's settings that hold a profile's own
    keys too (resume positions, followed series, the watched marks' cache),
    as the window opens them (main_window._open_*_settings)."""
    ini, user = QSettings.Format.IniFormat, QSettings.Scope.UserScope
    return [QSettings(ini, user, ORG, name) for name in ("resume", "follow", "cache")]


def main() -> int:
    """Launch the application."""
    # importlib whole on this thread before any other starts: a first import
    # of it on a worker thread, beside another's, could leave the import
    # machinery half made on Python 3.12.3 (NameError: name 'sys').
    import importlib.util  # noqa: F401
    # PyInstaller's windowed (no-console) build - our Windows release - leaves
    # sys.stdout (and sometimes sys.stderr) as None. Any print()/flush() then
    # crashes with "'NoneType' object has no attribute 'write'/'flush'" - which
    # is exactly what bit the shutdown flush below, and would bite every stray
    # debug print too. Give them a throwaway sink so all output is harmless.
    # No-op where a real console exists (Linux/macOS, or the dev console build).
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")
    # A start by a dopeiptv:// link takes the link and nothing after it:
    # what follows is the link's own text (core/commands.own_arguments), and
    # neither the options below nor Qt's own ever read it.
    from .core.commands import is_link, own_arguments
    sys.argv[1:] = own_arguments(sys.argv[1:])
    configure_logging()
    # Nothing to dopeiptv.org until the sources are known to check it against.
    from .core import site_out
    site_out.require_settings()
    # What the player's libraries were taken from, said now the log is up
    # (dopeiptv.py and media/players.py chose them before it was).
    from .core import host_libs
    host_libs.report()
    # One unconditional startup line so packaging smoke tests can prove
    # Python + our package imported cleanly before any GL/Qt init runs.
    log.info("%s starting", BUILD_VERSION)

    if "--self-check" in sys.argv:
        # GUI-less packaging check: did the *bundled* libmpv load? This runs
        # the frozen bundle without creating a QApplication, which aborts
        # under headless CI (no GPU) long before the app would otherwise
        # report whether libmpv is present. It lets CI prove the embedded
        # player is wired up on a machine with no system mpv - the exact case
        # that used to slip through because the build host had mpv installed.
        missing_qt = _qt_modules_missing()
        if missing_qt:
            log.error("self-check: Qt could not load %s", "; ".join(missing_qt))
            return 1
        log.info("self-check: every Qt module the app uses loads")
        if _libmpv is None:
            reason = _libmpv_error
        else:
            reason = embedded_playback_reason()
        if reason:
            log.error("self-check: embedded playback DISABLED: %s", reason)
            return 1
        from .core import host_libs
        log.info("self-check: embedded playback OK (%s libmpv loaded)",
                 "the system's" if host_libs.CHOSEN[0] else "bundled")
        problem = _media_readers_missing()
        if problem:
            log.error("self-check: %s", problem)
            return 1
        log.info("self-check: the player and ffmpeg read DASH, HLS, MP4 and MPEG-TS")
        problem = _authorities_missing()
        if problem:
            log.error("self-check: %s", problem)
            return 1
        log.info("self-check: the list of certificate authorities is in the package")
        if sys.platform == "win32" and getattr(sys, "frozen", False):
            # libmpv hard-links vulkan-1.dll, which Windows does not ship:
            # graphics drivers do. The build machine has one, so the load
            # above succeeds there whether or not the bundle carries its own
            # copy - which is how 1.2.11 shipped without one and had no
            # in-app video on any PC whose driver predates Vulkan (#19).
            # The bundle dir is first in the DLL search order, so if the
            # loaded copy is not the bundled one, the bundle has none.
            from .core.platform_windows import loaded_module_path
            bundle = getattr(sys, "_MEIPASS", "") or ""
            loaded = loaded_module_path("vulkan-1.dll")

            def _same(a: str, b: str) -> bool:
                return (os.path.normcase(os.path.realpath(a))
                        == os.path.normcase(os.path.realpath(b)))
            if loaded is None:
                # A static import is loaded with the DLL, so not loaded
                # means this libmpv build does not link it at all.
                log.info("self-check: libmpv does not link vulkan-1.dll")
            elif not _same(os.path.dirname(loaded), bundle):
                log.error("self-check: vulkan-1.dll must come from the "
                          "bundle (%s) but was loaded from %s - libmpv "
                          "will not load on a PC without a Vulkan driver",
                          bundle, loaded)
                return 1
            else:
                log.info("self-check: vulkan-1.dll loaded from the bundle "
                         "(%s)", loaded)
        if sys.platform == "darwin" and getattr(sys, "frozen", False):
            # The app updates itself with the .dmg for its own CPU; a build
            # that cannot tell which (a universal2 Python's "universal2"
            # once) offers every Mac the download page instead.
            from .core import macupdate
            if macupdate.arch() is None:
                log.error("self-check: this build cannot tell its CPU, so "
                          "it cannot update itself")
                return 1
            log.info("self-check: updates itself with the %s .dmg",
                     macupdate.arch())
        # Every shipped language must actually load from THIS bundle. The
        # locale JSONs live outside the code archive in frozen builds, so a
        # packaging slip silently collapses the picker to English-only (the
        # 1.0.0 regression) - fail the build loudly instead.
        # Each file is read here: the app itself reads only the one in use.
        from .i18n import LANGUAGES, _NATIVE_NAMES, broken_languages
        broken = broken_languages()
        missing = [c for c in _NATIVE_NAMES if c not in LANGUAGES or c in broken]
        if missing:
            log.error(
                "self-check: %d language(s) did not load from the bundle: %s",
                len(missing), ", ".join(missing))
            return 1
        log.info("self-check: all %d languages loaded", len(LANGUAGES))
        if sys.platform in ("darwin", "win32") and getattr(sys, "frozen", False):
            # The system's media controls come through a bridge (PyObjC's
            # MediaPlayer, PyWinRT) whose pieces the freezer has to be told
            # about; a bundle without them runs - without the controls.
            from .services.media_session import bundle_problem
            problem = bundle_problem()
            if problem:
                log.error("self-check: the system's media controls are not "
                          "in this bundle: %s", problem)
                return 1
            log.info("self-check: the system's media controls are in the "
                     "bundle")
        if sys.platform == "darwin" and getattr(sys, "frozen", False):
            # AirPlay goes through PyObjC's AVFoundation and AVKit, which
            # the freezer has to be told about just the same.
            from .services.airplay_macos import bundle_problem as airplay_problem
            problem = airplay_problem()
            if problem:
                log.error("self-check: AirPlay (AVFoundation, AVKit) is not "
                          "in this bundle: %s", problem)
                return 1
            log.info("self-check: AirPlay is in the bundle")
        # The programme guide is parsed by this same executable started as a
        # process of its own (providers/epg.py). A bundle that cannot do that
        # still parses in the app, slowly - the regression this catches.
        from .providers.epg import XmltvGuide
        probe = XmltvGuide(None)
        if not probe._parse_elsewhere(
                b'<tv><channel id="c1"><display-name>One</display-name>'
                b'</channel></tv>') or probe._by_name.get("one") != "c1":
            log.error("self-check: the guide parse process did not run "
                      "from this bundle")
            return 1
        log.info("self-check: the guide parse process works")
        return 0

    _install_crash_hooks()
    # Official, modified or from source (core/build_check.py): worked out on
    # a thread of its own while the window comes up, never in its way.
    try:
        from .core import build_check
        build_check.start()
    except Exception as e:
        log.warning("build: check not started (%s)", e)
    global _original_msg_handler
    from PyQt6.QtCore import qInstallMessageHandler
    _original_msg_handler = qInstallMessageHandler(_qt_message_filter)

    if _libmpv is None:
        log.warning("Embedded playback disabled: %s", _libmpv_error)

    if _libmpv is not None:
        os.environ.setdefault("LC_NUMERIC", "C")

    if sys.platform == "darwin":
        from .core.platform_macos import fix_app_name
        fix_app_name(APP_NAME)
        if _libmpv is not None:
            from .core.platform_macos import setup_opengl
            setup_opengl()
    elif sys.platform == "win32" and _libmpv is not None:
        from .core.platform_windows import setup_opengl
        setup_opengl()

    if "--video-check" in sys.argv:
        # Packaging check: the picture drawn on a thread of its own, its GL
        # context made and a generated test picture shown (exit 0); 3 when
        # this machine cannot try (no threaded OpenGL, no screen), 1 when it
        # could and drew nothing.
        from .media.video_thread import video_check
        return video_check()

    # The settings files hold every login and token: this user's alone
    # before the restore below or anything else writes them.
    from .core import settings_files
    settings_files.protect()

    # A backup restored over everything in Settings waits for this moment:
    # put in place before anything reads the settings it replaces (the size
    # of the interface below included) - but only by a start that opens the
    # window. One with a command (--play, a dopeiptv:// link) may hand it to
    # a copy still running and end: that copy holds its stores in memory
    # and would write them over the restore as it closes. Such a start puts
    # the restore in place once it knows no copy took the command.
    from .core.commands import parse_command
    command = parse_command(sys.argv[1:])
    if command is None and any(is_link(a) for a in sys.argv[1:]):
        # A link that asks nothing the app knows: the window comes forward -
        # never a second copy of the app for every such link a page opens.
        command = {"open": True}
    restored = _put_restore_in_place() if command is None else None

    # Opt-in X11/XWayland backend (Settings > "Run via X11"). Must be set
    # before QApplication. Guarded so it can never wedge startup: Linux only,
    # never overrides a user-set QT_QPA_PLATFORM, and `--no-x11` bypasses it
    # if XWayland is ever unavailable and the app won't open.
    if (sys.platform.startswith("linux")
            and "--no-x11" not in sys.argv
            and not os.environ.get("QT_QPA_PLATFORM")):
        try:
            if QSettings(ORG, ORG).value("force_x11", "false") == "true":
                os.environ["QT_QPA_PLATFORM"] = "xcb"
        except Exception:
            pass

    # Hardware decoding "On - direct" (zero-copy): VA-API's frames reach
    # OpenGL through EGL, which Qt's X11 plugin draws with only when asked
    # (Wayland is EGL already). Any profile's choice counts - which one
    # plays is known only later - and only where this system has an EGL.
    # A QT_XCB_GL_INTEGRATION the person set is theirs. core/hwdec.py.
    if sys.platform.startswith("linux"):
        try:
            from .core import hwdec
            s = QSettings(ORG, ORG)
            wanted = hwdec.egl_wanted(hwdec.hwdec_values(s.allKeys(), s.value))
            if wanted and hwdec.egl_present() and hwdec.choose_egl(os.environ, True):
                log.info("hardware decoding direct: Qt draws through EGL on X11")
        except Exception:
            pass

    # Settings -> Appearance -> Size of text and controls: Qt scales the
    # whole interface, so text, icons and rows stay in proportion. Read
    # before QApplication, like the X11 choice above; a QT_SCALE_FACTOR the
    # user set in the environment wins.
    if not os.environ.get("QT_SCALE_FACTOR"):
        try:
            from .ui.theme import ui_scale_factor
            factor = ui_scale_factor(QSettings(ORG, ORG).value("ui_scale", "100"))
            if factor:
                os.environ["QT_SCALE_FACTOR"] = str(factor)
                log.info("interface size %d%%", round(factor * 100))
        except Exception:
            pass

    # Qt reads options of its own from what it is handed (-platform,
    # -platformpluginpath, -style, -stylesheet...). A start by a link hands
    # it the program's name and nothing else: whatever stands beside a link
    # is never Qt's to act on. The person's own command line is as before.
    linked = any(is_link(a) for a in sys.argv[1:])
    # On Linux no dialog is ever the desktop's own (ui/file_pick.py): a
    # file dialog asked for as Qt's own was made the GTK way first.
    from .ui import file_pick
    file_pick.own_dialogs_only()
    app = QApplication(sys.argv[:1] if linked else sys.argv)
    # QApplication has just set every locale category from the environment
    # (a LC_ALL there wins over the LC_NUMERIC above): put the one libmpv
    # needs back now, on this thread, before any worker makes a core
    # (media/players.numeric_c; every core is made after it again).
    if _libmpv is not None:
        from .media.players import numeric_c
        numeric_c()
    # A command (--play, --channel, a dopeiptv:// link) goes to the copy
    # already running, if there is one; this start then ends here.
    if command is not None:
        from .core.instance import send_to_running
        if send_to_running(command):
            return 0
        # This start opens the window: the restore goes in now (the X11
        # choice and the interface size above came from the settings as they
        # were, for this one start).
        restored = _put_restore_in_place()
    # Cyclic garbage collection on the GUI thread only: collected on a pool
    # thread, a cycle holding Qt objects segfaults (see core/gcguard.py).
    from .core.gcguard import GcGuard
    GcGuard(app)
    # Every way between Qt and Python - a signal, an event, each list row a
    # delegate paints, many a widget call, every video frame - takes the
    # interpreter lock, and while pool threads were busy in Python (lists,
    # guide, artwork) each one waited out their 5 ms turn: building Home's
    # 18 cards took 9 s instead of 16 ms next to two busy threads, and the
    # window and the player crawled whenever anything loaded. 0.2 ms brings
    # that to 0.5 s. Windows rounds a wait under 1 ms down to none, which
    # would have busy threads trade the lock back and forth all the time.
    sys.setswitchinterval(0.001 if sys.platform == "win32" else 0.0002)
    # Base the proxy on Fusion, not the native platform style: the app is
    # fully QSS-themed anyway, and the native macOS style ignores QSS
    # subcontrol arrows (spin-box steppers, combo-box ▼), leaving bare boxes.
    # Fusion renders the stylesheet faithfully on every OS.
    from PyQt6.QtWidgets import QStyleFactory
    _base = QStyleFactory.create("Fusion")
    app.setStyle(_NoButtonIconsStyle(_base if _base is not None
                                     else app.style()))
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(ORG)
    app.setApplicationDisplayName(APP_NAME)
    # A Reset all's folders emptied again, now that their names are known
    # and before anything opens them (core/reset.finish).
    _finish_reset()
    # The cache holds the providers' lists, a portal's links with its MAC:
    # this user's alone before anything writes there.
    from .core.source_files import private_cache
    private_cache()
    # The window's app_id: "dopeiptv", or the name of the entry this run was
    # started from when that is a copy of ours (see launched_app_id).
    try:
        from .core.desktop_entry import launch_choice
        found, why = launch_choice()
        app_id = found or "dopeiptv"
    except Exception:
        app_id, why = "dopeiptv", "default"
    app.setDesktopFileName(app_id)
    if sys.platform.startswith("linux"):
        # Which entry the dock ties the window to, and why: the first thing
        # to know when a window comes up beside its pinned icon.
        log.info("window app_id %s (%s; %s session)", app_id, why,
                 os.environ.get("XDG_SESSION_TYPE") or "unknown")
    # Roomier global pixmap cache: the list/grid delegates memoise their
    # smooth-scaled logos and posters here (see ChannelDelegate._scaled_logo),
    # and the default 10 MB evicts them constantly with thousands of channels.
    # 32 MB holds several hundred of a row's small logos - far more than a
    # screen shows - without the 64 MB it once kept filling as a person
    # clicked from category to category.
    from PyQt6.QtGui import QPixmapCache
    QPixmapCache.setCacheLimit(PIXMAP_CACHE_KB)
    # The app's icon - the one picked on Settings > Appearance - drawn as
    # this system wants it (ui/app_icon.platform_icon: Apple's and GNOME's
    # margin, a retina Dock's size) and set for every window; on Linux also
    # written into the XDG icon theme, where Wayland takes it from.
    settings = _settings_at_start()
    from .ui import app_icon
    try:
        look = app_icon.chosen(settings)
    except Exception as e:          # an icon is never worth a failed start
        log.warning("app icon: %s", e)
        look = app_icon.DEFAULT
    app_icon.show(look, theme_icons=sys.platform.startswith("linux"))
    from .i18n import is_rtl, set_language, tr as _tr
    set_language(settings.value("language", "en"))
    _profiles_at_start(settings, _tr("profile_me"))
    from .ui.qt_i18n import apply_qt_language
    apply_qt_language(app)          # Qt's own buttons and dialogs too
    # Right-to-left languages (Arabic, Persian) mirror the whole UI.
    app.setLayoutDirection(
        Qt.LayoutDirection.RightToLeft if is_rtl()
        else Qt.LayoutDirection.LeftToRight)
    apply_theme(settings)
    app.setStyleSheet(build_style())
    from .ui.a11y import FocusRing
    FocusRing(app)                  # where the keyboard is, in every dialog
    log.info("Qt platform: %s", app.platformName())
    if _libmpv is not None:
        # X11 aborts outright on a GL widget without GLX; see probe_opengl.
        from .media.players import probe_opengl
        probe_opengl(app.platformName())
        # DOPEIPTV_GUI_RENDER=tuned only; nothing otherwise.
        from .media.video_surface import prepare_gui_render
        prepare_gui_render()
    if _libmpv is not None:
        reason = embedded_playback_reason()
        if reason:
            log.warning("Embedded playback disabled: %s", reason)
        else:
            log.info("Embedded playback: enabled")
    store = _sources_at_start(settings)

    # Open the window IMMEDIATELY - no splash, no blocking authenticate.
    # The client is built from the stored playlist and credentials are
    # verified in the background after the window is up: content loads as
    # soon as the server answers (or from the on-disk list/EPG caches), and
    # a genuine credential rejection surfaces as an in-window warning that
    # points at Settings -> Playlists.
    # Nerd's profile before the first client is made (the window installs it
    # again): its user agent, headers and proxy, and the source's own route -
    # own DNS, a pinned certificate - are on that client from the start.
    from .core import nerd
    nerd.install(settings)
    pl = store.active()
    welcome = pl is None
    if welcome:
        # No provider configured yet (first run): "explore" mode with a
        # do-nothing client; the welcome screen offers to connect one.
        client = OfflineClient()
    else:
        client = make_client(pl)
        settings.setValue("server", pl["server"])
        settings.setValue("username", pl.get("username", ""))
        settings.setValue("password", pl.get("password", ""))

    w = MainWindow(client, settings, store)
    from .core import start_channel
    if start_channel.skips(command):
        # The command wins over "Start on the last channel" (mw_start_channel).
        w._start_channel_skip("the app was started with a command")
    w.show()
    _close_on_interrupt(w)
    if restored is not None:
        from .i18n import tr
        w._show_toast(tr("restore_done_start") if restored
                      else tr("restore_failed_start"), 8000)
    w._start_command_server()
    w._remote_apply()
    w._phone_apply()
    w._cast_rx_apply()
    w._server_apply()
    w._events_apply(started=True)
    _watch_link_events(app, w)
    _watch_stalls(app)
    if command is not None:
        # After the window and its source are up: a channel needs its list.
        QTimer.singleShot(1500, lambda: w.handle_command(command))
    if welcome and w._welcome_due():
        # The guide - unless the person chose their own files and radio
        # alone there (ui/mw_onboarding.FILES_ONLY_KEY): Settings > Sources
        # and the strip over the lists still add a source. "Start in TV
        # mode" asks the same and waits for it (mw_tv); a command that
        # plays something takes it away first (mw_commands).
        w.show_welcome()
    if "--updated" in sys.argv:
        # Opened by the installer at the end of an update (Windows,
        # packaging/windows/dopeiptv.nsi): it asks for the front itself.
        QTimer.singleShot(0, w._come_forward)
    for _ in range(5):
        app.processEvents()

    # Offline mode at the start (the system says there is no network): the
    # window shows what is downloaded, and nothing is asked of the source
    # until the network is back (ui/mw_offline.py logs in then, as here).
    from .core import offline
    if not welcome and offline.on():
        log.info("offline mode: the source is not asked at the start")
    if not welcome and not offline.on():
        import threading
        auth_err: list = [None]
        auth_ok: list = [None]

        def _do_auth():
            try:
                auth_ok[0] = client.authenticate()
            except Exception as exc:
                auth_err[0] = exc

        _t = threading.Thread(target=_do_auth, daemon=True)
        _t.start()

        def _check_auth() -> None:
            if _t.is_alive():
                QTimer.singleShot(500, _check_auth)
                return
            e = auth_err[0]
            if e is None:
                # Its account running out: said from this login's answer.
                w._expiry_check(pl, auth_ok[0])
                # A source with no favourites of its own offered another's, once.
                w._fav_carry_soon(pl)
            elif w._offline_unreached(e):
                # No network after all (the system did not say so): offline
                # mode, the downloads shown - never an error to click away.
                return
            # Nerd: the source's pinned server showed another certificate.
            if e is not None:
                from .ui.cert_trust import offer_review
                if offer_review(w, store, pl, w.switch_playlist):
                    return
            # Only a real credential rejection deserves a dialog; network
            # failures already surface through the list-load error paths and
            # recover by themselves (cooldown + caches).
            if wrong_login(e):
                from .i18n import tr
                from .ui import message_box
                where = f"{tr('settings_title')} → {tr('set_page_sources')}"
                message_box.warning(
                    w, tr("msg_connection_failed"),
                    f"{pl['name']}: {e}\n\n" + tr("msg_check_playlist_credentials", where=where))

        QTimer.singleShot(500, _check_auth)

    rc = app.exec()
    # After the event loop returns, MainWindow.closeEvent has already torn down
    # mpv, recording, casting and flushed all persistence. Letting the Python
    # interpreter then garbage-collect the Qt object tree (notably the libmpv
    # QOpenGLWidget) can segfault on shutdown - the C++ objects get freed in an
    # order sip/PyQt don't guarantee, especially on newer Pythons. Everything
    # important is already released, so exit hard and skip that GC teardown.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(rc if isinstance(rc, int) else 0)
