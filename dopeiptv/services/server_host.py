"""The server's own window seen from a paired app, and its channel changed
from there - "take over the server" (docs/design/server-api.md 9.4). No Qt.

**What the window plays** (``GET /api/v1/host``, scope ``watch``): its
live channel as the asking device's own lineup names it - ``channel``
(name, number, logo), ``source``, ``stream``, ``now`` and ``next`` from the
guide's copy on disk, whether it is ``paused``, and whether a device that
joins it shares the window's connection (``shared``: the player's rewind
buffer streams it, so the restream joins it - core/restream's
``app_session``) or needs one of its own. ``playing`` is null - nothing
said - when nothing plays, when what plays is not a live channel, when it
plays privately (core/privacy: as ``holders`` have it, named to nobody),
and for a channel not in that device's lineup (a kids device hears only of
its own lineup's). ``window`` false: no window runs (``dopeiptv
--server``), nothing to see or change.

An eligible film or episode has a separate ``media`` field. Older
clients continue to see only a live channel in ``playing``. A join reads
the host's existing buffer (server_movie) or a shared library file.

**Followed live** on the event stream: ``host.changed`` (services/
server_events.py) whenever what the window plays changes - another
channel, stopped, paused or played on - with the same answer as ``GET
host``, as that device may see it; one that would tell a device nothing
new (a private zap, a channel it may not see) is not sent to it. The
window says when it changes (its player's first picture, stop, pause:
``poke``), and while a stream is open it is also looked at every
``LOOK_S`` (``HostWatch``); while none is open it is looked at only when
asked.

**Changed from the app** (``POST /api/v1/host/play``, ``host/stop``; scope
``control``, "May control what plays on the server computer" - core/server_devices):
a channel of the device's own lineup, and of the source the window's lists
show (``other_source`` else), played through the window's own path as the
phone remote plays one (ui/mw_server.py): the lists' filters, a kids
profile's door, the account's connections - and any question the window
would ask comes back to the app (409 ``question``, sent again with the
answer), never left on a screen nobody may be at. Nothing is logged of
which channel.

**Its film moved from the app** (``POST /api/v1/host/seek``, scope
``control``): the film or episode a device follows from the window's own
buffer has no place of its own to seek to - the buffer holds only what
the window read. A controller moves the window's player instead, to
``position`` seconds in the buffer ``id`` it was shown; the player then
says its seek (``media.seek``) and every follower follows it. A buffer
that is no longer the one shown is a 409 ``conflict``: nothing moves.
"""
from __future__ import annotations

import re
import threading
import time
from typing import Any

from ..core import server_devices as sd
from ..core.log import log

#: How often the window is looked at while an event stream is open; how
#: long the watcher sleeps between looks at whether one is.
LOOK_S = 2.0
QUIET_S = 30.0
#: How long a command waits for a window too busy to say what it plays
#: (its thread stalled behind a compositor that holds a covered window's
#: frames, a slow disk): the zap is done, and only its answer is late.
PATIENCE_S = 12.0
_creation = threading.Lock()
#: A source's or stream's id as the window may name them.
_ID = re.compile(r"[0-9A-Za-z_.:-]{1,64}")
_KINDS = ("live", "film", "episode", "other")
#: The longest place in a title a device may ask for, in seconds - what
#: ``clean`` takes of the window's own position.
SEEK_MAX = 604800


