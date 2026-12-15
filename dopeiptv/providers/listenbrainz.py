"""ListenBrainz: the music played here told to the person's own account at
listenbrainz.org - off until they turn it on and give their user token. No
Qt: every request is made on a worker thread (ui/mw_listenbrainz.py).

What leaves, and when (AGENTS.md rules 1, 3 and 4):
- only to ``api.listenbrainz.org`` over https, through the app's request
  path (core/_lazy_requests: certificates checked, every connection judged
  by core/dest_guard), no redirect followed, the user agent
  ``dopeIPTV/<version>`` alone;
- the token in the ``Authorization`` header alone, never in an address,
  and registered with the log's mask before a request carries it;
- Check token: ``validate-token``, which answers the user name the token
  belongs to;
- a song that plays: ``submit-listens`` with ``playing_now`` as it starts
  and one ``single`` listen once it has played for half its length or four
  minutes, whichever comes first, and at least 30 seconds (``due_after``;
  time counted only while it plays - ``Listening``). Each says the artist,
  the title, the album where its tags name one, the length where it is
  known and that dopeIPTV sent it (``metadata``) - nothing else;
- only music with an artist and a title its own tags or the home server
  name (``what_plays``, ``file_track``): never a channel, a film, an
  episode, a station, a podcast or an audiobook;
- nothing for a playback that is private (core/privacy.playback_private,
  asked of that very playback as each request is queued and again as it is
  sent) and nothing while offline mode is on (``allowed``).

What comes back is read as from outside (rule 5): the answer within
``ANSWER_MAX``, JSON held to safe_json's depth, only the two fields read
(``read_validation``, ``read_submission``), a user name one line, cut.
"""

from __future__ import annotations

import collections
import math
import os
import re
import threading
from dataclasses import dataclass
from typing import Any

from .. import VERSION
from ..core import offline, privacy
from ..core._lazy_requests import requests
from ..core.log import log, register_secrets

HOST = "api.listenbrainz.org"
API = f"https://{HOST}/1"
VALIDATE_URL = f"{API}/validate-token"
SUBMIT_URL = f"{API}/submit-listens"
UA = f"dopeIPTV/{VERSION}"
CLIENT_NAME = "dopeIPTV"

#: The settings it keeps - a profile's own (core/profiles.OWN_KEYS): the
#: switch, the token (a login: core/backup.LOGIN_SETTINGS) and the user
#: name Check token found for it.
ON_KEY = "listenbrainz_on"
TOKEN_KEY = "listenbrainz_token"
USER_KEY = "listenbrainz_user"

ANSWER_MAX = 64 * 1024
TIMEOUT = (10, 20)
TOKEN_MAX = 128
USER_MAX = 64
FIELD_MAX = 400
#: A listen counts after half the song or this many seconds, never before
#: LEAST_S (ListenBrainz's own rule, as Last.fm's).
CAP_S = 240.0
LEAST_S = 30.0
#: A song longer than a day is no song's length.
LENGTH_MAX = 86400.0
#: Listens waiting for the one sender thread; past it the oldest goes.
WAITING_MAX = 8

PLAYING_NOW = "playing_now"
SINGLE = "single"

#: Why a request did not go through, said in the person's words by the window.
TOKEN = "token"
BUSY = "busy"
NETWORK = "network"
ANSWER = "answer"
OFFLINE = "offline"

_TOKEN = re.compile(r"[A-Za-z0-9_.~+/=-]{8,128}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")
_SPACE = re.compile(r"\s+")
#: What the window plays as music (core/library.AUDIO_EXTS) - an audiobook
#: (.m4b) left out.
MUSIC_EXTS = (".mp3", ".flac", ".m4a", ".aac", ".ogg", ".oga", ".opus",
              ".wav", ".wma", ".aiff", ".aif", ".alac", ".ape", ".wv",
              ".dsf", ".dff", ".mpc", ".mka", ".mp2", ".ac3",
              ".dts", ".amr", ".spx", ".tta")


