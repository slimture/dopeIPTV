"""The player's library found, and a stream opened in a window of its own
(launch_window): the app once more, in a process of its own."""

from __future__ import annotations

import os
import subprocess
from typing import Any

from ..core import offline
from ..core.log import log
from ..core.privacy import for_log

from PyQt6.QtCore import QCoreApplication, QObject, QTimer, pyqtSignal

from ..i18n import english, tr
from ..ui import message_box

from ..core.player_exec import address_scheme, fetchable

_libmpv_error: str | None = None

try:
    from . import dope_core as _libmpv
except Exception as _e:
    _libmpv = None  # type: ignore[assignment]
    _libmpv_error = f"{type(_e).__name__}: {_e}"


def throwaway_mpv(sound: bool = False, **options: Any):
    """A core that shows nothing: one that plays nothing either, to try
    options on (Nerd's checks), or with *sound* one that plays sound alone
    (media/side_music.py), *options* over these; None without libmpv, or
    where libmpv would make none. An option this libmpv lacks raises."""
    if _libmpv is None:
        return None
    made: dict[str, Any] = {"vo": "null", "terminal": False, "idle": True}
    if not sound:
        made["ao"] = "null"
    return _libmpv.MPV(**{**made, **options})


def lacks(option: str) -> bool:
    """Whether the player cannot do what *option* (mpv's name) asks, so that
    a choice of it is shown as one there is not."""
    return option in getattr(getattr(_libmpv, "MPV", None), "lacks", ())


# Set by probe_opengl() when the display offers no OpenGL at all.
_gl_error: str | None = None


def _glx_usable() -> bool | None:
    """Does the X server behind $DISPLAY offer a GLX window config at all?

    Asked through Xlib/GLX directly, because asking Qt is not safe: its GLX
    integration calls qFatal ("Could not initialize GLX") when it finds no
    matching FBConfig, and that aborts the process even for a bare
    QOpenGLContext. The attributes are the minimum Qt falls back to (RGBA,
    window-drawable, one bit per colour), so "none" here means Qt would
    fail too. False only on a definite no; None when it cannot tell - then
    nothing is disabled."""
    import ctypes
    try:
        x11 = ctypes.CDLL("libX11.so.6")
    except OSError:
        return None
    try:
        gl = ctypes.CDLL("libGL.so.1")
    except OSError:
        return False          # no GL library: Qt's GLX integration cannot load
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XDefaultScreen.argtypes = [ctypes.c_void_p]
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    x11.XFree.argtypes = [ctypes.c_void_p]
    gl.glXQueryExtension.argtypes = [ctypes.c_void_p,
                                     ctypes.POINTER(ctypes.c_int),
                                     ctypes.POINTER(ctypes.c_int)]
    gl.glXChooseFBConfig.restype = ctypes.c_void_p
    gl.glXChooseFBConfig.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                     ctypes.POINTER(ctypes.c_int),
                                     ctypes.POINTER(ctypes.c_int)]
    dpy = x11.XOpenDisplay(None)
    if not dpy:
        return None
    try:
        err, ev = ctypes.c_int(), ctypes.c_int()
        if not gl.glXQueryExtension(dpy, ctypes.byref(err), ctypes.byref(ev)):
            return False
        # GLX_DRAWABLE_TYPE=WINDOW, GLX_RENDER_TYPE=RGBA, R/G/B >= 1, None
        attrs = (ctypes.c_int * 11)(0x8010, 1, 0x8011, 1, 8, 1, 9, 1, 10, 1,
                                    0)
        n = ctypes.c_int(0)
        cfgs = gl.glXChooseFBConfig(dpy, x11.XDefaultScreen(dpy), attrs,
                                    ctypes.byref(n))
        if cfgs:
            x11.XFree(cfgs)
        return n.value > 0
    finally:
        x11.XCloseDisplay(dpy)


def probe_opengl(platform: str) -> None:
    """Find out, before any video surface exists, whether this display can
    give us OpenGL at all.

    On X11 without a usable GLX - a virtual machine with no 3D acceleration,
    a VNC or remote X session, a headless test runner - Qt does not fail a
    video widget gracefully: it aborts the whole process ("Could not
    initialize GLX") the moment one is created. With the answer in hand the
    window is built without the player, so the app opens and says why there is
    no picture instead of dying on launch. Only X11 is
    asked; elsewhere nothing changes."""
    global _gl_error
    if platform != "xcb":
        return
    if "egl" in os.environ.get("QT_XCB_GL_INTEGRATION", "").lower():
        return                # EGL chosen explicitly: GLX is not in play
    try:
        usable = _glx_usable()
    except Exception as e:    # never let the probe itself stop start-up
        log.warning("OpenGL probe failed: %s", e)
        return
    if usable is False:
        _gl_error = "this display offers no usable OpenGL (GLX), which the picture needs"


