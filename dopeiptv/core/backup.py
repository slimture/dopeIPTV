"""A backup of everything a person would miss on a new computer, and putting
one back.

One JSON file: a format number, the app version that made it, when, and the
keys of four settings files - the app's own settings ("main") and the three
files beside them (main_window._open_*_settings): resume positions, followed
series, and the cache file's watched and watch-later marks. It is written
atomically, readable only by its owner where the system has such a thing.

What goes in: every key of the app's settings but those _LEFT_OUT - where
the windows sit on this screen, this computer's graphics and desktop entry,
what the update check last found, the feedback reply codes, the remote
control's token (one is made on the computer that turns it on), and caches
the app fills again by itself. Of the other three files only the person's
own keys go; the rest of them is cache.

Logins go in only when the person gives the backup a password. Without one
they are left out (without_logins): the settings that are a login, a
playlist's password, token and box MAC, a login in its addresses - the file
says so (NO_LOGINS), and a restore keeps the logins of the computer it is
put back on (Backup.keep, _logins_from_here). With one (lock, for_file) the
file is one JSON object of its own: a
header that says how it is locked (MAGIC "encrypted", v, kdf, cipher,
rounds, salt, nonce) and *data* - the whole backup, logins and all,
encrypted with ChaCha20-Poly1305 (core/chacha20poly1305.py) under the
key PBKDF2-HMAC-SHA256 makes of the password (NFC, UTF-8) and the salt, the
header itself as the associated data, so a changed header fails as a
changed byte does. read_any() checks the header before any work (Locked);
Locked.unlock() makes the key and opens the file - slow, a worker's job -
and a wrong password and a changed file are one error ("password"), never
which. What is inside then goes on as a backup without one does. The
design, and what it does not protect against: docs/SECURITY.md, "A
backup's password".

Folders and files a setting names (_PATHS) go in as they are. A restore
takes one only where it exists on the computer restoring and keeps that
computer's own otherwise - a recordings folder that is not there would fail
every recording.

Putting a backup back over everything replaces the files the backup has,
and only those: a file it does not have stays exactly as it is here. One
whose app settings hold neither playlists nor settings is not put back over
everything at all (replaceable()): it would only empty what is here.

What runs something, lets others in or sends the connections elsewhere
(risky, risky_sources - one choice each, risky_choices) is brought only when
the person ticks it, in either way of restoring (without): a setting not
ticked stays as it is here (Backup.keep, kept with a staged restore), a
playlist not ticked comes without those options.

That is done as the app starts: stage() now, apply_pending() at the next
start, before anything reads the settings.
The running window holds its stores in memory and writes them back as it
closes (recordings, resume points, watched marks), which would have
overwritten a restore written under it. A file that does not read as a whole
is refused before anything changes.

An export from before this module - a list of playlists - still reads, as
playlists only.

Profiles (core/profiles.py) go in whole: the household's list and each
profile's own keys, kept under ``profiles/<id>/`` in the same four files.
A key is covered by what it is without that part. A backup that has them
counts each profile's own; the copies the first start left under the old
names (for a downgrade) go along but are not counted twice. One from before
profiles puts the old names back, and the next start makes them the first
profile's again.
"""

from __future__ import annotations

import base64
import binascii
import functools
import hashlib
import json
import math
import os
import re
import secrets
import tempfile
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol

from . import chacha20poly1305 as _aead
from . import profiles as _profiles
from .log import log
from .privacy import ENDED
from . import safe_json

FORMAT = 1
MAGIC = "dopeiptv_backup"
#: The settings files a backup covers, by the name it gives them.
STORES = ("main", "resume", "follow", "cache")
#: A backup is a few MB at most; past this it is not one.
MAX_BYTES = 64 * 1024 * 1024
PENDING_NAME = "restore-pending.json"

#: What a backup counts, in the order a summary lists it.
KINDS = ("sources", "profiles", "favorites", "history", "resume", "watched",
         "watchlist", "followed", "reminders", "recordings", "hidden", "numbers",
         "settings")

# The other files give only these keys (the name, or the name + "_<source>").
_ONLY = {"resume": "resume_positions", "follow": "followed_series"}
_CACHE_KEYS = frozenset({"trakt_watched_cache", "trakt_watchlist_cache"})

#: Never in a backup, and never taken from one.
#: The tuner's door (services/home_server.K_OPEN, K_OPEN_HOSTS): kept here by
#: a restore of a backup that brings no server mode.
_SERVER_DOOR = frozenset({"nerd_server_open", "nerd_server_open_hosts"})
#: Whether this computer was told the tuner is open to every device
#: (services/home_server.K_OPEN_RETOLD): left out, and let go when server mode
#: is put back (restore).
_OPEN_RETOLD = "nerd_server_open_retold"
_LEFT_OUT = frozenset({
    "rec_auto_showing", "rec_auto_source", "rec_auto_archive",
    # Where the windows sit on this computer's screen.
    "window_geometry", "window_state", "splitter_state", "sidebar_collapsed",
    "docked_video_height", "mv_geometry", "popout_geometry",
    "guide_channel_col", "settings_side_w",
    # This computer's graphics and desktop: on another one X11 or a decoder
    # chosen here can cost the picture.
    "force_x11", "hwdec_mode", "hwdec_suggested", "mac_picture", "hdr_screen", "desktop_entry", "desktop_entry_asked",
    # What this computer lacked when it was told of (core/missing.py).
    "missing_told",
    # The name this computer has among the ones that sync (core/sync_devices.py).
    "sync_device_name",
    # The copy an update replaced (deleted at start).
    "selfupdate_old_path",
    # The reply codes of this computer's feedback reports.
    "feedback_tickets", "feedback_last", "feedback_sent",
    # Whoever has it controls the player: never from a file (a new one is
    # made here when remote control or sharing is turned on). The shared
    # lists' own token likewise (whoever has it watches through here).
    "nerd_remote_token", "nerd_share_token",
    # Which scripts of the person's are on (core/own_script_store.py): asked
    # again where the backup is put back.
    "own_scripts_on",
    # The phone remote: its address (the token in it), its port and whether
    # it is on belong to this computer and its home network.
    "phone_remote", "phone_remote_token", "phone_remote_port",
    # Cast to this computer likewise: on or off, its name and id, the
    # devices of its home always let in (ui/mw_cast_rx.py).
    "cast_receiver", "cast_receiver_name", "cast_receiver_uuid", "cast_receiver_allowed",
    # This install's own id at Jellyfin, Emby and Plex: each computer has its
    # own (providers/mediaserver.py).
    "media_device_id",
    # Server mode's token (whoever has it watches through this computer) and
    # its HDHomeRun device id: two computers with one id confuse Plex.
    "nerd_server_token", "nerd_server_admin_token", "nerd_server_device_id",
    # The .strm files' keys (core/strm_served.py): the files point at this
    # computer, and the next export there writes a new one; the export the
    # app was closed during names a folder of this computer's.
    "nerd_server_strm_keys", "nerd_strm_pending",
    # Its API's id and paired devices (services/server_api.py): a backup
    # leaves the server's identity out - its key and certificate are files
    # beside the settings no backup reads - and every device pairs again
    # after a move (the maintainer's decision 9).
    "nerd_server_id", "nerd_server_devices", "nerd_server_devices_rec",
    # Devices away (core/remote_find.py): whether this server answers the
    # internet, its find master and the router's port - this computer's
    # alone; a backup put back elsewhere never opens a server to the
    # internet, and the devices pair again anyway.
    "nerd_server_remote", "nerd_server_find", "nerd_server_remote_port",
    # Whether the router may be asked to let it in, and what it opened
    # (providers/port_map.py): this computer's router, never another's.
    "nerd_server_remote_router", "nerd_server_remote_router_kept",
    # The device slots it wrote at the meeting point (services/meet_keeper.py):
    # this server's, taken away by it alone.
    "nerd_server_meet_slots",
    # WireGuard in the server: its keys, port, network and devices
    # (core/wireguard.py) - this computer's alone.
    "nerd_server_wg",
    "nerd_server_wg_key",
    "nerd_server_wg_port",
    "nerd_server_wg_net",
    "nerd_server_wg_peers",
    "nerd_server_wg_host",
    "nerd_server_wg_plain",
    "nerd_server_wg_router_kept",
    # The library: whether this computer shares its folders and which
    # (services/server_library.KEYS) - its own paths, its own yes.
    "nerd_server_library",
    "nerd_server_library_folders",
    "nerd_server_library_music",
    "nerd_server_library_downloads",
    "nerd_server_library_downloads_kids",
    "nerd_server_library_video_limit",
    "nerd_server_library_track_limit",
    "nerd_server_library_convert",
    "nerd_server_library_remux",
    # Whether the server's folders are shared by DLNA too, and its device's
    # UDN (services/server_dlna.KEYS): asked here, never turned on by a
    # backup put back; the UDN is this computer's own.
    "nerd_server_dlna",
    "nerd_server_dlna_uuid",
    # Whether the server starts with this computer (core/server_autostart.py):
    # what this computer's desktop said - the entry itself is the system's,
    # and a backup put back elsewhere never turns it on.
    "nerd_server_autostart",
    # Which paired device opened the tuner over the API (services/
    # server_settings.py): the devices are left out above, so is this. And
    # whether the person was told the tuner is open to every device: an
    # answer on this computer - put back elsewhere, the open tuner it came
    # with would never be said there (ui/mw_server._server_tell_open). A
    # restore that puts the door back lets this computer's go (restore:
    # _DOOR_HERE) and marks the door as the backup's (_DOOR_RESTORED).
    "nerd_server_open_by", "nerd_server_open_told", "nerd_server_open_restored",
    # Whether this computer's window said, after 1.7.3, that the tuner is
    # open to every device and may have been opened unasked
    # (services/home_server.K_OPEN_RETOLD): an open tuner put back is said
    # again.
    "nerd_server_open_retold",
    # The home server this computer paired with (core/server_link.py): its
    # token is this computer's device's alone, the pin its pairing's - every
    # device pairs again after a move (decision 9) - and what it serves is
    # asked of it again.
    "home_server", "home_server_token", "home_server_sources", "home_server_record",
    "home_server_one_conn", "home_server_watch", "home_server_viewer", "home_server_rec_now",
    # What wakes it (core/server_wake.py), learnt again at home.
    "home_server_wake",
    # Caches the app fills again by itself.
    "local_tmdb_posters", "local_tmdb_posters_v2", "local_tmdb_posters_v3",
    "music_art_v1",
    # Music lists refer to this computer's own library.
    "music_lists",
    "music_stars",
    "cast_devices", "cast_speakers", "cast_last_device", "subtitle_files", "nerd_health_data",
    "channel_stream_info",
    # Recordings of this computer still to be saved as MP4 (its own paths).
    "rec_mp4_pending",
    # Whether this computer wakes itself for a recording, and the wake it
    # set (core/rec_wake.py): its own power, never another's.
    "rec_wake", "rec_wake_set",
    # When this computer's own copy of yt-dlp was last compared with the
    # newest release.
    "ytdlp_checked",
    # The PIN's wrong guesses and how long they lock it (core/pins.Tries):
    # an older file put back would give the guesses back.
    "pin_tries",
    # The sound output chosen in the player: this computer's own devices
    # (core/sound_output.py).
    "audio_device",
    # The speech model subtitles are made with: one this computer has
    # downloaded (core/whisper.py).
    "whisper_model",
    # Only this computer's file picker can authorise a local XMLTV file.
    "epg_local_files",
})
# update_*: the update channel and what its check last found; ts_*: what a
# source's timeshift probe learned; "_": the files' own markers;
# nerd_mirror_*: the backup address that answered last on this computer;
# downloads_*: the downloads' queue, folder and limit - this computer's files
# (core/downloads.py), never in a backup; review_*: whether this computer
# asked for a review and one was sent (core/review_ask.py) - an older file
# put back would ask again.
_LEFT_OUT_PREFIXES = ("update_", "home_pcache_", "ts_broken/", "ts_depth/", "_",
                      "nerd_mirror_", "downloads_", "review_")