def clean(raw: Any) -> dict[str, Any]:
    """The window's answer (its host's ``host_now``) read as from outside:
    ``{"window": bool, "playing": None | {"kind", "source", "stream",
    "private", "paused", "shared"}}`` - anything else is nothing playing,
    a missing private flag private. A film or an episode keeps its kind
    only with the IDs that name it (a library's, or its source's with an
    episode's series): any other is "other", its account still said."""
    if not isinstance(raw, dict) or raw.get("window") is not True:
        return {"window": False, "playing": None}
    p = raw.get("playing")
    if not isinstance(p, dict):
        return {"window": True, "playing": None}
    kind = p.get("kind") if p.get("kind") in _KINDS else "other"
    source, stream = str(p.get("source") or ""), str(p.get("stream") or "")
    if kind in ("film", "episode") and p.get("private") is False:
        media = {"kind": kind, "private": False, "paused": p.get("paused") is True,
                 "shared": False}
        lid, series = str(p.get("library") or ""), str(p.get("series") or "")
        pos = p.get("position")
        if isinstance(pos, (float, int)) and not isinstance(pos, bool) and 0 <= pos <= 604800:
            media["position"] = float(pos)
        if re.fullmatch(r"l_[0-9a-f]{20}", lid):
            return {"window": True, "playing": {**media, "library": lid}}
        if (_ID.fullmatch(source) and _ID.fullmatch(stream)
                and (kind == "film" or _ID.fullmatch(series))):
            buffer = str(p.get("buffer") or "")
            if re.fullmatch(r"m_[0-9a-f]{24}", buffer):
                media["buffer"] = buffer
                seek = p.get("seek")
                if type(seek) is int and 0 <= seek <= 2**31 - 1 and "position" in media:
                    media["seek"] = seek
            return {"window": True, "playing": {**media, "source": source, "stream": stream,
                                               "series": series if kind == "episode" else ""}}
    if kind == "live" and not (_ID.fullmatch(source) and _ID.fullmatch(stream)):
        kind, source, stream = "other", "", ""
    elif kind in ("film", "episode"):
        # Not one a device could be told of. Its account is taken all the same.
        kind, stream = "other", ""
    return {"window": True, "playing": {
        "kind": kind, "source": source, "stream": stream,
        "private": p.get("private") is not False, "paused": p.get("paused") is True,
        "shared": p.get("shared") is True}}


def stop_target(item: dict) -> str:
    """Local identity rechecked when a conditional Stop reaches the GUI."""
    if item.get("private") is not False:
        return ""
    if item.get("kind") == "live":
        return f"live/{item['source']}/{item['stream']}"
    return item.get("buffer") or item.get("library") or ""


def read_window(home: Any) -> dict[str, Any]:
    """Only a genuinely windowless server can report no window. The GUI
    thread can be busy during a change. Do not publish a fictitious Stop,
    serve stale titles or accept a command based on an unverified state."""
    try:
        state = clean(home.host_now())
        if not state["window"] and getattr(home, "mark", "") == "window":
            raise ValueError("the window did not return its state")
        return state
    except Exception as e:  # noqa: BLE001 - HTTP 503, including a failed GUI call
        log.info("server: window status temporarily unavailable (%s)", type(e).__name__)
        raise TimeoutError("window status unavailable") from e


def view(api: Any, dev: sd.Device, state: dict[str, Any], version: int) -> dict[str, Any]:
    """What device *dev* is told of *state* (``clean``'s)."""
    from .server_api import device_channel
    from .server_sessions import channel_view
    out: dict[str, Any] = {"version": version, "window": bool(state.get("window")),
                           "playing": None}
    p = state.get("playing")
    if (isinstance(p, dict) and p.get("kind") in ("film", "episode")
            and p.get("private") is False and not dev.kids and not dev.local and dev.may("watch")):
        from . import server_movie
        media = server_movie.visible(api, dev, p)
        if media:
            out["media"] = media
        return out
    if not isinstance(p, dict) or p.get("kind") != "live" or p.get("private"):
        return out
    try:
        ch = device_channel(api.home, api.store, dev, p["source"], p["stream"])
    except TimeoutError:
        # A filter lookup waiting for the window is not a Stop. Let the
        # caller retry with the permission checks intact.
        raise
    except Exception:  # noqa: BLE001 - said as nothing, never half
        return out
    if ch is None:
        return out
    out["playing"] = {"source": ch.source, "stream": ch.stream, **channel_view(api, ch),
                      "paused": bool(p.get("paused")), "shared": bool(p.get("shared"))}
    return out


def playback_stamp(state: dict[str, Any]) -> dict[str, Any]:
    """The state which advances the host version, ignoring normal playback progress."""
    playback = state.get("playing")
    if playback and "position" in playback:
        plain = dict(playback)
        plain.pop("position")
        return {**state, "playing": plain}
    return state


