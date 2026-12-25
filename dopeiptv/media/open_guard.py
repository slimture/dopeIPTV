"""What mpv opens by itself after the file the app handed it.

The app judges a source's address before mpv sees it (core/stream_address.py)
and the bridge every http(s) connection mpv makes for a source on the
internet (core/net_bridge.py). But a channel's address may answer with a
playlist - M3U, PLS, a list of addresses - and mpv expands it itself and
opens its entries: over any protocol mpv calls safe for a network playlist
(rtsp, rtmp, mmsh, mmst, srt...), none of which goes through the bridge. An
``mmsh://`` entry is a plain GET to any host and port - this computer's own
services, the router's page - that the app never saw.

So every core (docked, multiview: video_surface._create_core) gets a hook on
mpv's ``on_load`` (``install``): before any file opens, mpv waits for it.
What the app loaded itself passes - mpv says so: its ``playlist-path`` is
empty. An entry of a playlist mpv expanded is judged by
``stream_address.refusal`` where that playlist is (``judge``): a playlist
file on this computer as the person's own; a source's stream at that
source's level (on the internet, at home - its ``home_addresses``); any
other at its own address's. One that may not be opened gets an empty
address to open: it fails to load, as a stream that does not play, said in
the log once per reason - never its address. The hook runs before every
script's (``PRIORITY``): mpv's ytdl hook never sees a refused one.

The player says what it opens (``expect``; ``again`` for a file it loads
itself for the same stream, the rewind buffer's next run): the address,
whose stream it is, and whether it is the person's own web page through
yt-dlp - whose playlist, what yt-dlp makes of the page, is left as it
always was (the bridge does not see yt-dlp either). A libmpv without
``playlist-path`` (older than 0.36) has its entries told from the app's
own file by the address the player expected.

The same hook opens an HLS playlist without FFmpeg's reconnect on an FFmpeg
that never finishes one with it (``_reconnects``, core/ffmpeg_eof.py): every
core has the hook, so no player is left out.

Never a hang: mpv waits for the hook, so it is let go whatever happens
(``_on_event``). A python-mpv or libmpv without hooks gets none, said once.
"""

from __future__ import annotations

import ctypes
import sys
import threading
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..core import ffmpeg_eof, net_bridge, stream_address
from ..core.log import log

#: mpv's raw hook priority: lower runs first. A script's mp.add_hook(name,
#: pri) is raw pri - 50 (the ytdl hook's 10 is -40), so this runs before
#: every script's own.
PRIORITY = -1000
#: The hook's userdata: its events among the core's.
USERDATA = 0x6F70656E      # "open"
#: python-mpv's event id for a hook (MpvEventID.HOOK).
_HOOK = 25
#: What a refused entry opens instead: nothing - its load fails.
NOTHING = ""
#: What the log calls it (stream_address.played's *what*).
WHAT = "a playlist the stream answered with"


@dataclass(frozen=True)
class Opened:
    """What the player handed a core (``expect``): the *address* it loads,
    the *source* whose stream it is (core/nerd.source()'s form: its options
    with ``_kind`` and ``_server``; None for none), *web*: the person's own
    page through yt-dlp."""

    address: str = ""
    source: dict | None = None
    web: bool = False


# Allocating the next Opened can collect an old core on the same thread.
# Its weakref finalizer (_forget) takes this lock too.
_lock = threading.RLock()
_expected: dict[int, Opened] = {}
_said: set[str] = set()


def _network(address: str) -> bool:
    return stream_address.scheme_of(address) in stream_address.NETWORK