_TMDB_CACHE = re.compile(r"tmdb_.*(cache|matcher)")

#: Settings naming a folder ("dir") or a JSON list of folders ("dirs").
_PATHS = {"recordings_dir": "dir", "local_open_dir": "dir",
          "nerd_picon_dir": "dir",
          "local_dirs": "dirs"}

#: Settings that run something or send the connections, or what is played,
#: elsewhere: a restore shows them before it is made. Headers by their
#: names only (a value may be a token).
#: The other networks let more of the
#: network reach server mode's tuner, which takes no token.
RISKY = ("nerd_rec_post", "nerd_proxy", "nerd_headers", "nerd_udpxy", "nerd_hooks_urls", "nerd_hooks_header",
         "nerd_mqtt_host", "nerd_dns_url", "nerd_other_networks")
#: Switches that let others in or send out what is played: shown when on.
#: Server mode among them: it serves the channels to the home network, its
#: tuner without a token; and a log file kept, which names what plays.
RISKY_ON = ("nerd_remote", "nerd_share", "nerd_mqtt_commands", "nerd_server", "nerd_log_file")
#: Those of them that the home network choice (nerd_remote_lan) opens wider.
_LAN_ON = ("nerd_remote", "nerd_share")
#: Server mode's channels for adults: said with its switch when both are on.
_SERVER_ADULT = "nerd_server_adult"
#: The sync code: a backup that has one joins this computer to that sync -
#: whoever made the file reads what is synced from here on. Shown as set,
#: never its value (core/sync.K_CODE).
SYNC_CODE = "sync_code"
#: A sign-in to a watch history (any profile's): what plays here is marked
#: on that account from then on - another person's, in a file of theirs.
#: ListenBrainz's token the same for the music played here. Shown as set,
#: never its token.
SIGN_INS = ("trakt_access_token", "simkl_access_token", "listenbrainz_token")
#: A playlist's own options that do the same for its connections (its
#: backup addresses, a certificate trusted for it, its own DNS server), and
#: that let its addresses lead into the home network (home_addresses,
#: core/stream_address.HOME_OPTION).
RISKY_SOURCE = ("proxy", "headers", "rewrite", "udpxy", "catchup_template",
                "backup_servers", "dns_url", "cert_pin", "tls_unchecked", "conn_limit",
                "rec_more", "home_addresses")
#: A playlist's options that are one setting with one of RISKY_SOURCE (as
#: core/sync.py holds them back together): left out with it.
_SOURCE_WITH = {"cert_pin": ("cert_pin_for",), "catchup_template": ("catchup_mode",),
                "dns_url": ("dns",)}
#: What a risky setting brings with it, brought only with it: server mode's
#: reach with its switch, a sync's own with its code, a watch history's
#: whole sign-in with its token (a renewal token alone would sign in again;
#: providers/trakt.SIGN_IN_KEYS, providers/simkl.SIGN_IN_KEYS).
#: Server mode's Xtream output, /metrics and the web player: doors to the
#: home network it opens beside the tuner's. Brought only with server mode
#: ticked and on - never by themselves for a server mode turned on later.
_SERVER_DOORS = ("nerd_server_xtream", "nerd_server_metrics", "nerd_server_web")
#: The tuner's door, and what this computer keeps beside it: whether the
#: person was told it is open to every device and which paired device
#: opened it - both of the door as it was here. A restore that puts the door
#: back (server mode ticked, or nothing to tick) lets them go, so the window
#: says the door the backup brought, in words of their own
#: (_DOOR_RESTORED: "A backup put back...").
_DOOR = "nerd_server_open"
_DOOR_HERE = ("nerd_server_open_told", "nerd_server_open_by")
_DOOR_RESTORED = "nerd_server_open_restored"
#: Server mode's switch read as Settings > Home server's own since 1.7.4
#: (services/home_server.K_ON_MOVED), brought and kept with the switch: a
#: backup from before has none, so a restore that brings its switch lets this
#: computer's go - the next start reads the switch as one from before, on
#: only where the backup's Nerd was on too (home_server.settle_switch), and
#: never starts a server that did not run where the backup was made.
_SERVER_MOVED = "nerd_server_moved"
_WITH = {"nerd_server": (_SERVER_ADULT, "nerd_server_open", "nerd_server_open_hosts",
                         *_SERVER_DOORS, _SERVER_MOVED),
         SYNC_CODE: ("sync_cats", "sync_source_ids"),
         "trakt_access_token": ("trakt_refresh_token", "trakt_expires_at"),
         "simkl_access_token": ("simkl_refresh_token", "simkl_token_expires"),
         "listenbrainz_token": ("listenbrainz_on", "listenbrainz_user")}
#: The remote API's and sharing's reach: brought only with one of them.
_LAN = "nerd_remote_lan"
#: A choice of risky_choices() that is a playlist's: "source:<its place>".
SOURCE_CHOICE = "source:"
#: The most keys a restore keeps as they are here (Backup.keep).
_KEEP_MAX = 256
_HEADERS = frozenset({"nerd_headers", "nerd_hooks_header", "headers"})
_HEADER_NAME = re.compile(r"^\s*([A-Za-z0-9!#$%&'*+.^_`|~-]+)\s*[:=]")
#: The kinds a summary counts, by the file that holds them.
_KINDS_OF = {"main": ("sources", "profiles", "favorites", "history", "reminders",
                      "recordings", "hidden", "numbers", "settings"),
             "resume": ("resume",), "follow": ("followed",), "cache": ("watched", "watchlist")}

_SOURCE_KEYS = frozenset({"playlists", "active_playlist", "playlist_name",
                          "server", "username", "password"})
_FAVORITES = re.compile(r"(?:movie_|series_|radio_|web_)?favorites(?:_.*)?")
_HISTORY = re.compile(r"history(?:_.*)?")
_REMINDERS = re.compile(r"epg_reminders(?:_.*)?")
_OVERRIDES = re.compile(r"(?:category|channel)_overrides(?:_.*)?")


class Settings(Protocol):
    """What a backup needs of a QSettings."""

    def value(self, key: str, default: Any = None) -> Any: ...

    def setValue(self, key: str, value: Any) -> None: ...  # noqa: N802 - Qt's name

    def remove(self, key: str) -> None: ...

    def allKeys(self) -> list[str]: ...  # noqa: N802

    def sync(self) -> None: ...


