"""The home server's paired devices (docs/design/server-api.md, section 6):
each with a token of its own, kept on the server only as its hash, and its
scopes. No Qt.

A device (``Device``, kept in ``nerd_server_devices`` as a JSON list - never
synced, never in a backup): ``id`` (``d_`` and 16 hex digits from
``secrets``), ``name`` (what the device said, at most NAME_MAX characters,
control and format characters taken out - always shown as plain text),
``kind`` (KINDS), ``scopes``, ``kids``, ``token_sha256``, ``created`` and
``seen`` - the *day* it last asked, nothing finer, and no address - and,
for a kids device, ``profile``: the kids profile it belongs to
(core/profiles.py), whose "Only what a grown-up allows" its lineup takes
(services/server_api.py); a kids device without one, or whose profile is
gone, gets nothing. Any other device that watches, ``viewer``: the profile
it said it watches as (services/server_continue.py, its resume points), and
``viewer_pin``, a stamp of that profile's PIN as it was when given - a PIN
changed since, or one set since, and the choice is gone.

The token: 32 bytes from ``secrets``, handed to the device once as
``dpt1_<base64url>`` (48 characters: the prefix lets a secret scanner find
a leaked one). Only ``SHA-256(token text)`` is kept; a request's token is
hashed and compared with every device's hash with ``hmac.compare_digest``
(``DeviceStore.by_token``) - a stolen device list opens nothing.

Scopes (``allows``): ``watch`` within ``record`` within ``admin``;
``metrics``, ``xtream`` and ``subsonic`` open nothing else. ``control`` -
"May change this computer's channel" (services/server_host.py) - only
beside one of the ladder's, and ``admin`` holds it anyway (``shaped``). A
kids device is never more than ``watch`` - or, an Xtream login's,
``xtream`` alone (``parse_one``) -, whatever its record says: never
``control``, never ``recordings``.

``recordings`` - "May see recordings" - stands beside ``watch`` the same
way: the server's finished recordings, its jobs and its rules seen and
played, nothing made. ``record`` and ``admin`` hold it anyway and a client
is told it only beside ``watch`` (``told``); kept under ``record``, it is
what stays when ``record`` is taken away. Off for a device paired now
unless its code gave it; the devices paired before there was such a right
- each that watched saw the recordings - were given it once, as the server
first ran (``DeviceStore.carry_recordings``, K_CARRIED).

Two kinds are made by the admin rather than paired (section 11.3 and 12.1):
a **metrics token** (kind ``metrics``, scope ``metrics``: a token as above,
for Prometheus - ``DeviceStore.add_metrics``) and an **Xtream login** (kind
``xtream``, scope ``xtream``: the player's own name as its user name -
``user_of``: small letters, digits and "-", one of its own on the server -
and a password of SHORT_PASS_LEN characters of LOGIN_ALPHABET from
``secrets``, shown as two groups of four - ``new_password``, ``shown``,
``DeviceStore.add_login``). About 40 bits: short enough to type with a
TV's remote, the maintainer's decision of 8 December 2026 and an exception
to the security rules' 128 bits for a server's token - written down in
docs/SECURITY.md: the Xtream output answers on the home network and inside
WireGuard's tunnel alone, never the internet; every wrong try counts
towards the address's lock-out and waits a quarter of a second, and tries
at a user name are counted from every address together and lock it but
for its players' own addresses (services/server_xtream.Guesses), so a
guess takes far longer than anyone has. A login made before (a user name of
XTREAM_USER_LEN and a password of XTREAM_PASS_LEN, about 139 bits) is
still taken. The login is kept as ``SHA-256("USER:PASSWORD")`` in
``token_sha256`` (``login_hash``) and looked up as one
(``DeviceStore.by_login``, core/home_gate.hashed_token: constant time
against every login), so a wrong user name and a wrong password answer
alike; it is read without regard to case, a "-" or a space in the password
left out (``login_form``: a TV's keyboard often starts with small letters).

A third is made for a music app (services/server_subsonic.py): a
**Subsonic API key** (kind and scope ``subsonic``, never a kids device's):
KEY_LEN characters of LOGIN_ALPHABET from ``secrets`` - about 138 bits -,
shown in groups of four (``new_key``, ``shown``, ``DeviceStore.add_key``)
and read without regard to case, a "-" or a space left out (``key_form``);
only its SHA-256 kept, every key's compared in constant time
(``DeviceStore.by_key``, core/home_gate.hashed_token).

A fourth is paired from a web browser with the same code (the web player,
services/web_player.py): a **browser** (kind ``browser``, scope ``watch``
- and ``recordings``, where it may -, a kids device as any other). It has no token: what its requests
are signed with is derived on both sides from the pairing (core/server_pair
``web_key``) and never crosses the network, so the server keeps it itself -
in ``token_sha256``, as 64 hex digits (``DeviceStore.add_browser``) - and
it opens nothing but the web player (``by_token`` takes only a ``dpt1_``
token). Revoked, its next request is refused.

The stored list is read as from outside (``parse_devices``: a settings file
restored, edited by hand or planted): at most RAW_MAX characters, JSON held
to core/safe_json's depth, every field checked - a device with any field
wrong is left out, never half taken.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import threading
import time
import unicodedata
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Callable

from . import num, outside_text, safe_json

K_DEVICES = "nerd_server_devices"
#: Set once the devices paired before ``recordings`` was a right of its own
#: were given it (``DeviceStore.carry_recordings``).
K_CARRIED = "nerd_server_devices_rec"
#: Every scope there is, and the ladder of the first three.
SCOPES = ("watch", "record", "admin", "metrics", "xtream", "control", "subsonic", "recordings")
LADDER = ("watch", "record", "admin")
#: Changing the server's own window's channel (services/server_host.py).
CONTROL = "control"
#: Seeing and playing the server's recordings (services/server_rec.py).
RECORDINGS = "recordings"
#: Whether a device nobody has chosen for may keep files (``Device.downloads``).
DOWNLOAD_FROM_START = False
KINDS = ("desktop", "phone", "tablet", "apple-tv", "android-tv", "web", "cli", "xtream",
         "metrics", "subsonic", "browser", "other")
#: A web browser paired with the web player (services/web_player.py).
BROWSER = "browser"
TOKEN_PREFIX = "dpt1_"
TOKEN_BYTES = 32
_TOKEN = re.compile(r"dpt1_[A-Za-z0-9_-]{43}")
_ID = re.compile(r"d_[0-9a-f]{16}")
_HASH = re.compile(r"[0-9a-f]{64}")
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
#: A profile's id as core/profiles makes them (and "me").
_PROFILE = re.compile(r"[A-Za-z0-9_-]{1,32}")
#: The stamp of a profile's PIN a device's choice was made with.
_STAMP = re.compile(r"[0-9a-f]{32}")
NAME_MAX = 64
#: Devices a server keeps; one more is refused (``Full``).
MAX_DEVICES = 64
#: The stored list is read no further than this.
RAW_MAX = 256 * 1024
#: The earliest and latest ``created`` taken (seconds since 1970).
_TIME_MAX = 10 ** 11
#: An Xtream login (section 12.1): the pairing code's alphabet - no 0/O,
#: 1/I/L. One made before 8 December 2026: a user name of 8 and a password
#: of 20, log2(31) * 28, about 139 bits looked up together - still taken.
LOGIN_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
XTREAM_USER_LEN = 8
XTREAM_PASS_LEN = 20
_LOGIN_USER = re.compile(f"[{LOGIN_ALPHABET}]{{{XTREAM_USER_LEN}}}")
_LOGIN_PASS = re.compile(f"[{LOGIN_ALPHABET}]{{{XTREAM_PASS_LEN}}}")
#: One made since: the player's name as its user name and a password of 8,
#: log2(31) * 8, about 40 bits (the module's docstring says why that is
#: enough). The user name sits in a stream's address (/live/USER/PASS/...),
#: so it is small letters, digits and "-" alone.
SHORT_PASS_LEN = 8
USER_MAX = 24
_SHORT_PASS = re.compile(f"[{LOGIN_ALPHABET}]{{{SHORT_PASS_LEN}}}")
_SHORT_USER = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,22}[a-z0-9])?")
#: A music app's API key: log2(31) * 28, about 138 bits.
KEY_LEN = 28
_KEY = re.compile(f"[{LOGIN_ALPHABET}]{{{KEY_LEN}}}")


class Full(ValueError):
    """The server keeps MAX_DEVICES devices already."""


def new_token() -> str:
    """A device's token: ``dpt1_`` and 32 bytes from ``secrets`` in base64url."""
    return TOKEN_PREFIX + secrets.token_urlsafe(TOKEN_BYTES)