def judge(entry: str, playlist: str, opened: Opened | None) -> str:
    """Why *entry* - an entry of the playlist at *playlist* that mpv
    expanded - is not to be opened, "" when it may be. *opened*: what the
    player said it loaded (None: nothing said - the playlist's own address
    decides)."""
    if opened is not None and opened.web:
        return ""
    if not _network(playlist):
        # A playlist file on this computer: the person's own list.
        return stream_address.refusal(entry, remote=False)
    src = opened.source if opened is not None else None
    if isinstance(src, dict) and opened is not None and _network(opened.address):
        remote, internet = net_bridge.source_place(src, playlist)
        home_ok = stream_address.home_allowed(src)
    else:
        remote, internet, home_ok = True, stream_address.on_internet(playlist), False
    return stream_address.refusal(entry, remote=remote, internet=internet, home_ok=home_ok)


def expect(core: Any, address: str, source: dict | None = None, web: bool = False) -> None:
    """The player is about to load *address* on *core* (``Opened``)."""
    key = id(core)
    with _lock:
        new = key not in _expected
        _expected[key] = Opened(str(address or ""), source if isinstance(source, dict) else None,
                                bool(web))
    if new:
        try:
            weakref.finalize(core, _forget, key)
        except TypeError:
            pass


def again(core: Any, address: str) -> None:
    """The player loads *address* on *core* itself, for the stream it said
    last (``expect``) - the rewind buffer's next run on its server here:
    the app's own file still, whose stream it is as it was. A libmpv
    without ``playlist-path`` tells the app's own file by this address
    alone, and refused the buffer's loopback address as a playlist's
    entry for a source on the internet."""
    was = expected(core)
    expect(core, address, was.source if was is not None else None,
           was.web if was is not None else False)


def expected(core: Any) -> Opened | None:
    if isinstance(core, _HookProperties):
        core = core.core
    with _lock:
        return _expected.get(id(core))


def _forget(key: int) -> None:
    with _lock:
        _expected.pop(key, None)


def _say(what: str) -> None:
    with _lock:
        first = what not in _said and len(_said) < 64
        if first:
            _said.add(what)
    if first:
        log.warning("player: %s", what)


def _text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return "" if value is None else str(value)


def _check(core: Any) -> None:
    """The file *core* is about to open, judged (the module's docstring)."""
    entry = _text(getattr(core, "stream_open_filename", ""))
    opened = expected(core)
    try:
        playlist = _text(core.playlist_path)
    except AttributeError:
        # No playlist-path (a libmpv older than 0.36): the app's own file is
        # the one it said it loads; anything else came of it.
        if opened is None or entry == opened.address:
            return
        playlist = opened.address
    if not playlist:
        return                              # loaded by the app itself
    why = judge(entry, playlist, opened)
    if not why:
        return
    _say(f"{WHAT} named {why} - not opened")      # once per reason, never the address
    core.stream_open_filename = NOTHING


def install(core: Any) -> bool:
    """Hook *core*'s on_load (the module's docstring). Whether it took."""
    return _install(core, b"on_load", USERDATA, _guard)


def _guard(core: Any) -> None:
    try:
        _check(core)
    except Exception as e:
        # A file not judged is not opened: the hook never lets one by
        # for want of an answer.
        log.warning("player: a playlist's entry not judged (%s) - not opened",
                    type(e).__name__)
        core.stream_open_filename = NOTHING
    try:
        _reconnects(core)
    except Exception as e:
        log.debug("player: FFmpeg's reconnect left as it was (%s)", type(e).__name__)


def _reconnects(core: Any) -> None:
    """An HLS playlist opened without FFmpeg's reconnect where this FFmpeg
    asks for a finished list for ever (core/ffmpeg_eof.py): for this file
    alone, in both of mpv's lists - mpv turns it on by itself for the
    first playlist. A web page's stream keeps the options it has."""
    opened = expected(core)
    if opened is not None and opened.web:
        return
    address = _text(core.stream_open_filename)
    if not ffmpeg_eof.is_hls(address):
        return
    version = _text(core.ffmpeg_version)
    if not ffmpeg_eof.faulty(version):
        return
    for name in ("demuxer-lavf-o", "stream-lavf-o"):
        now = core[name]
        core[name] = {**(now if isinstance(now, dict) else {}), "reconnect": "0"}
    log.debug("player: an HLS list opened without FFmpeg's reconnect (FFmpeg %s)", version)