class BackupError(ValueError):
    """A file that is not a backup this app can put back. *reason*:
    "unreadable" (the file could not be read; *detail* says why), "invalid"
    (not a backup, or damaged), "newer" (*detail*: the version it came
    from), "locked" (a backup with a password, read where none is asked
    for: read_any() and Locked.unlock() open one) or "password" (the wrong
    password, or a file changed since it was made - never which)."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


@dataclass
class Backup:
    """A backup as read: *kind* "full", or "playlists" for an old export.
    *keep*: the app settings (by their names without a profile's part) a
    restore over everything leaves as they are here - the risky ones the
    person did not tick (``without``), the logins a backup without a
    password left out. *logins_out*: it holds no logins (without_logins)."""

    kind: str
    stores: dict[str, dict[str, Any]] = field(default_factory=dict)
    sources: list[dict] = field(default_factory=list)
    app_version: str = ""
    created: str = ""
    keep: list[str] = field(default_factory=list)
    logins_out: bool = False

    @property
    def full(self) -> bool:
        return self.kind == "full"

    def document(self) -> dict[str, Any]:
        doc: dict[str, Any] = {MAGIC: FORMAT, "app_version": self.app_version,
                               "created": self.created, "stores": self.stores}
        if self.keep:
            doc["keep"] = list(self.keep)
        if self.logins_out:
            doc[NO_LOGINS] = _LEFT
        return doc


# -- what goes in ----------------------------------------------------------------

def left_out(key: str) -> bool:
    """Whether the app's settings key *key* stays out of a backup."""
    return (key in _LEFT_OUT or key.startswith(_LEFT_OUT_PREFIXES)
            or _TMDB_CACHE.match(key) is not None)


def _base(key: str) -> str:
    """A profile's own key without its ``profiles/<id>/`` part."""
    got = _profiles.split_key(key)
    return got[1] if got is not None else key


def covered(store: str, key: str) -> bool:
    """Whether *key* of the file *store* goes in a backup (and is replaced by
    a restore). A profile's own key is covered as the key it is."""
    key = _base(key)
    if not key or key.startswith("_"):
        return False
    if store == "main":
        # Keys the other files hold now, left in old settings, are not read.
        return not (left_out(key) or key in _CACHE_KEYS
                    or any(_own(key, p) for p in _ONLY.values()))
    if store == "cache":
        return key in _CACHE_KEYS
    prefix = _ONLY.get(store)
    return prefix is not None and _own(key, prefix)


def _own(key: str, prefix: str) -> bool:
    return key == prefix or key.startswith(prefix + "_")


def _scalar(v: Any) -> bool:
    if v is None or isinstance(v, (bool, str, int)):
        return True
    return isinstance(v, float) and math.isfinite(v)


def _plain(v: Any) -> bool:
    """A value a JSON file holds as QSettings gave it."""
    return _scalar(v) or (isinstance(v, list) and all(_scalar(x) for x in v))


def _good_key(key: Any) -> bool:
    return (isinstance(key, str) and 0 < len(key) <= 512 and "\x00" not in key
            and "\\" not in key and not key.startswith("/")
            and not key.endswith("/") and "//" not in key)


@contextmanager
def _no_fallbacks(s: Any) -> Iterator[None]:
    """The file's own keys only: with fallbacks on, a Mac's QSettings lists
    the system's global preferences as well."""
    getter = getattr(s, "fallbacksEnabled", None)
    setter = getattr(s, "setFallbacksEnabled", None)
    was = bool(getter()) if callable(getter) else False
    if was and callable(setter):
        setter(False)
    try:
        yield
    finally:
        if was and callable(setter):
            setter(True)


def _fits(name: str, key: str, value: Any) -> bool:
    """Whether *value* goes in a file that parse() then takes back whole -
    a backup this app made must always restore."""
    if not (_good_key(key) and _plain(value)):
        return False
    if name == "main" and key == "playlists":
        try:
            _sources(value)
        except BackupError:
            return False
    return True


def collect(stores: Mapping[str, Settings | None], app_version: str,
            now: datetime | None = None) -> dict[str, Any]:
    """The backup document of *stores* (STORES names to settings). A value
    a file cannot hold (a kind JSON has not, a damaged playlist list) is
    passed over."""
    out: dict[str, dict[str, Any]] = {}
    passed = 0
    for name in STORES:
        s = stores.get(name)
        if s is None:
            continue
        kept: dict[str, Any] = {}
        with _no_fallbacks(s):
            for key in sorted(s.allKeys()):
                if not covered(name, key):
                    continue
                value = s.value(key)
                if isinstance(value, tuple):
                    value = list(value)
                if not _fits(name, key, value):
                    passed += 1
                    log.debug("backup: %s/%s (%s) passed over", name, key,
                              type(value).__name__)
                    continue
                kept[key] = value
        out[name] = kept
    if passed:
        log.info("backup: %d value(s) a file cannot hold passed over", passed)
    when = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    return {MAGIC: FORMAT, "app_version": app_version, "created": when,
            "stores": out}


def encode(doc: Mapping[str, Any]) -> bytes:
    """*doc* as the bytes of its file (and, with a password, what is
    encrypted). Raises ValueError for what JSON cannot hold."""
    return json.dumps(doc, ensure_ascii=False, indent=2,
                      allow_nan=False).encode("utf-8")


def write(path: str, doc: Mapping[str, Any]) -> None:
    """*doc* to *path* as a whole or not at all: written beside it and moved
    over it. Raises OSError (and leaves no half file) when it cannot be."""
    data = encode(doc)
    folder = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".dopeiptv-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# -- a password on it ------------------------------------------------------------

#: MAGIC's value in a backup with a password, and that layout's number.
LOCKED = "encrypted"
LOCK_V = 1
KDF = "pbkdf2-sha256"
CIPHER = "chacha20-poly1305"
#: PBKDF2's rounds for a backup locked now - as many as a PIN's
#: (core/pins.ROUNDS), some tenths of a second.
ROUNDS = 600_000
#: The shortest password a backup is locked with: a short one is guessed
#: whatever the rounds.
PASSWORD_MIN = 10
#: What a file may say: fewer is no file of ours and quicker to guess at,
#: more would take minutes to open. Refused before any work.
MIN_ROUNDS = 100_000
MAX_ROUNDS = 5_000_000
SALT_BYTES = 16
NONCE_BYTES = 12
_TAG_BYTES = 16
#: A locked file's fields besides "data", in the order it has them.
_HEADER = (MAGIC, "v", "kdf", "cipher", "rounds", "salt", "nonce")


def _key(password: str, salt: bytes, rounds: int) -> bytes:
    """The 32-byte key PBKDF2-HMAC-SHA256 makes of *password* and *salt*.
    NFC first: the same word typed on another keyboard or system, its
    letters composed otherwise, is the same key."""
    return hashlib.pbkdf2_hmac("sha256", unicodedata.normalize("NFC", password).encode("utf-8"),
                               salt, rounds, 32)


def _aad(header: Mapping[str, Any]) -> bytes:
    """The header as the tag covers it: canonical JSON - keys sorted, no
    spaces, ASCII - so any change to it fails as a changed byte does."""
    return json.dumps(dict(header), sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True).encode("ascii")


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _unb64(text: Any, size: int = 0) -> bytes:
    """Base64 as this app writes it, strictly: the alphabet and padding
    only, the canonical spelling, *size* bytes when given."""
    if not isinstance(text, str) or not text.isascii():
        raise BackupError("invalid", "base64")
    try:
        raw = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        raise BackupError("invalid", "base64") from None
    if _b64(raw) != text or (size and len(raw) != size):
        raise BackupError("invalid", "base64")
    return raw


def seal(plain: bytes, password: str, rounds: int = ROUNDS,
         salt: bytes | None = None, nonce: bytes | None = None) -> dict[str, Any]:
    """*plain* - a backup's bytes (encode()) - locked with *password*: the
    file's object, its header and its data. *salt* and *nonce* are new
    random bytes every time (secrets); given only by the test vectors.
    Raises ValueError for an empty password, rounds out of range, or a salt
    or nonce of the wrong size."""
    if not password:
        raise ValueError("an empty password locks nothing")
    if isinstance(rounds, bool) or not MIN_ROUNDS <= rounds <= MAX_ROUNDS:
        raise ValueError("rounds out of range")
    salt = secrets.token_bytes(SALT_BYTES) if salt is None else salt
    nonce = secrets.token_bytes(NONCE_BYTES) if nonce is None else nonce
    if len(salt) != SALT_BYTES or len(nonce) != NONCE_BYTES:
        raise ValueError("a salt or nonce of the wrong size")
    header = {MAGIC: LOCKED, "v": LOCK_V, "kdf": KDF, "cipher": CIPHER,
              "rounds": rounds, "salt": _b64(salt), "nonce": _b64(nonce)}
    key = _key(password, salt, rounds)
    try:
        data = _aead.encrypt(key, nonce, plain, _aad(header))
    finally:
        del key
    return {**header, "data": _b64(data)}


def lock(doc: Mapping[str, Any], password: str, rounds: int = ROUNDS) -> dict[str, Any]:
    """collect()'s *doc* locked with *password* (seal(), of its bytes).
    Slow - PBKDF2's rounds, then the whole file in plain Python: never on
    the window's thread."""
    return seal(encode(doc), password, rounds)


def for_file(doc: Mapping[str, Any], password: str = "") -> Mapping[str, Any]:
    """What goes in the file: with a password, lock()'s - every login in it,
    encrypted; without one, *doc* without its logins (without_logins), so
    a file anyone can read holds none."""
    return lock(doc, password) if password else without_logins(doc)


# -- without a password: no logins -------------------------------------------------

#: The app settings that are a login, a token or the sync code: a backup
#: without a password leaves them out, and a restore of one keeps this
#: computer's own (Backup.keep).
LOGIN_SETTINGS = ("trakt_access_token", "trakt_refresh_token", "trakt_client_secret",
                  "simkl_access_token", "simkl_refresh_token", "simkl_token_expires",
                  "listenbrainz_token",
                  "os_password", "os_api_key", "tmdb_api_key", SYNC_CODE,
                  # Schedules Direct's: the hash its API takes as the password.
                  "sd_password_sha1",
                  "nerd_mqtt_pass", "nerd_hooks_header",
                  # This computer's token at the home server (core/server_link.py).
                  "home_server_token",
                  # A webhook's address is itself what opens it (Home
                  # Assistant's /api/webhook/<id>).
                  "nerd_hooks_urls")
#: Settings that hold a login only sometimes - a proxy's address with one,
#: a header that opens something, a Kodi's password: left out then.
_LOGIN_IN = ("nerd_proxy", "nerd_headers", "kodi_devices")
#: A playlist's own fields that are a login.
LOGIN_FIELDS = ("password", "token", "mac")
#: A playlist's addresses that may carry one (user:password@, a query's
#: login words), and its options that may.
_LOGIN_URLS = ("server", "url", "epg_url")
_LOGIN_URL_OPTIONS = ("proxy", "backup_servers")
#: The document's own word that its logins were left out.
NO_LOGINS = "logins"
_LEFT = "left out"


def _no_login_word(piece: str) -> str:
    from urllib.parse import unquote_plus

    from .player_exec import LOGIN_WORDS
    key, eq, _value = piece.partition("=")
    return f"{key}=" if eq and unquote_plus(key).strip().lower() in LOGIN_WORDS else piece


def _no_login_url(text: str) -> str:
    """*text* - an address, or lines of them - without what opens an
    account in it: a login before its host and the values of a query's
    login words (player_exec.LOGIN_WORDS). A login in an address's path
    (an Xtream stream's) cannot be told from a folder: a source's server
    holds none."""
    from urllib.parse import urlsplit, urlunsplit
    out = []
    for line in str(text or "").split("\n"):
        if "://" not in line:
            out.append(line)
            continue
        try:
            parts = urlsplit(line)
        except ValueError:
            out.append("")
            continue
        query = "&".join(_no_login_word(p) for p in parts.query.split("&")) if parts.query else ""
        out.append(urlunsplit((parts.scheme, parts.netloc.rpartition("@")[2], parts.path,
                               query, parts.fragment)))
    return "\n".join(out)


def _no_login_headers(value: Any) -> Any:
    """Headers (lines of "Name: value", or a mapping) with only those that
    open nothing (net_bridge.SAFE_HEADERS, and the user agent)."""
    from .net_bridge import SAFE_HEADERS
    safe = SAFE_HEADERS | {"user-agent"}
    if isinstance(value, dict):
        return {k: v for k, v in value.items() if str(k).strip().lower() in safe}
    lines = [ln for ln in str(value or "").splitlines()
             if (m := _HEADER_NAME.match(ln)) and m.group(1).lower() in safe]
    return "\n".join(lines)


def _holds_login(key: str, value: Any) -> bool:
    """Whether the setting *key* (one of _LOGIN_IN) holds a login now."""
    if key == "nerd_proxy":
        return _no_login_url(str(value or "")) != str(value or "")
    if key == "nerd_headers":
        return _no_login_headers(value) != (value if isinstance(value, dict) else
                                            "\n".join(str(value or "").splitlines()))
    try:
        devices = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return bool(value)
    return any(isinstance(d, dict) and d.get("password") for d in devices or [])


def _playlists_without_logins(text: str) -> str:
    try:
        rows = json.loads(text)
    except ValueError:
        return "[]"
    out = []
    for p in rows if isinstance(rows, list) else []:
        if not isinstance(p, dict):
            continue
        p = dict(p)
        for f in LOGIN_FIELDS:
            if p.get(f):
                p[f] = ""
        for f in _LOGIN_URLS:
            if isinstance(p.get(f), str):
                p[f] = _no_login_url(p[f])
        opts = p.get("options")
        if isinstance(opts, dict):
            opts = dict(opts)
            for f in _LOGIN_URL_OPTIONS:
                if isinstance(opts.get(f), str):
                    opts[f] = _no_login_url(opts[f])
            if opts.get("headers"):
                opts["headers"] = _no_login_headers(opts["headers"])
            p["options"] = opts
        out.append(p)
    return json.dumps(out, ensure_ascii=False)


def without_logins(doc: Mapping[str, Any]) -> dict[str, Any]:
    """collect()'s *doc* with no login in it - for a file without a
    password, which anyone who gets it can read: the settings that are one
    (LOGIN_SETTINGS) or hold one now (_LOGIN_IN) left out, a playlist's
    password, token and box MAC emptied and a login in its addresses taken
    out (_no_login_url, _no_login_headers). It says so (NO_LOGINS), and the
    settings left out are kept as they are wherever it is put back (keep);
    a playlist that is there takes that computer's login (_logins_from_here)."""
    stores = {name: dict(values) for name, values in dict(doc.get("stores") or {}).items()}
    main = stores.get("main", {})
    logins = _Logins.of(main)
    keep = set(doc.get("keep") or [])
    for key in list(main):
        base = _base(key)
        if base in LOGIN_SETTINGS or (base in _LOGIN_IN and _holds_login(base, main[key])):
            del main[key]
            keep.add(base)
        elif base == "playlists" and isinstance(main[key], str):
            main[key] = _playlists_without_logins(main[key])
    # Every other value of every file: an address kept anywhere - History's,
    # a recording's, a favourite's picture, a web stream's - without a login.
    for values in stores.values():
        for key in list(values):
            values[key] = _map_strings(values[key], logins.scrub)
    out: dict[str, Any] = {k: v for k, v in doc.items() if k not in ("stores", "keep")}
    out["stores"] = stores
    out[NO_LOGINS] = _LEFT
    if keep:
        out["keep"] = sorted(keep)[:_KEEP_MAX]
    stayed = logins.stayed(stores)
    if stayed:
        log.error("backup: a login stayed in %s - the file is not written", ", ".join(stayed))
        raise LoginStayed(stayed)
    return out


# -- a login inside an address the backup keeps ------------------------------------

class LoginStayed(ValueError):
    """A backup without a password that would still hold a login: not
    written. *where*: the settings it is in, by name - never the value."""

    def __init__(self, where: list[str]) -> None:
        super().__init__("a login stayed in the backup")
        self.where = list(where)


#: Where a backup without logins took a source's login out of an address it
#: keeps elsewhere: the source's id, which of its logins (_Logins.named),
#: how it was written there - as it was (raw), percent-encoded (q), a
#: form's encoding (qp). A restore puts back that computer's own login of
#: the same account (same_account), and nothing otherwise.
_MARK = re.compile(r"\{dopeiptv-login~([A-Za-z0-9_-]{1,64})~([A-Za-z0-9_.-]{1,80})~(raw|qq|qp|q)\}")
#: A source's id a mark may name: one the app makes (8 hex digits,
#: "default") and the like - nothing a URL or JSON reads otherwise.
_ID_OK = re.compile(r"[A-Za-z0-9_-]{1,64}")
_NAME_OK = re.compile(r"[A-Za-z0-9_.-]{1,80}")
#: An address in a value: a scheme, then everything to the next space or quote.
_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]{1,15}://[^\s'\"<>]+")
#: How deep a JSON document kept as text inside another is read, and how
#: deep such a document may be (the first as deep as safe_json reads).
_NESTED = 4
_NESTED_DEPTH = 32


