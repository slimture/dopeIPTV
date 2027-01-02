"""Settings sync for everyone: favorites, settings, playlists and watch
history kept the same on several computers through dopeiptv.org, end-to-end
encrypted.

Privacy. The secret is a random 256-bit *sync code*, made on the first
computer and typed or pasted on the others. From it come (HKDF-SHA256) the
*slot* - the random-looking number the site keeps the data under - and the
key it is encrypted with (ChaCha20-Poly1305, core/chacha20poly1305.py),
here, before anything is sent. The site sees the slot, the size and when;
it never sees the code or the key, and cannot read a byte of what is kept.
Nor can it change one unnoticed: the tag refuses a changed copy. What it
could do is hand back an earlier copy of its own; every copy carries a
counter, sealed with the rest (counter()), so a computer that has seen a
later one says so, keeps its own and puts it back (RoundResult.older). A
computer that joins has seen none: every copy also carries when it was put
there (saved_at, put back unchanged once a week), and one older than a
month is not taken by a joining computer until the person says so
(round_trip's *stale_ok*, SyncError "stale").
No account, no e-mail and no name go along: nothing that
says who asks (donate/sync.py on the website branch). A copy no computer
has read or written for 180 days is deleted there.

The slot names the copy; it does not open it. Every request also carries
a third value from the code (auth_of, X-Sync-Auth), of which the site
keeps only a SHA-256: the first write with it binds the slot to it, and
from then on a request without it - to read, write or delete - is turned
down. Whoever learns a slot (the site's own log, were there one, or its
disk) can neither delete the copy nor write another in its place. A slot
written only by an older app, which sends none, goes on as before until a
computer with this one writes to it; after that the older app's requests
are turned down and it says so (sync_err_refused) until it is updated.

What syncs (one switch each): favorites with their folders and the series followed, settings from
an explicit allow-list (never window sizes, folders and paths of this
computer, the sync code, logins of other services),
playlists with their logins (off by default), and watch history with resume
points (off by default).

Keyboard shortcuts sync only between computers of the same system - macOS
with macOS, Linux with Linux, Windows with Windows: ⌘ is not Ctrl, and each
system keeps keys of its own. Kept here as they always were
(``keyboard_shortcuts``), they are sent as "keyboard_shortcuts@<system>"
(entry_of); a computer applies its own system's and leaves another's as it
is, neither applied nor removed (setting_of). An entry naming no system is
nobody's here: no version sent one, and what it was for cannot be told.

Profiles (core/profiles.py). Every profile's own syncs: the first profile's
under the entries it always had (so a computer with an older app syncs on
with it), each other one's under its id - a source's fingerprint as
"<fp>@<profile>", a setting as "profiles/<profile>/<key>" - and the
household's profiles themselves as "profile/<id>": the name, colour, emoji
and level, never the PIN (each computer keeps its own). A profile is added
or renamed by sync, never taken out.

How it merges. Each upload is a whole snapshot. Everything in it is an entry
with a time - a value, or a tombstone where something was removed - and two
snapshots merge entry by entry, the later one winning (ties go the same way
everywhere). Favorites are thereby a union in which a removal travels;
settings and playlists are last-writer-wins per key and per playlist;
history keeps the newest of each title. This computer keeps its own copy of
the last snapshot (with the times) beside the settings, and a change found
since then gets the time it was found. A computer that joins starts with
the time 0 on all of its own, so what the others had wins where both differ
and the rest is added.

What was changed here. The copy also keeps what this computer never had: the
favorites of a source it lacks, a setting only a newer version syncs. So
that copy alone does not say what the person did here. Beside it the state
keeps what this computer had when it last looked (State.had), and since when
it has each source, profile and setting (State.known): gone since then is
removed, different since then is changed; anything else in the copy that is
not here - or is otherwise here - is another computer's, and is taken. A
source added by hand, one taken out and added again, an address changed, an
update that syncs more settings and a window opened where only a server
synced so far each take what the others have, and remove nothing.

What sync never puts in place by itself. A playlist's options that send its
connections elsewhere - its proxy, extra headers, address rewrite, udpxy,
catch-up address, backup addresses, own DNS server and trusted certificate
(core/backup.RISKY_SOURCE: the list a restored backup shows before it is
taken) - are worth more to whoever holds the sync code than anything else
in the copy: changed there, every stream of the playlist goes where they
say, and nothing on this computer would have said so. So where the copy has
one of them otherwise than this computer does, the rest of the playlist is
taken as ever and those stay as they are here - a playlist new here comes
without them (hold_back). What the copy has waits in this computer's state
(State.held), the window asks once (Applied.held; ui/mw_sync.py,
ui/sync_review.py), and only the person's answer moves it: taken
(take_held) or left (drop_held). While one waits, this computer's snapshot
of the playlist has the copy's value for it, so its own is not sent as a
change and the copy stays as it was; left, its own is the newer change, goes
to the others, and they are asked the same. A newer value from the copy
takes the waiting one's place, one the copy no longer has otherwise is
forgotten, and the computer that made a change is asked nothing about it.
An ``options`` that is no set of options - a list of pairs reads as one
where options are used - is never stored. The values are not logged, only
which they are: a proxy's can hold a login.

A computer of the household alone - ``dopeiptv --server`` without a
window (services/server_sync.py) - syncs the sources and the household's
settings and nothing of a profile's own (Context.household): it neither
collects, applies nor takes out a profile's setting or the household's list
of profiles, and its own copy keeps what it did not put in place as it had
it before the round (_household_keep), so a window that syncs on the same
computer later finds no change there it never made.

Plain data and the network only: nothing here touches a widget, and the
round trip (round_trip) runs on a worker thread. The window (ui/mw_sync.py)
reads and writes the stores on its own thread (collect, apply).
"""
from __future__ import annotations

import base64
import copy
import functools
import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
import time
import zlib
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from . import build_check
from . import chacha20poly1305 as aead
from . import profiles as _profiles
from . import shortcut_keys, site_out, sync_devices
from .backup import RISKY_SOURCE
from .cert_pin import KEY as _PIN
from .cert_pin import KEY_FOR as _PIN_FOR
from .log import log, register_secrets
from .stores import FavoriteStore, FollowedSeriesStore, HistoryStore
from . import safe_json

ENDPOINT = "https://dopeiptv.org/sync/"
#: The most the site keeps for one slot (the ciphertext).
MAX_BLOB = 2 * 1024 * 1024
FORMAT = 1
_AAD = b"dopeIPTV sync v1"
_SALT = b"dopeIPTV sync v1"
#: Inflated, the most a snapshot may be (a broken one cannot fill memory).
_MAX_PLAIN = 64 * 1024 * 1024

CATEGORIES = ("favorites", "settings", "sources", "history")
DEFAULT_CATS = ("favorites", "settings")
#: The series a profile follows: goes along with the favorites, no switch of
#: its own (docs/SYNC_PROTOCOL.md, 7.9).
FOLLOWS = "follows"
#: Whose entries are each a source's, named by its tag first.
_BY_SOURCE = ("favorites", "history", FOLLOWS)

# This computer's own keys in the shared settings (all "sync_": none syncs).
K_CODE = "sync_code"
K_CATS = "sync_cats"
K_LAST = "sync_last"

#: A tombstone is forgotten after this long (a computer away for longer can
#: bring a removed thing back).
TOMB_DAYS = 400
#: Per playlist, the most history entries and resume points kept.
MAX_HISTORY = HistoryStore.MAX_ENTRIES
MAX_RESUME = 300


class SyncError(Exception):
    """A round that did not finish. *kind*: net (no answer), busy (the site
    is busy, or rate-limited), refused (the site turned the request down),
    full (the site has no room for a new copy; one kept there already can
    still be written), big (too much to sync), none (nothing under this
    code), read (the copy there could not be read with this code), newer (a
    newer app made it), modified (not asked: a modified build), stale (a
    computer new to the slot was handed a copy last saved more than
    STALE_DAYS ago, at *saved*: asked about first), pair (no package
    under a pair code: mistyped, used or run out - core/sync_pair.py).
    *sent*: this computer's copy as it went out, when the answer to that
    never came (State.missed)."""

    def __init__(self, kind: str, size: int = 0, saved: int = 0) -> None:
        super().__init__(kind)
        self.kind = kind
        self.size = size
        self.saved = saved
        self.sent: dict[str, Any] | None = None


# -- the code, the slot and the key ---------------------------------------------

_B32 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
_LOOKALIKE = str.maketrans("018", "OIB")


def format_code(raw: bytes) -> str:
    """32 bytes as base32 in groups of four: 13 groups."""
    text = base64.b32encode(raw).decode("ascii").rstrip("=")
    return "-".join(text[i:i + 4] for i in range(0, len(text), 4))


def new_code() -> str:
    return format_code(secrets.token_bytes(32))


def parse_code(text: str) -> bytes | None:
    """The 32 bytes of a code as typed or pasted (any case, any separators,
    0/1/8 read as O/I/B), or None for anything that is not one."""
    s = "".join(ch for ch in str(text or "").upper() if ch.isalnum())
    s = s.translate(_LOOKALIKE)
    if len(s) != 52 or any(ch not in _B32 for ch in s):
        return None
    try:
        raw = base64.b32decode(s + "====")
    except (ValueError, TypeError):
        return None
    if len(raw) != 32 or format_code(raw).replace("-", "") != s:
        return None
    return raw


def masked(code: str) -> str:
    """The code with all but its first and last group hidden."""
    groups = code.split("-")
    if len(groups) < 3:
        return "••••"
    return "-".join([groups[0], "••••", "••••", "…", groups[-1]])


def hkdf(ikm: bytes, salt: bytes, info: bytes, length: int) -> bytes:
    """HKDF-SHA256 (RFC 5869)."""
    if not 0 < length <= 255 * 32:
        raise ValueError("HKDF-SHA256 makes 1 to 8160 bytes")
    prk = hmac.new(salt or b"\0" * 32, ikm, hashlib.sha256).digest()
    out, block = b"", b""
    counter = 1
    while len(out) < length:
        block = hmac.new(prk, block + info + bytes([counter]), hashlib.sha256).digest()
        out += block
        counter += 1
    return out[:length]


def derive(raw: bytes) -> tuple[str, bytes]:
    """(slot, key) for a code: the slot the site keeps it under (64 hex)
    and the encryption key, each from its own HKDF label - knowing one says
    nothing about the other."""
    slot = hkdf(raw, _SALT, b"slot", 32).hex()
    return slot, hkdf(raw, _SALT, b"key", 32)


def auth_of(raw: bytes) -> str:
    """The credential a request to the code's slot carries (64 hex): from a
    label of its own, so neither the slot nor the key says anything of it,
    and the site keeps only its SHA-256."""
    return hkdf(raw, _SALT, b"auth", 32).hex()


# -- a snapshot, sealed -----------------------------------------------------------

def empty_doc() -> dict[str, Any]:
    return {"v": FORMAT, "c": {}}


#: The copy's counter: one more on every upload, sealed with the rest, so
#: an earlier copy handed back is told from the latest. An entry in a
#: category of its own that no computer applies - an older app keeps it
#: as it keeps any entry (its merge takes the higher) without counting.
_META = "~"
_COUNTER = "n"
#: When the copy was put there, in the same category: sealed with the rest,
#: so the site cannot make an old copy look new (saved_at).
_SAVED = "s"
#: A time no copy was made before (2020): a counter or a newcomer's 0 is
#: no time.
_EPOCH = 1_577_836_800
#: A computer that joins - or joins again after a restore - and has no
#: memory of the newest copy is asked before it takes one older than this
#: (round_trip's *stale_ok*): another computer may have a newer one, and
#: the site could hand back an earlier copy it cannot tell.
STALE_DAYS = 30
#: A copy unchanged this long is put back by the next round all the same,
#: so its time says when a computer last synced, not only last changed.
REFRESH_DAYS = 7


def counter(doc: dict[str, Any]) -> int:
    e = (doc["c"].get(_META) or {}).get(_COUNTER)
    if not isinstance(e, dict) or not isinstance(e.get("v"), int):
        return 0
    return max(0, int(e["v"]))


def _saved_stamp(doc: dict[str, Any]) -> int:
    e = (doc["c"].get(_META) or {}).get(_SAVED)
    if not isinstance(e, dict) or not isinstance(e.get("v"), int) or e["v"] < _EPOCH:
        return 0
    return int(e["v"])


def saved_at(doc: dict[str, Any]) -> int:
    """When the copy *doc* was last put there, as far as it says itself:
    its own stamp (a copy an app up to 1.6.10 made has none) or the newest
    time of an entry in it, whichever is later - seconds since the epoch, 0
    when it tells no time. Everything it reads is sealed: the site can hand
    back an old copy, never make one look newer."""
    newest = _saved_stamp(doc)
    for cat, entries in doc["c"].items():
        if cat == _META:
            continue
        for e in entries.values():
            t = e.get("t") if isinstance(e, dict) else None
            if isinstance(t, int) and t > newest:
                newest = t
    return newest if newest >= _EPOCH else 0