class HostWatch:
    """What the server's window plays, as last looked at, and a version that
    grows with each change - told on the event stream as ``host.changed``.
    *api* is services/server_api.ApiServer (its ``home`` and ``events``)."""

    def __init__(self, api: Any, look_s: float = LOOK_S, quiet_s: float = QUIET_S) -> None:
        self.api = api
        self.look_s, self.quiet_s = look_s, quiet_s
        self.version = 1
        self._state: dict[str, Any] | None = None
        self._lock = threading.Lock()           # one look at the window at a time
        self.command = threading.Lock()         # concurrent controllers cannot both act on one snapshot
        self._poked = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def settled(self) -> tuple[dict[str, Any], int]:
        """``now`` for a command, asked again for PATIENCE_S while the window
        is too busy to answer: a channel it changed to is never told as a
        failure because its answer came late."""
        until = time.monotonic() + PATIENCE_S
        while True:
            try:
                return self.now()
            except TimeoutError:
                if self._stop.is_set() or time.monotonic() >= until:
                    raise
                self._stop.wait(0.1)

    def now(self) -> tuple[dict[str, Any], int]:
        """The window asked now: (its state, the version) - a change told."""
        with self._lock:
            state = read_window(self.api.home)
            # Position is useful to a new viewer. It must not invalidate a
            # control request or publish a change on every tick.
            stamp = playback_stamp(state)
            if self._state is not None and stamp != self._state:
                self.version += 1
                changed = True
            else:
                changed = False
            self._state = stamp
            version = self.version
        if changed:
            events = getattr(self.api, "events", None)
            if events is not None:
                events.publish("host.changed", {"version": version, **state})
        return state, version

    def cached(self) -> tuple[dict[str, Any], int] | None:
        """The state as last looked at, and its version - no look; None
        before the first."""
        with self._lock:
            return (self._state, self.version) if self._state is not None else None

    def poke(self) -> None:
        """The window says what it plays changed (its thread: never waits)."""
        self._poked.set()

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="server-host", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._poked.set()

    def _streams(self) -> int:
        events = getattr(self.api, "events", None)
        try:
            return int(events.streams()) if events is not None else 0
        except Exception:  # noqa: BLE001
            return 0

    def _run(self) -> None:
        while not self._stop.is_set():
            poked = self._poked.wait(self.look_s if self._streams() else self.quiet_s)
            self._poked.clear()
            if self._stop.is_set():
                return
            if poked or self._streams():
                try:
                    self.now()
                except TimeoutError:
                    continue   # no event, try again while devices are watching


def watch_of(api: Any) -> HostWatch:
    """*api*'s HostWatch, made and started the first time it is needed."""
    with _creation:
        w = getattr(api, "host_watch", None)
        if not isinstance(w, HostWatch):
            w = HostWatch(api)
            api.host_watch = w
            w.start()
        return w


def told_now(api: Any, dev: sd.Device) -> dict[str, Any] | None:
    """Prime the event stream with the window as this device may see it.
    A watcher started by GET /host can be in its 30 s idle wait when
    the first subscriber arrives. Wake it even if no frame is drawn."""
    watch = watch_of(api)
    got = watch.now()
    watch.poke()
    return view(api, dev, *got) if got[0]["window"] else None


def event_view(api: Any, dev: sd.Device, data: dict[str, Any]) -> dict[str, Any] | None:
    """A ``host.changed`` event's data as device *dev* is told it; None for
    a device that may not watch."""
    if not dev.may("watch"):
        return None
    got = data.get("version")
    version = got if isinstance(got, int) else 0
    return view(api, dev, clean({"window": data.get("window"), "playing": data.get("playing")}),
                version)


def _api_error(status: int, code: str, message: str, **more: Any) -> Exception:
    from .server_api import ApiError
    return ApiError(status, code, message, **more)