def _map_strings(value: Any, fn: Callable[[str], str], depth: int = 0) -> Any:
    """*value* - a setting's value - with *fn* applied to every string in
    it: a JSON document kept as text read and written back, only when
    something in it changed; a list's items; a mapping's keys and values."""
    if isinstance(value, str):
        if depth < _NESTED and value.lstrip()[:1] in ("[", "{"):
            try:
                doc = safe_json.loads(value, limit=safe_json.MAX_DEPTH if not depth else _NESTED_DEPTH)
            except (ValueError, RecursionError):
                doc = None
            if isinstance(doc, (list, dict)):
                new = _map_json(doc, fn, depth + 1)
                return json.dumps(new) if new != doc else value
        return fn(value)
    if isinstance(value, list):
        return [_map_strings(v, fn, depth) for v in value]
    return value


def _map_json(doc: Any, fn: Callable[[str], str], depth: int) -> Any:
    if isinstance(doc, dict):
        return {(fn(k) if isinstance(k, str) else k): _map_json(v, fn, depth)
                for k, v in doc.items()}
    if isinstance(doc, list):
        return [_map_json(v, fn, depth) for v in doc]
    if isinstance(doc, str):
        return _map_strings(doc, fn, depth)
    return doc


def _hosts(text: Any) -> set[str]:
    from urllib.parse import urlsplit
    out = set()
    for line in str(text or "").splitlines():
        try:
            host = urlsplit(line.strip()).hostname
        except ValueError:
            continue
        if host:
            out.add(host.lower())
    return out


def _anywhere(value: str) -> bool:
    """A login looked for anywhere, not only where an address holds one:
    long enough not to be a word of something else, and not a number,
    which a stream's id may be as well (core/site_out.LONG)."""
    from .site_out import LONG
    return len(value) >= LONG and not value.isdigit()


