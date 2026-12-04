"""What a playlist said about a channel, kept by the address it plays at, no
Qt: whoever opens that address - the player, the rewind buffer, a recording,
server mode, a cast, the diagnosis of a failure - asks here for its headers
and keys (core/playlist_extras.Extras).

An M3U source's client notes each channel's extras as it reads its list
(``note``), and make_client's wrappers the address handed out once the
person's rewrite rules made another of it - never in a channel's row, which
History, favourites and sync keep. Only in memory, for the app's run: a
key or a header that opens something is registered with the log's mask and
kept from dopeiptv.org the first time it is used (``of(..., use=True)``).

The player's side: ``merged`` puts the person's own Nerd headers over the
playlist's (theirs win), ``lavf_keys``/``apply_keys`` hand a ClearKey
stream's keys to FFmpeg for that stream alone - several keys by their key id
from FFmpeg 8.1 (``takes_many``), one default key before it; an HLS stream's
to the reader of each of its segments (``seg_format_options``: fMP4 with
CENC, the keys given apart from the playlist - FFmpeg 5.0 and later read
it) - and ``skips_buffer`` keeps a DASH stream, which the rewind buffer
cannot read, out of it, and an encrypted one unless the app's own ffmpeg
decrypts it into the buffer (core/decrypt_here.py). A ClearKey key server
is asked by ``fetch_license`` on a worker: the stream's key ids from its
manifest, the server's keys for them, kept ``LICENSE_KEEP_S``.

Whether an encrypted stream is a finished file - on demand - or goes on:
its manifest says it (a DASH manifest's type, static unless it says
dynamic; an HLS playlist's end, ``#EXT-X-ENDLIST`` or a VOD type), read on
a worker before it plays (``look_on_demand``, or the key server's ask,
which reads the manifest anyway) and kept by its address
(``on_demand``). A file is played straight from its server with its keys -
seekable, its length known - never through the rewind buffer, which takes
a stream to go on and opened a 60-second clip again from its start as it
ended (core/decrypt_here.ready)."""
from __future__ import annotations

import base64
import re
import threading
import time
from typing import Any
from urllib.parse import urlsplit

from .log import log, register_secrets
from .playlist_extras import KEYS_MAX, Extras, keys_from_json

#: The most addresses kept: a playlist's every channel, several sources'.
MAX_ADDRESSES = 400_000
#: How long a key server's keys are used again before it is asked anew.
LICENSE_KEEP_S = 3600.0
#: How much of a stream's manifest is read for its key ids.
MANIFEST_MAX = 2 * 1024 * 1024
#: How much of a key server's answer is read.
ANSWER_MAX = 64 * 1024
#: How long a manifest that could not be read is not asked again: the
#: stream plays as a stream that goes on meanwhile.
KIND_RETRY_S = 300.0
#: The most streams whose kind (on demand or not) is kept.
KINDS_MAX = 4096
#: FFmpeg's options for the keys: DASH's, then MP4's, then what HLS hands
#: each segment's reader (an fMP4 segment's MP4 reader takes them there).
KEY_OPTIONS = ("cenc_decryption_keys", "cenc_decryption_key", "decryption_keys", "decryption_key",
               "seg_format_options")

_lock = threading.Lock()
_by_url: dict[str, Extras] = {}
_used: set[Extras] = set()
#: What a key server gave, by the address and the key server: two channels
#: of one address with servers of their own never take each other's keys.
_fetched: dict[tuple[str, str], tuple[float, tuple[tuple[str, str], ...]]] = {}
#: Whether a stream is a finished file, by its address: (when, True for a
#: file, False for one that goes on, None for a manifest that could not be
#: read).
_kinds: dict[str, tuple[float, bool | None]] = {}
_full_said = False
_hide_protected = False