def answer(h: Any, route: str, method: str, dev: sd.Device, q: dict[str, str]) -> bool:
    """The routes of the server's window for handler *h*: whether *route*
    was one of them (answered, or an ApiError raised)."""
    first, _, rest = route.partition("/")
    if first != "host":
        return False
    api = h.api
    watch = watch_of(api)
    if rest.startswith("media/"):
        from . import server_movie
        h._need(dev, "watch")
        ident, _, part = rest[6:].partition("/")
        movie = getattr(getattr(api.home.host, "win", None), "_server_movie", None)
        if part == "position":
            from . import server_continue
            h._only(method, "PUT")
            body = h._read_body()
            media = view(api, dev, *watch.now()).get("media") or {}
            if (movie is None or movie.ident != ident or not server_movie.FILE_ID.fullmatch(ident)
                    or media.get("id") != ident):
                raise _api_error(404, "not_found", "no such playback")
            h._send(200, server_continue.report_buffer(api, dev, media, body))
            return True
        if rest[6:] != ident:
            raise _api_error(404, "not_found", "no such playback")
        h._only(method, "GET", "HEAD")

        def current(device: Any) -> bool:
            if not api.running or movie is None or movie.ident != ident:
                return False
            try:
                media = view(api, device, *watch.now()).get("media") or {}
                return bool(media.get("id") == ident)
            except TimeoutError:
                return False

        if movie is None or not server_movie.FILE_ID.fullmatch(ident) or not current(dev):
            raise _api_error(404, "not_found", "no such playback")
        with api.home.media_traffic.reading(h, dev, "movie"):
            server_movie.serve(h, dev, movie, method, current)
        return True
    if not rest:
        h._only(method, "GET")
        h._need(dev, "watch")
        state, version = watch.now()
        out = view(api, dev, state, version)
        if q.get("activity") == "1":
            out["channels"] = api.live_channels(dev, api.home.restream.status())
        h._send(200, out)
        return True
    h._only(method, "POST")
    if dev.local or dev.kids or not dev.may(sd.CONTROL):
        raise _api_error(403, "scope", "this device may not change this computer's channel "
                         "(control is needed)")
    if rest not in ("stop", "play", "seek"):
        raise _api_error(404, "not_found", "no such thing")
    body = h._read_body() if rest in ("play", "seek") else None
    # Read the request before taking the lock. Never hold it while waiting
    # for the client to answer a question or read the response.
    if not watch.command.acquire(blocking=False):
        raise _api_error(409, "conflict", "another device is changing the channel")
    try:
        expected = ""
        guard = None
        if rest == "seek":
            _seek(api, dev, watch, body)
        elif "if_version" in q or "if_idle" in q:
            state, version = watch.settled()
            if (not state["window"] or ("if_version" in q and q["if_version"] != str(version))
                    or ("if_idle" in q and state["playing"] is not None)):
                raise _api_error(409, "conflict", "the server player has changed")
            if rest == "play":
                guard = (watch, version, playback_stamp(state))
            if rest == "stop" and "if_version" in q:
                expected = stop_target(state["playing"] or {})
                if not expected:
                    raise _api_error(409, "conflict", "no shared playback to stop")
        if rest != "seek":
            _command(api, dev, rest, body, expected, guard)
        state, version = watch.settled()
    finally:
        watch.command.release()
    h._send(200, view(api, dev, state, version))
    return True


def read_seek(body: Any) -> tuple[str, float]:
    """A seek's body as (the shared title's id, seconds from its start):
    those two fields and nothing else, the id in the relay's own form, the
    position a finite number within ``SEEK_MAX`` - never a text, a truth
    value, NaN or an infinity. Anything else is an ``ApiError`` (400, 422)."""
    from ..core import num
    from . import server_movie
    if not isinstance(body, dict):
        raise _api_error(400, "bad_request", "the body is a JSON object")
    if set(body) - {"id", "position"}:
        raise _api_error(422, "invalid", "seek by the shared title's id and a position")
    ident, position = body.get("id"), body.get("position")
    if not (isinstance(ident, str) and server_movie.FILE_ID.fullmatch(ident)):
        raise _api_error(422, "invalid", "id is the shared title's", field="id")
    seconds = (num.number(position, None, lo=0, hi=SEEK_MAX)
               if isinstance(position, (int, float)) and not isinstance(position, bool)
               else None)
    if seconds is None:
        raise _api_error(422, "invalid", "position is seconds from the title's start",
                         field="position")
    return ident, float(seconds)


