"""What a browser plays in the web player (services/web_player.py), through
the paths the paired devices play by - never a second connection to a
provider. No Qt.

* **A live channel**: a session of services/server_sessions.py, as any
  device's - the restream's one connection, shared with whoever watches it -
  read here (``_Pipe``) and handed to ffmpeg on its input
  (server_transcode.begin_fed: ``pipe:0`` alone, no address in its
  arguments), which makes a live HLS of it. What the stream holds is what
  its PMT says (core/ts_analysis.Analyzer, ``_ts_plan``): H.264 copied, any
  other picture made H.264; the sound always AAC.
* **A provider's film or episode**: a file session, as any device's. An
  MP4 is played as it is (``AS_IS``: a browser asks for ranges of it,
  server_sessions.serve_file); anything else is read the same way into
  ffmpeg - what it holds probed from its first ``SNIFF_BYTES`` - and made
  HLS from its start.
* **A shared file** (services/server_library.py) **or a recording**
  (services/server_rec.py): server_transcode's plays as the Apple apps'
  are, for what a browser plays (``CAN``: H.264 and AAC in MP4 or HLS - every
  browser's; Safari plays HEVC, AC-3 and E-AC-3 too, but one set of words
  for all keeps one way).

Each play is one of server_transcode's (an id of 80 bits, a key of 128
bits in its path, ``IDLE_S`` after its last read, the device's play before
ended), reached at ``/web/media/<play>/<key>/<name>``; each read asks
again whether the device is still paired and may still see what it plays.
``keep`` - every quarter of a minute while the page's player is open -
renews it, and for a title tells where it is (services/server_continue.py,
for the profile the device watches as; none chosen, nothing kept).
"""
from __future__ import annotations

import re
import threading
import time
from typing import Any, Callable

from ..core import home_gate
from ..core.log import log
from .server_api import ApiError

#: What every browser plays (server_transcode.WORDS).
CAN = frozenset({"mp4", "h264", "aac"})
#: A provider's films a browser is handed as they are.
AS_IS = ("mp4", "m4v")
#: How much of a stream is read to tell what it holds, and for how long at
#: most; what is held meanwhile at most.
SNIFF_BYTES = 4 * 1024 * 1024
SNIFF_S = 15.0
HOLD_MAX = 24 * 1024 * 1024
_PLAY = r"p_[0-9a-f]{20}"
#: A play's subtitle track as the page asks for its cues, and how many an
#: answer holds at most.
SUBS = re.compile(r"s(\d{1,2})\.json")
CUES_PAGE = 2000


class _Tap:
    """A stream on its way to ffmpeg: held from its start until ffmpeg is
    there (``attach``) - its first bytes looked at meanwhile (*sniff*: a
    plan once it can tell) -, then handed on. ``close`` stops it and lets
    go of what it reads (*on_close*)."""

    def __init__(self, sniff: Callable[[bytes], Any], on_close: Callable[[], Any]) -> None:
        self._sniff, self._on_close = sniff, on_close
        self._lock = threading.Condition()
        self._room: int | None = None       # handing on (``attach``): held past this, a write waits
        self._decided = threading.Event()
        self._held: list[bytes] = []
        self._size = 0
        self._out: Any = None
        self.plan: Any = None
        self.closed = False
        self.ended = False

    def write(self, data: bytes) -> None:
        with self._lock:
            while self._room is not None and self._size > self._room and not self.closed:
                self._lock.wait(1.0)        # ffmpeg takes them slower than they come
            if self.closed:
                raise OSError("closed")
            out = self._out
            if out is None:
                self._held.append(bytes(data))
                self._size += len(data)
                if self.plan is None:
                    self.plan = self._sniff(bytes(data))
                    if self.plan is not None:
                        self._decided.set()
                if self._size > HOLD_MAX and self._room is None:
                    self.closed = True
                    self._decided.set()
                    raise OSError("nothing took the stream")
                return
        out.write(data)

    def finish(self) -> None:
        """What it reads has ended: ffmpeg's input closed, so its HLS ends."""
        with self._lock:
            self.ended = True
            out = self._out
        self._decided.set()
        if out is not None:
            try:
                out.close()
            except OSError:
                pass

    def wait(self, timeout: float) -> bool:
        self._decided.wait(timeout)
        return self.plan is not None and not self.closed

    def head(self) -> bytes:
        with self._lock:
            return b"".join(self._held)

    def attach(self, out: Any) -> _Tap:
        # What came while the held bytes were handed on is handed on too,
        # in order, before the stream goes straight to *out*. An ffmpeg slower
        # than the provider makes the provider wait - never the stream cut
        # where HOLD_MAX is. Two rounds: held on to in the first, waited with
        # in the second, so a provider that is always faster ends it too.
        try:
            for room in (HOLD_MAX, -1):
                with self._lock:
                    held, self._held, self._size, self._room = self._held, [], 0, room
                    self._lock.notify_all()
                for chunk in held:
                    out.write(chunk)
        finally:
            with self._lock:
                self._room, self._out, ended = None, out, self.ended
                self._lock.notify_all()
        if ended:
            out.close()
        return self

    def close(self) -> None:
        with self._lock:
            self.closed = True
            out, self._out = self._out, None
            self._held = []
            self._lock.notify_all()
        self._decided.set()
        if out is not None:
            try:
                out.close()
            except OSError:
                pass
        try:
            self._on_close()
        except Exception:  # noqa: BLE001 - closing never fails the play's end
            log.debug("web player: a stream did not let go", exc_info=True)