def age_days(saved: int, now: int | None = None) -> int:
    """Whole days since *saved* (saved_at), 0 for none or a time ahead."""
    if saved <= 0:
        return 0
    now = int(time.time()) if now is None else now
    return max(0, (now - saved) // 86400)


def is_stale(saved: int, now: int | None = None) -> bool:
    """Whether a copy saved at *saved* is older than STALE_DAYS."""
    return saved > 0 and age_days(saved, now) > STALE_DAYS


def _counted(doc: dict[str, Any], n: int, saved: int = 0) -> dict[str, Any]:
    """*doc* with the counter *n* - and, with *saved*, the time it is put
    there (its categories copied, so a shared one is not changed)."""
    out = _copy(doc)
    meta = dict(out["c"].get(_META) or {}, **{_COUNTER: {"t": n, "v": n}})
    if saved >= _EPOCH:
        meta[_SAVED] = {"t": saved, "v": saved}
    out["c"][_META] = meta
    return out


def _canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)


def seal(key: bytes, doc: dict[str, Any]) -> bytes:
    """The snapshot as the site keeps it: a format byte, a random nonce and
    the compressed JSON, encrypted and authenticated."""
    plain = zlib.compress(_canon(doc).encode("utf-8"), 6)
    nonce = secrets.token_bytes(12)
    head = bytes([FORMAT])
    return head + nonce + aead.encrypt(key, nonce, plain, _AAD + head)


def unseal(key: bytes, blob: bytes) -> dict[str, Any]:
    if not blob:
        raise SyncError("read")
    if blob[0] > FORMAT:
        raise SyncError("newer")
    if blob[0] != FORMAT or len(blob) < 1 + 12 + 16:
        raise SyncError("read")
    try:
        plain = aead.decrypt(key, blob[1:13], blob[13:], _AAD + blob[:1])
        inflate = zlib.decompressobj()
        text = inflate.decompress(plain, _MAX_PLAIN)
        if inflate.unconsumed_tail:
            raise ValueError("too big")
        doc = safe_json.loads(text.decode("utf-8"))
    except (ValueError, RecursionError, zlib.error, UnicodeDecodeError) as e:
        raise SyncError("read") from e
    if not isinstance(doc, dict) or not isinstance(doc.get("c"), dict):
        raise SyncError("read")
    # The layout's number as another computer wrote it: one that is no
    # number ("x", 1e400, a list) is no copy this app wrote - int() of it
    # raised (tests/test_fuzz_readers.py).
    try:
        version = int(doc.get("v") or 0)
    except (TypeError, ValueError, OverflowError):
        raise SyncError("read") from None
    if version > FORMAT:
        raise SyncError("newer")
    clean = empty_doc()
    for cat, entries in doc["c"].items():
        if isinstance(entries, dict):
            clean["c"][str(cat)] = {
                str(k): e for k, e in entries.items()
                if isinstance(e, dict) and isinstance(e.get("t"), int)
                and ("v" in e or e.get("d") == 1)}
    return clean


# -- which settings go ------------------------------------------------------------

#: Settings that sync: how the app looks and plays, never this computer's.
SETTINGS_ALLOW = frozenset({
    "language",
    "theme", "accent", "accent_custom", "theme_follow_system", "theme_light",
    "corner_style", "ui_scale", "view_density", "view_grid", "sort_order", "category_order", "category_flags",
    "tv_density",
    # How big TV and Movies / Series draw what they show (core/view_size.py).
    "tv_size", "poster_size",
    "start_place", "popular_movies", "popular_series", "follow_notify",
    # The Movies place's grid or list (ui/mw_place_films.py), and Home's
    # favourite folders' (ui/mw_mitt.py).
    "films_view", "mitt_folders_view",
    # What the places show (core/places.py), each profile its own.
    "places_hidden", "places_folded", "just_the_list",
    "place_row_tv_recent", "place_row_films_continue", "place_row_series_continue",
    "place_row_local_continue", "place_row_music_stations", "place_row_radio_favs",
    "place_row_rec_now",
    "place_row_tv_favs", "place_row_films_favs", "place_row_series_favs",
    # The favourites' folders in the person's order (core/fav_look.py): their
    # names alone. A setting, not a favourites entry - an older app that does
    # not know it leaves it alone instead of taking it for one removed.
    "fav_folder_order",
    # Which places' ★ Favourites are folded away in the categories.
    "fav_cat_folded",
    "stream_format", "cache_secs", "autoplay_preview", "autoplay_next_episode",
    "nextup_lead_secs", "skip_intro_show", "seek_step", "auto_reconnect_live",
    "hide_upcoming_prompt",
    "live_rewind_minutes",
    "audio_lang", "sub_mode", "sub_lang", "sub_lang2", "sub_live", "sub_scale", "sub_color",
    "sub_background", "aspect_mode", "video_deinterlace", "video_sharpen",
    "video_tonemapping",
    "epg_upcoming_count", "epg_delay_min", "replay_delay_min", "guide_now_line",
    "guide_genre_colours",
    "mv_frameless", "mv_on_top", "mv_remember_geo", "mv_stop_docked",
    "mv_new_unmuted", "mv_conflict_mode", "mv_autohide_secs", "mv_seek_step_min",
    "mv_cells", "mv_sets",
    "metadata_source", "tvmaze_series", "detail_cast", "music_art_online", "check_updates", "radio_report_clicks",
    # One's own music (ui/mw_now_playing.py): its even loudness, the cover and words.
    "music_replaygain", "music_cover",
    # Music beside a video or one at a time (ui/mw_side_music.py).
    "sound_beside_video", "music_with_video",
    # Under this system's name, between computers of one system (entry_of).
    shortcut_keys.SETTING,
})
#: Families of settings that sync: the sidebar's colours.
#: (Not the old editor's "shortcut/<platform>/<action>": moved into
#: keyboard_shortcuts at the first start since 1.5.0, and one left in a file
#: is another system's.)
SETTINGS_ALLOW_PREFIX = ("nav_color_", "nav_bg_")
#: Never, whatever the lists above say: what belongs to this computer, a
#: secret, or the sync itself.
SETTINGS_DENY = frozenset({
    "rec_auto_showing", "rec_auto_source", "rec_auto_archive",
    "window_geometry", "splitter_state", "docked_video_height",
    "mv_geometry", "popout_geometry", "recordings_dir", "local_dirs",
    "local_open_dir", "music_lists", "music_stars", "playlists", "active_playlist", "server", "username",
    "password", "parental_pin_hash", "parental_salt", "hwdec_mode", "hwdec_suggested", "mac_picture", "hdr_screen", "volume",
    "volume_music", "volume_radio",
    "live_rewind_space_gb", "cast_pause_gb", "recording_jobs", "cast_devices",
    "cast_speakers",
    "cast_last_device",
    # Cast to this computer (ui/mw_cast_rx.py): this computer's to turn on,
    # its own name and id, and the devices at its home let in.
    "cast_receiver", "cast_receiver_name", "cast_receiver_uuid", "cast_receiver_allowed",
    "tmdb_api_key", "os_api_key", "os_username", "os_password",
    "feedback_tickets", "force_x11", "desktop_entry", "mpris",
    # The viewing statistics stay on the computer that counted them; the
    # recordings still to save as MP4 are this computer's files.
    "viewing_stats", "rec_mp4_pending",
    # Mine's queue order: Watch later itself does not sync (the cache file),
    # so neither does the order of it - nor the favourites' folders' order,
    # as the favourites do not.
    "watch_later_order", "mitt_folder_order",
    # The sound output chosen: another computer has other devices.
    "audio_device",
    # The speech model subtitles are made with: one this computer has
    # downloaded (core/whisper.py).
    "whisper_model",
    # Local XMLTV paths and the decision to read them belong here.
    "epg_local_files",
    # Whether this computer wakes itself for a recording, and the wake it
    # set (core/rec_wake.py).
    "rec_wake", "rec_wake_set",
    # The home server's API: its id and paired devices are that computer's
    # alone (named here as well as under "nerd_", which may change).
    "nerd_server_id", "nerd_server_devices", "nerd_server_devices_rec",
    "nerd_server_remote", "nerd_server_find", "nerd_server_remote_port",
    "nerd_server_remote_router", "nerd_server_remote_router_kept",
    # The device slots it wrote at the meeting point (services/meet_keeper.py).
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
    # UDN (services/server_dlna.KEYS) - this computer's own yes, its own id.
    "nerd_server_dlna",
    "nerd_server_dlna_uuid",
    # Whether the server starts with this computer: what the desktop's
    # Background portal said here (core/server_autostart.py) - another
    # computer's desktop never said it.
    "nerd_server_autostart",
    # Which paired device opened this server's tuner over its API
    # (services/server_settings.py): a device of this server's alone - and
    # that a backup put back opened it (core/backup._DOOR_RESTORED).
    "nerd_server_open_by", "nerd_server_open_restored",
    # The home server this computer paired with (core/server_link.py): its
    # token and pin are this computer's device's alone.
    "home_server", "home_server_token", "home_server_sources", "home_server_record",
    "home_server_one_conn", "home_server_watch", "home_server_rec_now",
    # What wakes it (core/server_wake.py): learnt at home by this computer.
    "home_server_wake",
    # Who a profile is on that server (core/server_viewer.py): this
    # computer's device's choice there.
    "home_server_viewer",
})
# Simkl's sign-in like Trakt's, ListenBrainz's token too; a Kodi's login,
# and Discord's status, are this computer's.
# Downloads (core/downloads.py): this computer's files, queue and folder.
# Whether this computer asked for a review and one went (core/review_ask.py).
SETTINGS_DENY_PREFIX = ("sync_", "trakt_", "simkl_", "listenbrainz_", "kodi_", "discord_",
                        "downloads_", "sd_", "review_",
                        "nerd_", "selfupdate_", "update_",
                        "donate_", "feedback_", "parental_", "resume_positions",
                        "favorites", "movie_favorites", "series_favorites",
                        "history", "category_overrides", "channel_overrides",
                        "followed_series", "ts_broken/", "ts_depth/", "sort::")
_DENY_PARTS = ("geometry", "splitter", "_dir", "path", "token", "password",
               "secret", "private")


#: A household's profile in the settings category: "profile/<id>".
PROFILE_ENTRY = "profile/"


def syncable(key: str) -> bool:
    """Whether settings key *key*, as this computer keeps it, syncs."""
    key = str(key)
    if key.startswith(PROFILE_ENTRY):
        return len(key) > len(PROFILE_ENTRY)
    own = _profiles.split_key(key)
    if own is not None:
        # Another profile's own setting: as the first profile's would.
        return _profiles.is_own(own[1]) and syncable(own[1])
    if key in SETTINGS_DENY or key.startswith(SETTINGS_DENY_PREFIX):
        return False
    if any(part in key.lower() for part in _DENY_PARTS):
        return False
    return key in SETTINGS_ALLOW or key.startswith(SETTINGS_ALLOW_PREFIX)


# -- keyboard shortcuts, per system ----------------------------------------------

#: In a State's *seen*: this computer has synced its keyboard shortcuts. One
#: that synced before 1.6.1 never sent them, and its first round with them
#: is a newcomer's for them (newcomer()).
SEEN_SHORTCUTS = "settings:" + shortcut_keys.SETTING


def system_of(platform: str = sys.platform) -> str:
    """The operating system as an entry names it: macos, windows, linux, or
    another's own name (freebsd)."""
    if platform == "darwin":
        return "macos"
    if platform.startswith(("win32", "cygwin", "msys")):
        return "windows"
    if platform.startswith("linux"):
        return "linux"
    return platform.rstrip("0123456789") or "other"


def is_shortcuts(key: str) -> bool:
    """Whether settings key *key* (a profile's too) holds keyboard shortcuts."""
    own = _profiles.split_key(key)
    return (own[1] if own is not None else str(key)) == shortcut_keys.SETTING


def entry_of(key: str, platform: str = sys.platform) -> str:
    """The id a setting syncs under: its own name, the shortcuts' with this
    system's ("keyboard_shortcuts@macos")."""
    key = str(key)
    return f"{key}@{system_of(platform)}" if is_shortcuts(key) else key


def setting_of(ident: str, platform: str = sys.platform) -> str | None:
    """The setting a settings entry is here - or None for one this computer
    leaves as it is: what does not sync, another system's shortcuts, and
    shortcuts that name no system (no version sent them; which system they
    were for cannot be told, and applied on another they would be wrong)."""
    ident = str(ident)
    base, at, system = ident.rpartition("@")
    if at and is_shortcuts(base):
        return base if system == system_of(platform) and syncable(base) else None
    if is_shortcuts(ident):
        return None
    return ident if syncable(ident) else None


def newcomer(seen: Collection[str] | None, there: dict[str, Any],
             platform: str = sys.platform) -> set[str]:
    """This system's shortcut entries in *there* (the copy on the site, or
    this computer's own of it) while this computer has not synced its
    shortcuts yet (*seen*: State.seen; None counts as synced): its own then
    lose to what is there, as a joining computer's do, and none it lacks
    counts as removed. Without this the first round after the update
    overrode the other computers' keys with its own at the time now - or
    removed them, with no keys of its own."""
    if seen is None or SEEN_SHORTCUTS in seen:
        return set()
    entries = there.get("c", {}).get("settings") or {}
    return {ident for ident in entries
            if (key := setting_of(ident, platform)) is not None and is_shortcuts(key)}