def opengl_available() -> bool:
    """False only when probe_opengl() found no OpenGL on this display."""
    return _gl_error is None


def embedded_playback_reason(localized: bool = False) -> str | None:
    """None when in-app video works; otherwise why not - in English for the
    log, or in the user's language (*localized*) for Settings."""
    say = tr if localized else english
    if _gl_error:
        return say("play_err_gl")
    if _libmpv is None:
        return say("play_err_libmpv", error=_libmpv_error)
    if not hasattr(_libmpv, "MpvRenderContext"):
        return say("play_err_libmpv", error="nothing to draw with")
    return None


def embedded_playback_supported() -> bool:
    return embedded_playback_reason() is None


def teletext_decoder() -> bool | None:
    """The player decodes teletext itself."""
    return True


def launch_window(url: str, title: str | None = None, parent: object = None, *,
                  live: bool = False, outside: bool = False, web: bool = False, sound: str = "",
                  headers: dict[str, str] | None = None, kind: str = "", key: Any = None,
                  item: Any = None, at: float | None = 0.0, ctx: Any = None) -> subprocess.Popen | None:
    """*url* in a window of its own: this app once more, playing with the
    same player in a process of its own (ui/own_window.py) - a crash there
    leaves the app alone, and the window lives on when the app is closed.
    Never on an address offline mode or the VPN guard refuses.

    *kind*, *key*, *item* (*ctx*: an episode's series): what it is in the
    app, *at*: where it starts (ui/mw_own_window.py) - what the app plays
    itself is taken over, where it is.

    What it plays goes in through its standard input (core/window_handoff.py),
    never as an argument; of the person's own player settings those that count
    for it (mw_scripts). Its process, or None when none was started - told to
    *parent* too (``_external_launched``: the home server's direct hold for
    it lasts as long as the process, ui/mw_home_watch.py)."""
    # Read with the first window, not at the app's start.
    from ..core import standby, window_handoff
    proc: subprocess.Popen | None = None
    title = title or "dopeIPTV"
    try:
        log.info("own window: opening %s", for_log(title))
        why = _window_refused(url, sound, parent)
        if why:
            message_box.warning(parent, tr("own_window_open"), why)
        if why is not None:
            return None
        settings = getattr(parent, "settings", None)
        ours = getattr(parent, "_own_settings_for", None)
        own = ours(url, title, kind or ("live" if live else ""), item, outside) if callable(ours) else ""
        made = getattr(parent, "_ow_made", None)
        more, taking, later = made(url, kind, key, item, at, ctx) if callable(made) else ({}, None, None)
        data = window_handoff.packet(url, title, settings, live=live, outside=outside, web=web,
                                     sound=sound, headers=headers, more=more, own=own)
        try:
            proc = subprocess.Popen(
                window_handoff.argv(), env=window_handoff.environment(),
                **{**standby.popen_options(), "stdin": subprocess.PIPE,
                   **({"stdout": subprocess.PIPE} if taking else {})})
        except OSError as e:
            log.warning("own window: not started (%s)", type(e).__name__)
            message_box.warning(parent, tr("own_window_open"), tr("own_window_failed"))
            _tell(parent, "_ow_started", more, None)
            return None
        _tell(parent, "_ow_started", more, getattr(proc, "pid", 0))
        out = window_handoff.hand_over(proc.stdin, data, 1 + bool(taking) + bool(later))
        _watch_window(proc, title, parent)
        if taking:
            taking.begin(proc, out)
        if later:
            def give(queue: dict[str, Any] | None) -> None:
                told = window_handoff.queue_told(queue, settings) if queue else {}
                _tell(parent, "_ow_started", told, proc.pid)
                out.put(window_handoff.line(told) if told else b"")
            later(give)
        return proc
    finally:
        _tell_launched(parent, proc)


def _window_refused(url: str, sound: str, parent: object) -> str | None:
    """Why no window is opened for *url*, in the person's words - "" when
    the app has said it already; None: it may open."""
    if not fetchable(url) or (sound and not fetchable(sound)):
        # No stream's address and no file's path (player_exec.fetchable): a
        # playlist's line that would read this computer's files by another name.
        log.warning("own window: not a stream's address (%s:)", address_scheme(url)[:20] or "-")
        return tr("open_address_bad")
    if offline.stream_refusal(url) or (sound and offline.stream_refusal(sound)):
        log.info("own window: offline mode - it needs the network")
        say = getattr(parent, "_offline_refused", None)
        if callable(say):
            say("a window of its own")
            return ""
        return tr("offline_needs_network")
    blocked = getattr(parent, "_vpn_guard_blocks", None)
    if callable(blocked) and blocked(url):
        return ""                               # said by the guard itself
    return None