class _Pipe:
    """A request's handler as server_sessions writes a stream to it: the
    stream goes to *tap*, its status and headers nowhere."""

    def __init__(self, tap: _Tap, h: Any) -> None:
        self.wfile = tap
        self.headers: dict[str, str] = {}
        self.close_connection = False
        self._body_done = False
        self.server = getattr(h, "server", None)
        self.client_address = getattr(h, "client_address", ("", 0))
        self.media_traffic = None
        self.status = 0

    def send_response(self, code: int, message: Any = None) -> None:
        self.status = code

    def send_header(self, key: str, value: str) -> None:
        pass

    def end_headers(self) -> None:
        if self.status >= 400:
            raise OSError(f"answered {self.status}")

    def _idle_limit(self, seconds: float) -> None:
        pass


def _ts_plan() -> Callable[[bytes], Any]:
    """A sniff of an MPEG-TS stream: the plan once its PMT says what it
    holds (server_transcode.Plan) - H.264 copied, another picture made
    H.264, the sound made AAC. The PMT's word, never which packets came
    first: a channel's first bytes may hold a picture's alone."""
    from ..core.ts_analysis import Analyzer
    from . import server_transcode as st
    a = Analyzer()

    def look(data: bytes) -> Any:
        a.feed(data)
        named = a.streams()
        video = next((c for c, k in named if k == "video"), "")
        audio = any(k == "audio" for _c, k in named)
        if not video and not audio:
            return None
        v = "copy" if video == "h264" else ("h264" if video else "")
        return st.Plan(st.CONVERT if v == "h264" else st.REMUX, v, "aac" if audio else "")
    return look


def _bytes_seen(most: int) -> Callable[[bytes], Any]:
    seen = [0]

    def look(data: bytes) -> Any:
        seen[0] += len(data)
        return True if seen[0] >= most else None
    return look


def _feed(name: str, run: Callable[[], Any], tap: _Tap) -> None:
    def work() -> None:
        try:
            run()
        except Exception as e:  # noqa: BLE001 - said, then the stream ends
            log.info("web player: a stream ended (%s)", type(e).__name__)
        finally:
            tap.finish()
    threading.Thread(target=work, name=name, daemon=True).start()


def _paired(api: Any, dev: Any) -> Callable[[], bool]:
    return lambda: api.store.get(dev.id) is not None


def _end_device_plays(api: Any, dev: Any) -> None:
    """The device's play before ended - and with it its session - before a
    new one opens: a browser zapping holds one connection, not two."""
    from . import server_transcode as st
    plays = st.plays_of(api)
    for play in plays.all():
        if play.device_id == dev.id:
            plays.end(play)