def seen_after(cats: Collection[str], applied: Applied) -> set[str]:
    """What a round synced here, for State.seen: its categories but one
    changed meanwhile (the next round takes it), and with the settings this
    system's shortcuts."""
    done = set(cats) - applied.skipped
    return done | {SEEN_SHORTCUTS} if "settings" in done else done


def _scalar(value: Any) -> str | None:
    """A setting as the text the ini file keeps (what reads back after a
    restart), or None for what is not a plain value."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return f"{value:g}" if isinstance(value, float) else str(value)
    if isinstance(value, str):
        return value
    return None


# -- what this computer has ---------------------------------------------------------

_FAV_KINDS = (("chan", "favorites", "stream_id"),
              ("movie", "movie_favorites", "stream_id"),
              ("series", "series_favorites", "series_id"))
#: Favourites of no source - radio stations, web streams (YouTube, Twitch):
#: under GLOBAL_FP instead of a source's fingerprint, the key without a
#: source's id.
GLOBAL_FP = "*"
_GLOBAL_FAV_KINDS = (("radio", "radio_favorites", "stationuuid"),
                     ("web", "web_favorites", "url"))
#: History of these kinds stays here: a file or a recording of this computer.
_LOCAL_KINDS = ("local", "recording")
_RESUME_GROUPS = ("vod:", "episode:")


def tag(fp: str, profile: str = "") -> str:
    """A source's fingerprint (or GLOBAL_FP) for *profile*: as it is for
    the first profile, "<fp>@<profile>" for the others."""
    return f"{fp}@{profile}" if profile else fp


def source_fp(p: dict) -> str:
    """The same playlist on another computer, whatever its id there: its
    kind, address, user name and MAC."""
    ident = [str(p.get("kind") or "xtream"),
             str(p.get("server") or "").strip().rstrip("/").lower(),
             str(p.get("username") or "").strip(),
             str(p.get("mac") or "").strip().upper()]
    return hashlib.sha256(_canon(ident).encode("utf-8")).hexdigest()[:20]


def _eid(*parts: Any) -> str:
    return json.dumps([str(p) for p in parts], ensure_ascii=False)


#: The sources' entry that keeps the playlists' order (a list of their ids).
_ORDER = _eid("o")


def _parts(ident: str) -> list[str]:
    try:
        got = json.loads(ident)
    except ValueError:
        return []
    return [str(x) for x in got] if isinstance(got, list) else []


def _json(value: Any, empty: Any) -> Any:
    try:
        got = json.loads(value or "")
    except (TypeError, ValueError):
        return empty
    return got if isinstance(got, type(empty)) else empty


@dataclass
class Context:
    """Where this computer keeps what syncs: the shared settings, the resume
    positions' file, and the playlists (a PlaylistStore, or None). With
    profiles, *settings* and *resume_settings* are the first profile's
    (core/profiles.MAIN_ID); *others* the other profiles' (id, settings,
    resume settings); *registry* the household's profiles."""
    settings: Any
    resume_settings: Any = None
    playlists: Any = None
    others: list[tuple[str, Any, Any]] = field(default_factory=list)
    registry: Any = None
    #: (settings, resume settings) of a profile by its id: for one that a
    #: round brings (its own arrive in the same round).
    pin: Any = None
    #: This computer's system (sys.platform): whose keyboard shortcuts.
    platform: str = sys.platform
    #: What the copy has of a playlist's connection settings that waits for
    #: the person, by the playlist's id here (State.held: the state's own
    #: mapping, so what a round holds back is kept with it).
    held: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: A computer of the household alone (``dopeiptv --server``): its
    #: settings are the household's, read as they are stored - a profile's
    #: own is never collected, put in place or taken out by it (profile_part).
    household: bool = False
    #: Where a profile's followed series are kept, by its id (None: not here).
    follows: Callable[[str], Any] | None = None

    def refresh_others(self) -> None:
        """The other profiles as the registry has them now."""
        reg, pin = self.registry, self.pin
        if reg is None or pin is None:
            return
        self.others = [(p.id, *pin(p.id)) for p in reg.profiles()
                       if p.id != _profiles.MAIN_ID]

    def views(self) -> list[tuple[str, Any, Any]]:
        """(profile, settings, resume settings) of every profile; "" for
        the first."""
        return [("", self.settings, self.resume_settings)] + list(self.others)

    def places(self) -> dict[str, tuple[str, Any, Any]]:
        """Every source's fingerprint, and GLOBAL_FP, of every profile (as
        tag() makes them) -> (playlist id or GLOBAL_FP, settings, resume
        settings)."""
        out: dict[str, tuple[str, Any, Any]] = {}
        fps = self.fps()
        for label, st, rs in self.views():
            for fp, pid in fps.items():
                out[tag(fp, label)] = (pid, st, rs)
            out[tag(GLOBAL_FP, label)] = (GLOBAL_FP, st, rs)
        return out

    def profile_ids(self) -> set[str]:
        reg = self.registry
        return {p.id for p in reg.profiles()} if reg is not None else set()

    def sources(self) -> list[dict]:
        store = self.playlists
        return [p for p in (store.items if store is not None else [])
                if isinstance(p, dict) and p.get("id")]

    def fps(self) -> dict[str, str]:
        """Fingerprint -> playlist id, the first of two that are the same."""
        out: dict[str, str] = {}
        for p in self.sources():
            out.setdefault(source_fp(p), str(p["id"]))
        return out


@dataclass
class Snapshot:
    """What syncs, as this computer has it now: per category, entry id ->
    value. *fps*: this computer's playlists by fingerprint."""
    values: dict[str, dict[str, Any]] = field(default_factory=dict)
    fps: dict[str, str] = field(default_factory=dict)
    #: The profiles this computer has (their own settings are in domain).
    profiles: set[str] = field(default_factory=set)
    #: This computer's system (Context.platform).
    platform: str = sys.platform
    #: The sources (as tag() names them) whose history list is full here:
    #: a title older than the oldest one kept fell off its end, and was not
    #: removed (stamp()).
    capped: set[str] = field(default_factory=set)
    #: Context.household's: a profile's settings are never this computer's.
    household: bool = False
    #: Every playlist's id here (*fps* names the first of two that are the
    #: same).
    pids: set[str] = field(default_factory=set)

    def scopes(self, cat: str) -> dict[str, str]:
        """The parts of *cat* that are this computer's to change, each with
        what it is kept under here: a source's favorites or history (its
        tag -> the playlist's id - added again it is another one), and every
        setting it syncs, set or not."""
        if cat in _BY_SOURCE:
            return dict(self.fps)
        if cat != "settings":
            return {}
        names = {n for n in SETTINGS_ALLOW if syncable(n)} | set(SETTINGS_ALLOW_PREFIX)
        out = {n: "" for n in names if not _profiles.is_own(n)}
        if not self.household:
            own = [n for n in names if _profiles.is_own(n)]
            out.update((n, "") for n in own)
            for pid in self.profiles:
                out[PROFILE_ENTRY + pid] = ""
                if pid != _profiles.MAIN_ID:
                    out.update((f"{pid}/{n}", "") for n in own)
        return out


def profile_part(ident: str) -> bool:
    """Whether settings entry *ident* is a profile's: the household's list
    of profiles ("profile/<id>"), or a profile's own setting - the first
    profile's under its plain name, another's under "profiles/<id>/"."""
    ident = str(ident)
    return (ident.startswith(PROFILE_ENTRY) or _profiles.split_key(ident) is not None
            or _profiles.is_own(ident))


def _scope_of(cat: str, ident: str) -> str:
    """The part of *cat* (Snapshot.scopes) entry *ident* is in; "" for the
    sources, which are all one."""
    if cat in _BY_SOURCE:
        return (_parts(ident) or [""])[0]
    if cat != "settings" or ident.startswith(PROFILE_ENTRY):
        return ident if cat == "settings" else ""
    base, at, _system = ident.rpartition("@")
    key = base if at and is_shortcuts(base) else ident
    own = _profiles.split_key(key)
    name = own[1] if own is not None else key
    name = next((f for f in SETTINGS_ALLOW_PREFIX if name.startswith(f)), name)
    return f"{own[0]}/{name}" if own is not None else name


def _mark(value: Any) -> str:
    """A value as State.had keeps it: enough to see that it changed."""
    return hashlib.sha256(_canon(value).encode("utf-8", "replace")).hexdigest()[:12]


def _collect_settings(ctx: Context) -> dict[str, Any]:
    out: dict[str, Any] = {}
    settings = ctx.settings
    for key in settings.allKeys():
        if ctx.household and profile_part(key):
            continue            # left behind by an older start, or a profile's
        if syncable(key):
            value = _scalar(settings.value(key))
            if value is not None:
                out[entry_of(key, ctx.platform)] = value
    for label, view, _rs in ctx.others:
        for key in view.allKeys():
            if _profiles.is_own(key) and syncable(key):
                value = _scalar(view.value(key))
                if value is not None:
                    out[entry_of(f"{_profiles.ROOT}/{label}/{key}", ctx.platform)] = value
    reg = ctx.registry
    for p in (reg.profiles() if reg is not None else []):
        out[PROFILE_ENTRY + p.id] = _canon(
            {"name": p.name, "colour": p.colour, "emoji": p.emoji, "kids": p.kids})
    return out


def _collect_store(out: dict[str, Any], settings: Any, fp: str, kind: str,
                   key: str, id_key: str) -> None:
    store = FavoriteStore(settings, key, id_key)
    for group, items in store.groups.items():
        out[_eid(fp, kind, "g", group)] = 1
        order = []
        for item in items:
            ident = item.get(id_key)
            if ident is None or ident == "":
                continue
            out[_eid(fp, kind, "i", group, ident)] = item
            order.append(str(ident))
        if len(order) > 1:
            out[_eid(fp, kind, "o", group)] = order
    colours = _json(settings.value(f"{key}_colors"), {})
    for group, colour in colours.items():
        if isinstance(colour, dict) and any(colour.values()):
            out[_eid(fp, kind, "c", group)] = colour


