"""Continue watching on the home server: the profile a paired device
watches as, and where a film or an episode got to for it
(docs/design/server-api.md, section 9.6). No Qt.

**Who watches.** A device that watches - and is no child's - says which of
the household's profiles (core/profiles.py) it watches as: ``GET viewers``
lists them as the app's "Who's watching?" does (name, initials, colour or
emoji, kids, whether it has a PIN - never the PIN), ``PUT viewer`` chooses
one. A profile with a PIN takes its PIN, or the parental PIN, as the app
does; a wrong one is counted with the app's own wrong tries
(core/pins.Tries, the household's ``pin_tries``: two free, then waits up to
a minute - a slow-down, never a lock), and a PIN is checked only once the
wait is over, one at a time. The choice is kept on the server with the
device (core/server_devices ``viewer``) until the device chooses another,
``DELETE viewer``, or the device is taken away; a PIN changed or set since
- its stamp, never the PIN - and the choice is gone. A kids device watches
as its kids profile and no other. Which profile a device watches as decides
whose resume points it reads and keeps - never what it may see: that is
the device's own (its kids rules, the lists' hidden and locked categories).

**Where a title got to.** The profile's own resume points of the source -
the very ones the app keeps (services/resume.ResumeStore,
``resume_positions_<source>`` under the profile in the resume file), so a
film paused on the TV goes on from there on the computer and the other way
round: a film's by its stream id, an episode's by its id
(core/series_view.episode_key, the window's own key). A file session's
device says where it is (``PUT sessions/<id>/position``); kept as the app
keeps one - after the first minute and short of 95 %, else the point is
gone - never for a private session, nor while the computer that hosts the
server views privately (ResumeStore's own check). A film's details, a
series' episodes and a new file session say where each got to
(``resume``); ``GET continue`` lists the source's films and episodes under
way, newest first, as the source's lists show them to the device;
``DELETE continue/...`` takes one off. Through the host (``resume_call``):
the window's thread with its own store for the profile and source it shows,
the headless server's resume file under its lock.
"""
from __future__ import annotations

import hashlib
import math
import re
import threading
from typing import Any, Callable

from ..core import num
from ..core.log import log

#: The most titles ``GET continue`` lists.
CONTINUE_MAX = 50
#: The longest a title may be said to be, and so where it may be (s): a week.
LENGTH_MAX = 7 * 86400
#: The longest PIN tried: the parental PIN may be any text of four or more.
PIN_MAX = 64

_PROFILE = re.compile(r"[A-Za-z0-9_-]{1,32}")
_ID = re.compile(r"[0-9A-Za-z_.-]{1,40}")
#: One PIN checked at a time, whoever asks: the wait after wrong ones is
#: never got round by asking at once from several devices.
_PIN_LOCK = threading.Lock()


def _api_error(status: int, code: str, message: str, **more: Any) -> Exception:
    from .server_api import ApiError
    return ApiError(status, code, message, **more)


# -- who watches --------------------------------------------------------------------------

def household(store: Any) -> list[Any]:
    """The household's profiles as the settings of device store *store*
    have them now."""
    from ..core.profiles import ProfileStore
    with store.lock:
        try:
            store.settings.sync()
        except Exception:  # noqa: BLE001 - a store of a test's has none
            pass
        profiles = ProfileStore(store.settings)
    return profiles.profiles()


def stamp(profile: Any) -> str:
    """A stamp of *profile*'s PIN as kept now ("" for none): a choice made
    with another stamp is gone. Of the PIN's hash and salt, never the PIN."""
    if not profile.has_pin:
        return ""
    made = f"dopeIPTV viewer pin\x1f{profile.pin_salt}\x1f{profile.pin_hash}"
    return hashlib.sha256(made.encode("utf-8", "replace")).hexdigest()[:32]


def viewer(api: Any, dev: Any) -> Any:
    """The profile *dev* watches as, or None: a kids device's kids profile
    while it is one; any other device's choice while the profile is there
    and its PIN as it was."""
    if getattr(dev, "local", False):
        return None
    if dev.kids:
        return api.kids_profile(dev.profile) if dev.profile else None
    if not dev.viewer:
        return None
    p = next((p for p in household(api.store) if p.id == dev.viewer), None)
    if p is None or stamp(p) != dev.viewer_pin:
        return None
    return p


def profile_view(p: Any) -> dict[str, Any]:
    """A profile as a device is told of it: never its PIN."""
    v = p.public()
    return {"id": v["id"], "name": v["name"], "initials": v["initials"],
            "colour": v["colour"], "emoji": v["emoji"] or None, "kids": bool(v["kids"]),
            "pin": bool(v["pin"])}