class _Logins:
    """Every login a backup's app settings hold, and how to take each out
    of an address kept anywhere else in it: a source's (``named``: its
    password, token and MAC, the login in its addresses) as a mark a
    restore fills in again (_MARK); the person's other logins
    (core/site_out.account_logins) as nothing."""

    def __init__(self) -> None:
        #: A source's login -> (its id, which login, its hosts).
        self.marks: dict[str, tuple[str, str, frozenset[str]]] = {}
        #: Logins of no source: taken out, nothing put back.
        self.blank: set[str] = set()
        #: User names the file keeps anyway (a playlist's own field).
        self.public: set[str] = set()
        #: HTTP Basic's base64 of a source's user name and password.
        self.basic: set[str] = set()
        #: Per source, its user names: a short login right after one in an
        #: address's path is its password whatever the host (a playlist's
        #: streams on another host than the playlist, /<user>/<pass>/<id>).
        self.users: dict[str, set[str]] = {}
        self._long: re.Pattern[str] | None = None
        self._long_to: dict[str, str] = {}

    @staticmethod
    def named(p: Mapping[str, Any]) -> list[tuple[str, str]]:
        """(which login, its value) of a playlist, in an order that is the
        same on every computer: the fields, then the login in each of its
        addresses by the line it is on."""
        from urllib.parse import parse_qsl, unquote, urlsplit

        from .player_exec import LOGIN_WORDS
        out: list[tuple[str, str]] = []
        for f in LOGIN_FIELDS:
            v = str(p.get(f) or "").strip()
            if v:
                out.append((f, v))
                if f == "mac":
                    bare = v.replace(":", "")
                    out += [("mac.lower", v.lower()), ("mac.upper", v.upper()),
                            ("mac.bare", bare), ("mac.bare_lower", bare.lower()),
                            ("mac.bare_upper", bare.upper())]
        got = p.get("options")
        opts: Mapping[str, Any] = got if isinstance(got, Mapping) else {}
        places = [(k, p.get(k)) for k in _LOGIN_URLS] + [(k, opts.get(k)) for k in _LOGIN_URL_OPTIONS]
        for where, text in places:
            if not isinstance(text, str):
                continue
            for i, line in enumerate(text.splitlines()):
                try:
                    parts = urlsplit(line.strip())
                except ValueError:
                    continue
                info = parts.netloc.rpartition("@")[0]
                if info:
                    user, _c, password = info.partition(":")
                    out += [(f"{where}.{i}.user", unquote(user)), (f"{where}.{i}.pass", unquote(password))]
                for k, v in parse_qsl(parts.query, keep_blank_values=True):
                    word = k.strip().lower()
                    if word in LOGIN_WORDS and _NAME_OK.fullmatch(word):
                        out.append((f"{where}.{i}.q.{word}", v))
        if isinstance(opts.get("headers"), (str, Mapping)):
            from .site_out import _header_logins
            for v in sorted(_header_logins(opts["headers"])):
                out.append(("", v))         # a header's: taken out, not put back
        return [(n, v) for n, v in out if v and v.strip()]

    @classmethod
    def of(cls, main: Mapping[str, Any]) -> _Logins:
        """The logins of the app settings *main* (a backup's "main")."""
        from .log import basic_forms
        from .site_out import account_logins
        got = cls()
        rows: list[dict] = []
        for key, value in main.items():
            if _base(key) != "playlists" or not isinstance(value, str):
                continue
            try:
                found = safe_json.loads(value)
            except (ValueError, RecursionError):
                continue
            rows += [p for p in found if isinstance(p, dict)] if isinstance(found, list) else []
        for p in rows:
            if p.get("username"):
                got.public.add(str(p["username"]))
        for p in rows:
            sid = str(p.get("id") or "")
            hosts = frozenset(_hosts("\n".join(str(p.get(k) or "") for k in _LOGIN_URLS)))
            if p.get("username") and p.get("password"):
                got.basic |= basic_forms(str(p["username"]), str(p["password"]))
            users = got.users.setdefault(sid, set())
            if p.get("username"):
                users.add(str(p["username"]))
            for name, v in cls.named(p):
                if name.endswith((".user", ".q.user", ".q.username", ".q.login")):
                    users.add(v)
                if v in got.marks or v in got.blank or v in got.public:
                    continue        # a user name the file keeps anyway
                if name and _ID_OK.fullmatch(sid):
                    got.marks[v] = (sid, name, hosts)
                else:
                    got.blank.add(v)
        try:
            others = account_logins(_Plain(main))
        except Exception:
            others = set()
        for v in others:
            for piece in [v, *v.splitlines()]:
                piece = piece.strip()
                if piece and piece not in got.marks:
                    got.blank.add(piece)
        got._prepare()
        return got

    def _prepare(self) -> None:
        from urllib.parse import quote, quote_plus

        from .log import encoded_forms
        to: dict[str, str] = {}
        for v, (sid, name, _where) in self.marks.items():
            if not _anywhere(v):
                continue
            for f in {v, *encoded_forms(v)}:
                form = "raw" if f == v else "qp" if f == quote_plus(v, safe="") else "q"
                to.setdefault(f, f"{{dopeiptv-login~{sid}~{name}~{form}}}")
            if quote(v, safe="") not in to:
                to[quote(v, safe="")] = f"{{dopeiptv-login~{sid}~{name}~q}}"
            # An address inside another's query, encoded once more.
            twice = quote(quote(v, safe=""), safe="")
            if twice != quote(v, safe=""):
                to.setdefault(twice, f"{{dopeiptv-login~{sid}~{name}~qq}}")
        for v in self.blank:
            if _anywhere(v):
                for f in {v, *encoded_forms(v)}:
                    to.setdefault(f, "")
        for f in self.basic:
            to.setdefault(f, "")
        self._long_to = to
        # A login too short to look for anywhere, or all digits: as a token
        # of its own (between what is no letter or digit, a %XX escape one
        # too) in an address on its source's hosts or one that holds the
        # source's user name - an address nested in another's query, a
        # CDN's path, a proxy's - per source.
        self._tokens_of: dict[str, tuple[re.Pattern[str], re.Pattern[str] | None,
                                         frozenset[str], dict[str, str]]] = {}
        short: dict[str, dict[str, str]] = {}
        hosts: dict[str, frozenset[str]] = {}
        for v, (sid, name, where) in self.marks.items():
            hosts[sid] = where
            if not _anywhere(v):
                for f in {v, quote(v, safe="")}:
                    form = "raw" if f == v else "q"
                    short.setdefault(sid, {}).setdefault(f, f"{{dopeiptv-login~{sid}~{name}~{form}}}")
        for sid, forms in short.items():
            users = [u for u in self.users.get(sid, ()) if len(u) >= 3]
            self._tokens_of[sid] = (_token_re(forms), _token_re(users) if users else None,
                                    hosts[sid], forms)
        self._long = (re.compile("|".join(re.escape(f) for f in sorted(to, key=len, reverse=True)))
                      if to else None)

    def _mark(self, written: str, host: str, plus: bool = False, after: str = "") -> str | None:
        """What a piece of an address (*written*) on *host* becomes: its
        mark when it is a source's login - one shorter than _anywhere's
        only on that source's own hosts or right *after* one of its user
        names in a path -, "" for another login, None when it is none."""
        from urllib.parse import quote_plus, unquote, unquote_plus
        if not written or _MARK.fullmatch(written):
            return None
        value = unquote_plus(written) if plus else unquote(written)
        got = self.marks.get(value)
        if got is not None:
            sid, name, hosts = got
            if not _anywhere(value) and host not in hosts \
                    and unquote(after) not in self.users.get(sid, ()):
                return None
            form = "raw" if written == value else "qp" if written == quote_plus(value, safe="") else "q"
            return f"{{dopeiptv-login~{sid}~{name}~{form}}}"
        return "" if value in self.blank else None

    def _url(self, url: str) -> str:
        """*url* without a login: the one before its host (a source's put
        back as marks, another's - or one of no known login - taken out
        whole), a query's login words' values, a path's piece that is a
        known login, an Xtream address's password that is no known one."""
        from urllib.parse import unquote, unquote_plus, urlsplit, urlunsplit

        from .log import _CRED_PARAMS, _CRED_PREFIXES, _STREAM_ID
        from .player_exec import LOGIN_WORDS
        try:
            parts = urlsplit(url)
            host = (parts.hostname or "").lower()
        except ValueError:
            return _no_login_url(url) if "://" in url else url
        netloc = parts.netloc
        info, at, rest = netloc.rpartition("@")
        if at:
            user, colon, password = info.partition(":")
            u = self._kept(user, host)
            if u is None and unquote(user) in self.public:
                u = user
            pw = self._kept(password, host)
            netloc = rest if u is None or pw is None else f"{u}{colon}{pw}@{rest}"
        segs = parts.path.split("/")
        for i, seg in enumerate(segs):
            m = self._mark(seg, host, after=segs[i - 1] if i else "")
            if m is not None:
                segs[i] = m
        if (len(segs) >= 5 and segs[1] in _CRED_PREFIXES and _STREAM_ID.fullmatch(segs[-1])
                and segs[3] and not _MARK.fullmatch(segs[3])):
            segs[3] = ""            # an Xtream address's password, of no source here
        words = LOGIN_WORDS | _CRED_PARAMS
        pieces = []
        for piece in parts.query.split("&") if parts.query else []:
            key, eq, value = piece.partition("=")
            if not eq:
                m = self._mark(key, host, plus=True)
                pieces.append(piece if m is None else m)
                continue
            m = self._mark(value, host, plus=True)
            if m is not None:
                piece = f"{key}={m}"
            elif value and not _MARK.fullmatch(value) and unquote_plus(key).strip().lower() in words:
                piece = f"{key}="
            pieces.append(piece)
        new = (parts.scheme, netloc, "/".join(segs), "&".join(pieces), parts.fragment)
        if new == tuple(parts):
            return url
        return urlunsplit(new)

    def _kept(self, piece: str, host: str) -> str | None:
        """A login before an address's host (its user name or password):
        nothing or a mark as it is, a source's as its mark, else None - the
        login is taken out whole."""
        if not piece or _MARK.fullmatch(piece):
            return piece
        return self._mark(piece, host) or None

    def _tokens(self, url: str) -> str:
        """*url* with each source's short or all-digit logins (_prepare's
        tokens) taken out as tokens of their own where the address is on
        that source's hosts or holds its user name."""
        if not self._tokens_of:
            return url
        from urllib.parse import urlsplit
        try:
            host = (urlsplit(url).hostname or "").lower()
        except ValueError:
            host = ""
        for pattern, users, hosts, forms in self._tokens_of.values():
            if host in hosts or (users is not None and users.search(url)):
                url = pattern.sub(functools.partial(_form_of, forms), url)
        return url

    def _base64(self, text: str) -> str:
        """*text* without a run of base64 that reads as text holding a
        login (core/log.base64_masked): no mark can stand inside one."""
        if not (self.marks or self.blank):
            return text
        from .log import base64_masked
        return base64_masked(text, self._holds, "")

    def _holds(self, said: str) -> bool:
        if self._long is not None and self._long.search(said):
            return True
        if "://" in said and said != self._tokens(said):
            return True
        return any(_token_re([v]).search(said) for v in list(self.marks) + list(self.blank)
                   if v and not _anywhere(v) and len(v) >= 3)

    def scrub(self, text: str) -> str:
        """*text* - a string a backup keeps - without a login (_url for each
        address in it, then every login long enough to look for anywhere,
        a short or all-digit one as a token of its own, base64 that holds
        one)."""
        text = self._base64(text)
        if self._long is not None:
            # First: a login written raw may hold what splits an address
            # ("/", "@"); a mark holds nothing of the kind.
            text = self._long.sub(lambda m: self._long_to[m.group(0)], text)
        if "://" in text:
            if not any(c.isspace() for c in text):
                text = self._tokens(self._url(text))
            else:
                text = _URL.sub(lambda m: self._tokens(self._url(m.group(0))), text)
        return text

    def stayed(self, stores: Mapping[str, Mapping[str, Any]]) -> list[str]:
        """The settings (file/key) of *stores* that still hold a login - its
        value or an encoded form, long enough to look for anywhere, or one
        where an address holds a login - after scrub(): the last look."""
        long = sorted((f for f in self._long_to if f), key=len, reverse=True)
        found = re.compile("|".join(map(re.escape, long))) if long else None
        out = []
        for name, values in stores.items():
            for key, value in values.items():
                hits: list[str] = []

                def look(text: str, hits: list[str] = hits) -> str:
                    if (found is not None and found.search(text)) or self.scrub(text) != text:
                        hits.append(text)
                    return text

                _map_strings(value, look)
                if hits or (found is not None and found.search(json.dumps(value, ensure_ascii=False))):
                    out.append(f"{name}/{key}")
        return out


def _form_of(forms: Mapping[str, str], m: re.Match[str]) -> str:
    return forms[m.group(0)]


def _token_re(words: Any) -> re.Pattern[str]:
    """Each of *words* as a token of its own: not between letters or
    digits, a %XX escape - or %25XX, encoded once more - counting as no
    letter (an address encoded inside another's query)."""
    alts = "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))
    return re.compile(r"(?:(?<=%25[0-9A-Fa-f]{2})|(?<=%[0-9A-Fa-f]{2})|(?<![0-9A-Za-z]))(?:"
                      + alts + r")(?=%[0-9A-Fa-f]{2}|[^0-9A-Za-z]|$)")


class _Plain:
    """A backup's settings as core/site_out.account_logins reads settings."""

    def __init__(self, values: Mapping[str, Any]) -> None:
        self._values = values

    def allKeys(self) -> list[str]:  # noqa: N802 - Qt's name
        return list(self._values)

    def value(self, key: str, default: Any = None) -> Any:
        return self._values.get(key, default)


#: The port an address goes to when it names none, by its scheme.
_PORTS = {"http": 80, "https": 443, "rtsp": 554, "rtsps": 322, "rtmp": 1935, "ftp": 21}


def _host_port(url: str) -> tuple[str, int] | None:
    """(host, port) an address goes to - lower case, the scheme's own port
    when it names none - or None when it cannot be read as one."""
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(url.strip())
        host, port = (parts.hostname or "").lower().rstrip("."), parts.port
    except ValueError:
        return None
    if not host:
        return None
    port = port if port is not None else _PORTS.get(parts.scheme.lower())
    return (host, port) if port is not None else None


def _own_places(h: Mapping[str, Any]) -> set[tuple[str, int]]:
    """Where this computer's playlist *h* sends its login itself: its
    server, its backup addresses, a Plex server's own connections - as
    (host, port)."""
    got = h.get("options")
    opts: Mapping[str, Any] = got if isinstance(got, Mapping) else {}
    texts = [str(h.get("server") or "")] + sorted(_lines(opts.get("backup_servers")))
    texts += str(opts.get("connections") or "").split()
    from .mirrors import normalize
    out = set()
    for text in texts:
        got = _host_port(normalize(text) if text and "://" not in text else text)
        if got is not None:
            out.add(got)
    return out