class ListenBrainzError(Exception):
    """A request that did not go through; ``reason`` one of the words above."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def clean_token(value: Any) -> str:
    """*value* as a user token, or "" for what cannot be one."""
    text = str(value or "").strip()
    return text if _TOKEN.fullmatch(text) else ""


def _text(value: Any, most: int = FIELD_MAX) -> str:
    if not isinstance(value, str):
        return ""
    return _SPACE.sub(" ", _CONTROL.sub(" ", value[:most * 4])).strip()[:most].strip()


def _length(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    v = float(value)
    return v if math.isfinite(v) and 0 < v < LENGTH_MAX else None


@dataclass(frozen=True)
class Track:
    """A song as it is told: artist and title always, album "" unknown,
    length in seconds or None."""
    artist: str
    title: str
    album: str = ""
    length: float | None = None


def track(artist: Any, title: Any, album: Any = "", length: Any = None) -> Track | None:
    """A Track of what is known, or None without an artist and a title."""
    a, t = _text(artist), _text(title)
    if not a or not t:
        return None
    return Track(a, t, _text(album), _length(length))


def metadata(t: Track) -> dict[str, Any]:
    """The listen's track_metadata: nothing but what the module's docstring
    names."""
    info: dict[str, Any] = {"submission_client": CLIENT_NAME,
                            "submission_client_version": VERSION}
    if t.length:
        info["duration_ms"] = int(round(t.length * 1000))
    meta: dict[str, Any] = {"artist_name": t.artist, "track_name": t.title}
    if t.album:
        meta["release_name"] = t.album
    meta["additional_info"] = info
    return meta


def body(listen_type: str, t: Track, listened_at: int | None = None) -> dict[str, Any]:
    """``submit-listens``' body for one listen; *listened_at* (when the song
    began, Unix seconds) only for a ``single``."""
    listen: dict[str, Any] = {}
    if listen_type == SINGLE and listened_at is not None:
        listen["listened_at"] = int(listened_at)
    listen["track_metadata"] = metadata(t)
    return {"listen_type": listen_type, "payload": [listen]}


def due_after(length: float | None) -> float:
    """Seconds of playing after which a song is listened to: half of it or
    four minutes, whichever comes first, and at least 30 seconds."""
    half = length / 2 if length else CAP_S
    return max(LEAST_S, min(half, CAP_S))


class Listening:
    """One song's playback: how long it has played - counted only while it
    plays, each stretch at most *most* seconds (a stalled clock or a
    suspended computer is no listening) - and what of it was sent."""

    def __init__(self, kind: str, key: str, started_at: float, now: float) -> None:
        self.kind, self.key = kind, key
        self.started_at = started_at
        self.track: Track | None = None
        self.played = 0.0
        self.playing = True
        self.held = False           # once private or offline, nothing more
        self.sent = False
        self._mark = now

    def count(self, now: float, most: float) -> None:
        if self.playing:
            self.played += max(0.0, min(now - self._mark, most))
        self._mark = now

    def pause(self, now: float, paused: bool, most: float) -> None:
        self.count(now, most)
        self.playing = not paused

    def due(self) -> bool:
        return (self.track is not None and not self.sent and not self.held
                and self.played >= due_after(self.track.length))


def allowed(kind: str, key: Any) -> bool:
    """Whether anything of the playback (*kind*, *key*) may be told now."""
    return not offline.on() and not privacy.playback_private(kind, key)


def _server_song(key: Any) -> bool:
    from ..core import server_songs
    return server_songs.is_song(key)


def what_plays(kind: str, key: Any, item: Any) -> Track | str | None:
    """What the window's playback is as a song: a Track the row names (a
    song of the home server's: no file here), a file's path to read its
    tags from (``file_track``, on a worker), or None - not music."""
    if kind != "local" or not isinstance(key, str) or not key:
        return None
    row = item if isinstance(item, dict) else {}
    if _server_song(key):
        title = row.get("_title") or row.get("name")
        return track(row.get("_artist"), "" if title == "?" else title,
                     row.get("_album"), row.get("_seconds"))
    if "://" in key or not os.path.isabs(key):
        return None
    return key if key.lower().endswith(MUSIC_EXTS) else None


def file_track(path: str) -> Track | None:
    """A music file's own tags as a Track: its artist (else its album's),
    its title - never one made of its file name -, album and length."""
    from ..core import audiotags
    p = audiotags.probe(path)
    tags = p.tags
    return track(tags.get("artist") or tags.get("albumartist"), tags.get("title"),
                 tags.get("album"), p.length)


# -- what comes back -----------------------------------------------------------------------------

def read_validation(data: Any) -> str:
    """``validate-token``'s answer: the user name the token belongs to, or
    ListenBrainzError(TOKEN) where it says the token is not valid, (ANSWER)
    where it says nothing that can be read."""
    if not isinstance(data, dict):
        raise ListenBrainzError(ANSWER)
    if data.get("valid") is not True:
        raise ListenBrainzError(TOKEN if data.get("valid") is False else ANSWER)
    user = _text(data.get("user_name"), USER_MAX)
    if not user:
        raise ListenBrainzError(ANSWER)
    return user


def read_submission(data: Any) -> bool:
    """``submit-listens``' answer: whether it says the listen was taken."""
    return isinstance(data, dict) and data.get("status") == "ok"