def note(url: str, extras: Extras | None) -> None:
    """*url*'s extras from now on (None or empty: it has none)."""
    global _full_said
    if not url:
        return
    with _lock:
        if not extras:
            _by_url.pop(url, None)
            return
        if url not in _by_url and len(_by_url) >= MAX_ADDRESSES:
            if not _full_said:
                _full_said = True
                log.warning("stream extras: %d addresses kept - no more this session",
                            MAX_ADDRESSES)
            return
        _by_url[url] = extras


def forget(urls: Any) -> None:
    """The extras of *urls* gone (a list read anew)."""
    with _lock:
        gone = set(urls or ())
        for u in gone:
            _by_url.pop(u, None)
        for k in [k for k in _fetched if k[0] in gone]:
            del _fetched[k]
        for u in gone:
            _kinds.pop(u, None)


def of(url: str, use: bool = False) -> Extras | None:
    """*url*'s extras, or None. *use*: it is about to be opened - what in it
    opens something is masked in the log and kept from dopeiptv.org from now on."""
    if not url:
        return None
    with _lock:
        got = _by_url.get(url)
        first = use and got is not None and got not in _used
        if first and got is not None:
            _used.add(got)
    if first and got is not None:
        _keep_secret(got.secrets())
    return got


def _keep_secret(values: list[str]) -> None:
    values = [v for v in values if v]
    if not values:
        return
    register_secrets(*values)
    try:
        from . import site_out
        site_out.never(*values)
    except Exception as e:          # never in the way of playing
        log.debug("stream extras: secrets not told to the site check: %s", e)


def clear() -> None:
    """Everything forgotten (the tests)."""
    global _full_said
    with _lock:
        _by_url.clear()
        _used.clear()
        _fetched.clear()
        _kinds.clear()
        _full_said = False


# -- the protected channels ------------------------------------------------------

#: Settings > Appearance: whether the lists show a channel only a DRM the
#: app cannot use opens, with a lock (the household's; on by default).
SHOW_KEY = "list_show_protected"


def shown_in(settings: Any) -> bool:
    """Whether *settings* say the lists show the protected channels."""
    if settings is None:
        return True
    try:
        value = settings.value(SHOW_KEY, "true")
    except Exception:
        return True
    return str(value).strip().lower() not in ("false", "0", "no", "off")


def settle(settings: Any) -> None:
    """The lists as *settings* say (the window's start, Settings)."""
    set_hide_protected(not shown_in(settings))


def hide_protected() -> bool:
    """Whether the lists leave out a channel only a DRM the app cannot use
    opens (Settings > Appearance; shown with a lock by default)."""
    return _hide_protected


def set_hide_protected(on: bool) -> None:
    global _hide_protected
    _hide_protected = bool(on)


# -- the player -----------------------------------------------------------------

def is_dash(url: str) -> bool:
    """Whether *url* names a DASH manifest."""
    try:
        return urlsplit(url).path.lower().endswith(".mpd")
    except ValueError:
        return False


def skips_buffer(url: str) -> bool:
    """Whether *url* plays without the rewind buffer: a DASH manifest, which
    the buffer cannot read, and an encrypted stream - unless the app's own
    ffmpeg decrypts it into the buffer (core/decrypt_here.ready)."""
    got = of(url)
    if got is not None and got.encrypted:
        from . import decrypt_here
        return not decrypt_here.ready(url)
    return is_dash(url)


def merged(person: dict[str, str] | None, channel: dict[str, str] | None) -> dict[str, str]:
    """The headers a stream is opened with: the playlist's for its channel
    (Extras.header_dict), with the person's own (Nerd's) over them - a name
    set by both is theirs, whatever its case."""
    out: dict[str, tuple[str, str]] = {}
    for k, v in (channel or {}).items():
        out[k.lower()] = (k, v)
    for k, v in (person or {}).items():
        out[k.lower()] = (k, v)
    return dict(out.values())


def keys_for(url: str, extras: Extras | None = None) -> tuple[tuple[str, str], ...]:
    """The keys *url* decrypts with: the playlist's own, else what its key
    server gave within LICENSE_KEEP_S."""
    e = extras if extras is not None else of(url)
    if e is None:
        return ()
    if e.keys:
        return e.keys
    with _lock:
        got = _fetched.get((url, e.license_url))
    if got is not None and time.monotonic() - got[0] < LICENSE_KEEP_S:
        return got[1]
    return ()