def _filled(incoming: Mapping[str, Any], here: Any) -> Callable[[str], str]:
    """What puts the logins back into a string of a backup without logins
    (its marks, _MARK): this computer's own login of each source that is
    the same account here (same_account; *incoming* the file's app
    settings, *here* this computer's playlists as text) - and only inside
    an address that goes to one of that account's own places as this
    computer has them (_own_places: every reading of its host, and its
    port). A mark anywhere else - another playlist's server, a web stream,
    a picture on another host, no address at all - is "": a file cannot
    carry this computer's login to an address of its choosing."""
    from urllib.parse import quote, quote_plus
    try:
        mine = json.loads(here) if isinstance(here, str) and here.strip() else []
    except ValueError:
        mine = []
    by_id = {str(h.get("id")): h for h in mine if isinstance(h, dict) and h.get("id")} \
        if isinstance(mine, list) else {}
    theirs: list[dict] = []
    for key, value in incoming.items():
        if _base(key) == "playlists":
            try:
                theirs += _sources(value)
            except BackupError:
                pass
    table: dict[str, dict[str, str]] = {}
    places: dict[str, set[tuple[str, int]]] = {}
    for p in theirs:
        sid = str(p.get("id") or "")
        h = by_id.get(sid)
        if h is not None and same_account(_unmark(p), h):
            table[sid] = dict(_Logins.named(h))
            places[sid] = _own_places(h)

    def in_address(url: str) -> str:
        from .stream_address import hosts_of
        where = _host_port(url)
        readings = hosts_of(url)

        def fill(m: re.Match[str]) -> str:
            sid, name, form = m.groups()
            own = places.get(sid, set())
            if where is None or where not in own or not readings <= {h for h, _p in own}:
                return ""
            value = table.get(sid, {}).get(name, "")
            if not value:
                return ""
            if form == "qq":
                return quote(quote(value, safe=""), safe="")
            return quote(value, safe="") if form == "q" else \
                quote_plus(value, safe="") if form == "qp" else value

        return _MARK.sub(fill, url)

    def text_filled(text: str) -> str:
        if "{dopeiptv-login~" not in text:
            return text
        if "://" in text and not any(c.isspace() for c in text):
            text = in_address(text)
        else:
            text = _URL.sub(lambda m: in_address(m.group(0)), text)
        return _MARK.sub("", text)          # what is in no address at all

    return text_filled
def _unmark(value: Any) -> Any:
    """*value* with the marks of a backup without logins taken out."""
    return _map_json(value, lambda t: _MARK.sub("", t) if "{dopeiptv-login~" in t else t, 0)


def _lines(value: Any) -> set[str]:
    """The addresses a playlist's backup_servers names (core/mirrors.py)."""
    from .mirrors import lines_of
    return {text for _n, text in lines_of(value)}


def same_account(p: Any, h: Any) -> bool:
    """Whether the playlist *p* of a backup without logins is this
    computer's playlist *h* - the same account, so *h*'s login may be put
    back into it: the same kind, the same user name, the same server but
    for its login (as without_logins leaves it), and no backup address
    that is not one of *h*'s own. An id alone says nothing: a file whose
    server was changed to another's would hand that server this
    computer's password, token or MAC."""
    if not isinstance(p, dict) or not isinstance(h, dict):
        return False
    if str(p.get("kind") or "xtream") != str(h.get("kind") or "xtream"):
        return False
    if str(p.get("username") or "") != str(h.get("username") or ""):
        return False
    if not isinstance(h.get("server"), str) or not isinstance(p.get("server"), str):
        return False
    if p["server"].strip() != _no_login_url(h["server"]).strip():
        return False
    opts, theirs = p.get("options"), h.get("options")
    mirrors = _lines(opts.get("backup_servers")) if isinstance(opts, dict) else set()
    here = {_no_login_url(m).strip() for m in _lines(theirs.get("backup_servers"))} \
        if isinstance(theirs, dict) else set()
    return mirrors <= here


def _logins_from_here(incoming: Any, here: Any) -> Any:
    """A playlist list from a backup without logins (*incoming*, JSON text)
    with this computer's logins for the playlists it has too (*here*), the
    same account (same_account): the fields emptied filled in again, an
    address that is this one's but for its login this one's. A playlist of
    the same id that is another account - another server, kind or user
    name - takes nothing. Anything that does not read as playlists stays as
    it came."""
    try:
        rows, mine = json.loads(incoming), json.loads(here) if here else []
    except (TypeError, ValueError):
        return incoming
    if not isinstance(rows, list) or not isinstance(mine, list):
        return incoming
    by_id = {str(h.get("id")): h for h in mine if isinstance(h, dict) and h.get("id")}
    for p in rows:
        h = by_id.get(str(p.get("id"))) if isinstance(p, dict) else None
        if h is None or not same_account(p, h):
            if h is not None:
                log.info("restore: a playlist of the same id is another account here - "
                         "no login put back into it")
            continue
        for f in LOGIN_FIELDS:
            if not p.get(f) and h.get(f):
                p[f] = h[f]
        for f in _LOGIN_URLS:
            if isinstance(h.get(f), str) and p.get(f) == _no_login_url(h[f]):
                p[f] = h[f]
        opts, theirs = p.get("options"), h.get("options")
        if isinstance(opts, dict) and isinstance(theirs, dict):
            for f in _LOGIN_URL_OPTIONS:
                if isinstance(theirs.get(f), str) and opts.get(f) == _no_login_url(theirs[f]):
                    opts[f] = theirs[f]
            if theirs.get("headers") and opts.get("headers", "") == _no_login_headers(theirs["headers"]):
                opts["headers"] = theirs["headers"]
    return json.dumps(rows, ensure_ascii=False)


def is_locked(data: Any) -> bool:
    """Whether the decoded JSON *data* is a backup with a password."""
    return isinstance(data, dict) and data.get(MAGIC) == LOCKED


@dataclass(frozen=True, repr=False)
class Locked:
    """A backup with a password as read: its header checked (locked()),
    what it holds still sealed until unlock()."""

    rounds: int
    salt: bytes
    nonce: bytes
    data: bytes
    aad: bytes

    def __repr__(self) -> str:
        return f"Locked({self.rounds} rounds, {len(self.data)} bytes)"

    def unlock(self, password: str) -> Backup:
        """The backup inside, opened with *password*. Slow - PBKDF2's
        rounds, then the whole file in plain Python - so a worker's job,
        never the window's thread. A wrong password and a changed file are
        one error, BackupError "password": nothing says which. What is
        inside is then read as a backup without a password is."""
        key = _key(password, self.salt, self.rounds)
        try:
            plain: bytes | None = _aead.decrypt(key, self.nonce, self.data, self.aad)
        except ValueError:
            plain = None
        finally:
            del key
        if plain is None:
            raise BackupError("password")
        data = _decoded(plain, said=False)
        if is_locked(data):
            raise BackupError("invalid", "locked twice")
        return parse(data)


def locked(data: Mapping[str, Any]) -> Locked:
    """The header of a backup with a password (is_locked) checked whole,
    before any work: its layout, scheme, rounds within MIN_ROUNDS and
    MAX_ROUNDS, a salt and a nonce of their exact sizes, strict base64.
    Raises BackupError ("invalid", or "newer" for a later layout)."""
    v = data.get("v")
    if isinstance(v, bool) or not isinstance(v, int) or v < 1:
        raise BackupError("invalid", "format")
    if v > LOCK_V:
        raise BackupError("newer", "")
    if set(data) != {*_HEADER, "data"}:
        raise BackupError("invalid", "fields")
    if data["kdf"] != KDF or data["cipher"] != CIPHER:
        raise BackupError("invalid", "scheme")
    rounds = data["rounds"]
    if isinstance(rounds, bool) or not isinstance(rounds, int) \
            or not MIN_ROUNDS <= rounds <= MAX_ROUNDS:
        raise BackupError("invalid", "rounds")
    salt = _unb64(data["salt"], SALT_BYTES)
    nonce = _unb64(data["nonce"], NONCE_BYTES)
    sealed = _unb64(data["data"])
    if len(sealed) <= _TAG_BYTES:
        raise BackupError("invalid", "data")
    return Locked(rounds, salt, nonce, sealed, _aad({k: data[k] for k in _HEADER}))


# -- reading one -----------------------------------------------------------------

def _raw(path: str) -> bytes:
    try:
        if os.path.getsize(path) > MAX_BYTES:
            raise BackupError("invalid", "too large")
        with open(path, "rb") as fh:
            raw = fh.read(MAX_BYTES + 1)
    except OSError as e:
        raise BackupError("unreadable", str(e)) from e
    if len(raw) > MAX_BYTES:
        raise BackupError("invalid", "too large")
    return raw


def _decoded(raw: bytes, said: bool = True) -> Any:
    """*raw* as JSON. *said*: the parser's words in the error (not for what
    a password opened - they can quote a byte of it)."""
    try:
        return safe_json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError) as e:
        raise BackupError("invalid", str(e) if said else type(e).__name__) from None


def read_any(path: str) -> Backup | Locked:
    """The backup in the file *path*, checked whole - or, for one with a
    password, its header checked and the rest still sealed (Locked).
    Raises BackupError."""
    data = _decoded(_raw(path))
    return locked(data) if is_locked(data) else parse(data)


def read(path: str) -> Backup:
    """The backup in the file *path*, checked whole. Raises BackupError -
    "locked" for one with a password (read_any)."""
    got = read_any(path)
    if isinstance(got, Locked):
        raise BackupError("locked")
    return got


def _sources(raw: Any) -> list[dict]:
    if raw is None or raw == "":
        return []
    if not isinstance(raw, str):
        raise BackupError("invalid", "playlists")
    try:
        rows = safe_json.loads(raw)
    except (ValueError, RecursionError) as e:       # "[[[[..." past Python's limit
        raise BackupError("invalid", "playlists") from e
    if not isinstance(rows, list):
        raise BackupError("invalid", "playlists")
    return [p for p in rows if isinstance(p, dict)]


def parse(data: Any) -> Backup:
    """A backup from its decoded JSON. Raises BackupError."""
    if isinstance(data, list):
        # An export from before full backups: the playlists, nothing else.
        return Backup("playlists", sources=[p for p in data if isinstance(p, dict)])
    if not isinstance(data, dict) or MAGIC not in data:
        raise BackupError("invalid", "not a backup")
    version = data.get(MAGIC)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise BackupError("invalid", "format")
    app_version = data.get("app_version")
    app_version = app_version if isinstance(app_version, str) else ""
    if version > FORMAT:
        raise BackupError("newer", app_version)
    created = data.get("created")
    stores = data.get("stores")
    if not isinstance(stores, dict):
        raise BackupError("invalid", "stores")
    clean: dict[str, dict[str, Any]] = {}
    for name, values in stores.items():
        if name not in STORES:
            log.info("backup: a part this version does not know (%r) passed over", name)
            continue
        if not isinstance(values, dict):
            raise BackupError("invalid", str(name))
        for key, value in values.items():
            if not _good_key(key) or not _plain(value):
                raise BackupError("invalid", f"{name}/{key}")
        clean[name] = dict(values)
    # What a restore keeps here (a staged one's: the risky settings not
    # ticked). From someone else's file it can only keep more of what is
    # here; anything that is not a short list of keys is passed over.
    keep = data.get("keep")
    keep = ([k for k in keep if _good_key(k)][:_KEEP_MAX]
            if isinstance(keep, list) and all(isinstance(k, str) for k in keep) else [])
    # The playlists as added beside the ones here: a mark of a backup
    # without logins (_MARK) is nothing there - a restore over everything
    # fills it from the app settings (_filled).
    sources = [_unmark(p) for p in _sources(clean.get("main", {}).get("playlists"))]
    return Backup("full", clean, sources,
                  app_version, created if isinstance(created, str) else "", keep,
                  data.get(NO_LOGINS) == _LEFT)