def _session(h: Any, api: Any, dev: Any, who: str, body: dict) -> tuple[Any, Any]:
    """A session as any device's. With ``follow`` "host" (a browser that
    follows the server's window) it joins the window's own read of the
    channel and never opens a connection of its own (server_sessions'
    *join*): the window changed channel meanwhile is a 409, not a second
    connection."""
    from . import server_sessions as ss
    sessions = ss.sessions_of(api)
    _status, out = sessions.open(dev, body, who, str(h.headers.get("Host") or ""),
                                 alive=_paired(api, dev), join=body.get("follow") == "host",
                                 away=home_gate.from_away(h))
    return sessions, sessions.find(dev, str(out.get("session") or ""))


# -- beginning a play ----------------------------------------------------------------------------

def begin(h: Any, api: Any, dev: Any, who: str, body: Any) -> dict[str, Any]:
    """``POST /web/api/play``: ``{"what": "live", "source", "stream"}``,
    ``{"what": "film", "source", "film"}``, ``{"what": "episode", "source",
    "series", "episode"}``, ``{"what": "file", "id"}`` or ``{"what": "rec",
    "id"}`` (and ``start`` in seconds for the last two): the play and where
    its media is."""
    from ..core.num import number
    from . import server_transcode as st
    if not isinstance(body, dict):
        raise ApiError(400, "bad_request", "the body is a JSON object")
    what = body.get("what")
    _end_device_plays(api, dev)
    plays = st.plays_of(api)
    start = number(body.get("start"), 0.0, lo=0.0, hi=st.START_MAX) or 0.0
    if what == "live":
        ask = {"source": body.get("source"), "stream": body.get("stream")}
        if body.get("follow") is True and not dev.kids:
            ask["follow"] = "host"      # a child's device cannot follow: watched as asked
        play, key = _begin_live(h, api, dev, who, ask)
    elif what in ("film", "episode"):
        ask = {"source": body.get("source")}
        ask.update({"film": body.get("film")} if what == "film"
                   else {"series": body.get("series"), "episode": body.get("episode")})
        play, key = _begin_title(h, api, dev, who, ask)
    elif what == "file":
        from . import server_library
        _shelf, it = server_library._item(api, dev, str(body.get("id") or ""))
        play, key = plays.begin(dev, it.iid, it.path, CAN, float(start))
    elif what == "rec":
        it = _recording(api, dev, str(body.get("id") or ""))
        play, key = plays.begin(dev, "rec:" + it.rid, it.path, CAN, float(start))
    else:
        raise ApiError(422, "invalid", "what is live, film, episode, file or rec", field="what")
    here = f"/web/media/{play.id}/{key}/"
    out = st.view(play)
    out["subtitles"] = [_track_view(t, play, here) for t in out.get("subtitles") or []]
    out.update(url=here + ("file" if play.how == st.FILE else "index.m3u8"),
               master=None if play.how == st.FILE or not play.feed else here + "master.m3u8",
               live=play.live)
    return out


def _track_view(t: dict[str, Any], play: Any, here: str) -> dict[str, Any]:
    """A subtitle track as the page is told it: where its cues are, and
    ``by_lang`` when its name is no more than its language's in English
    (services/server_subtitles.name_of) - the page names it in its own
    language then."""
    from . import server_subtitles as ss
    track = ss.track_by(play.subs, str(t.get("id") or "")[1:])
    plain = (track is not None and bool(track.lang)
             and re.sub(r" \((?:forced|SDH)\)$| \d{1,2}$", "", track.name) == ss.name_of(track.lang))
    return dict(t, url=f"{here}{t['id']}.json", by_lang=plain)