def needs_license(url: str) -> bool:
    """Whether *url*'s keys are to be asked of its key server first."""
    e = of(url)
    return bool(e is not None and e.license_url and not keys_for(url, e))


_VERSION = re.compile(r"(?:^|[^0-9])n?(\d+)\.(\d+)")


def takes_many(version: Any) -> bool:
    """Whether the FFmpeg mpv names (its ``ffmpeg-version``) takes several
    keys by their key id: 8.1 and later, and a build from FFmpeg's git."""
    text = str(version or "").strip()
    if not text:
        return False
    if text.startswith(("N-", "git-")) or text.lower().startswith("git"):
        return True
    m = _VERSION.search(text)
    if not m:
        return False
    return (int(m.group(1)), int(m.group(2))) >= (8, 1)


_HEX_WORD = re.compile(r"\A[0-9a-f]{1,64}\Z")


def lavf_keys(keys: tuple[tuple[str, str], ...], many: bool,
              hls: bool = False) -> dict[str, str]:
    """FFmpeg's demuxer options for *keys*: by key id where it takes several
    (*many*), and a default key - the one without a key id, the only one, or
    (an FFmpeg before 8.1) the first. With *hls* the same for each segment's
    reader too, in ``seg_format_options`` (a dictionary of its own: the keys
    by id quoted, so its ":" and "=" stay theirs). Nothing for no keys."""
    if not keys:
        return {}
    out: dict[str, str] = {}
    by_id = [(kid, key) for kid, key in keys
             if kid and _HEX_WORD.match(kid) and _HEX_WORD.match(key)][:KEYS_MAX]
    seg: list[str] = []
    if many and by_id:
        joined = ":".join(f"{kid}={key}" for kid, key in by_id)
        out["cenc_decryption_keys"] = out["decryption_keys"] = joined
        seg.append(f"decryption_keys='{joined}'")
    bare = next((key for kid, key in keys if not kid), "")
    default = bare or (keys[0][1] if (len(keys) == 1 or not many) else "")
    if default and _HEX_WORD.match(default):
        out["cenc_decryption_key"] = out["decryption_key"] = default
        seg.append(f"decryption_key={default}")
    if hls and seg:
        out["seg_format_options"] = ":".join(seg)
    return out


def _pairs(value: Any) -> dict[str, str]:
    if isinstance(value, dict):
        return {str(k): str(v) for k, v in value.items()}
    out: dict[str, str] = {}
    for part in str(value or "").split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def apply_keys(mpv: Any, keys: tuple[tuple[str, str], ...], url: str = "") -> bool:
    """*keys* in mpv's demuxer-lavf-o for the stream it opens next (*url*:
    an HLS one's go to its segments' reader too, lavf_keys), the last
    stream's taken out - nothing written when there were none and are none.
    Whether keys are set."""
    try:
        current = _pairs(mpv["demuxer-lavf-o"])
    except Exception:
        current = {}
    had = any(k in current for k in KEY_OPTIONS)
    if not keys and not had:
        return False
    try:
        version = mpv["ffmpeg-version"]
    except Exception:
        version = ""
    many = takes_many(version)
    if keys and len([1 for kid, _k in keys if kid]) > 1 and not many:
        log.info("clearkey: this player's FFmpeg (%s) takes one key - the stream's other "
                 "tracks may not play", version or "unknown")
    kept = {k: v for k, v in current.items() if k not in KEY_OPTIONS}
    kept.update(lavf_keys(keys, many, hls=bool(url) and not is_dash(url)))
    try:
        mpv["demuxer-lavf-o"] = kept
    except Exception as e:
        log.warning("clearkey: the keys were not handed to the player (%s)", type(e).__name__)
        return False
    return bool(keys)


# -- a ClearKey key server ---------------------------------------------------------