def profiles_answer(api: Any, dev: Any) -> dict[str, Any]:
    """``GET viewers``: the household's profiles - a kids device its own
    alone - and the one it watches as."""
    chosen = viewer(api, dev)
    items = ([chosen] if chosen is not None else []) if dev.kids else household(api.store)
    return {"items": [profile_view(p) for p in items],
            "chosen": chosen.id if chosen is not None else None}


def _pin_given(api: Any, p: Any, given: str) -> None:
    """*given* is *p*'s PIN or the parental PIN - else ApiError: 429
    ``pin_wait`` while wrong ones make it wait, 403 ``pin_wrong`` (with the
    wait that follows). Counted as the app counts them (core/pins.Tries)."""
    from ..core import pins
    from ..core.profiles import raw
    store = api.store
    with _PIN_LOCK:
        with store.lock:
            settings = raw(store.settings)
            parental = (str(settings.value("parental_pin_hash", "") or ""),
                        str(settings.value("parental_salt", "") or ""))
            tries = pins.Tries(settings)
            names = [f"profile/{p.id}"] + (["parental"] if parental[0] else [])
            wait = tries.wait(*names)
        if wait > 0:
            n = max(1, math.ceil(wait))
            raise _api_error(429, "pin_wait", "wrong PINs: the next try waits", wait=n,
                             headers={"Retry-After": str(n)})
        right = ""
        if 0 < len(given) <= PIN_MAX:
            if pins.check(p.pin_hash, p.pin_salt, given):
                right = f"profile/{p.id}"
            elif parental[0] and pins.check(parental[0], parental[1], given):
                right = "parental"
        with store.lock:
            if right:
                tries.right(right)
            else:
                wait = tries.wrong(*names)
            try:
                settings.sync()
            except Exception:  # noqa: BLE001 - a store of a test's has none
                pass
    if not right:
        n = math.ceil(wait) if wait > 0 else 0
        more: dict[str, Any] = {"field": "pin", "wait": n}
        if n:
            more["headers"] = {"Retry-After": str(n)}
        log.info("server API: a wrong PIN for a profile%s",
                 f" - the next try waits {n} s" if n else "")
        raise _api_error(403, "pin_wrong", "that PIN does not open this profile", **more)


def choose(api: Any, dev: Any, body: Any) -> dict[str, Any]:
    """``PUT viewer``: the profile *dev* watches as from now on."""
    from ..core import server_devices as sd
    if not isinstance(body, dict) or not body or not set(body) <= {"profile", "pin"}:
        raise _api_error(422, "invalid", "profile, and its pin where it has one")
    pid = body.get("profile")
    if not isinstance(pid, str) or not _PROFILE.fullmatch(pid):
        raise _api_error(422, "invalid", "profile is a profile's id", field="profile")
    pin = body.get("pin")
    if pin is not None and not isinstance(pin, str):
        raise _api_error(422, "invalid", "pin is text", field="pin")
    if dev.kids:
        own = api.kids_profile(dev.profile) if dev.profile else None
        if own is None or own.id != pid:
            raise _api_error(403, "kids", "a kids device watches as its own profile")
        return {"profile": profile_view(own)}
    if getattr(dev, "local", False) or not any(s in sd.LADDER for s in dev.scopes):
        raise _api_error(403, "scope", "this device watches nothing")
    p = next((p for p in household(api.store) if p.id == pid), None)
    if p is None:
        raise _api_error(404, "not_found", "no such profile", field="profile")
    if p.has_pin:
        given = (pin or "").strip()
        if not given:
            raise _api_error(403, "pin_needed", "this profile has a PIN", field="pin")
        _pin_given(api, p, given)
    if api.store.set_viewer(dev.id, p.id, stamp(p)) is None:
        raise _api_error(401, "unauthorized", "this token opens nothing")
    log.info("server API: %s watches as a profile of the household", dev.name)
    return {"profile": profile_view(p)}


def forget(api: Any, dev: Any) -> None:
    """``DELETE viewer``: *dev* watches as nobody."""
    if dev.kids:
        raise _api_error(403, "kids", "a kids device watches as its own profile")
    if getattr(dev, "local", False):
        return
    try:
        api.store.set_viewer(dev.id, "")
    except ValueError:
        pass


# -- where a title got to -------------------------------------------------------------------

def call(api: Any, profile: str, source: str, fn: Callable[[Any], Any]) -> Any:
    """*fn* given profile *profile*'s resume points of *source* (a
    services/resume.ResumeStore), as the host keeps them: its answer."""
    host = getattr(api.home, "host", None)
    run = getattr(host, "resume_call", None)
    if not callable(run):
        raise LookupError("this server keeps no resume points")
    return run(profile, source, fn)