def _seek(api: Any, dev: sd.Device, watch: HostWatch, body: Any) -> None:
    """The window's film or episode moved to the place *dev* asks for -
    only the buffer that device is shown now, so a seek meant for one title
    never lands in the next. Nothing is logged of which title or where."""
    try:
        _seek_to(api, dev, watch, *read_seek(body))
    except Exception as e:
        # Its status and code alone: a follower's move that never came.
        log.info("server: a device's move of the window's film was refused (%s %s)",
                 getattr(e, "status", ""), getattr(e, "code", "") or type(e).__name__)
        raise


def _seek_to(api: Any, dev: sd.Device, watch: HostWatch, ident: str, seconds: float) -> None:
    state, version = watch.now()
    if not state["window"]:
        raise _api_error(409, "no_window", "no window of dopeIPTV runs on the server")
    if (view(api, dev, state, version).get("media") or {}).get("id") != ident:
        raise _api_error(409, "conflict", "the server player has changed")
    got = api.home.host_seek(ident, seconds)
    if got is None:
        raise _api_error(409, "no_window", "no window of dopeIPTV runs on the server")
    if got is not True:
        raise _api_error(409, "conflict", "the server player has changed")
    log.info("server: a device moved the window's film")


def _command(api: Any, dev: sd.Device, rest: str, body: Any, expected: str = "",
             guard: tuple[HostWatch, int, dict] | None = None) -> None:
    def recheck() -> dict | None:
        if guard is None:
            return None
        watch, version, stamp = guard
        if watch.settled()[1] != version:
            raise _api_error(409, "conflict", "the server player has changed")
        return stamp

    if rest == "stop":
        if expected:
            if not api.home.host_stop(expected):
                raise _api_error(409, "conflict", "the server player has changed")
        elif not api.home.host_stop():
            raise _api_error(409, "no_window", "no window of dopeIPTV runs on the server")
        log.info("server: a device stopped what the window plays")
    else:
        if not isinstance(body, dict):
            raise _api_error(400, "bad_request", "the body is a JSON object")
        source, stream = body.get("source"), body.get("stream")
        if any(k in body for k in ("film", "series", "episode")):
            from . import server_sessions, server_vod
            if set(body) - {"source", "film", "series", "episode", "answers"}:
                raise _api_error(422, "invalid", "play a film or an episode by ID")
            ask = server_sessions.read_ask(body)
            title = server_vod.playable(api, dev, ask.source, ask.film, ask.series, ask.episode,
                                        with_queue=True)
            current = api.store.get(dev.id)
            if not current or current.kids or not current.may(sd.CONTROL):
                raise _api_error(403, "scope", "control is needed")
            _played(api.home.host_title(title, body.get("answers"), recheck()))
            return
        if not (isinstance(source, str) and _ID.fullmatch(source)
                and isinstance(stream, str) and _ID.fullmatch(stream)):
            raise _api_error(422, "invalid", "source and stream are a channel's ids",
                             field="stream")
        from .server_api import device_channel
        if device_channel(api.home, api.store, dev, source, stream) is None:
            raise _api_error(404, "not_found", "no such channel")
        _played(api.home.host_play(source, stream, body.get("answers"), recheck()))
        log.info("server: a device changed the window's channel")


def _played(got: Any) -> None:
    """What the window said of a play, raised as the app's answer: a
    question to ask (409 ``question``), a refusal in the window's words
    (409 ``refused``), no window (409 ``no_window``), another source's
    channel (409 ``other_source``)."""
    if got is None:
        raise _api_error(409, "no_window", "no window of dopeIPTV runs on the server")
    if not isinstance(got, dict):
        raise _api_error(409, "refused", "the window did not play it")
    if got.get("changed"):
        raise _api_error(409, "conflict", "the server player has changed")
    if got.get("other_source"):
        raise _api_error(409, "other_source", "the window's lists show another source: a "
                         "channel of that one alone")
    ask = got.get("ask")
    if isinstance(ask, dict):
        raise _api_error(409, "question", "the window asks first - send it again with the "
                         "answer", question=ask)
    if got.get("ok") is not True:
        note = str(got.get("note") or got.get("why") or "the window did not play it")
        raise _api_error(409, "refused", note[:300])