def token_hash(token: str) -> str:
    """What the server keeps of a token: SHA-256 of its text, 64 hex."""
    return hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()


def token_form(text: Any) -> bool:
    """Whether *text* is written as a device's token is."""
    return isinstance(text, str) and _TOKEN.fullmatch(text) is not None


def new_login() -> tuple[str, str]:
    """An Xtream login: (user name, password) from ``secrets``, each of
    LOGIN_ALPHABET - handed out once."""
    def pick(n: int) -> str:
        return "".join(secrets.choice(LOGIN_ALPHABET) for _ in range(n))
    return pick(XTREAM_USER_LEN), pick(XTREAM_PASS_LEN)


def new_password() -> str:
    """A login's password: SHORT_PASS_LEN of LOGIN_ALPHABET from ``secrets``."""
    return "".join(secrets.choice(LOGIN_ALPHABET) for _ in range(SHORT_PASS_LEN))


def shown(password: str) -> str:
    """A short password as the person is shown it: two groups of four - a
    music app's key in groups of four too."""
    if len(password) == SHORT_PASS_LEN:
        return f"{password[:4]}-{password[4:]}"
    if len(password) == KEY_LEN:
        return "-".join(password[i:i + 4] for i in range(0, KEY_LEN, 4))
    return password


def new_key() -> str:
    """A music app's API key: KEY_LEN of LOGIN_ALPHABET from ``secrets``."""
    return "".join(secrets.choice(LOGIN_ALPHABET) for _ in range(KEY_LEN))