def point(pos: Any, dur: Any, at: Any) -> dict[str, Any] | None:
    """A resume point as a device is told of it - where (s), the title's
    length (s), when kept (Unix time) - or None for none worth going on
    from (the app's own rule: past the first minute)."""
    where = num.number(pos, 0.0, lo=0.0, hi=float(LENGTH_MAX))
    length = num.number(dur, 0.0, lo=0.0, hi=float(LENGTH_MAX))
    if where <= 60 or length <= 0:
        return None
    when = num.whole(at, 0, lo=0, hi=10 ** 11)
    return {"position": int(round(where)), "length": int(round(length)),
            "at": when or None}


def _group_kind(group: str) -> str:
    return "movie" if group == "vod" else "episode"


def points(api: Any, dev: Any, source: str,
           keys: list[tuple[str, str]]) -> dict[tuple[str, str], dict | None]:
    """Where the profile *dev* watches as got to in each of *keys* - (group,
    key): ``vod`` a film, ``episode`` an episode - of *source*; {} without
    a profile, or when the host could not tell (never in the way of what
    asks)."""
    if not keys:
        return {}
    p = viewer(api, dev)
    if p is None:
        return {}

    def read(store: Any) -> dict[tuple[str, str], dict | None]:
        out: dict[tuple[str, str], dict | None] = {}
        for group, key in keys:
            pos, dur, at = store.progress(key, _group_kind(group))
            out[(group, key)] = point(pos, dur, at)
        return out
    try:
        got = call(api, p.id, source, read)
    except Exception as e:  # noqa: BLE001 - the answer without them
        log.debug("server: resume points not read (%s)", type(e).__name__)
        return {}
    return got if isinstance(got, dict) else {}


def _must_viewer(api: Any, dev: Any) -> Any:
    p = viewer(api, dev)
    if p is None:
        raise _api_error(409, "no_profile", "choose who watches first (PUT /api/v1/viewer)")
    return p


def position_of(body: Any) -> tuple[float, float]:
    """``{"position", "length"}`` in seconds, read as from outside: finite
    numbers, the position within the length, the length at most LENGTH_MAX
    - else ApiError 422."""
    if not isinstance(body, dict) or set(body) != {"position", "length"}:
        raise _api_error(422, "invalid", "position and length, in seconds")
    vals = []
    for name in ("position", "length"):
        v = body.get(name)
        f = None if isinstance(v, bool) or not isinstance(v, (int, float)) else \
            num.number(v, None, lo=0.0, hi=float(LENGTH_MAX))
        if f is None:
            raise _api_error(422, "invalid", f"{name} is a number of seconds, at most a week",
                             field=name)
        vals.append(f)
    pos, length = vals
    if not 0 < length <= LENGTH_MAX:
        raise _api_error(422, "invalid", "length is more than 0 and at most a week",
                         field="length")
    if not 0 <= pos <= length:
        raise _api_error(422, "invalid", "position is within the length", field="position")
    return pos, length


def report(api: Any, dev: Any, s: Any, body: Any) -> dict[str, Any]:
    """``PUT sessions/<id>/position``: where file session *s* of *dev* is,
    kept for the profile it watches as - never for a private session.
    ``kept``: whether a point stands now (none in the first minute and from
    95 % on: the title begun or done)."""
    pos, length = position_of(body)
    t = s.file
    if t is None:
        raise _api_error(404, "not_found", "a channel has no position")
    p = _must_viewer(api, dev)
    if s.private:
        return {"kept": False}
    return _keep_title(api, p, t, pos, length)


def report_buffer(api: Any, dev: Any, media: dict, body: Any) -> dict[str, Any]:
    """The host checked this buffer. Only its catalogue entry is writable."""
    from . import server_vod
    pos, length = position_of(body)
    profile = _must_viewer(api, dev)
    episode = media["kind"] == "episode"
    title = server_vod.playable(api, dev, media["source"],
                                film_id="" if episode else media["stream"],
                                series_id=media["series"] if episode else "",
                                episode_id=media["stream"] if episode else "")
    return _keep_title(api, profile, title, pos, length)


def _keep_title(api: Any, p: Any, t: Any, pos: float, length: float) -> dict[str, Any]:
    group = "vod" if t.kind == "film" else "episode"
    key = t.key or t.ident
    item = dict(t.item) if isinstance(t.item, dict) else {"name": t.name}
    ctx = dict(t.ctx) if isinstance(t.ctx, dict) else None

    def keep(store: Any) -> bool:
        store.record(group, key, pos, length, item=item, series_ctx=ctx)
        return store.progress(key, _group_kind(group))[1] > 0
    try:
        kept = bool(call(api, p.id, t.source, keep))
    except LookupError as e:
        raise _api_error(501, "unavailable", "this server keeps no resume points") from e
    except Exception as e:  # noqa: BLE001 - the host's to say
        log.info("server: a resume point not kept (%s)", type(e).__name__)
        raise _api_error(503, "unavailable", "the resume point was not kept",
                         headers={"Retry-After": "5"}) from e
    return {"kept": kept}