_KID_ATTR = re.compile(r"(?:^|\})default_KID\Z")


def manifest_kids(data: bytes) -> list[str]:
    """The key ids a DASH manifest names (its ContentProtection's
    cenc:default_KID), in lower-case hex, at most KEYS_MAX. Read as from
    outside: no DTD (core/safe_xml.py), none on a parse error."""
    from . import safe_xml
    try:
        root = safe_xml.fromstring(data, "a manifest")
    except Exception:
        return []
    out: list[str] = []
    for el in root.iter():
        for name, value in el.attrib.items():
            if not _KID_ATTR.search(name):
                continue
            kid = str(value or "").strip().replace("-", "").lower()
            if re.fullmatch(r"[0-9a-f]{32}", kid) and kid not in out:
                out.append(kid)
                if len(out) >= KEYS_MAX:
                    return out
    return out


def license_request(kids: list[str]) -> dict[str, Any]:
    """What a ClearKey key server is sent: the key ids in base64url, as the
    W3C's ClearKey license request has them."""
    ids = [base64.urlsafe_b64encode(bytes.fromhex(k)).decode("ascii").rstrip("=") for k in kids]
    return {"kids": ids, "type": "temporary"}


def _read(resp: Any, most: int) -> bytes:
    body = bytearray()
    for chunk in resp.iter_content(16384):
        body += chunk
        if len(body) > most:
            raise ValueError("answer too large")
    return bytes(body)


def fetch_license(url: str, extras: Extras | None = None, http: Any = None,
                  person: dict[str, str] | None = None) -> tuple[tuple[str, str], ...]:
    """(a worker) The keys *url*'s key server gives for the key ids its
    manifest names, kept LICENSE_KEEP_S - () when none came. *http*: the
    requests module to go through (the app's own guarded one by default);
    *person*: the person's own headers for the stream, over the playlist's."""
    e = extras if extras is not None else of(url, use=True)
    if e is None or not e.license_url:
        return ()
    if http is None:
        from ._lazy_requests import requests as http
    hdrs = merged(person, e.header_dict())
    try:
        r = http.get(url, headers=hdrs, timeout=(8, 12), stream=True)
        r.raise_for_status()
        data = _read(r, MANIFEST_MAX)
        kids = manifest_kids(data)
    except Exception as err:
        log.info("clearkey: the stream's key ids not read (%s)", type(err).__name__)
        return ()
    # The manifest read anyway: whether it is a file, with no ask of its own.
    if is_dash(url):
        note_kind(url, dash_on_demand(data))
    if not kids:
        log.info("clearkey: the stream names no key id - its key server not asked")
        return ()
    lic_headers = {**dict(e.license_headers), "Content-Type": "application/json"}
    try:
        r = http.post(e.license_url, json=license_request(kids), headers=lic_headers,
                      timeout=(8, 12), stream=True)
        r.raise_for_status()
        from . import safe_json
        keys = tuple(keys_from_json(safe_json.loads(_read(r, ANSWER_MAX))))
    except Exception as err:
        log.info("clearkey: the key server gave no keys (%s)", type(err).__name__)
        return ()
    if not keys:
        log.info("clearkey: the key server's answer held no key")
        return ()
    _keep_secret([k for _kid, k in keys])
    with _lock:
        _fetched[(url, e.license_url)] = (time.monotonic(), keys)
    return keys


def missing_kids(keys: tuple[tuple[str, str], ...], kids: list[str]) -> list[str]:
    """The key ids a manifest names that *keys* have no key for - none when
    a key without an id is among them (it is tried for every track)."""
    if any(not kid for kid, _k in keys):
        return []
    have = {kid for kid, _k in keys}
    return [k for k in kids if k not in have]


# -- a file, or a stream that goes on ------------------------------------------------

def on_demand(url: str) -> bool:
    """Whether *url*'s manifest said it is a finished file (on demand)."""
    with _lock:
        got = _kinds.get(url)
    return bool(got is not None and got[1])