def key_form(text: Any) -> str | None:
    """A music app's key as it is kept - capitals, its "-" and spaces left
    out - or None for text not written as one (never looked up)."""
    if not isinstance(text, str) or len(text) > KEY_LEN * 3:
        return None
    key = re.sub(r"[\s-]+", "", text).upper()
    return key if _KEY.fullmatch(key) is not None else None


def user_of(name: Any, taken: set[str] | frozenset[str] = frozenset()) -> str:
    """A player's user name from its *name*: its letters without their
    accents, small, digits, the rest one "-", at most USER_MAX - "player"
    for none -, a number after it where *taken* has it already."""
    text = name if isinstance(name, str) else ""
    plain = unicodedata.normalize("NFKD", text[:NAME_MAX * 4]).encode("ascii", "ignore").decode()
    word = re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")[:USER_MAX].strip("-")
    word = word or "player"
    if word not in taken:
        return word
    for n in range(2, MAX_DEVICES + 2):
        tail = f"-{n}"
        cand = word[:USER_MAX - len(tail)].strip("-") + tail
        if cand not in taken:
            return cand
    return "player-" + secrets.token_hex(4)


def login_form(user: Any, password: Any) -> tuple[str, str] | None:
    """(user name, password) as a login is kept, or None when they are not
    written as one is (wrong all the same: never looked up). A short one:
    the user name small, the password's "-" and spaces left out, its
    letters capital; one made before: both in capitals, as then."""
    if not isinstance(user, str) or not isinstance(password, str):
        return None
    u = user.strip()[:64]
    p = re.sub(r"[\s-]+", "", password.strip()[:64]).upper()
    if _SHORT_PASS.fullmatch(p) is not None:
        low = u.lower()
        return (low, p) if _SHORT_USER.fullmatch(low) is not None else None
    if _LOGIN_USER.fullmatch(u.upper()) is not None and _LOGIN_PASS.fullmatch(p) is not None:
        return u.upper(), p
    return None