def continue_items(pid: str, rows: list[Any], films: dict[str, dict],
                   series: dict[str, dict]) -> list[dict[str, Any]]:
    """The films and episodes under way of source *pid* - *rows* as
    ResumeStore.continue_watching gives them, newest first - that its lists
    show the device: a film in *films*, an episode whose series is in
    *series* (by their ids). What a row holds came from a settings file a
    sync may have written: read as from outside."""
    from ..core import series_view
    from .server_vod import FILM, SERIES, item, text
    out: list[dict[str, Any]] = []
    for row in rows:
        if len(out) >= CONTINUE_MAX:
            break
        if not isinstance(row, dict):
            continue
        where = point(row.get("_resume_pos"), row.get("_resume_dur"), row.get("_ts"))
        if where is None:
            continue
        kind = row.get("_kind")
        if kind == "vod":
            fid = row.get("stream_id")
            fid = "" if fid is None or isinstance(fid, bool) else str(fid)
            film = films.get(fid) if _ID.fullmatch(fid) else None
            if film is None:
                continue
            entry = item(pid, FILM, fid, film)
            entry.update(kind="film", resume=where)
            out.append(entry)
        elif kind == "episode":
            ctx = row.get("_series_ctx")
            sid = ctx.get("series_id") if isinstance(ctx, dict) else None
            sid = "" if sid is None or isinstance(sid, bool) else str(sid)
            eid = row.get("id")
            eid = "" if eid is None or isinstance(eid, bool) else str(eid)
            show = series.get(sid) if _ID.fullmatch(sid) else None
            if show is None or not _ID.fullmatch(eid):
                continue
            name = str(show.get("name") or "")
            ep = {k: row.get(k) for k in ("title", "episode_num")}
            entry = item(pid, SERIES, sid, show)
            season = num.whole(row.get("season"), -1, lo=0, hi=10_000)
            entry.update(kind="episode", episode=eid,
                         season=season if season >= 0 else None,
                         number=series_view.episode_number(ep),
                         episode_title=text(series_view.episode_title(ep, name), 300) or None,
                         resume=where)
            out.append(entry)
    return out


def continue_answer(api: Any, dev: Any, q: dict[str, str]) -> dict[str, Any]:
    """``GET continue?source=``: the profile's films and episodes under way
    of a source, as its lists show them to the device, newest first."""
    from . import server_vod as sv
    pid = q.get("source")
    if not pid:
        raise _api_error(422, "invalid", "source is needed", field="source")
    pl = sv.served_source(api, pid)
    p = _must_viewer(api, dev)
    films = sv._shown_for(api, dev, pid, sv.FILM).by_id if sv.offers(pl, sv.FILM) else {}
    shows = sv._shown_for(api, dev, pid, sv.SERIES).by_id if sv.offers(pl, sv.SERIES) else {}
    try:
        rows = call(api, p.id, pid, lambda store: store.continue_watching())
    except LookupError:
        rows = []
    return {"items": continue_items(pid, rows if isinstance(rows, list) else [], films, shows)}


def drop(api: Any, dev: Any, rest: str) -> None:
    """``DELETE continue/<source>/film/<id>`` and ``…/episode/<id>``: a
    title off the profile's Continue watching, here and in the app."""
    parts = rest.split("/")
    if len(parts) != 3 or parts[1] not in ("film", "episode") or not _ID.fullmatch(parts[2]):
        raise _api_error(404, "not_found", "no such thing")
    from . import server_vod as sv
    pid, what, ident = parts
    sv.served_source(api, pid)
    p = _must_viewer(api, dev)
    group = "vod" if what == "film" else "episode"
    try:
        call(api, p.id, pid, lambda store: store.clear(group, ident))
    except LookupError as e:
        raise _api_error(501, "unavailable", "this server keeps no resume points") from e


def answer(h: Any, route: str, method: str, dev: Any, q: dict[str, str]) -> bool:
    """The routes of who watches and Continue watching for handler *h*."""
    first, _, rest = route.partition("/")
    if first not in ("viewers", "viewer", "continue"):
        return False
    h._need(dev, "watch")
    api = h.api
    if first == "viewers":
        if rest:
            raise _api_error(404, "not_found", "no such thing")
        h._only(method, "GET")
        h._send(200, profiles_answer(api, dev))
    elif first == "viewer":
        if rest:
            raise _api_error(404, "not_found", "no such thing")
        h._only(method, "PUT", "DELETE")
        if method == "PUT":
            h._send(200, choose(api, dev, h._read_body()))
        else:
            forget(api, dev)
            h._send(204, None)
    elif not rest:
        h._only(method, "GET")
        h._send(200, continue_answer(api, dev, q))
    else:
        h._only(method, "DELETE")
        drop(api, dev, rest)
        h._send(204, None)
    return True