# -- the requests --------------------------------------------------------------------------------

def _refusal(status: int) -> str:
    if status in (400, 401, 403):
        return TOKEN
    if status == 429:
        return BUSY
    if status >= 500:
        return NETWORK
    return ANSWER


class Client:
    """ListenBrainz's two calls, each on the caller's (worker) thread."""

    def _request(self, method: str, url: str, token: str, payload: Any = None) -> Any:
        if offline.on():
            raise ListenBrainzError(OFFLINE)
        token = clean_token(token)
        if not token:
            raise ListenBrainzError(TOKEN)
        register_secrets(token)
        headers = {"User-Agent": UA, "Authorization": f"Token {token}",
                   "Accept": "application/json"}
        session: Any = requests.Session()
        try:
            session.max_response = ANSWER_MAX
            r = session.request(method, url, headers=headers, json=payload,
                                timeout=TIMEOUT, allow_redirects=False)
            if r.status_code != 200:
                raise ListenBrainzError(_refusal(r.status_code))
            try:
                return r.json()
            except ValueError:
                raise ListenBrainzError(ANSWER) from None
        except (requests.ConnectionError, requests.Timeout):
            raise ListenBrainzError(NETWORK) from None
        except requests.RequestException:
            raise ListenBrainzError(ANSWER) from None
        finally:
            session.close()

    def validate(self, token: str) -> str:
        """The user name *token* belongs to (``read_validation``)."""
        return read_validation(self._request("GET", VALIDATE_URL, token))

    def submit(self, token: str, listen_type: str, t: Track,
               listened_at: int | None = None) -> None:
        """One listen told; ListenBrainzError where it was not taken."""
        if not read_submission(self._request("POST", SUBMIT_URL, token,
                                             body(listen_type, t, listened_at))):
            raise ListenBrainzError(ANSWER)


@dataclass(frozen=True)
class Job:
    """A listen to send: the token read on the window's thread, the playback
    it is of (asked again as it is sent)."""
    token: str
    listen_type: str
    track: Track
    kind: str
    key: str
    listened_at: int | None = None


class Sender:
    """One thread at a time sends what is queued, oldest first, and ends
    once nothing waits. A failure is logged once until one goes through
    again, never in the way; a listen that failed is not tried again."""

    def __init__(self, client: Client | None = None) -> None:
        self.client = client or Client()
        self._lock = threading.Lock()
        self._waiting: collections.deque[Job] = collections.deque(maxlen=WAITING_MAX)
        self._running = False
        self._failing = ""

    def put(self, job: Job) -> None:
        with self._lock:
            self._waiting.append(job)
            if self._running:
                return
            self._running = True
        threading.Thread(target=self._run, name="listenbrainz", daemon=True).start()

    def _run(self) -> None:
        while True:
            with self._lock:
                if not self._waiting:
                    self._running = False
                    return
                job = self._waiting.popleft()
            self.send(job)

    def send(self, job: Job) -> bool:
        if not allowed(job.kind, job.key):
            return False
        try:
            self.client.submit(job.token, job.listen_type, job.track, job.listened_at)
        except ListenBrainzError as e:
            if e.reason != self._failing:
                log.warning("ListenBrainz: a listen was not sent (%s)", e.reason)
                self._failing = e.reason
            else:
                log.debug("ListenBrainz: a listen was not sent (%s)", e.reason)
            return False
        except Exception as e:      # a slip of ours is no crash of the window's
            log.debug("ListenBrainz: a listen slipped: %s", type(e).__name__)
            return False
        if self._failing:
            log.info("ListenBrainz: listens go through again")
            self._failing = ""
        return True