def login_hash(user: str, password: str) -> str:
    """What the server keeps of a login: SHA-256 of "USER:PASSWORD", 64 hex,
    as ``login_form`` writes them - so any case gives the same."""
    form = login_form(user, password)
    if form is None:
        return token_hash(f"{user.strip().upper()}:{password.strip().upper()}")
    return token_hash(f"{form[0]}:{form[1]}")


def clean_name(text: Any, default: str = "") -> str:
    """A device's name as it is kept and shown: control, format and
    separator characters taken out (a terminal's escape, a right-to-left
    override, a line's end), runs of space made one, at most NAME_MAX
    characters; *default* for none."""
    return outside_text.clean(text, NAME_MAX) or default


def clean_kind(text: Any) -> str:
    """A device's kind: one of KINDS, else "other"."""
    kind = text.strip().lower() if isinstance(text, str) else ""
    return kind if kind in KINDS else "other"


def clean_scopes(value: Any) -> tuple[str, ...]:
    """The scopes of *value* (a list) that there are, each once, in SCOPES'
    order."""
    if not isinstance(value, (list, tuple)):
        return ()
    given = {s for s in value[:16] if isinstance(s, str)}
    return tuple(s for s in SCOPES if s in given)


def shaped(scopes: tuple[str, ...]) -> tuple[str, ...]:
    """*scopes* as a device may hold them: ``control`` and ``recordings``
    only beside one of the ladder's (alone they open nothing it could use)."""
    if not any(s in LADDER for s in scopes):
        return tuple(s for s in scopes if s not in (CONTROL, RECORDINGS))
    return scopes


def told(scopes: tuple[str, ...]) -> tuple[str, ...]:
    """*scopes* as a client is told them: ``recordings`` beside ``watch``
    alone - ``record`` and ``admin`` say it themselves."""
    if "record" in scopes or "admin" in scopes:
        return tuple(s for s in scopes if s != RECORDINGS)
    return scopes


def allows(scopes: Any, need: str) -> bool:
    """Whether *scopes* open *need*: ``watch`` within ``record`` within
    ``admin``; ``control`` itself or ``admin``; ``recordings`` itself,
    ``record`` or ``admin``; ``metrics``, ``xtream`` and
    ``subsonic`` only themselves."""
    have = shaped(clean_scopes(scopes))
    if need == CONTROL:
        return CONTROL in have or "admin" in have
    if need == RECORDINGS:
        return any(s in have for s in (RECORDINGS, "record", "admin"))
    if need in LADDER:
        ranks = [LADDER.index(s) for s in have if s in LADDER]
        return bool(ranks) and max(ranks) >= LADDER.index(need)
    return need in have


def may_get_record(dev: Any) -> bool:
    """Whether the admin may give device *dev* ``record`` or take it away
    after pairing: one that watches and is no child's, no web browser (it
    signs its requests, and watches alone), no login, no admin (it records
    anyway)."""
    return not dev.kids and dev.kind != BROWSER and "admin" not in dev.scopes and \
        any(s in ("watch", "record") for s in dev.scopes)


def may_get_recordings(dev: Any) -> bool:
    """Whether the admin may give device *dev* ``recordings`` or take it
    away: one that watches and is no child's, a web browser too - never a
    login, nor one that records or runs the server (it sees them anyway)."""
    return not dev.kids and "watch" in dev.scopes


def may_get_download(dev: Any) -> bool:
    """Whether the admin may say if device *dev* may keep files: one that
    watches or records, a child's too - never a web browser, a login, nor an
    admin (which could say it of itself)."""
    return dev.kind != BROWSER and "admin" not in dev.scopes and \
        any(s in ("watch", "record") for s in dev.scopes)


def today(clock: Callable[[], float] = time.time) -> str:
    """The day as ``seen`` keeps it (UTC)."""
    return datetime.fromtimestamp(clock(), timezone.utc).strftime("%Y-%m-%d")