def _begin_live(h: Any, api: Any, dev: Any, who: str, ask: dict) -> tuple[Any, str]:
    from . import server_transcode as st
    sessions, s = _session(h, api, dev, who, ask)
    tap = _Tap(_ts_plan(), lambda: sessions.end(s, "the web player let it go"))
    alive = _paired(api, dev)
    _feed("web player live", lambda: sessions.serve(_Pipe(tap, h), s, "GET",
                                                     lambda: alive() and not tap.closed), tap)
    if not tap.wait(SNIFF_S):
        tap.close()
        raise ApiError(504, "no_stream", "the channel sent nothing a browser can be shown")
    try:
        return st.plays_of(api).begin_fed(dev, f"live:{s.source}:{s.stream}", tap.plan,
                                          tap.attach, live=True)
    except Exception:
        tap.close()
        raise


def _begin_title(h: Any, api: Any, dev: Any, who: str, ask: dict) -> tuple[Any, str]:
    from . import server_sessions as ss
    from . import server_transcode as st
    sessions, s = _session(h, api, dev, who, ask)
    iid = f"title:{s.source}:{s.file.kind}:{s.file.ident}"
    if s.file.ext in AS_IS:
        return st.plays_of(api).begin_held(dev, iid, _Held(sessions, s))
    tap = _Tap(_bytes_seen(SNIFF_BYTES), lambda: sessions.end(s, "the web player let it go"))
    alive = _paired(api, dev)
    _feed("web player title", lambda: ss.serve_file(sessions, _Pipe(tap, h), s, "GET",
                                                     lambda: alive() and not tap.closed), tap)
    tap.wait(SNIFF_S)
    head = tap.head()
    if tap.closed or not head:
        tap.close()
        raise ApiError(502, "source", "the provider sent nothing of the title")
    plays = st.plays_of(api)
    try:
        media = plays.probe_head(head)
        p = st.plan(media, CAN)
        if p.how == st.FILE:
            p = st.Plan(st.REMUX, "copy" if media.video else "", "aac" if media.audio else "")
        if tap.closed:
            # More came than is held while it was looked into: said, never
            # made a film that ends where the held bytes do.
            raise ApiError(503, "busy", "the server could not keep up with the provider",
                           headers={"Retry-After": "5"})
        return plays.begin_fed(dev, iid, p, tap.attach, live=False, duration=media.duration,
                               fmt="")
    except st.CannotPlay as e:
        tap.close()
        raise ApiError(415, "cannot_play", "nothing a browser plays can be made of it") from e
    except Exception:
        tap.close()
        raise


class _Held:
    """A provider's film a browser plays as it is: its file session, ended
    with the play."""

    def __init__(self, sessions: Any, s: Any) -> None:
        self.sessions, self.session = sessions, s

    def close(self) -> None:
        self.sessions.end(self.session, "the web player let it go")


def _recording(api: Any, dev: Any, rid: str) -> Any:
    from . import server_rec
    if dev.kids:
        raise ApiError(403, "kids", "not for a kids device")
    seen = server_rec.Seen(api, dev)
    it = next((r for r in server_rec.listing(api) if r.rid == rid), None)
    if it is None:
        it = next((r for r in server_rec.listing(api, fresh=True) if r.rid == rid), None)
    if it is None or not seen.recording(it):
        raise ApiError(404, "not_found", "no such recording")
    return it


# -- a play's life ----------------------------------------------------------------------------

def _own_play(api: Any, dev: Any, body: Any) -> Any:
    from . import server_transcode as st
    pid = body.get("play") if isinstance(body, dict) else None
    play = st.plays_of(api).get(pid) if isinstance(pid, str) and re.fullmatch(_PLAY, pid) else None
    if play is None or play.device_id != dev.id:
        raise ApiError(404, "not_found", "no such play")
    return play


def keep(api: Any, dev: Any, body: Any) -> dict[str, Any]:
    """``POST /web/api/keep`` ``{"play", "position", "length"}``: the play
    renewed - its file session too -, and where a title is kept for the
    profile the device watches as (none: nothing kept)."""
    from . import server_continue as sc
    from . import server_transcode as st
    play = _own_play(api, dev, body)
    st.plays_of(api).touch(play)
    held = play.feed
    s = getattr(held, "session", None)
    if s is not None:
        s.seen = held.sessions._clock()     # a paused browser's keep renews its session
    if play.live or "position" not in body:
        return {"kept": False}
    where = {"position": body.get("position"), "length": body.get("length")}
    try:
        if s is not None and s.file is not None:
            return sc.report(api, dev, s, where)
        if play.iid.startswith("l_"):
            return _file_point(api, dev, play, where)
    except ApiError as e:
        if e.status in (403, 409, 501):
            return {"kept": False}           # no profile watched as, or none kept here
        raise
    return {"kept": False}