def kind_known(url: str) -> bool:
    """Whether *url*'s kind is known: what its manifest said, or a manifest
    that could not be read within KIND_RETRY_S (not asked again so soon)."""
    with _lock:
        got = _kinds.get(url)
    if got is None:
        return False
    return got[1] is not None or time.monotonic() - got[0] < KIND_RETRY_S


def note_kind(url: str, value: bool | None) -> None:
    """*url* a file (True), a stream that goes on (False), or not known -
    its manifest not read (None)."""
    if not url:
        return
    with _lock:
        _kinds.pop(url, None)
        while len(_kinds) >= KINDS_MAX:
            _kinds.pop(next(iter(_kinds)))
        _kinds[url] = (time.monotonic(), value)


def dash_on_demand(data: bytes) -> bool | None:
    """Whether a DASH manifest is a finished file: its MPD's type, static
    unless it says dynamic (the DASH standard's default). None for what is
    no manifest. Read as from outside (core/safe_xml.py)."""
    from . import safe_xml
    try:
        root = safe_xml.fromstring(data, "a manifest")
    except Exception:
        return None
    if str(root.tag).rsplit("}", 1)[-1] != "MPD":
        return None
    return str(root.get("type") or "static").strip().lower() != "dynamic"


def hls_variant(text: str, base: str) -> str:
    """The first version an HLS master playlist names, as an http(s)
    address on *base* - "" for a playlist that names none (a media
    playlist), or a version at any other kind of address."""
    from urllib.parse import urljoin
    want = False
    for line in text.splitlines():
        s = line.strip()
        if s.upper().startswith("#EXT-X-STREAM-INF"):
            want = True
        elif want and s and not s.startswith("#"):
            try:
                address = urljoin(base, s)
                scheme = urlsplit(address).scheme.lower()
            except ValueError:
                return ""
            return address if scheme in ("http", "https") else ""
    return ""


def hls_on_demand(text: str) -> bool | None:
    """Whether an HLS media playlist is a finished file: it ends
    (#EXT-X-ENDLIST) or says it is VOD. None for what is no playlist."""
    if not text.lstrip("\ufeff").startswith("#EXTM3U"):
        return None
    for line in text.splitlines():
        s = line.strip().upper()
        if s == "#EXT-X-ENDLIST" or s.replace(" ", "") == "#EXT-X-PLAYLIST-TYPE:VOD":
            return True
    return False


def _get(http: Any, url: str, headers: dict[str, str]) -> bytes:
    r = http.get(url, headers=headers, timeout=(6, 8), stream=True)
    r.raise_for_status()
    return _read(r, MANIFEST_MAX)


def look_on_demand(url: str, extras: Extras | None = None, http: Any = None,
                   person: dict[str, str] | None = None) -> bool | None:
    """(a worker) Whether *url* is a finished file, from its manifest - an
    HLS master playlist's first version asked too -, noted (``note_kind``)
    whatever came: None when it could not be read, and then not asked
    again for KIND_RETRY_S. Never raises. *http* and *person* as for
    fetch_license: the app's guarded requests, the person's own headers."""
    verdict: bool | None = None
    try:
        e = extras if extras is not None else of(url, use=True)
        if http is None:
            from ._lazy_requests import requests as http
        hdrs = merged(person, e.header_dict() if e is not None else {})
        data = _get(http, url, hdrs)
        if is_dash(url) or b"<MPD" in data[:4096]:
            verdict = dash_on_demand(data)
        else:
            text = data.decode("utf-8", "replace")
            variant = hls_variant(text, url)
            if variant:
                text = _get(http, variant, hdrs).decode("utf-8", "replace")
            verdict = hls_on_demand(text)
    except Exception as err:
        log.info("clearkey: the stream's manifest not read (%s)", type(err).__name__)
        verdict = None
    note_kind(url, verdict)
    if verdict is not None:
        from .privacy import url_for_log
        log.info("clearkey: %s is %s", url_for_log(url),
                 "a file - played straight with its keys" if verdict else "a stream that goes on")
    return verdict