@dataclass(frozen=True)
class Device:
    id: str
    name: str
    kind: str
    scopes: tuple[str, ...]
    kids: bool
    token_sha256: str
    created: int
    seen: str = ""
    #: A kids device's kids profile (its id); "" for any other device.
    profile: str = ""
    #: The profile any other device watches as (services/server_continue.py),
    #: and the stamp of its PIN then ("" for none): "" when none was chosen.
    viewer: str = ""
    viewer_pin: str = ""
    #: Whether its app may keep files to play without the server, as the
    #: admin chose: None where nobody has (``downloads``).
    download: bool | None = None
    #: The one this computer's dopeiptvctl holds (services/server_api.py):
    #: never stored, never listed.
    local: bool = field(default=False, compare=False)

    def public(self) -> dict[str, Any]:
        """What a client is told of it - never its token's hash."""
        return {"id": self.id, "name": self.name, "kind": self.kind,
                "scopes": list(told(self.scopes)), "kids": self.kids, "created": self.created,
                "seen": self.seen or None, "profile": self.profile or None,
                "viewer": self.viewer or None, "download": self.downloads()}

    def downloads(self) -> bool:
        """Whether its app offers to keep files - a wish the app follows, no
        lock: what a device may watch it can read whole anyway."""
        if "admin" in self.scopes:
            return True
        if not may_get_download(self):
            return False
        return DOWNLOAD_FROM_START if self.download is None else self.download

    def stored(self) -> dict[str, Any]:
        out = {"id": self.id, "name": self.name, "kind": self.kind,
               "scopes": list(self.scopes), "kids": self.kids,
               "token_sha256": self.token_sha256, "created": self.created, "seen": self.seen,
               "profile": self.profile}
        if self.viewer:
            out.update(viewer=self.viewer, viewer_pin=self.viewer_pin)
        if self.download is not None:
            out["download"] = self.download
        return out

    def may(self, need: str) -> bool:
        return allows(self.scopes, need)


def _kids_scopes(scopes: tuple[str, ...]) -> tuple[str, ...]:
    """What a kids device may hold of *scopes*: ``watch`` alone - or, an
    Xtream login's, ``xtream`` alone (it watches and nothing more)."""
    if any(s in LADDER for s in scopes):
        return ("watch",)
    return ("xtream",) if "xtream" in scopes else ()


def parse_one(obj: Any) -> Device | None:
    """One stored device, or None when any field is wrong."""
    if not isinstance(obj, dict):
        return None
    did, digest = obj.get("id"), obj.get("token_sha256")
    if not (isinstance(did, str) and _ID.fullmatch(did)):
        return None
    if not (isinstance(digest, str) and _HASH.fullmatch(digest)):
        return None
    name = clean_name(obj.get("name"))
    kids = obj.get("kids") is True
    scopes = shaped(clean_scopes(obj.get("scopes")))
    if kids:
        scopes = _kids_scopes(scopes)
    if not scopes:
        return None
    created = num.whole(obj.get("created"), 0, lo=0, hi=_TIME_MAX)
    seen = obj.get("seen")
    seen = seen if isinstance(seen, str) and _DAY.fullmatch(seen) else ""
    profile = obj.get("profile")
    profile = profile if kids and isinstance(profile, str) and _PROFILE.fullmatch(profile) else ""
    viewer, stamp = obj.get("viewer"), obj.get("viewer_pin")
    viewer = viewer if not kids and isinstance(viewer, str) and _PROFILE.fullmatch(viewer) \
        and any(s in LADDER for s in scopes) else ""
    stamp = stamp if viewer and isinstance(stamp, str) and _STAMP.fullmatch(stamp) else ""
    download = obj.get("download")
    return Device(did, name or "Device", clean_kind(obj.get("kind")), scopes, kids, digest,
                  created, seen, profile, viewer, stamp,
                  download if isinstance(download, bool) else None)


def parse_devices(raw: Any) -> list[Device]:
    """The stored list, as from outside: every device that reads, each id
    and token once, at most MAX_DEVICES; [] for anything that is no list."""
    if isinstance(raw, (list, tuple)):
        data: Any = list(raw)
    else:
        text = raw if isinstance(raw, str) else ""
        if not text.strip() or len(text) > RAW_MAX:
            return []
        try:
            data = safe_json.loads(text)
        except ValueError:
            return []
    if not isinstance(data, list):
        return []
    out: list[Device] = []
    ids: set[str] = set()
    digests: set[str] = set()
    for item in data[:MAX_DEVICES * 2]:
        d = parse_one(item)
        if d is None or d.id in ids or d.token_sha256 in digests:
            continue
        ids.add(d.id)
        digests.add(d.token_sha256)
        out.append(d)
        if len(out) >= MAX_DEVICES:
            break
    return out