#: The windows opened by this run that are not known to have ended, and the
#: clock that looks at them.
_windows: list[tuple[subprocess.Popen, str, Any]] = []
_windows_clock: QTimer | None = None


def _watch_window(proc: subprocess.Popen, title: str, parent: object) -> None:
    """*proc* looked at until it ends: one that could not show anything, or
    crashed, is said in the app - it has nobody else to say it."""
    global _windows_clock
    if QCoreApplication.instance() is None:
        return
    _windows.append((proc, title, parent))
    if _windows_clock is None:
        _windows_clock = QTimer()
        _windows_clock.setInterval(1000)
        _windows_clock.timeout.connect(_look_at_windows)
    _windows_clock.start()


def forget_window(proc: subprocess.Popen) -> None:
    """*proc*'s end is nothing to say: whoever ended it says so."""
    _windows[:] = [w for w in _windows if w[0] is not proc]


def _tell(parent: object, name: str, *args: Any) -> None:
    fn = getattr(parent, name, None)
    if callable(fn):
        try:
            fn(*args)
        except RuntimeError:                    # the app's window is gone
            pass


def _look_at_windows() -> None:
    from ..core.window_handoff import CANNOT_SHOW
    for entry in list(_windows):
        proc, title, parent = entry
        code = proc.poll()
        if code is None:
            _tell(parent, "_ow_tick")
            continue
        _windows.remove(entry)
        _tell(parent, "_ow_ended", getattr(proc, "pid", 0))
        if not code:
            continue
        log.warning("own window: it ended with %s", code)
        say = getattr(parent, "_show_toast", None)
        if callable(say):
            try:
                say(tr("own_window_failed") if code == CANNOT_SHOW
                    else tr("own_window_gone", title=title), 8000)
            except RuntimeError:                # the app's window is gone
                pass
    if not _windows and _windows_clock is not None:
        _windows_clock.stop()


def _tell_launched(parent: object, proc: subprocess.Popen | None) -> None:
    note = getattr(parent, "_external_launched", None)
    if callable(note):
        try:
            note(proc)
        except Exception as e:  # noqa: BLE001 - the window is open either way
            log.debug("own window: not told: %s", e)


class _EndFileRelay(QObject):
    """Carry the load that ended across the mpv thread / Qt queue boundary."""

    ended = pyqtSignal(int, object)

    def __init__(self, owner: QObject) -> None:
        super().__init__(owner)
        self.generation = 0
        #: Told, on mpv's event thread, once the file loaded now is let go
        #: of - whatever ended it (EmbeddedPlayer._file_leaving).
        self.let_go: list[Any] = []
        self.ended.connect(self.deliver)

    def deliver(self, generation: int, error: str | None) -> None:
        owner: Any = self.parent()
        if (generation != self.generation or getattr(owner, "_end_files", None) is not self
                or getattr(owner, "mpv", None) is None):
            return
        if error is None:
            owner.eof_event.emit()
        else:
            owner.playback_error.emit(error)


def begin_load(surface: Any) -> None:
    """A replace, never a gapless append (both songs share the EOF guard)."""
    relay = getattr(surface, "_end_files", None)
    if isinstance(relay, _EndFileRelay):
        relay.generation += 1


def _register_error_callback(mpv_instance: Any, owner: Any) -> None:
    """Forward the authoritative EOF and errors of this core only."""
    relay = owner._end_files = _EndFileRelay(owner)
    entry = None
    generation = 0

    @mpv_instance.event_callback("start-file")
    def _on_start_file(evt):
        nonlocal entry, generation
        entry = getattr(evt.data, "playlist_entry_id", None)
        generation = relay.generation

    @mpv_instance.event_callback("end-file")
    def _on_end_file(evt):
        told, relay.let_go = relay.let_go, []
        for fn in told:
            fn()
        try:
            data = evt.data
            ended = getattr(data, "playlist_entry_id", None)
            if entry is not None and ended is not None and entry != ended:
                return
            gen = generation if entry is not None else relay.generation
            reason = getattr(data, "reason", None)
            if reason == _libmpv.MpvEventEndFile.ERROR:
                try:
                    msg = _libmpv.ErrorCode.human_readable(data.error)
                except Exception:
                    msg = "playback failed"
                relay.ended.emit(gen, msg)
            elif reason == _libmpv.MpvEventEndFile.EOF:
                relay.ended.emit(gen, None)
        except Exception:
            pass