def _collect_favorites(ctx: Context, fps: dict[str, str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for label, settings, _rs in ctx.views():
        for fp, pid in fps.items():
            for kind, prefix, id_key in _FAV_KINDS:
                _collect_store(out, settings, tag(fp, label), kind, f"{prefix}_{pid}", id_key)
        for kind, key, id_key in _GLOBAL_FAV_KINDS:
            _collect_store(out, settings, tag(GLOBAL_FP, label), kind, key, id_key)
    return out


@functools.lru_cache(maxsize=32)
def _followed_ids(text: str) -> tuple[str, ...]:
    """The series followed, of a store's text: asked every few seconds for
    the same one (digest())."""
    return tuple(sorted(k for k, v in _json(text, {}).items()
                        if k and isinstance(v, dict) and isinstance(v.get("snap"), dict)))


def _follow_views(ctx: Context) -> list[tuple[str, Any]]:
    """(profile, where its followed series are kept); "" for the first."""
    if ctx.follows is None:
        return []
    return [(label, ctx.follows(label or _profiles.MAIN_ID)) for label, _st, _rs in ctx.views()]


def _collect_follows(ctx: Context, fps: dict[str, str]) -> dict[str, Any]:
    return {_eid(tag(fp, label), "series", sid): 1
            for label, store in _follow_views(ctx) for fp, pid in fps.items()
            for sid in _followed_ids(str(store.value(f"followed_series_{pid}", "") or ""))}


def _collect_history(ctx: Context, fps: dict[str, str],
                     capped: set[str] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for label, settings, resume in ctx.views():
        for fp, pid in fps.items():
            at = tag(fp, label)
            rows = _json(settings.value(f"history_{pid}"), [])
            if capped is not None and len(rows) >= MAX_HISTORY:
                capped.add(at)
            for e in rows:
                if not isinstance(e, dict) or e.get("_kind") in _LOCAL_KINDS:
                    continue
                if e.get("_key") in (None, "") or not e.get("_kind"):
                    continue
                out[_eid(at, "h", e["_kind"], e["_key"])] = e
            if resume is not None:
                data = _json(resume.value(f"resume_positions_{pid}"), {})
                for rkey, v in data.items():
                    if str(rkey).startswith(_RESUME_GROUPS) and isinstance(v, dict):
                        out[_eid(at, "r", rkey)] = v
    return out


#: This computer's playlists kept in the copy under an id that is not
#: their own here (playlist id -> the copy's id): two computers that each
#: had a playlist of another provider under the legacy id "default".
K_SOURCE_IDS = "sync_source_ids"


class SourceIds:
    """A playlist's id here and the id the copy keeps it under: the same,
    but for one whose id another computer's playlist had already taken
    (_keep_own_sources). Kept beside the playlists (K_SOURCE_IDS)."""

    def __init__(self, store: Any) -> None:
        self.settings = getattr(store, "settings", None)
        mine = {str(p.get("id")) for p in getattr(store, "items", None) or []
                if isinstance(p, dict) and p.get("id")}
        raw = _json(self.settings.value(K_SOURCE_IDS) if self.settings is not None
                    else None, {})
        self.to_entry: dict[str, str] = (
            {str(k): str(v) for k, v in raw.items() if str(k) in mine and v}
            if isinstance(raw, dict) else {})
        self.to_local = {v: k for k, v in self.to_entry.items()}

    def entry_of(self, pid: str) -> str:
        return self.to_entry.get(pid, pid)

    def local_of(self, entry: str) -> str | None:
        """The playlist id here for the copy's *entry*: None when that is
        the id of a playlist here that the copy keeps under another."""
        if entry in self.to_local:
            return self.to_local[entry]
        return None if entry in self.to_entry else entry

    def set(self, pid: str, entry: str) -> None:
        if entry == pid:
            self.to_entry.pop(pid, None)
        else:
            self.to_entry[pid] = entry
        self._changed()

    def forget(self, pid: str) -> None:
        if self.to_entry.pop(pid, None) is not None:
            self._changed()

    def _changed(self) -> None:
        self.to_local = {v: k for k, v in self.to_entry.items()}
        if self.settings is not None:
            self.settings.setValue(K_SOURCE_IDS, json.dumps(self.to_entry, sort_keys=True))


# -- a playlist's connection settings: never taken unasked ---------------------------

#: With one of RISKY_SOURCE, what is one setting with it: the address a
#: trusted certificate is for, how a catch-up address is used, the choice
#: that puts an own DNS server in use. They wait and are taken together, so
#: a playlist never has half a setting (a DNS choice without its server
#: fails every lookup).
_HELD_WITH: dict[str, tuple[str, ...]] = {
    _PIN: (_PIN_FOR,), "catchup_template": ("catchup_mode",), "dns_url": ("dns",)}
#: Per setting, by its RISKY_SOURCE name: the options whose difference holds
#: it back, and the options that wait with it.
_UNITS: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = tuple(
    (key, (key, _PIN_FOR) if key == _PIN else (key,), (key, *_HELD_WITH.get(key, ())))
    for key in RISKY_SOURCE)
#: Every option that can wait.
HELD_KEYS = frozenset(k for _name, _why, keys in _UNITS for k in keys)
#: A companion's value that goes without saying beside its setting.
_IMPLIED = {"dns": "custom", "catchup_mode": "auto"}
#: In what waits for a playlist: the copy's has no options at all - not even
#: an empty set - so this computer's snapshot of it has none either.
_BARE = "~"
#: The most of one value that is shown (a copy can hold megabytes of it).
SHOWN_MAX = 2000
#: Rewrite rules longer than this are shown as they are stored, not read.
_RULES_MAX = 64 * 1024


def _options(p: Any) -> dict[str, Any]:
    """A playlist's options: a set of them, or none. Anything else under
    that name is none - a list of pairs reads as options where they are
    used (dict(options, ...)), and came past every check of a set."""
    o = p.get("options") if isinstance(p, dict) else None
    return o if isinstance(o, dict) else {}


def _plain(value: Any) -> str:
    """An option as it counts where it is used: its text without the space
    round it, "" for none (not there, empty, false)."""
    if not value:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)):
        return str(value)
    return _canon(value)


def hold_back(theirs: dict, mine: dict | None = None) -> tuple[dict, dict[str, Any]]:
    """The copy's playlist *theirs* as this computer takes it by itself, and
    what of it waits for the person (State.held's for it; empty for
    nothing). Of the settings that send a playlist's connections elsewhere
    (_UNITS), each one the copy has otherwise than *mine* - this computer's
    playlist, None for one new here - stays as it is here, and the copy's
    options for it wait (None: the copy has none). Everything else is
    *theirs*, as ever. An ``options`` that is no set of them is left out."""
    raw = theirs.get("options")
    there, here = _options(theirs), _options(mine)
    waits: dict[str, Any] = {}
    for _name, why, keys in _UNITS:
        if any(_plain(there.get(k)) != _plain(here.get(k)) for k in why):
            waits.update((k, there.get(k)) for k in keys)
    if not waits and (raw is None or isinstance(raw, dict)):
        return theirs, waits
    opts = dict(there)
    for k in waits:
        if k in here:
            opts[k] = here[k]
        else:
            opts.pop(k, None)
    taken = dict(theirs)
    if opts or isinstance(raw, dict):
        taken["options"] = opts
    else:
        taken.pop("options", None)
    if waits and not isinstance(raw, dict):
        waits[_BARE] = 1
    return taken, waits


def _with_held(p: dict, waits: dict[str, Any] | None) -> dict:
    """Playlist *p* with the copy's values in the options that wait
    (*waits*) - the playlist as the copy has it. It is what goes into this
    computer's snapshot, so that its own values for them are no change to
    send while the person has not answered; and what take_held() stores."""
    if not waits:
        return p
    opts = dict(_options(p))
    for k, v in waits.items():
        if k not in HELD_KEYS:
            continue
        if v is None:
            opts.pop(k, None)
        else:
            opts[k] = v
    out = dict(p)
    if opts or not waits.get(_BARE):
        out["options"] = opts
    else:
        out.pop("options", None)
    return out


def _values(waits: dict[str, Any]) -> str:
    """The options that wait, as one text to compare."""
    return _canon({k: v for k, v in waits.items() if k in HELD_KEYS})


def _still_waits(p: Any, waits: dict[str, Any]) -> list[str]:
    """The settings (their RISKY_SOURCE names) of *waits* that playlist *p*
    still has otherwise than the copy."""
    here = _options(p)
    return [name for name, why, _keys in _UNITS
            if name in waits and any(_plain(waits.get(k)) != _plain(here.get(k)) for k in why)]


def _put(store: Any, new: dict) -> None:
    """*new* in the place of the playlist with its id. A new dict, not this one changed:
    the playlist in use is held by what plays now, which goes on as it was
    until the next start."""
    store.replace(new)


def _hold(ctx: Context, pid: str, waits: dict[str, Any], out: Applied) -> None:
    """What the copy has for playlist *pid* that this computer did not take:
    kept in place of what waited for it before (a newer value from sync),
    or nothing left waiting. Only which settings is logged, never a value."""
    if not waits:
        ctx.held.pop(pid, None)
        return
    was = ctx.held.get(pid)
    ctx.held[pid] = waits
    if was is not None and _values(was) == _values(waits):
        return                      # the same ones as before: no news
    out.held.add(pid)
    log.info("sync: a playlist's connection settings were not taken from the copy - "
             "they wait for the person: %s",
             ", ".join(name for name, _why, _keys in _UNITS if name in waits))


def settle_held(store: Any, held: dict[str, dict[str, Any]]) -> bool:
    """What waits for nothing any more, forgotten: a playlist's that is gone
    from this computer, and values this computer now has itself. True when
    anything went."""
    went = False
    for pid in list(held):
        p = store.get(pid) if store is not None else None
        if not isinstance(p, dict) or not _still_waits(p, held[pid]):
            del held[pid]
            went = True
    return went


@dataclass
class HeldChange:
    """What the copy has of one playlist's connection settings that this
    computer has not taken. *rows*: per setting (its RISKY_SOURCE name) how
    it is here and how the copy has it, as text for the person ("" for
    none; never to be read as markup). *waits*: what it was made from, so an
    answer is about what was looked at."""
    pid: str
    name: str
    rows: list[tuple[str, str, str]] = field(default_factory=list)
    waits: dict[str, Any] = field(default_factory=dict)

    @property
    def settings(self) -> list[str]:
        return [name for name, _here, _there in self.rows]


def _cut(text: str, most: int = SHOWN_MAX) -> str:
    return text if len(text) <= most else text[:most - 1] + "…"


def _text(value: Any) -> str:
    return _plain(value) if not isinstance(value, str) else value.strip()


def _rules_text(value: Any) -> str:
    """Rewrite rules as lines, "find  →  replace" (a regular expression
    marked as its editor marks one); what does not read as rules as it is
    stored."""
    if isinstance(value, str) and len(value) > _RULES_MAX:
        return _text(value)
    from . import url_rewrite
    try:
        rules = url_rewrite.parse(value)
    except (RecursionError, ValueError, TypeError):
        rules = []
    if not rules:
        return _text(value)
    return "\n".join(f"{r.find}  →  {r.replace}" + ("  (.*)" if r.regex else "")
                     for r in rules)


def _shown(name: str, values: dict[str, Any]) -> str:
    """One setting's options (*values*) as text to read: "" for none, cut at
    SHOWN_MAX."""
    if name == "rewrite":
        return _cut(_rules_text(values.get(name)))
    if name == _PIN:
        from .cert_pin import normal, pretty
        fp = normal(_text(values.get(name)))
        return _cut(" · ".join(x for x in (_text(values.get(_PIN_FOR)),
                                           pretty(fp) if fp else _text(values.get(name))) if x))
    parts = [_text(values.get(name))]
    parts += [x for k in _HELD_WITH.get(name, ())
              if (x := _text(values.get(k))) and x != _IMPLIED.get(k)]
    return _cut(" · ".join(x for x in parts if x))


def held_changes(store: Any, held: dict[str, dict[str, Any]]) -> list[HeldChange]:
    """What waits (*held*), per playlist of *store* in their order, for the
    window to ask about: only the settings this computer still has
    otherwise than the copy."""
    out: list[HeldChange] = []
    for p in (getattr(store, "items", None) or []):
        if not isinstance(p, dict):
            continue
        pid = str(p.get("id") or "")
        waits = held.get(pid)
        if not pid or not waits:
            continue
        here, still = _options(p), _still_waits(p, waits)
        rows = [(name, _shown(name, {k: here.get(k) for k in keys}),
                 _shown(name, {k: waits.get(k) for k in keys}))
                for name, _why, keys in _UNITS if name in still]
        if rows:
            name = p.get("name") if isinstance(p.get("name"), str) else ""
            server = p.get("server") if isinstance(p.get("server"), str) else ""
            out.append(HeldChange(pid, _cut(" ".join((name or server or "?").split()), 60),
                                  rows, dict(waits)))
    return out


def _looked_at(held: dict[str, dict[str, Any]], changes: list[HeldChange]) -> list[str]:
    """The playlists of *changes* whose waiting values are still the ones
    that were looked at (a round can bring newer ones meanwhile: those wait
    on, to be looked at first)."""
    return [c.pid for c in changes
            if c.pid in held and _values(held[c.pid]) == _values(c.waits)]


def take_held(store: Any, held: dict[str, dict[str, Any]],
              changes: list[HeldChange]) -> set[str]:
    """The person's "apply": what waits for the playlists of *changes* -
    exactly what was looked at - put in their options as the copy has it,
    stored the way a round stores a playlist, and no longer waiting.
    Returns the playlists (their ids) changed."""
    done: set[str] = set()
    for pid in _looked_at(held, changes):
        waits = held.pop(pid)
        p = store.get(pid) if store is not None else None
        if not isinstance(p, dict):
            continue
        _put(store, _with_held(p, waits))
        done.add(pid)
    if done:
        log.info("sync: connection settings from the copy taken for %d playlist(s), "
                 "as the person said", len(done))
    return done


def drop_held(held: dict[str, dict[str, Any]], changes: list[HeldChange]) -> set[str]:
    """The person's "keep mine": what waits for the playlists of *changes*
    forgotten. This computer's own values are then what its snapshot has -
    the newer change, sent with the next round. Returns the playlists."""
    done = set(_looked_at(held, changes))
    for pid in done:
        del held[pid]
    if done:
        log.info("sync: connection settings from the copy left for %d playlist(s) - "
                 "this computer's are kept", len(done))
    return done


def keep_own(held: dict[str, dict[str, Any]],
             changes: list[HeldChange]) -> tuple[set[str], set[str]]:
    """The person's "keep mine" on a computer that may have none of its own
    (``dopeiptv --sync-review`` on a server): of what waits for the
    playlists of *changes* - exactly what was looked at -, each setting this
    computer has a value of its own for is forgotten, so that value is what
    its snapshot has and goes to the others with the next round, as
    drop_held does; one it has no value of its own for keeps waiting -
    forgotten, its lack would be the newer change and take the setting away
    from every computer (a server that joined came without them, hold_back).
    Returns (the playlists nothing waits for any more, the settings - their
    RISKY_SOURCE names - that wait on)."""
    gone: set[str] = set()
    still: set[str] = set()
    looked = set(_looked_at(held, changes))
    for c in changes:
        if c.pid not in looked:
            continue
        waits = dict(held[c.pid])
        for name, here, _there in c.rows:
            if not here:
                still.add(name)
                continue
            for _name, _why, keys in _UNITS:
                if _name == name:
                    for k in keys:
                        waits.pop(k, None)
        if any(k in HELD_KEYS for k in waits):
            held[c.pid] = waits
        else:
            del held[c.pid]
            gone.add(c.pid)
    if looked:
        log.info("sync: connection settings from the copy left for %d playlist(s) - this "
                 "computer's own kept%s", len(looked),
                 f"; {', '.join(sorted(still))} wait on: it has none of its own" if still else "")
    return gone, still


def _collect_sources(ctx: Context) -> dict[str, Any]:
    out: dict[str, Any] = {}
    ids = SourceIds(ctx.playlists)
    srcs = ctx.sources()
    for p in srcs:
        pid = str(p["id"])
        e = ids.entry_of(pid)
        out[_eid("s", e)] = dict(_with_held(p, ctx.held.get(pid)), id=e)
    out[_eid("o")] = [ids.entry_of(str(p["id"])) for p in srcs]
    return out


def collect(ctx: Context, cats: tuple[str, ...] | list[str]) -> Snapshot:
    """What syncs of *cats*, read from the settings (the window's thread)."""
    fps = ctx.fps()
    snap = Snapshot(fps={k: v[0] for k, v in ctx.places().items()},
                    profiles=ctx.profile_ids(), platform=ctx.platform,
                    household=ctx.household, pids={str(p["id"]) for p in ctx.sources()})
    if "settings" in cats:
        snap.values["settings"] = _collect_settings(ctx)
    if "favorites" in cats:
        snap.values["favorites"] = _collect_favorites(ctx, fps)
    if FOLLOWS in cats and ctx.follows is not None:
        snap.values[FOLLOWS] = _collect_follows(ctx, fps)
    if "history" in cats:
        snap.values["history"] = _collect_history(ctx, fps, snap.capped)
    if "sources" in cats and ctx.playlists is not None:
        snap.values["sources"] = _collect_sources(ctx)
    return snap


def digest(ctx: Context, cats: tuple[str, ...] | list[str]) -> str:
    """A cheap fingerprint of what *cats* would collect: the stored texts
    as they are, nothing parsed - asked every few seconds to see a change."""
    h = hashlib.sha1(",".join(sorted(cats)).encode())
    st = ctx.settings

    def take(store: Any, key: str) -> None:
        value = store.value(key)
        h.update(key.encode("utf-8", "replace") + b"\0"
                 + str(value).encode("utf-8", "replace") + b"\1")

    if "settings" in cats:
        for key in sorted(k for k in st.allKeys() if syncable(k)):
            take(st, key)
        for label, view, _rs in ctx.others:
            h.update(label.encode("utf-8", "replace") + b"\2")
            for key in sorted(k for k in view.allKeys()
                              if _profiles.is_own(k) and syncable(k)):
                take(view, key)
        if ctx.registry is not None:
            take(_profiles.raw(st), _profiles.K_LIST)
    pids = [str(p["id"]) for p in ctx.sources()]
    if "sources" in cats:
        take(st, "playlists")
        store = getattr(ctx.playlists, "settings", None)
        if store is not None:
            take(store, K_SOURCE_IDS)
        if ctx.held:
            # A snapshot has the copy's values where one waits (_with_held).
            h.update(_canon(ctx.held).encode("utf-8", "replace") + b"\4")
    for label, view, resume in ctx.views():
        h.update(label.encode("utf-8", "replace") + b"\3")
        if "favorites" in cats:
            for _kind, key, _id in _GLOBAL_FAV_KINDS:
                take(view, key)
                take(view, f"{key}_colors")
        for pid in pids:
            if "favorites" in cats:
                for _kind, prefix, _id in _FAV_KINDS:
                    take(view, f"{prefix}_{pid}")
                    take(view, f"{prefix}_{pid}_colors")
            if "history" in cats:
                take(view, f"history_{pid}")
                if resume is not None:
                    take(resume, f"resume_positions_{pid}")
    if FOLLOWS in cats:
        # Which, not their whole text: that changes as the provider is asked.
        for label, store in _follow_views(ctx):
            for pid in pids:
                ids = _followed_ids(str(store.value(f"followed_series_{pid}", "") or ""))
                h.update(_canon([label, pid, *ids]).encode("utf-8", "replace") + b"\5")
    return h.hexdigest()


# -- times, merging -------------------------------------------------------------------

def _iso_time(text: Any) -> int:
    try:
        return int(datetime.fromisoformat(str(text)).timestamp())
    except (TypeError, ValueError, OverflowError, OSError):
        return 0


def _own_time(ident: str, value: Any) -> int:
    """A history entry's own time: when it was watched."""
    parts = _parts(ident)
    if len(parts) > 1 and parts[1] == "r":
        try:
            return int(value.get("ts") or 0)
        except (TypeError, ValueError, AttributeError):
            return 0
    return _iso_time(value.get("_watched_at") if isinstance(value, dict) else None)


def _in_domain(cat: str, ident: str, entry: dict, snap: Snapshot) -> bool:
    """Whether an entry not found here was removed here - rather than never
    being this computer's (another one's playlist and what belongs to it, a
    setting this version does not sync)."""
    if cat == "settings":
        if ident.startswith(PROFILE_ENTRY):
            return False        # a profile is never taken out by sync
        if snap.household and profile_part(ident):
            return False        # a profile's own: never this computer's
        if setting_of(ident, snap.platform) is None:
            return False        # not synced here: another system's shortcuts too
        own = _profiles.split_key(ident)
        # Another profile's own: only one this computer has.
        return own is None or own[0] in snap.profiles
    parts = _parts(ident)
    if cat == "favorites" and parts[:1] == [GLOBAL_FP]:
        return True
    if cat in _BY_SOURCE:
        return bool(parts) and parts[0] in snap.fps
    if cat == "sources":
        if parts[:1] == ["s"] and isinstance(entry.get("v"), dict):
            # Another computer's copy of a playlist this one has under an
            # id of its own is not removed while that one is here.
            return source_fp(entry["v"]) not in snap.fps
        return bool(parts)
    return False


def _history_floors(local: dict[str, Any], snap: Snapshot) -> dict[str, int]:
    """Per source whose history list is full here (Snapshot.capped): when
    the oldest title it still keeps was watched."""
    floors: dict[str, int] = {}
    if not snap.capped:
        return floors
    for ident, value in local.items():
        parts = _parts(ident)
        if len(parts) > 1 and parts[1] == "h" and parts[0] in snap.capped:
            t = _own_time(ident, value)
            floors[parts[0]] = min(floors.get(parts[0], t), t)
    return floors


def _fell_off(ident: str, entry: dict, floors: dict[str, int]) -> bool:
    """Whether a history title not found here only fell off the end of a
    full list - which also holds this computer's own files and recordings,
    so it keeps fewer titles than the others. Removed is something else:
    as a tombstone it took the title from the computers with room for it."""
    if not floors:
        return False
    parts = _parts(ident)
    return len(parts) > 1 and parts[1] == "h" and parts[0] in floors \
        and int(entry["t"]) <= floors[parts[0]]


def _same_order(theirs: Any, mine: Any, entries: dict[str, dict],
                local: dict[str, Any]) -> bool:
    """Whether the playlists' order kept in the copy (*theirs*) is the one
    here (*mine*) - told by what each playlist is, not by its id: a
    playlist added by hand on two computers has an id of its own on each,
    and each then took the other's order for a change of its own, round
    after round. One this computer does not have is left out."""
    if not isinstance(theirs, list) or not isinstance(mine, list):
        return False
    fp_of: dict[str, str] = {}
    for source in ({k: e.get("v") for k, e in entries.items()}, local):
        for ident, value in source.items():
            parts = _parts(ident)
            if parts[:1] == ["s"] and len(parts) == 2 and isinstance(value, dict):
                fp_of[parts[1]] = source_fp(value)
    here = list(dict.fromkeys(fp_of.get(str(i), str(i)) for i in mine))
    there = list(dict.fromkeys(fp_of.get(str(i), str(i)) for i in theirs))
    return [fp for fp in there if fp in set(here)] == here


def stamp(doc: dict[str, Any], snap: Snapshot, cats: tuple[str, ...] | list[str],
          now: int, fresh: bool | set[str] | frozenset[str] = False,
          new: Collection[str] = (), had: dict[str, dict[str, str]] | None = None,
          there: dict[str, Any] | None = None) -> bool:
    """Bring this computer's copy *doc* up to *snap*: a value that is new or
    changed gets the time *now*; one that went gets a tombstone. History
    keeps the time it was watched. *fresh* (True, or the categories): this
    computer is new to them - joining, or a category just turned on that
    others sync already - so its own get the time 0 and lose where the
    others differ, and nothing it lacks counts as removed. *new*: entries
    it is new to in the same way (newcomer()). True when anything
    changed.

    *had*: what this computer had when it last looked (State.had, after
    State.adopt). Only what is gone since then was removed here, and only
    what is otherwise since then was changed here; a value here that is as
    it was gives way to the copy's, and one the copy lacks is new to all -
    unless *there*, the copy on the site, has it (None: not asked, as the
    window closes; the next round decides). Without *had* the copy *doc* is
    taken for what was here, as versions up to 2.0.3 did."""
    new_here = set(cats) if fresh is True else set(fresh or ())
    changed = False
    for cat in cats:
        if cat not in snap.values:
            continue
        local = snap.values[cat]
        entries = doc["c"].setdefault(cat, {})
        timed = cat == "history"
        fresh_cat = cat in new_here
        was = had.get(cat, {}) if had is not None else None
        for ident, value in local.items():
            e = entries.get(ident)
            if e is not None and "v" in e and _canon(e["v"]) == _canon(value):
                continue
            if cat == "sources" and ident == _ORDER and e is not None and "v" in e \
                    and _same_order(e["v"], value, entries, local):
                continue
            if timed:
                t = _own_time(ident, value)
                if e is not None and int(e["t"]) > t:
                    continue        # removed or newer elsewhere: apply catches up
            elif fresh_cat or ident in new:
                t = 0
            elif was is not None and was.get(ident) == _mark(value):
                # Not changed here: the copy's, whatever it says of it.
                if e is not None or there is None or ident in (there["c"].get(cat) or {}):
                    continue
                t = now
            else:
                t = max(now, int(e["t"]) + 1) if e is not None else now
            entries[ident] = {"t": t, "v": value}
            changed = True
        if fresh_cat:
            continue
        floors = _history_floors(local, snap) if timed else {}
        for ident, e in list(entries.items()):
            if "v" in e and ident not in local and ident not in new \
                    and (was is None or ident in was) and _in_domain(cat, ident, e, snap) \
                    and not _fell_off(ident, e, floors):
                entries[ident] = {"t": max(now, int(e["t"]) + 1), "d": 1}
                changed = True
    return changed


def _wins(a: dict, b: dict) -> bool:
    """Whether entry *a* beats *b*: the later, and on a tie the same one on
    every computer."""
    if a["t"] != b["t"]:
        return a["t"] > b["t"]
    return _canon(a) > _canon(b)


def merge(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """Two snapshots as one, entry by entry (the order does not matter)."""
    out = empty_doc()
    for cat in set(a["c"]) | set(b["c"]):
        mine = dict(a["c"].get(cat) or {})
        for ident, e in (b["c"].get(cat) or {}).items():
            cur = mine.get(ident)
            if cur is None or _wins(e, cur):
                mine[ident] = e
        out["c"][cat] = mine
    return out


def prune(doc: dict[str, Any], now: int) -> None:
    """Tombstones older than TOMB_DAYS go; per playlist, history keeps its
    newest MAX_HISTORY and resume points their newest MAX_RESUME (and a
    tombstone older than the oldest kept goes with the rest)."""
    cutoff = now - TOMB_DAYS * 86400
    for entries in doc["c"].values():
        for ident in [k for k, e in entries.items() if "d" in e and e["t"] < cutoff]:
            del entries[ident]
    hist = doc["c"].get("history")
    if not hist:
        return
    groups: dict[tuple[str, str], list[tuple[int, str]]] = {}
    for ident, e in hist.items():
        parts = _parts(ident)
        if len(parts) >= 2:
            groups.setdefault((parts[0], parts[1]), []).append((e["t"], ident))
    for (_fp, sub), rows in groups.items():
        most = MAX_RESUME if sub == "r" else MAX_HISTORY
        live = sorted(((t, i) for t, i in rows if "v" in hist[i]), reverse=True)
        if len(live) < most:
            continue
        oldest = live[most - 1][0]
        for _t, ident in live[most:]:
            del hist[ident]
        for t, ident in rows:
            if ident in hist and "d" in hist[ident] and t < oldest:
                del hist[ident]


def _copy(doc: dict[str, Any]) -> dict[str, Any]:
    """A copy whose categories can change; entries are never changed in
    place, only replaced, so they are shared."""
    return {"v": FORMAT, "c": {cat: dict(m) for cat, m in doc["c"].items()}}


def live(doc: dict[str, Any], cat: str) -> dict[str, Any]:
    return {k: e["v"] for k, e in (doc["c"].get(cat) or {}).items() if "v" in e}


# -- the site ---------------------------------------------------------------------------

#: The header the slot's credential goes in (auth_of).
AUTH_HEADER = "X-Sync-Auth"


class SiteCall:
    """One address of dopeiptv.org's sync, asked the one way sync asks it:
    https alone, never followed elsewhere, never from a modified build, with
    nothing about the person - the app's name and version, the credential,
    the sealed bytes. Remote's and core/sync_pair.py's. Blocking: a worker
    thread's."""

    def __init__(self, url: str, timeout: float = 20.0, auth: str = "") -> None:
        self.url = url
        self.timeout = timeout
        from .. import __version__
        self.headers = {"User-Agent": f"dopeIPTV/{__version__}",
                        "Content-Type": "application/json", **build_check.headers()}
        if auth:
            self.headers[AUTH_HEADER] = auth

    def _call(self, method: str, body: dict | None = None) -> Any:
        from ._lazy_requests import requests
        if not build_check.allowed():
            # Never asked from a modified build: the site refuses it anyway.
            raise SyncError("modified")
        if not build_check.secure(self.url):
            log.warning("sync: not https - nothing sent")
            raise SyncError("net")
        try:
            # Never followed elsewhere: a copy goes to the slot named, or
            # nowhere.
            return requests.request(method, self.url, headers=self.headers,
                                    data=None if body is None
                                    else json.dumps(body).encode("ascii"),
                                    timeout=self.timeout, allow_redirects=False)
        except Exception as e:
            log.info("sync: %s not answered (%s)", method, type(e).__name__)
            raise SyncError("net") from e

    @staticmethod
    def _fail(status: int) -> SyncError:
        if status in (401, 403):
            return SyncError("refused")
        if status == 413:
            return SyncError("big")
        if status == 507:
            return SyncError("full")
        if status in (429, 502, 503, 504):
            return SyncError("busy")
        return SyncError("net")


class Remote(SiteCall):
    """GET, PUT and DELETE of one slot on dopeiptv.org - with nothing about
    the person: the app's name and version, and the ciphertext. Blocking: a
    worker thread's."""

    def __init__(self, slot: str, endpoint: str | None = None,
                 timeout: float = 20.0, auth: str = "") -> None:
        super().__init__((endpoint or ENDPOINT) + slot, timeout, auth)

    @classmethod
    def of(cls, raw: bytes, endpoint: str | None = None, timeout: float = 20.0) -> Remote:
        """The site's side of the code *raw*: its slot, with its credential."""
        return cls(derive(raw)[0], endpoint, timeout, auth=auth_of(raw))

    @staticmethod
    def _copy_of(r: Any) -> tuple[int, bytes] | None:
        try:
            got = r.json()
            version = int(got["version"])
            blob = base64.b64decode(str(got.get("blob") or ""), validate=True)
        except (ValueError, KeyError, TypeError) as e:
            raise SyncError("read") from e
        return (version, blob) if blob else None

    def get(self) -> tuple[int, bytes] | None:
        """(version, blob) kept there, or None for nothing yet."""
        r = self._call("GET")
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise self._fail(r.status_code)
        return self._copy_of(r)

    def put(self, version_seen: int, blob: bytes) -> tuple[bool, Any]:
        """(True, the new version) - or (False, (version, blob) | None) when
        the site has a newer copy than *version_seen*."""
        sealed = site_out.sealed(base64.b64encode(blob).decode("ascii"))
        r = self._call("PUT", {"version_seen": version_seen, "blob": sealed})
        if r.status_code == 200:
            try:
                return True, int(r.json()["version"])
            except (ValueError, KeyError, TypeError) as e:
                raise SyncError("read") from e
        if r.status_code == 409:
            try:
                got = r.json()
            except ValueError:
                got = {}
            if not got.get("blob"):
                return False, None
            return False, self._copy_of(r)
        raise self._fail(r.status_code)

    def delete(self) -> bool:
        r = self._call("DELETE")
        return r.status_code in (200, 204, 404)


@dataclass
class RoundResult:
    merged: dict[str, Any]
    stamped: dict[str, Any]
    version: int
    uploaded: bool
    size: int
    #: The copy there was older than one this computer had seen (its
    #: counter lower): this computer's was kept and put back.
    older: bool = False
    #: When the copy there was last put there, as it came (saved_at; 0 for
    #: none or no time): what a computer that joins is told.
    saved: int = 0
    #: The id this computer goes by among the devices from here on (*mine*'s,
    #: or a new one: core/sync_devices.write); "" when it wrote none.
    device: str = ""


def round_trip(remote: Remote, key: bytes, doc: dict[str, Any], snap: Snapshot,
               cats: tuple[str, ...] | list[str], now: int | None = None,
               fresh: bool = False, joining: bool = False,
               seen: set[str] | frozenset[str] | None = None,
               bind: bool = False, stale_ok: bool = True,
               had: dict[str, dict[str, str]] | None = None,
               mine: sync_devices.Mine | None = None) -> RoundResult:
    """One sync, on a worker thread: the site's copy fetched, this
    computer's copy brought up to *snap* and merged in, and the result put
    back if it is any different - on a conflict (another computer was
    quicker) merged again with what it put there. *fresh*: joining; *seen*:
    the categories this computer has synced before (one it has not, that
    the site has already, starts fresh), and whether its shortcuts
    (newcomer()). *doc* itself is not changed. Each upload counts one more
    than the highest counter either side has (counter()); a copy whose
    counter is below the one *doc* has seen is older than what this
    computer had - the merge keeps this computer's newer entries anyway,
    and the result is put back and said (*older*). *bind*: this computer
    has not yet written the slot with its credential (auth_of) - put it
    back even unchanged, so the site binds the slot on this first round
    and from then on refuses anyone without the credential. *had*: what this
    computer had when it last looked (stamp()). *mine*: what this computer
    says of itself in the list of devices, put in where it is due.

    Freshness. A computer new to the slot (*fresh*: joining, or again after
    a restore) has seen no counter, so it cannot tell an earlier copy the
    site hands back. Unless *stale_ok*, such a round stops before anything
    is merged, put back or applied when the copy says it was last saved
    more than STALE_DAYS ago (SyncError "stale", its *saved*): the window
    asks the person first. Every upload carries the time it was put there,
    and an unchanged copy is put back once it is REFRESH_DAYS old, so that
    time says when a computer last synced."""
    now = int(time.time()) if now is None else now
    highest = counter(doc)
    got = remote.get()
    if got is None and joining:
        raise SyncError("none")
    theirs = unseal(key, got[1]) if got else empty_doc()
    saved = saved_at(theirs) if got is not None else 0
    if fresh and not stale_ok and got is not None and is_stale(saved, now):
        log.info("sync: the copy there was last saved %d days ago - asked first", age_days(saved, now))
        raise SyncError("stale", saved=saved)
    older = got is not None and counter(theirs) < highest
    if older:
        log.warning("sync: the copy there is older than one seen here (%d < %d) - "
                    "this computer's is put back", counter(theirs), highest)
    for attempt in range(4):
        if attempt:
            # Another computer was quicker: its copy is the latest now -
            # asked about as the first was, should it be an old one.
            theirs = unseal(key, got[1]) if got else empty_doc()
            older = older or (got is not None and counter(theirs) < highest)
            if fresh and not stale_ok and got is not None and is_stale(saved_at(theirs), now):
                raise SyncError("stale", saved=saved_at(theirs))
        version = got[0] if got else 0
        # Against the copy that is there now: what is new to this computer
        # gives way to it, whoever was quicker.
        new_here: bool | set[str] = True if fresh else {
            c for c in cats if seen is not None and c not in seen and theirs["c"].get(c)}
        stamped = _copy(doc)
        stamp(stamped, snap, cats, now, new_here, newcomer(seen, theirs, snap.platform),
              had, theirs)
        merged = merge(theirs, stamped)
        prune(merged, now)
        device = ""
        if mine is not None:
            listed = merged["c"].setdefault(sync_devices.CATEGORY, {})
            device, put = sync_devices.write(listed, mine.ident, mine.value, now, mine.fresh_id)
            listed.update(put)
        refresh = _saved_stamp(theirs) < now - REFRESH_DAYS * 86400
        if got is not None and _canon(merged) == _canon(theirs) and not bind and not refresh:
            return RoundResult(merged, stamped, version, False, len(got[1]), older, saved,
                               device)
        merged = _counted(merged, max(counter(merged), highest) + 1, saved=now)
        blob = seal(key, merged)
        if len(blob) > MAX_BLOB:
            raise SyncError("big", len(blob))
        try:
            ok, info = remote.put(version, blob)
        except SyncError as e:
            e.sent = stamped
            raise
        if ok:
            return RoundResult(merged, stamped, int(info), True, len(blob), older, saved,
                               device)
        got = info
    raise SyncError("busy")


def sign_off(remote: Remote, key: bytes, doc: dict[str, Any], ident: str,
             now: int | None = None) -> bool:
    """This computer's last round, on a worker thread: its entry among the
    devices taken out of the copy there, and nothing else changed - none of
    what is here goes along. Nothing for a copy older than the one *doc* has
    seen: putting that back would pass it off as the latest. True when it was
    put there."""
    now = int(time.time()) if now is None else now
    got = remote.get()
    for _attempt in range(4):
        if got is None:
            return False
        theirs = unseal(key, got[1])
        put = sync_devices.leave(theirs["c"].get(sync_devices.CATEGORY) or {}, ident, now)
        if not put or counter(theirs) < counter(doc):
            return False
        out = _copy(theirs)
        out["c"][sync_devices.CATEGORY].update(put)
        ok, info = remote.put(got[0], seal(key, _counted(out, counter(theirs) + 1, saved=now)))
        if ok:
            return True
        got = info
    return False


# -- putting it here ---------------------------------------------------------------------

@dataclass
class Applied:
    """What a round changed on this computer."""
    settings: set[str] = field(default_factory=set)
    favorites: set[str] = field(default_factory=set)     # playlist ids, GLOBAL_FP
    history: set[str] = field(default_factory=set)       # playlist ids
    #: (profile's id, playlist's id) whose followed series changed.
    follows: set[tuple[str, str]] = field(default_factory=set)
    sources: bool = False
    skipped: set[str] = field(default_factory=set)       # changed meanwhile
    #: Something of this computer's own the copy does not have yet (a
    #: playlist that kept its own after its id was taken): the next round
    #: soon, not in half an hour.
    again: bool = False
    #: Playlists (their ids here) whose connection settings the copy has
    #: otherwise and this round did not take: new, or other than the ones
    #: that waited (State.held has them; the window asks).
    held: set[str] = field(default_factory=set)
    #: Sources (their tags) whose address this round changed here: their
    #: favorites and history are the next round's, which puts what this
    #: computer has together with the others' under the new address.
    moved: set[str] = field(default_factory=set)
    #: Entries this computer took in another form than the copy has them: its
    #: own goes back with the next round.
    mended: set[str] = field(default_factory=set)

    def any(self) -> bool:
        return bool(self.settings or self.favorites or self.history or self.sources
                    or self.follows)


def _apply_profiles(ctx: Context, new: dict[str, Any], old: dict[str, Any],
                    out: Applied) -> None:
    """The household's profiles another computer has, merged in (added or
    renamed, never taken out; the PIN stays this computer's)."""
    reg = ctx.registry
    if reg is None:
        return
    rows = []
    for key, value in new.items():
        if not key.startswith(PROFILE_ENTRY) or value == old.get(key):
            continue
        got = _json(value, {})
        if got:
            rows.append(dict(got, id=key[len(PROFILE_ENTRY):]))
    if rows and reg.merge_public(rows):
        out.settings.add(_profiles.K_LIST)


def _apply_settings(settings: Any, new: dict[str, Any], old: dict[str, Any],
                    out: Applied, ctx: Context | None = None) -> None:
    if ctx is not None:
        _apply_profiles(ctx, new, old, out)
    here = ctx.profile_ids() if ctx is not None else set()
    platform = ctx.platform if ctx is not None else sys.platform
    household = ctx is not None and ctx.household
    for ident in set(new) | set(old):
        if ident.startswith(PROFILE_ENTRY) or (household and profile_part(ident)):
            continue
        key = setting_of(ident, platform)
        if key is None:
            continue            # not synced here, or another system's shortcuts
        own = _profiles.split_key(key)
        if own is not None and own[0] not in here:
            continue            # a profile this computer does not have
        value = new.get(ident)
        if value == old.get(ident):
            continue
        if value is None:
            settings.remove(key)
        else:
            settings.setValue(key, str(value))
        out.settings.add(key)


def _by_bucket(values: dict[str, Any], depth: int) -> dict[tuple[str, ...], dict[str, Any]]:
    out: dict[tuple[str, ...], dict[str, Any]] = {}
    for ident, v in values.items():
        parts = _parts(ident)
        if len(parts) > depth:
            out.setdefault(tuple(parts[:depth]), {})[ident] = v
    return out


def _row_key(place: dict[str, int], row: tuple[int, str, dict]) -> tuple[int, int, str]:
    """A favorite's place in its folder: where the folder's order puts it,
    else after those, the longest there first."""
    return place.get(row[1], len(place)), row[0], row[1]


def _apply_favorites(ctx: Context, entries: dict[str, dict], new: dict[str, Any],
                     old: dict[str, Any], places: dict[str, tuple[str, Any, Any]],
                     out: Applied) -> None:
    new_b, old_b = _by_bucket(new, 2), _by_bucket(old, 2)
    kinds = {k: (prefix, id_key) for k, prefix, id_key in _FAV_KINDS}
    global_kinds = {k: key for k, key, _id in _GLOBAL_FAV_KINDS}
    for bucket in set(new_b) | set(old_b):
        fp, kind = bucket
        where = places.get(fp)
        if where is None or fp in out.moved:
            continue            # another computer's source, or profile
        found, settings, _rs = where
        if found == GLOBAL_FP:
            if kind not in global_kinds:
                continue
            pid, key = GLOBAL_FP, global_kinds[kind]
        else:
            if kind not in kinds:
                continue
            pid, key = found, f"{kinds[kind][0]}_{found}"
        mine = new_b.get(bucket, {})
        if _canon(mine) == _canon(old_b.get(bucket, {})):
            continue
        items: dict[str, list[tuple[int, str, dict]]] = {}
        orders: dict[str, list[str]] = {}
        colours: dict[str, dict] = {}
        for ident, value in mine.items():
            parts = _parts(ident)
            if len(parts) < 4:
                continue
            what, group = parts[2], parts[3]
            if what == "g":
                items.setdefault(group, [])
            elif what == "i" and len(parts) >= 5 and isinstance(value, dict):
                items.setdefault(group, []).append(
                    (int(entries.get(ident, {}).get("t", 0)), parts[4], value))
            elif what == "o" and isinstance(value, list):
                orders[group] = [str(x) for x in value]
            elif what == "c" and isinstance(value, dict):
                colours[group] = value
        groups: dict[str, list[dict]] = {}
        for group, rows in items.items():
            place = {ident: i for i, ident in enumerate(orders.get(group, []))}
            rows.sort(key=functools.partial(_row_key, place))
            groups[group] = [r[2] for r in rows]
        settings.setValue(key, json.dumps(groups))
        if colours:
            settings.setValue(f"{key}_colors", json.dumps(colours))
        else:
            settings.remove(f"{key}_colors")
        out.favorites.add(pid)


def _apply_follows(ctx: Context, new: dict[str, Any], old: dict[str, Any], out: Applied) -> None:
    """The series followed elsewhere followed here, and the other way: only
    what the copy has otherwise than this computer had it."""
    came: dict[str, set[str]] = {}
    went: dict[str, set[str]] = {}
    for ident in new.keys() ^ old.keys():
        parts = _parts(ident)
        if len(parts) == 3 and parts[1] == "series" and parts[2]:
            (came if ident in new else went).setdefault(parts[0], set()).add(parts[2])
    fps = ctx.fps()
    for label, settings in _follow_views(ctx):
        for fp, pid in fps.items():
            at = tag(fp, label)
            if at in out.moved or not (at in came or at in went):
                continue
            if FollowedSeriesStore(settings, pid).take(came.get(at, set()), went.get(at, set())):
                out.follows.add((label or _profiles.MAIN_ID, pid))


def _apply_history(ctx: Context, new: dict[str, Any], old: dict[str, Any],
                   places: dict[str, tuple[str, Any, Any]], out: Applied) -> None:
    new_b, old_b = _by_bucket(new, 2), _by_bucket(old, 2)
    for bucket in set(new_b) | set(old_b):
        fp, sub = bucket
        place = places.get(fp)
        mine = new_b.get(bucket, {})
        if place is None or place[0] == GLOBAL_FP or fp in out.moved \
                or _canon(mine) == _canon(old_b.get(bucket, {})):
            continue
        pid, settings, resume = place
        if sub == "h":
            here = [e for e in _json(settings.value(f"history_{pid}"), [])
                    if isinstance(e, dict) and e.get("_kind") in _LOCAL_KINDS]
            rows = here + [v for v in mine.values() if isinstance(v, dict)]
            rows.sort(key=lambda e: str(e.get("_watched_at") or ""), reverse=True)
            rows = rows[:MAX_HISTORY]
            if rows == _json(settings.value(f"history_{pid}"), []):
                # A full list keeps fewer titles than the others have: the
                # same ones again each round, and nothing changed here.
                continue
            settings.setValue(f"history_{pid}", json.dumps(rows))
        elif sub == "r" and resume is not None:
            key = f"resume_positions_{pid}"
            data = {k: v for k, v in _json(resume.value(key), {}).items()
                    if not str(k).startswith(_RESUME_GROUPS)}
            for ident, v in mine.items():
                parts = _parts(ident)
                if len(parts) >= 3 and isinstance(v, dict):
                    data[parts[2]] = v
            resume.setValue(key, json.dumps(data))
        else:
            continue
        out.history.add(pid)


def _keep_own_sources(ctx: Context, ids: SourceIds, wanted: dict[str, dict],
                      entries: dict[str, dict], own: dict[str, dict], out: Applied) -> None:
    """Two computers that each kept a playlist of another provider under the
    legacy id "default" (made from the settings of a version before
    playlists): joining, this one's own lost to the other's under the same
    id - its playlist became the other provider, its favourites with it.
    Told by this computer's own entry: new to the copy (the time 0) and
    beaten by another computer's of another playlist (not one of its own
    changed: the same playlist on both is the same address and login). This
    one keeps its own then, under another id in the copy - the other
    computer's id for it if the copy has one, else a new one - and the
    other's comes in beside it."""
    srcs = ctx.sources()
    used = {ids.entry_of(str(p["id"])) for p in srcs}
    for p in srcs:
        pid = str(p["id"])
        e = ids.entry_of(pid)
        mine, won, v = own.get(_eid("s", e)), entries.get(_eid("s", e)), wanted.get(e)
        if (v is None or not isinstance(mine, dict) or "v" not in mine
                or int(mine.get("t", 1)) != 0 or not isinstance(won, dict)
                or int(won.get("t", 0)) == 0):
            continue
        fp = source_fp(p)
        if source_fp(v) == fp:
            continue
        new = next((k for k, w in wanted.items()
                    if k not in used and source_fp(w) == fp), None)
        while new is None or new in used or (new in wanted and source_fp(wanted[new]) != fp):
            new = secrets.token_hex(4)
        log.info("sync: another computer's playlist had this one's id - each keeps its own")
        ids.set(pid, new)
        used.discard(e)
        used.add(new)
        out.again = True


def _apply_sources(ctx: Context, new: dict[str, Any], old: dict[str, Any],
                   out: Applied, entries: dict[str, dict] | None = None,
                   own: dict[str, dict] | None = None) -> None:
    """The copy's playlists here. Their ids in *new*, *old* and *entries*
    are the copy's (SourceIds); *own*: this computer's entries as it
    stamped them this round."""
    store = ctx.playlists
    if store is None or _canon(new) == _canon(old):
        return
    ids = SourceIds(store)
    wanted: dict[str, dict] = {}
    for ident, v in new.items():
        parts = _parts(ident)
        if parts[:1] == ["s"] and len(parts) == 2 and isinstance(v, dict):
            wanted[parts[1]] = v
    if own:
        _keep_own_sources(ctx, ids, wanted, entries or {}, own, out)
    here = {ids.entry_of(str(p["id"])): p for p in ctx.sources()}
    fps_here = {source_fp(p) for p in here.values()}

    def when(e: str) -> int:
        return int((entries or {}).get(_eid("s", e), {}).get("t", 0))

    # The same playlist kept under an id of its own on another computer
    # (added by hand on both): what was changed there last - its password,
    # its name, its options - comes here too. Without this only a playlist
    # with the same id on both followed a change.
    twins: dict[str, str] = {}
    for e, v in wanted.items():
        if e not in here:
            fp = source_fp(v)
            if fp not in twins or when(e) > when(twins[fp]):
                twins[fp] = e
    for e, p in here.items():
        pid = str(p["id"])
        v = wanted.get(e)
        twin = twins.get(source_fp(p))
        if v is not None and twin is not None and when(twin) > when(e):
            v = wanted[twin]
        if v is None:
            if _eid("s", e) not in old:
                continue
            ctx.held.pop(pid, None)         # the copy has nothing of it to wait for
            if pid == str(store.active_id):
                log.info("sync: playlist removed elsewhere kept - it is in use here")
                continue
            store.remove(pid)
            ids.forget(pid)
            out.sources = True
            continue
        # Its connection settings stay this computer's own (hold_back).
        taken, waits = hold_back(v, p)
        _hold(ctx, pid, waits, out)
        if not isinstance(v.get("options", {}), dict):
            out.mended.add(_eid("s", e))
        if _canon(dict(taken, id=pid)) != _canon(p):
            _put(store, dict(taken, id=pid))
            out.sources = True
    # The newest first: of two entries of one playlist, its later login.
    for e, v in sorted(wanted.items(), key=lambda kv: -when(kv[0])):
        if e in here or source_fp(v) in fps_here:
            continue                # here already, under an id of this computer's
        pid = e
        if store.get(pid) is not None or ids.local_of(e) is None:
            while store.get(pid) is not None or pid in ids.to_entry or pid in wanted:
                pid = secrets.token_hex(4)
        # New here: without the connection settings the copy has for it.
        taken, waits = hold_back(v)
        store.add(dict(taken, id=pid))
        _hold(ctx, pid, waits, out)
        if not isinstance(v.get("options", {}), dict):
            out.mended.add(_eid("s", e))
        if pid != e:
            ids.set(pid, e)
        fps_here.add(source_fp(v))
        out.sources = True
    order = new.get(_eid("o"))
    if isinstance(order, list) and order != old.get(_eid("o")):
        current = [str(p["id"]) for p in ctx.sources()]
        # By what each playlist is: one kept here under another id takes
        # its place in the order all the same.
        local_of: dict[str, str] = {}
        for p in ctx.sources():
            local_of.setdefault(source_fp(p), str(p["id"]))
        pids = []
        for x in order:
            i = str(x)
            mine_id = ids.local_of(i)
            if mine_id is not None and mine_id in current:
                pids.append(mine_id)
            elif i in wanted:
                pids.append(local_of.get(source_fp(wanted[i]), i))
            else:
                pids.append(i)
        store.reorder(pids)
        if [str(p["id"]) for p in ctx.sources()] != current:
            out.sources = True


def apply(ctx: Context, result: RoundResult, before: Snapshot, now_here: Snapshot,
          cats: tuple[str, ...] | list[str]) -> tuple[Applied, dict[str, Any]]:
    """Put a round's merged snapshot here (the window's thread), and say what
    changed. *before* is what the round was given; *now_here* what is here
    as it comes back - a category changed meanwhile is left alone this time
    (the next round takes it). Returns this computer's copy to keep."""
    out = Applied()
    keep = _copy(result.merged)
    for cat in cats:
        if cat not in before.values:
            continue
        if _canon(before.values[cat]) != _canon(now_here.values.get(cat, {})):
            out.skipped.add(cat)
            keep["c"][cat] = dict(result.stamped["c"].get(cat) or {})
    order = [c for c in ("sources", "settings", "favorites", "history", FOLLOWS)
             if c in cats and c in before.values and c not in out.skipped]
    for cat in order:
        new = live(result.merged, cat)
        old = before.values[cat]
        if cat == "settings":
            _apply_settings(ctx.settings, new, old, out, ctx)
            ctx.refresh_others()            # a profile that came with it
        elif cat == "sources":
            _apply_sources(ctx, new, old, out, result.merged["c"].get(cat) or {},
                           result.stamped["c"].get(cat) or {})
            held_here = {_scope_of(c, i) for c in _BY_SOURCE
                         for i in before.values.get(c, {})}
            had_it = {(t.partition("@")[2], pid) for t, pid in before.fps.items()
                      if t in held_here}
            out.moved = {t for t, place in ctx.places().items()
                         if t not in before.fps and (t.partition("@")[2], place[0]) in had_it}
            out.again = out.again or bool(out.moved)
        elif cat == "favorites":
            _apply_favorites(ctx, result.merged["c"].get(cat) or {}, new, old,
                             ctx.places(), out)
        elif cat == "history":
            _apply_history(ctx, new, old, ctx.places(), out)
        elif cat == FOLLOWS:
            _apply_follows(ctx, new, old, out)
    if ctx.held and ctx.playlists is not None:
        settle_held(ctx.playlists, ctx.held)
    if ctx.household:
        _household_keep(keep, result.stamped, cats)
    else:
        # A round merges the whole household copy for the site. Its local
        # baseline only needs the selected categories. Keep unknown ones
        # and the copy's counter for compatibility.
        for cat in (*CATEGORIES, FOLLOWS):
            if cat not in cats:
                keep["c"].pop(cat, None)
    return out, keep


def _household_keep(keep: dict[str, Any], stamped: dict[str, Any],
                    cats: tuple[str, ...] | list[str]) -> None:
    """A computer of the household alone (Context.household) keeps as its
    copy the merged entries only for what it put in place - the household's
    settings and the sources of *cats* - and everything else as it had it
    before the round (*stamped*: its copy brought up to what it collected).
    Its copy then says what it last took, never what it left alone: a
    window that syncs on this computer later - or whose state a server
    shares - would otherwise find its own older favourites, history or
    profile's settings there as changes of its own, made now, and send them
    over what another computer changed since."""
    for cat in set(keep["c"]) | set(stamped["c"]):
        if cat in (_META, sync_devices.CATEGORY):
            continue                # the counter, the devices: the merged one, always
        before = dict(stamped["c"].get(cat) or {})
        if cat not in cats:
            keep["c"][cat] = before
            continue
        if cat != "settings":
            continue
        entries = dict(keep["c"].get(cat) or {})
        for ident in set(entries) | set(before):
            if not profile_part(ident):
                continue
            if ident in before:
                entries[ident] = before[ident]
            else:
                entries.pop(ident, None)
        keep["c"][cat] = entries


# -- this computer's copy --------------------------------------------------------------------

#: In the state file after a restore (rejoin()): the next round, of any
#: slot, is this computer's first.
_REJOIN = "rejoin"


def _maps(raw: Any) -> dict[str, dict[str, str]]:
    """State.had or .known as its file has it; anything else none."""
    return {str(c): {str(k): str(v) for k, v in m.items()}
            for c, m in (raw.items() if isinstance(raw, dict) else ()) if isinstance(m, dict)}


def _twins(doc: dict[str, Any], snap: Snapshot) -> dict[str, str]:
    """The copy's entries, under ids of other computers, for playlists this
    one has: taken out here, a playlist goes under every id."""
    here = snap.values.get("sources", {})
    return {i: _mark(v) for i, v in live(doc, "sources").items()
            if i not in here and _parts(i)[:1] == ["s"] and isinstance(v, dict)
            and source_fp(v) in snap.fps}


class State:
    """This computer's copy of the last snapshot, beside the settings (a
    JSON file of its own: it can be large, and is never in the shared
    settings). *fresh*: joined, not yet synced; *joining*: the slot must
    already exist."""

    _lock = threading.Lock()

    def __init__(self, path: Path, slot: str) -> None:
        self.path = path
        self.slot = slot
        self.version = 0
        self.doc = empty_doc()
        self.fresh = False
        self.joining = False
        self.seen: set[str] = set()
        #: This computer has written the slot with its credential, so the
        #: site holds the slot bound to it (round_trip's *bind*).
        self.bound = False
        #: Per playlist (its id here): the connection settings the copy has
        #: for it that this computer has not taken - its options as the copy
        #: has them, None for one it has not (hold_back). They wait for the
        #: person; nothing uses them meanwhile.
        self.held: dict[str, dict[str, Any]] = {}
        #: Per category, what this computer had when it last looked - after
        #: a round, as the window closed -: entry id -> _mark. Gone or
        #: otherwise since then is the person's doing here (stamp()).
        self.had: dict[str, dict[str, str]] = {}
        #: Per category, the parts of it this computer has had meanwhile
        #: (Snapshot.scopes). A category not in it: a state kept by a
        #: version up to 2.0.3 (adopt()).
        self.known: dict[str, dict[str, str]] = {}
        #: The id this computer goes by among the devices that sync
        #: (core/sync_devices.py): random, this slot's alone, in no backup.
        self.device = ""

    def name_device(self) -> bool:
        """An id of its own for a computer that has none under this code -
        the one in its file, where that is this code's. True when it is a
        new one."""
        if self.device:
            return False
        self.device = State.load(self.path, self.slot).device
        if self.device:
            return False
        self.device = sync_devices.new_id()
        return True

    def apart(self) -> State:
        """A copy to note in while a worker still reads this one."""
        st = copy.copy(self)
        st.doc, st.seen = _copy(self.doc), set(self.seen)
        return st

    def devices(self) -> dict[str, Any]:
        """The devices' entries in this computer's copy."""
        return self.doc["c"].get(sync_devices.CATEGORY) or {}

    def take_off(self, ident: str, now: int) -> bool:
        """Device *ident* off the list, for the next round to take along.
        True when it was there."""
        put = sync_devices.leave(self.devices(), ident, now)
        if put:
            # A worker may still be reading the old one.
            self.doc = _copy(self.doc)
            self.doc["c"][sync_devices.CATEGORY].update(put)
        return bool(put)

    def adopt(self, snap: Snapshot) -> bool:
        """What is new to this computer since it last looked - a source, a
        profile, a setting this version is the first to sync - taken as it
        is here now for what it had: from here on a change is the person's,
        and what was here before gives way to what the others have. Asked as
        the app starts, and before each stamp(). True when anything was.

        A state kept by a version up to 2.0.3 says nothing of what was here,
        and all of it is new in this way. That version put what the person
        changed in the copy as it closed, so what the copy has and this
        computer lacks now is what it never took, not what was removed; a
        removal from now on is one. (Lost only where that version was killed
        between a removal and its next round: the thing is back. The other
        way round everything the copy alone has would go everywhere.)"""
        changed = False
        for cat, local in snap.values.items():
            scopes, known = snap.scopes(cat), dict(self.known.get(cat, {}))
            first = cat not in self.known
            if cat in _BY_SOURCE:
                # A source that is gone here: added again, it is a new one.
                gone = {s for s, pid in known.items() if pid != GLOBAL_FP and pid not in snap.pids}
            elif cat == "settings" and not snap.household:
                gone = {s for s in known if self._no_profile(s, snap.profiles)}
            else:
                gone = set()
            new = {s for s, pid in scopes.items() if known.get(s) != pid}
            if not (first or gone or new):
                continue
            had = {i: m for i, m in self.had.get(cat, {}).items()
                   if _scope_of(cat, i) not in gone | new}
            had.update((i, _mark(v)) for i, v in local.items()
                       if first or _scope_of(cat, i) in new)
            if first and cat == "sources":
                had.update(_twins(self.doc, snap))
            self.had = dict(self.had, **{cat: had})
            self.known = dict(self.known, **{cat: {
                **{s: pid for s, pid in known.items() if s not in gone}, **scopes}})
            changed = True
        return changed

    @staticmethod
    def _no_profile(scope: str, profiles: Collection[str]) -> bool:
        """Whether a settings *scope* is that of a profile not here."""
        if scope.startswith(PROFILE_ENTRY):
            return scope[len(PROFILE_ENTRY):] not in profiles
        pid, sep, _name = scope.partition("/")
        return bool(sep) and pid not in profiles

    def note(self, snap: Snapshot, skip: Collection[str] = ()) -> bool:
        """*snap* is what this computer has now, and the state's copy says
        so: what is otherwise later was changed here. *skip*: categories
        left as they were noted before, and tags (Applied.moved) not looked
        at yet. True when it was not so already."""
        changed = False
        for cat, local in snap.values.items():
            if cat in skip:
                continue
            was = self.had.get(cat, {})
            scopes = {s: p for s, p in snap.scopes(cat).items() if s not in skip}
            # A source at another address for now, and a profile's own where
            # only the household's was looked at: as last seen.
            had = {i: m for i, m in was.items() if scopes and _scope_of(cat, i) not in scopes}
            had.update((i, _mark(v)) for i, v in local.items()
                       if not scopes or _scope_of(cat, i) in scopes)
            if cat == "sources":
                had.update(_twins(self.doc, snap))
            known = {**self.known.get(cat, {}), **scopes}
            if had != was or known != self.known.get(cat):
                self.had = dict(self.had, **{cat: had})
                self.known = dict(self.known, **{cat: known})
                changed = True
        return changed

    def missed(self, snap: Snapshot, cats: Collection[str], now: int,
               sent: dict[str, Any] | None = None) -> bool:
        """A round given *snap* at *now* did not finish. What was changed
        here is noted as changed then, as when the window closes: found
        first once the site answers again, it would beat what another
        computer changed later. *sent* (SyncError.sent) may be there all the
        same: kept as this computer's copy, so that what is removed here
        before the next round is known to have been there - else it came
        back. True when anything is new. Nothing for a computer that joins:
        its first round decides."""
        if self.fresh:
            return False
        if sent is not None:
            changed = _canon(sent) != _canon(self.doc)
            self.doc = sent
        else:
            # A category not synced here yet waits for its first round.
            cats = [c for c in cats if c in self.seen]
            changed = stamp(self.doc, snap, cats, now,
                            new=newcomer(self.seen, self.doc, snap.platform), had=self.had)
        return self.note(snap, [c for c in snap.values if c not in cats]) or changed

    def took(self, before: Snapshot, after: Snapshot, applied: Applied) -> None:
        """A round is in place (apply(); the state's copy set): *before* is
        what it was given, *after* what is here now. A category the person
        changed meanwhile was not applied: the copy has *before* of it."""
        left = {c for c in after.values if c not in applied.skipped}
        self.note(before, left)
        self.note(after, applied.skipped | applied.moved)
        if applied.mended:
            # As if changed here: this computer's own goes back.
            self.had["sources"].update(dict.fromkeys(applied.mended, ""))
        if "favorites" in left:
            # A folder and its order follow from the titles two computers
            # filed: put together here, they go back as they became. A kind
            # only a newer version has is not here to compare.
            kinds = {k for k, *_ in (*_FAV_KINDS, *_GLOBAL_FAV_KINDS)}
            here, there = after.values["favorites"], live(self.doc, "favorites")
            for ident in here.keys() | there.keys():
                parts = _parts(ident)
                if parts[2:3] in (["g"], ["o"]) and parts[1] in kinds and parts[0] in after.fps \
                        and parts[0] not in applied.moved \
                        and _canon(here.get(ident)) != _canon(there.get(ident)):
                    self.had["favorites"][ident] = ""

    def limit_to(self, cats: Collection[str]) -> bool:
        """Forget disabled categories in a desktop's working copy only.
        Leave the user's stores alone. On rejoining a category, take its
        current baseline from the site before considering local changes."""
        off = {*CATEGORIES, FOLLOWS} - set(cats)
        discard = off | ({SEEN_SHORTCUTS} if "settings" in off else set())
        changed = bool(self.seen & discard)
        self.seen.difference_update(discard)
        if discard & (self.had.keys() | self.known.keys()):
            self.had = {c: m for c, m in self.had.items() if c not in off}
            self.known = {c: m for c, m in self.known.items() if c not in off}
            changed = True
        if "sources" in off and self.held:
            self.held.clear()
            changed = True
        if off.intersection(self.doc["c"]):
            # A worker may still be reading the old snapshot.
            self.doc = {"v": FORMAT, "c": {k: v for k, v in self.doc["c"].items() if k not in off}}
            changed = True
        return changed

    @classmethod
    def load(cls, path: Path, slot: str) -> State:
        st = cls(path, slot)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return st
        if not isinstance(data, dict):
            return st
        if data.get("slot") != slot:
            st.fresh = bool(data.get(_REJOIN))     # a restore brought this slot
            return st
        doc = data.get("doc")
        if isinstance(doc, dict) and isinstance(doc.get("c"), dict):
            st.doc = {"v": FORMAT, "c": {str(c): dict(m) for c, m in doc["c"].items()
                                         if isinstance(m, dict)}}
        st.version = int(data.get("version") or 0)
        st.fresh = bool(data.get("fresh"))
        st.joining = bool(data.get("joining"))
        st.bound = bool(data.get("bound"))
        held = data.get("held")
        for pid, waits in (held.items() if isinstance(held, dict) else ()):
            kept = ({k: v for k, v in waits.items() if k in HELD_KEYS or k == _BARE}
                    if isinstance(waits, dict) else {})
            if kept:
                st.held[str(pid)] = kept
        st.had, st.known = _maps(data.get("had")), _maps(data.get("known"))
        st.device = sync_devices.ident_of(data.get("device"))
        seen = data.get("seen")
        st.seen = {str(c) for c in seen} if isinstance(seen, list) else set()
        return st

    def dump(self) -> str:
        return json.dumps({"slot": self.slot, "version": self.version,
                           "fresh": self.fresh, "joining": self.joining,
                           "bound": self.bound, "held": self.held,
                           "seen": sorted(self.seen), "had": self.had,
                           "known": self.known, "device": self.device, "doc": self.doc},
                          ensure_ascii=False, separators=(",", ":"))


def state_path() -> Path:
    """Where this computer keeps its sync state (State), beside the
    settings - the window's and ``dopeiptv --server``'s alike."""
    from PyQt6.QtCore import QSettings

    from .. import ORG
    ini = QSettings(QSettings.Format.IniFormat, QSettings.Scope.UserScope,
                    ORG, "sync").fileName()
    return Path(ini).with_name("sync-state.json")


def write_private(path: Path, text: str) -> None:
    """*text* into *path* whole or not at all, readable by this user only
    (it can hold playlists' logins)."""
    with State._lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def rejoin(path: Path) -> bool:
    """After a backup was put in place over everything: this computer's copy
    of the last snapshot forgotten and its next round marked fresh, so it
    joins its slot again as a computer new to it - the others' newer values
    win where they differ and nothing the backup lacks is removed from them.
    Whatever slot the restored settings name (a backup can bring another
    sync code, or one to a computer that never synced). True when sync had
    been used here."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    used = isinstance(data, dict) and bool(data.get("slot"))
    seen = data.get("seen") if used and isinstance(data, dict) else None
    write_private(path, json.dumps(
        {"slot": str(data["slot"]) if used and isinstance(data, dict) else "",
         "version": 0, "fresh": True, "joining": False, _REJOIN: True,
         "seen": sorted(str(c) for c in seen) if isinstance(seen, list) else [],
         # The same computer still: its entry among the devices stays its own.
         "device": sync_devices.ident_of(data.get("device")) if isinstance(data, dict) else "",
         "doc": empty_doc()}, separators=(",", ":")))
    return used


def forget(path: Path) -> None:
    with State._lock:
        try:
            path.unlink()
        except OSError:
            pass


def chosen(settings: Any) -> tuple[str, ...]:
    """The categories this computer syncs: those chosen, and with the
    favorites the series followed."""
    raw = settings.value(K_CATS)
    text = ",".join(DEFAULT_CATS if raw is None else raw) if raw is None or isinstance(raw, list) \
        else str(raw)
    cats = tuple(c for c in CATEGORIES if c in text.split(","))
    return (*cats, FOLLOWS) if "favorites" in cats else cats


def set_chosen(settings: Any, cats: tuple[str, ...] | list[str]) -> None:
    settings.setValue(K_CATS, ",".join(c for c in CATEGORIES if c in cats) or "none")


def keep_secret(raw: bytes) -> None:
    """The code *raw* is the key to every synced setting: never in a log,
    never sent - in every way it is written."""
    shown = format_code(raw)
    register_secrets(shown, shown.replace("-", ""), shown.lower())
    site_out.never(shown, shown.replace("-", ""), shown.lower())


def code_of(settings: Any) -> bytes | None:
    raw = parse_code(str(settings.value(K_CODE, "") or ""))
    if raw is not None:
        keep_secret(raw)
    return raw