class DeviceStore:
    """The paired devices in the server's settings (K_DEVICES), read and
    written under *lock* - the host's own where it has one (the headless
    server's settings are shared by its threads)."""

    def __init__(self, settings: Any, lock: Any = None,
                 clock: Callable[[], float] = time.time) -> None:
        self.settings = settings
        self.lock = lock if lock is not None else threading.RLock()
        self.clock = clock
        self._raw: Any = None
        self._list: list[Device] = []

    # -- reading ---------------------------------------------------------------------------
    def devices(self) -> list[Device]:
        with self.lock:
            raw = self.settings.value(K_DEVICES, "")
            if raw != self._raw:
                self._raw, self._list = raw, parse_devices(raw)
            return list(self._list)

    def get(self, did: str) -> Device | None:
        return next((d for d in self.devices() if d.id == did), None)

    def by_token(self, token: Any) -> Device | None:
        """The device whose token *token* is - its hash compared with every
        device's in constant time; None for none."""
        if not token_form(token):
            return None
        digest = token_hash(token).encode("ascii")
        found = None
        for d in self.devices():
            if hmac.compare_digest(digest, d.token_sha256.encode("ascii")):
                found = d
        return found

    def by_key(self, text: Any) -> Device | None:
        """The music app whose API key *text* is - compared in constant time
        with every key's hash (core/home_gate.hashed_token); None for none,
        and for text not written as a key (``key_form``) alike."""
        from .home_gate import hashed_token
        form = key_form(text)
        keys = {d.id: d.token_sha256 for d in self.devices() if d.may("subsonic")}
        found = hashed_token(form or "\x00", keys)
        return self.get(found) if form is not None and found is not None else None

    def by_login(self, user: Any, password: Any) -> Device | None:
        """The Xtream login whose user name and password these are - looked
        up together, in constant time against every login's hash
        (core/home_gate.hashed_token); None for none, and for a pair not
        written as a login is (``login_form``) - never told apart."""
        from .home_gate import hashed_token
        form = login_form(user, password)
        logins = {d.id: d.token_sha256 for d in self.devices() if d.may("xtream")}
        given = f"{form[0]}:{form[1]}" if form is not None else "\x00"
        found = hashed_token(given, logins)
        if form is None or found is None:
            return None
        return self.get(found)

    # -- writing ---------------------------------------------------------------------------
    def room(self) -> bool:
        """Whether one device more may be kept (``Full`` otherwise)."""
        return len(self.devices()) < MAX_DEVICES

    def _write(self, devices: list[Device]) -> None:
        raw = json.dumps([d.stored() for d in devices], ensure_ascii=False,
                         separators=(",", ":")) if devices else ""
        if raw:
            self.settings.setValue(K_DEVICES, raw)
        else:
            self.settings.remove(K_DEVICES)
        try:
            self.settings.sync()
        except Exception:  # a store of a test's has none  # noqa: BLE001
            pass
        self._raw, self._list = (raw if raw else self.settings.value(K_DEVICES, "")), list(devices)

    def add(self, name: Any, kind: Any, scopes: Any, kids: bool = False,
            profile: str = "") -> tuple[Device, str]:
        """A device paired: (its record, its token - handed out once). A kids
        device names its kids *profile*. ValueError for no scope, or a kids
        device without a profile; Full when the server keeps MAX_DEVICES."""
        token = new_token()
        if clean_kind(kind) == BROWSER:
            kind = "other"      # a browser is paired by the web player alone (add_browser)
        return self._put(name, kind, scopes, kids, profile, token_hash(token)), token

    def add_metrics(self, name: Any) -> tuple[Device, str]:
        """A metrics token for Prometheus (kind and scope ``metrics``):
        (its record, its token - handed out once). Full as ``add``."""
        token = new_token()
        return self._put(name or "Prometheus", "metrics", ("metrics",), False, "",
                         token_hash(token)), token

    def add_login(self, name: Any, kids: bool = False,
                  profile: str = "") -> tuple[Device, str, str]:
        """An Xtream login for a player (kind and scope ``xtream``): (its
        record, its user name - the player's name, one of its own here -,
        its password as shown, in two groups - handed out once, only their
        hash kept). A kids login names its kids *profile*. ValueError and
        Full as ``add``."""
        name = clean_name(name, "Player")
        with self.lock:
            # Two players of one name told apart (only the hash is kept: two
            # alike would still work, each with its own password).
            taken = {user_of(d.name) for d in self.devices() if d.kind == "xtream"}
        user, password = user_of(name, taken), new_password()
        dev = self._put(name, "xtream", ("xtream",), kids, profile, login_hash(user, password))
        return dev, user, shown(password)

    def add_key(self, name: Any) -> tuple[Device, str]:
        """A music app's API key (kind and scope ``subsonic``): (its record,
        the key as shown - handed out once, only its hash kept). Full as
        ``add``."""
        key = new_key()
        dev = self._put(clean_name(name, "Music app"), "subsonic", ("subsonic",), False, "",
                        token_hash(key))
        return dev, shown(key)

    def add_browser(self, name: Any, kids: bool, profile: str, key_hex: str,
                    recordings: bool = False) -> Device:
        """A web browser paired with the web player: scope ``watch`` -
        with *recordings* that too -, whatever more the code offered;
        *key_hex* the key its requests are signed
        with (core/server_pair.web_key, as 64 hex digits). Full as ``add``."""
        if not _HASH.fullmatch(key_hex or ""):
            raise ValueError("not a browser's key")
        return self._put(clean_name(name, "Web browser"), BROWSER,
                         ("watch", RECORDINGS) if recordings else ("watch",), kids, profile,
                         key_hex)

    def _put(self, name: Any, kind: Any, scopes: Any, kids: bool, profile: str,
             digest: str) -> Device:
        sc = shaped(clean_scopes(scopes))
        if kids:
            sc = _kids_scopes(sc)
            if not (isinstance(profile, str) and _PROFILE.fullmatch(profile)):
                raise ValueError("a kids device belongs to a kids profile")
        if not sc:
            raise ValueError("no scope")
        with self.lock:
            have = self.devices()
            if len(have) >= MAX_DEVICES:
                raise Full(f"the server keeps {MAX_DEVICES} devices")
            taken = {d.id for d in have}
            did = "d_" + secrets.token_hex(8)
            while did in taken:
                did = "d_" + secrets.token_hex(8)
            dev = Device(did, clean_name(name, "Device"), clean_kind(kind), sc, bool(kids),
                         digest, int(self.clock()), today(self.clock),
                         profile if kids else "")
            self._write(have + [dev])
        return dev

    def revoke(self, did: str) -> Device | None:
        """The device taken away: its token opens nothing from now on."""
        with self.lock:
            have = self.devices()
            gone = next((d for d in have if d.id == did), None)
            if gone is not None:
                self._write([d for d in have if d.id != did])
            return gone

    def set_control(self, did: str, on: bool) -> Device | None:
        """Whether the device may change the server's window's channel
        (``control``), as the admin chose after pairing: its record now, or
        None for no such device. ValueError for one that cannot hold it - a
        kids device, a metrics token or an Xtream login."""
        with self.lock:
            have = self.devices()
            for i, d in enumerate(have):
                if d.id != did:
                    continue
                if d.kids or d.kind == BROWSER or not any(s in LADDER for s in d.scopes):
                    raise ValueError("only a device that watches, and is no child's, may")
                rest = tuple(s for s in d.scopes if s != CONTROL)
                have[i] = replace(d, scopes=clean_scopes([*rest, CONTROL]) if on else rest)
                self._write(have)
                return have[i]
        return None

    def set_record(self, did: str, on: bool) -> Device | None:
        """Whether the device may schedule recordings on the server
        (``record`` in place of ``watch``), as the admin chose after
        pairing: its record now, or None for no such device. ValueError for
        one that cannot hold it - a kids device, a web browser, a login - or
        that runs the server and so records anyway."""
        with self.lock:
            have = self.devices()
            for i, d in enumerate(have):
                if d.id != did:
                    continue
                if not may_get_record(d):
                    raise ValueError("only a device that watches, and is no child's, may")
                rest = [s for s in d.scopes if s not in LADDER]
                have[i] = replace(d, scopes=clean_scopes(["record" if on else "watch", *rest]))
                if have[i] != d:
                    self._write(have)
                return have[i]
        return None

    def set_recordings(self, did: str, on: bool) -> Device | None:
        """Whether the device may see and play the server's recordings
        (``recordings``), as the admin chose after pairing: its record now,
        or None for no such device. ValueError for one it is not asked of
        (``may_get_recordings``)."""
        with self.lock:
            have = self.devices()
            for i, d in enumerate(have):
                if d.id != did:
                    continue
                if not may_get_recordings(d):
                    raise ValueError("only a device that watches, and is no child's, is asked")
                rest = [s for s in d.scopes if s != RECORDINGS]
                have[i] = replace(d, scopes=clean_scopes([*rest, RECORDINGS] if on else rest))
                if have[i] != d:
                    self._write(have)
                return have[i]
        return None

    def set_download(self, did: str, on: bool) -> Device | None:
        """Whether the device's app may keep files (``Device.downloads``),
        as the admin chose: its record now, or None for no such device.
        ValueError for one it is not asked of (``may_get_download``)."""
        with self.lock:
            have = self.devices()
            for i, d in enumerate(have):
                if d.id != did:
                    continue
                if not may_get_download(d):
                    raise ValueError("only a device that watches, and is no browser, is asked")
                have[i] = replace(d, download=bool(on))
                if have[i] != d:
                    self._write(have)
                return have[i]
        return None

    def carry_recordings(self) -> int:
        """Once per server, as it first runs with ``recordings`` a right of
        its own: each device paired before - every one that watches and is
        no child's saw the recordings - given it, one that records too (it
        keeps them should ``record`` be taken away). How many were; never
        again, so what the admin takes away stays taken."""
        with self.lock:
            if self.settings.value(K_CARRIED, ""):
                return 0
            have = self.devices()
            new = [replace(d, scopes=clean_scopes([*d.scopes, RECORDINGS]))
                   if not d.kids and any(s in ("watch", "record") for s in d.scopes) else d
                   for d in have]
            given = sum(a != b for a, b in zip(have, new, strict=True))
            self.settings.setValue(K_CARRIED, "1")
            if given:
                self._write(new)
            return given

    def set_viewer(self, did: str, profile: str, stamp: str = "") -> Device | None:
        """The profile device *did* watches as (services/server_continue.py)
        - *stamp* its PIN's as given, "" for none - or none ("" *profile*):
        its record now, or None for no such device. ValueError for one that
        cannot choose - a kids device (its kids profile is its own), a
        metrics token or an Xtream login - or a malformed *profile* or
        *stamp*."""
        if profile and not _PROFILE.fullmatch(profile):
            raise ValueError("no such profile")
        if stamp and not (profile and _STAMP.fullmatch(stamp)):
            raise ValueError("no such stamp")
        with self.lock:
            have = self.devices()
            for i, d in enumerate(have):
                if d.id != did:
                    continue
                if d.kids or not any(s in LADDER for s in d.scopes):
                    raise ValueError("only a device that watches, and is no child's, chooses")
                if (d.viewer, d.viewer_pin) != (profile, stamp):
                    have[i] = replace(d, viewer=profile, viewer_pin=stamp if profile else "")
                    self._write(have)
                return have[i]
        return None

    def new_token_for(self, did: str) -> str | None:
        """A new token for the device - the old one stops at once."""
        with self.lock:
            have = self.devices()
            for i, d in enumerate(have):
                if d.id == did:
                    token = new_token()
                    have[i] = replace(d, token_sha256=token_hash(token))
                    self._write(have)
                    return token
        return None

    def saw(self, did: str) -> None:
        """The device asked today: its day kept - written once a day at most."""
        day = today(self.clock)
        with self.lock:
            have = self.devices()
            for i, d in enumerate(have):
                if d.id == did and d.seen != day:
                    have[i] = replace(d, seen=day)
                    self._write(have)
                    return