def _file_point(api: Any, dev: Any, play: Any, body: Any) -> dict[str, Any]:
    from . import server_continue as sc
    from . import server_library as sl
    pos, length = sc.position_of(body)
    _shelf, it = sl._item(api, dev, play.iid)
    p = sc._must_viewer(api, dev)
    path = it.path

    def kept(store: Any) -> bool:
        store.record(sl.POINTS_GROUP, path, pos, length)
        return sl.path_key(path) in sl._kept_points(store)
    return {"kept": bool(sc.call(api, p.id, sl.local_source(api), kept))}


def stop(api: Any, dev: Any, body: Any) -> dict[str, Any]:
    from . import server_transcode as st
    play = _own_play(api, dev, body)
    st.plays_of(api).end(play)
    return {"ended": play.id}


def answer(h: Any, server: Any, api: Any, dev: Any, method: str, route: str, raw: str,
           body: Any, who: str) -> Any:
    """A signed request of the page: a list (services/web_lists.py) or a
    play begun, kept or ended."""
    from . import web_lists
    if method == "GET":
        got = web_lists.answer(api, dev, route, raw)
        if got is not None:
            return got
        if route == "viewers":
            from . import server_continue
            return server_continue.profiles_answer(api, dev)
        if route == "live":
            from . import web_live
            return web_live.live(api, dev)
    elif method == "POST":
        if route == "viewer":
            from . import server_continue
            return server_continue.choose(api, dev, body)
        if route == "forget":
            _end_device_plays(api, dev)
            api.revoke(dev.id, dev)
            return {"forgotten": True}
        if route == "play":
            return begin(h, api, dev, who, body)
        if route == "keep":
            return keep(api, dev, body)
        if route == "stop":
            return stop(api, dev, body)
    raise ApiError(404, "not_found", "no such thing")


# -- the media --------------------------------------------------------------------------------

def media(h: Any, server: Any, api: Any, method: str, who: str, rest: str) -> None:
    """``/web/media/<play>/<key>/<name>``: a play's file, playlist or
    segment, opened by its own key - a wrong key for a play there is a 401
    counted as a wrong token; a play that is gone a 404, never counted.
    What it plays is asked again each time: a file no longer shared, a
    recording no longer seen - the play ends."""
    from . import server_rec
    from . import server_transcode as st
    from .web_player import Refused
    if method not in ("GET", "HEAD"):
        raise Refused(405, "use GET", {"Allow": "GET, HEAD"})
    bits = rest.split("/")
    if len(bits) != 3:
        raise Refused(404, "not found")
    pid, key, name = bits
    plays = st.plays_of(api)
    play = plays.by_key(pid, key)
    if play is None:
        if plays.live(pid):
            home_gate.wrong_token(server.limiter, who, h.headers,
                                  here=home_gate.this_computer(who),
                                  said="web player: an address on the network kept guessing a "
                                       "play's key")
            time.sleep(0.25)
            raise Refused(401, "this key opens nothing")
        raise Refused(404, "no such play")
    owner = api.store.get(play.device_id)
    try:
        if play.iid.startswith("l_"):
            from . import server_library
            server_library._item(api, owner, play.iid)
        elif play.iid.startswith("rec:"):
            _recording(api, owner, play.iid[4:])
    except ApiError:
        plays.end(play)
        raise
    plays.touch(play)
    head = method == "HEAD"
    alive = _alive(api, play)
    sub = SUBS.fullmatch(name)
    if sub is not None:
        if head:
            raise Refused(405, "use GET", {"Allow": "GET"})
        _subtitles(h, api, play, sub.group(1))
        return
    with server.media_traffic.reading(h, owner, "web"):
        if play.how == st.FILE:
            if name != "file":
                raise Refused(404, "not found")
            held = play.feed
            if held is not None:
                from . import server_sessions as ss
                ss.serve_file(held.sessions, h, held.session, method, alive)
            else:
                server_rec.serve_file(h, _File(play.path), head, mark=str(server.mark),
                                      alive=alive)
            return
        if not st.NAMES.fullmatch(name) or (name == "master.m3u8" and play.feed is None):
            raise Refused(404, "not found")
        path = st.wait_for(play, name, wait=st.FIRST_WAIT_S * 2 if play.feed else None)
        if path is None and name == "master.m3u8":
            path = st.wait_for(play, "index.m3u8") and st.wait_for(play, name)
        if path is None:
            if play.failed:
                raise Refused(502, "the server could not make it")
            if name in (*st.STARTS, "master.m3u8") and play.making:
                raise Refused(503, "still starting", {"Retry-After": str(st.STARTING_RETRY_S)})
            raise Refused(404, "not made yet")
        server_rec.serve_file(h, _File(path), head, ctype=st.TYPES.get(name, st.SEGMENT_TYPE),
                              mark=str(server.mark), alive=alive)