def on_preloaded(core: Any, callback: Callable[[Any], None]) -> bool:
    """A separate, optional hook after opening, before track selection.
    No callback failure here may prevent a file passing the guard from playing."""
    return _install(core, b"on_preloaded", 0x73756273, callback)  # "subs"


class _HookProperties:
    """Use python-mpv's property conversion with the hook's own client.

    terminate() clears and destroys the main handle *before* waiting for
    the event thread. Using it in a callback can crash inside libmpv, even
    with a check immediately before the call. The event handle stays valid
    until this thread finishes processing the shutdown event.
    """

    def __init__(self, core: Any, handle: Any) -> None:
        self.core = core
        self.handle = handle

    @property
    def file_local(self) -> _HookProperties:
        return self

    def check_core_alive(self) -> None:
        self.core.check_core_alive()

    def _read(self, name: str) -> Any:
        # Match python-mpv's public access. A local path or track label
        # can contain bytes which are not UTF-8.
        cls = type(self.core)
        decoder = getattr(sys.modules.get(cls.__module__), "lazy_decoder", None)
        if callable(decoder):
            return cls._get_property(self, name, decoder)
        return cls._get_property(self, name)

    def __getattr__(self, name: str) -> Any:
        return self._read(name.replace("_", "-"))

    @property
    def stream_open_filename(self) -> Any:
        return self._read("stream-open-filename")

    @stream_open_filename.setter
    def stream_open_filename(self, value: str) -> None:
        type(self.core)._set_property(self, "stream-open-filename", value)

    def __getitem__(self, name: str) -> Any:
        return self._read("file-local-options/" + name)

    def __setitem__(self, name: str, value: Any) -> None:
        type(self.core)._set_property(self, "file-local-options/" + name, value)


def _install(core: Any, name: bytes, tag: int, callback: Callable[[Any], None]) -> bool:
    unavailable = ("no hook on what mpv opens by itself here" if tag == USERDATA
                   else "no hook before mpv selects tracks here")
    lib: Any = sys.modules.get(type(core).__module__)
    backend: Any = getattr(lib, "backend", None)
    handle: Any = getattr(core, "_event_handle", None)
    handle_type: Any = getattr(lib, "MpvHandle", None)
    add: Any = getattr(backend, "mpv_hook_add", None)
    cont: Any = getattr(backend, "mpv_hook_continue", None)
    if (handle is None or handle_type is None or add is None or cont is None
            or not hasattr(core, "register_event_callback")):
        _say(f"{unavailable} (this python-mpv or libmpv has none)")
        return False
    try:
        add.argtypes = [handle_type, ctypes.c_uint64, ctypes.c_char_p, ctypes.c_int]
        add.restype = ctypes.c_int
        cont.argtypes = [handle_type, ctypes.c_uint64]
        cont.restype = ctypes.c_int
    except Exception as e:
        _say(f"{unavailable} ({type(e).__name__})")
        return False
    ref = weakref.ref(core)

    def _on_event(event: Any) -> None:
        try:
            if event.event_id.value != _HOOK or event.reply_userdata != tag:
                return
            hook_id = event.data.id
        except Exception:
            return
        try:
            target = ref()
            if target is not None:
                callback(_HookProperties(target, handle))
        except Exception as e:
            log.debug("player: mpv hook failed (%s)", type(e).__name__)
        finally:
            try:
                cont(handle, hook_id)
            except Exception as e:
                log.warning("player: mpv's load not let go on (%s)", type(e).__name__)

    try:
        core.register_event_callback(_on_event)
        if add(handle, tag, name, PRIORITY) < 0:
            core.unregister_event_callback(_on_event)
            _say(f"{unavailable} (mpv refused it)")
            return False
    except Exception as e:
        _say(f"{unavailable} ({type(e).__name__})")
        return False
    return True