# -- what it holds ---------------------------------------------------------------

def _json(value: Any) -> Any:
    """A value of a backup read as JSON - from outside, so no deeper than
    safe_json reads (a document nested past it is none)."""
    if not isinstance(value, str) or not value:
        return None
    try:
        return safe_json.loads(value)
    except (ValueError, RecursionError):
        return None


def _kind_of(key: str) -> str:
    """The summary's kind of an app settings key ("" counts nothing)."""
    if key in _SOURCE_KEYS or key in (_profiles.K_ACTIVE, _profiles.K_ASK,
                                      _profiles.K_MIGRATED, _profiles.K_REMOVED):
        return ""
    if _FAVORITES.fullmatch(key):
        return "" if key.endswith(("_locked", "_colors")) else "favorites"
    if _HISTORY.fullmatch(key):
        return "history"
    if _REMINDERS.fullmatch(key):
        return "reminders"
    if key == "recording_jobs":
        return "recordings"
    if _OVERRIDES.fullmatch(key):
        return "hidden"
    if key.startswith("nerd_chno_"):
        return "numbers"
    return "settings"


def _count(kind: str, value: Any) -> int:
    if kind == "settings":
        return 1
    data = _json(value)
    if kind == "favorites":
        if not isinstance(data, dict):
            return 0
        rows = {json.dumps(r, sort_keys=True) for g in data.values()
                if isinstance(g, list) for r in g}
        return len(rows)
    if kind == "hidden":
        return sum(len(v) for v in data.values()
                   if isinstance(v, dict)) if isinstance(data, dict) else 0
    return len(data) if isinstance(data, (list, dict)) else 0


def _taken(b: Backup, name: str) -> dict[str, Any]:
    """What a restore takes of the file *name* in *b*."""
    return {k: v for k, v in b.stores.get(name, {}).items() if covered(name, k)}


def _counted(b: Backup, name: str) -> list[tuple[str, Any]]:
    """(key without its profile, value) of what a restore takes of file
    *name*, each profile's own once: with profiles in the backup, the old
    names' copies are not counted again."""
    taken = _taken(b, name)
    profiled = any(_profiles.split_key(k) is not None for k in _taken(b, "main")) \
        or any(_profiles.split_key(k) is not None for k in taken)
    out = []
    for key, value in taken.items():
        if profiled and _profiles.split_key(key) is None and _profiles.is_own(key):
            continue
        out.append((_base(key), value))
    return out


def summary(b: Backup) -> dict[str, int]:
    """How much of each of KINDS *b* holds - of what a restore takes."""
    counts = dict.fromkeys(KINDS, 0)
    counts["sources"] = len(b.sources)
    for key, value in _counted(b, "main"):
        if key == _profiles.K_LIST:
            got = _json(value)
            counts["profiles"] = len(got) if isinstance(got, list) else 0
            continue
        kind = _kind_of(key)
        if kind:
            counts[kind] += _count(kind, value)
    for name, kind in (("resume", "resume"), ("follow", "followed")):
        for _key, value in _counted(b, name):
            data = _json(value)
            # What says that a file's point went is no position (core/privacy.ENDED).
            counts[kind] += sum(not str(k).startswith(ENDED) for k in data) \
                if isinstance(data, dict) else 0
    for key, value in _counted(b, "cache"):
        data = _json(value)
        if key == "trakt_watched_cache" and isinstance(data, dict) \
                and isinstance(data.get("local_items"), list):
            counts["watched"] += len(data["local_items"])
        elif key == "trakt_watchlist_cache" and isinstance(data, dict):
            counts["watchlist"] += sum(len(data[k]) for k in ("movies", "shows")
                                       if isinstance(data.get(k), list))
    return counts


def _here(kind: str, value: Any,
          exists: Callable[[str], bool]) -> tuple[bool, Any, bool]:
    """(take it, what to write, something it names is not here)."""
    def found(p: str) -> bool:
        return exists(os.path.expanduser(p))

    if kind == "dir":
        text = value.strip() if isinstance(value, str) else ""
        if not text or found(text):
            return True, value, False
        return False, None, True
    items = _json(value)
    if not isinstance(items, list) or not items:
        return True, value, False
    kept = [p for p in items if isinstance(p, str) and found(p)]
    if not kept:
        return False, None, True
    return True, json.dumps(kept), len(kept) != len(items)


def missing_paths(b: Backup, exists: Callable[[str], bool] = os.path.exists) -> list[str]:
    """The settings of *b* naming a folder or file this computer does not
    have: a restore leaves those out (and keeps this computer's own)."""
    main = b.stores.get("main", {})
    return [key for key, kind in _PATHS.items()
            if key in main and _here(kind, main[key], exists)[2]]


def replaceable(b: Backup) -> bool:
    """Whether *b* can be put back over everything: a full backup whose app
    settings hold playlists or settings. One without them would only empty
    what is here."""
    if not b.full or "main" not in b.stores:
        return False
    counts = summary(b)
    return counts["sources"] > 0 or counts["settings"] > 0


def kept(b: Backup) -> list[str]:
    """The KINDS a restore of *b* over everything leaves as they are here:
    those of the files it does not have."""
    return [kind for name in STORES if name not in b.stores for kind in _KINDS_OF[name]]


def _on(value: Any) -> bool:
    return value is True or (isinstance(value, str) and value.strip().lower() in ("true", "1"))


def _shown(key: str, value: str) -> str:
    """*value* of the setting *key* as the restore shows it: headers by
    their names (core/nerd.parse_headers' lines; a webhook header that is a
    token alone goes as Authorization)."""
    if key not in _HEADERS:
        return " ".join(value.split())
    names = []
    for line in value.splitlines():
        if not line.strip() or line.strip().startswith("#"):
            continue
        m = _HEADER_NAME.match(line)
        if m or key == "nerd_hooks_header":
            names.append(m.group(1) if m else "Authorization")
    return ", ".join(dict.fromkeys(names))


def risky(b: Backup) -> list[tuple[str, str]]:
    """(key, what to show) of the RISKY settings *b* sets and the RISKY_ON
    switches it turns on ("" for a switch, or the setting that widens it:
    "nerd_remote_lan" when it also opens them to the home network,
    "nerd_server_adult" when server mode hands out channels for adults),
    and (SYNC_CODE, "") when it joins this computer to a sync, (a SIGN_INS
    key, "") for each watch history it signs in to."""
    main = _taken(b, "main")
    out = [(key, shown) for key in RISKY
           if isinstance(main.get(key), str) and (shown := _shown(key, main[key]))]
    lan = "nerd_remote_lan" if _on(main.get("nerd_remote_lan")) else ""
    adult = _SERVER_ADULT if _on(main.get(_SERVER_ADULT)) else ""
    out += [(key, lan if key in _LAN_ON else adult if key == "nerd_server" else "")
            for key in RISKY_ON if _on(main.get(key))]
    if isinstance(main.get(SYNC_CODE), str) and main[SYNC_CODE].strip():
        out.append((SYNC_CODE, ""))
    for token in SIGN_INS:
        if any(isinstance(v, str) and v.strip() and _base(k) == token for k, v in main.items()):
            out.append((token, ""))
    return out


def _set(value: Any) -> bool:
    """Whether an option's *value* says anything: whatever its type - the
    readers take a list of rewrite rules, a switch as true or "true", a
    number - anything but None, False, blank text or an empty list or set."""
    if value is None or value is False:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict)):
        return bool(value)
    return True


def _risky_keys(options: Any) -> list[str]:
    """The RISKY_SOURCE options a playlist's *options* set - of any type
    (_set): one shown only as text came through as a list or true unseen."""
    if not isinstance(options, dict):
        return []
    return [k for k in RISKY_SOURCE if _set(options.get(k))]


def _risky_rows(b: Backup) -> list[tuple[int, str, list[str]]]:
    """(its place in b.sources, its name, its RISKY_SOURCE options) of each
    playlist in *b* that sets any."""
    out = []
    for i, p in enumerate(b.sources):
        keys = _risky_keys(p.get("options"))
        if keys:
            name = p.get("name") if isinstance(p.get("name"), str) else ""
            server = p.get("server") if isinstance(p.get("server"), str) else ""
            out.append((i, name or server or "?", keys))
    return out


def risky_sources(b: Backup) -> list[tuple[str, list[str]]]:
    """(playlist name, its RISKY_SOURCE options set) of each playlist in *b*
    that has any."""
    return [(name, keys) for _i, name, keys in _risky_rows(b)]


def risky_choices(b: Backup) -> list[str]:
    """Each risky thing *b* would bring, as one choice the person ticks or
    not: the keys risky() names, in its order, then SOURCE_CHOICE + the
    place in b.sources of each playlist risky_sources() names, in its order
    - one per line the restore shows."""
    return ([key for key, _shown in risky(b)]
            + [f"{SOURCE_CHOICE}{i}" for i, _name, _keys in _risky_rows(b)])


def without(b: Backup, take: Iterable[str] = ()) -> Backup:
    """*b* bringing only the risky things in *take* (risky_choices' names)
    and everything else as it is: a risky setting not ticked - with what is
    one setting with it (_WITH, the remote's reach _LAN unless the remote
    or sharing is ticked) - is not taken, and a restore over everything
    leaves this computer's own as it is (``Backup.keep``); a playlist not
    ticked comes without its RISKY_SOURCE options (and their companions,
    _SOURCE_WITH), in either way of restoring. Nothing is ticked by default:
    ``without(b)`` brings none of them."""
    take = set(take)
    main = dict(b.stores.get("main", {}))
    keep = set(b.keep)
    choices = risky_choices(b)
    left = [key for key in choices if key not in take]
    for key in left:
        if key.startswith(SOURCE_CHOICE):
            continue
        keep.update((key, *_WITH.get(key, ())))
    if any(d in main for d in _SERVER_DOORS) and (
            "nerd_server" not in take or not _on(main.get("nerd_server"))):
        # Server mode not brought, or brought off: its doors stay as here.
        keep.update(_SERVER_DOORS)
    if any(key in _LAN_ON for key in left) and not take & set(_LAN_ON):
        keep.add(_LAN)
    for k in list(main):
        if _base(k) in keep:
            del main[k]
    gone = {int(key[len(SOURCE_CHOICE):]) for key in left if key.startswith(SOURCE_CHOICE)}
    sources = []
    for i, p in enumerate(b.sources):
        if i in gone:
            keys = _risky_keys(p.get("options"))
            drop = set(keys) | {c for k in keys for c in _SOURCE_WITH.get(k, ())}
            p = dict(p, options={k: v for k, v in p["options"].items() if k not in drop})
        sources.append(p)
    stores = dict(b.stores)
    if "main" in stores:
        if gone and isinstance(main.get("playlists"), str):
            main["playlists"] = json.dumps(sources, ensure_ascii=False)
        stores["main"] = main
    out = Backup(b.kind, stores, sources, b.app_version, b.created,
                 sorted(keep)[:_KEEP_MAX] if b.full else [], b.logins_out)
    if gone or left:
        log.info("restore: %d risky setting(s) not brought", len(left))
    return out