# -- subtitles --------------------------------------------------------------------------------

def _subtitles(h: Any, api: Any, play: Any, number: str) -> None:
    """``/web/media/<play>/<key>/sN.json?from=<n>``: track N's cues from
    the n-th on (services/server_subtitles.cue_list: in the play's own time,
    as the page's <video> counts it), at most ``CUES_PAGE`` an answer -
    ``next`` the n to ask for after them, ``done`` once there are no more
    to come: a file beside the video is read whole at once, a track inside
    it as its own ffmpeg reads it (its last cue left for the next answer
    while it reads: it may be cut short)."""
    from urllib.parse import parse_qs, urlsplit

    from . import server_subtitles as ss
    from .web_player import Refused, _answer
    t = ss.track_by(play.subs, number)
    if t is None:
        raise Refused(404, "no such subtitles")
    raw = parse_qs(urlsplit(h.path).query).get("from", ["0"])[0]
    if not raw.isascii() or not raw.isdigit() or len(raw) > 6:
        raise Refused(400, "from is a number")
    first = int(raw)
    if t.source == ss.BESIDE:
        cues, done = _beside(api, play, t), True
    else:
        from . import server_library
        cues = server_library._inside_cues(play, t, None)
        _read, finished = ss.progress_of(play.folder)
        proc = play.subs_proc
        done = finished or play.ended or proc is None or proc.poll() is not None
    items = ss.cue_list(cues, play.begins)
    if not done and items:
        items = items[:-1]
    part = items[first:first + CUES_PAGE]
    nxt = first + len(part)
    _answer(h, 200, {"cues": part, "next": nxt, "done": bool(done and nxt >= len(items))})


def _beside(api: Any, play: Any, t: Any) -> tuple[Any, ...]:
    """The cues of the file beside a play's file: a shared file's inside
    its shared folder (server_library), a recording's in its own folder -
    never through a link."""
    import os

    from . import server_subtitles as ss
    from .web_player import Refused
    if play.iid.startswith("l_"):
        from . import server_library
        return server_library._beside_cues(api, play, t)
    if t.cues is not None:
        return t.cues
    from ..core.recording import _inside
    if not play.iid.startswith("rec:") or not _inside(os.path.dirname(play.path), t.path):
        raise Refused(404, "no such subtitles")
    data = ss.read_file(t.path)
    if data is None:
        raise Refused(404, "no such subtitles")
    t.cues = ss.parse(ss.decode(data), t.kind)
    return t.cues


def _alive(api: Any, play: Any) -> Callable[[], bool]:
    from . import server_transcode as st
    plays = st.plays_of(api)

    def alive() -> bool:
        if play.ended or api.store.get(play.device_id) is None:
            return False
        plays.touch(play)               # read on: still watched
        return True
    return alive


class _File:
    def __init__(self, path: str) -> None:
        import os
        self.path = path
        self.ext = os.path.splitext(path)[1].lower()