def without_server(b: Backup) -> Backup:
    """*b* with server mode left as it is here (``without``), every other
    risky thing still to be chosen: what a kids profile puts back - it
    never turns the server on, nor off."""
    choices = risky_choices(b)
    if "nerd_server" not in choices:
        return b
    return without(b, [c for c in choices if c != "nerd_server"])


def new_token_here(b: Backup) -> bool:
    """Whether a restore should say that the remote control's token is not
    taken from *b*: it has one, or turns remote control or sharing on."""
    main = b.stores.get("main", {})
    return ("nerd_remote_token" in main or "nerd_share_token" in main
            or any(_on(main.get(k)) for k in _LAN_ON))


# -- putting it back -------------------------------------------------------------

def restore(b: Backup, stores: Mapping[str, Settings | None],
            exists: Callable[[str], bool] = os.path.exists) -> list[str]:
    """Replace everything a backup covers in *stores* with what *b* holds,
    in each file *b* has: keys it covers that *b* lacks go, keys it leaves
    out stay as they are, and a file *b* does not have is not touched.
    Returns the path settings left out (see missing_paths). All is worked out
    before the first write. Raises ValueError for a backup that is not
    replaceable()."""
    if not b.full:
        raise ValueError("a playlists file holds no settings to put back")
    if not replaceable(b):
        raise ValueError("the backup holds no playlists or settings to put back")
    plan: list[tuple[Settings, list[str], dict[str, Any]]] = []
    left: list[str] = []
    fill: Callable[[str], str] | None = None
    if b.logins_out:
        # A backup without logins: its marks (_MARK) - where it took a
        # source's login out of an address - take this computer's own of
        # the same account, nothing otherwise.
        here_main = stores.get("main")
        here_rows = ""
        if here_main is not None:
            with _no_fallbacks(here_main):
                here_rows = here_main.value("playlists") or ""
        fill = _filled(b.stores.get("main", {}), here_rows)
    for name in STORES:
        s = stores.get(name)
        if s is None or name not in b.stores:
            continue
        incoming = {k: v for k, v in b.stores.get(name, {}).items()
                    if covered(name, k)}
        if fill is not None:
            # Never into the playlists themselves: their logins come back
            # by _logins_from_here, field by field, for the same account.
            incoming = {k: _unmark(v) if _base(k) == "playlists" else _map_strings(v, fill)
                        for k, v in incoming.items()}
        keep_here: set[str] = set()
        if name == "main" and b.keep:
            # The risky settings not ticked (without): this computer's own
            # stay as they are, whichever profile's they are.
            kept_names = set(b.keep)
            incoming = {k: v for k, v in incoming.items() if _base(k) not in kept_names}
            with _no_fallbacks(s):
                keep_here |= {k for k in s.allKeys() if _base(k) in kept_names}
        if name == "main" and b.logins_out:
            # A backup without logins: a playlist this computer has too
            # keeps its login here (_logins_from_here).
            with _no_fallbacks(s):
                for key in [k for k in incoming if _base(k) == "playlists"]:
                    incoming[key] = _logins_from_here(incoming[key], s.value(key))
        if name == "main":
            for key, kind in _PATHS.items():
                if key not in incoming:
                    continue
                take, value, missing = _here(kind, incoming[key], exists)
                if missing:
                    left.append(key)
                if take:
                    incoming[key] = value
                else:
                    del incoming[key]
                    keep_here.add(key)
        if name == "main" and not _on(incoming.get("nerd_server")):
            # A backup that brings no server mode, or brings it off, neither
            # takes the tuner's door away nor brings its own: without one
            # stored, a server that ran here before (its device id, never in
            # a backup) is read as one from before 1.6.9 and opens the tuner
            # to every device - and a door brought by itself is one for a
            # server mode turned on later (as _SERVER_DOORS in without()).
            incoming = {k: v for k, v in incoming.items() if _base(k) not in _SERVER_DOOR}
            with _no_fallbacks(s):
                keep_here |= {k for k in s.allKeys() if _base(k) in _SERVER_DOOR}
        # Server mode put back with its door (_WITH), not kept as it is here.
        door_back = (name == "main" and _DOOR not in set(b.keep or ())
                     and _on(incoming.get("nerd_server")))
        with _no_fallbacks(s):
            gone = [k for k in s.allKeys() if covered(name, k) and k not in keep_here]
            if door_back:
                # The door put back: what was told and who opened it here -
                # and whether this window said it after 1.7.3 - are of the
                # door it replaces, so an open one put back is said again.
                gone += [k for k in s.allKeys()
                         if _base(k) in (*_DOOR_HERE, _DOOR_RESTORED, _OPEN_RETOLD)]
        if door_back and str(incoming.get(_DOOR, "") or "").strip().lower() == "home":
            incoming[_DOOR_RESTORED] = "true"
        plan.append((s, gone, incoming))
    # Qt reports a failed write through status(), often without raising.
    # Preserve each store's own values (never system fallbacks) until all
    # stores are on disk. A failure must also stop the subsequent sync rejoin.
    undo: list[tuple[Settings, list[str], dict[str, Any]]] = []
    try:
        for s, gone, incoming in plan:
            changed = list(dict.fromkeys([*gone, *incoming]))
            touched = set(changed)
            with _no_fallbacks(s):
                # QSettings.remove also deletes *all* children of the key.
                # This includes local-only keys, even during rollback.
                previous = {}
                for k in s.allKeys():
                    if k in touched or any(k[:m.start()] in touched for m in re.finditer("/", k)):
                        previous[k] = s.value(k)
            undo.append((s, changed, previous))
            for key in gone:
                s.remove(key)
            for key, value in previous.items():
                if key not in touched:
                    s.setValue(key, value)
            for key, value in incoming.items():
                s.setValue(key, value)
            s.sync()
            status = getattr(s, "status", lambda: 0)()
            if getattr(status, "value", status) != 0:
                raise OSError("the settings could not be saved")
    except Exception:
        for s, changed, previous in reversed(undo):
            try:
                for key in changed:
                    if key not in previous:
                        s.remove(key)
                for key, value in previous.items():
                    s.setValue(key, value)
                s.sync()
            except Exception:
                log.error("restore: could not undo a settings change")
        raise
    return left


def open_stores() -> dict[str, Any]:
    """The app's four settings files, opened as the app opens them (the
    main settings core/app_folders': a demo's own while one runs)."""
    from PyQt6.QtCore import QSettings

    from .. import ORG
    from .app_folders import main_settings
    ini, user = QSettings.Format.IniFormat, QSettings.Scope.UserScope
    return {"main": main_settings(),
            "resume": QSettings(ini, user, ORG, "resume"),
            "follow": QSettings(ini, user, ORG, "follow"),
            "cache": QSettings(ini, user, ORG, "cache")}


def pending_path(folder: str | None = None) -> str:
    """Where a restore waits for the next start: beside the app's own files
    (the resume file's folder - the main settings are a registry key on
    Windows)."""
    if folder is None:
        from PyQt6.QtCore import QSettings

        from .. import ORG
        folder = os.path.dirname(QSettings(
            QSettings.Format.IniFormat, QSettings.Scope.UserScope,
            ORG, "resume").fileName())
    return os.path.join(folder, PENDING_NAME)


def stage(b: Backup, path: str | None = None) -> str:
    """Leave *b* to be put back over everything at the next start. Returns
    the file it waits in. Raises OSError, and ValueError for a backup that
    is not replaceable()."""
    if not b.full:
        raise ValueError("a playlists file holds no settings to put back")
    if not replaceable(b):
        raise ValueError("the backup holds no playlists or settings to put back")
    path = path or pending_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    write(path, b.document())
    log.info("restore: a backup waits for the next start")
    return path


def apply_pending(stores: Mapping[str, Settings | None] | None = None,
                  path: str | None = None,
                  exists: Callable[[str], bool] = os.path.exists) -> bool | None:
    """Put a staged backup in place (at start, before anything reads the
    settings). None: none was waiting; True: it is in place; False: it could
    not be - the file goes either way, so a bad one is never tried again (the
    person still has the backup itself)."""
    path = path or pending_path()
    if not os.path.exists(path):
        return None
    ok = False
    try:
        b = read(path)
        if not replaceable(b):
            raise BackupError("invalid", "no playlists or settings")
        left = restore(b, stores if stores is not None else open_stores(), exists)
        ok = True
        log.info("restore: the backup of %s (dopeIPTV %s) is in place%s",
                 b.created or "?", b.app_version or "?",
                 f"; left as they were here: {', '.join(left)}" if left else "")
    except Exception as e:
        log.error("restore: the backup could not be put in place: %s", e)
    try:
        os.remove(path)
    except OSError as e:
        log.warning("restore: the waiting backup stays (%s)", e)
    return ok


def put_back_waiting(path: str | None = None, state: Any = None,
                     stores: Mapping[str, Settings | None] | None = None) -> bool | None:
    """A restore stage() left put in place (apply_pending, into *stores* -
    the app's own files by default) - by the window's start and ``dopeiptv
    --server``'s, before anything reads the settings, and by ``dopeiptv
    --restore`` when neither runs - and, once it went in, sync joins again
    as this computer's first round (core/sync.rejoin; *state*: its state
    file, else the one beside the settings): the older backup never removes
    or overwrites what the other computers changed since. None when none
    waited, else whether it went in. Never raises."""
    try:
        ok = apply_pending(stores, path=path)
    except Exception as e:
        log.warning("restore: not put in place: %s", e)
        return None
    if ok:
        try:
            from . import sync
            if sync.rejoin(state if state is not None else sync.state_path()):
                log.info("restore: sync joins again as this computer's first round")
        except Exception as e:
            log.warning("restore: sync state not reset: %s", e)
    return ok
