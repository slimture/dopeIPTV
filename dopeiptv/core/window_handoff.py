"""What the app hands a window of its own - "Open in its own window": the
app itself, started once more with FLAG (ui/own_window.py), playing one
stream with the app's own player in a process of its own.

What it is to play goes in through its standard input and nowhere else: the
address, its headers and keys, the source's options and the settings the
player reads. Every account on a Linux computer can read a process's command
line, so nothing of it stands there, in the environment, in a file or in a
log. One line of JSON is the packet. A window that takes over what the app
plays answers on its standard output (``Channel``): it is ready, it plays, or
it could not - and is told on a second line where to go on, once the app has
let go of the provider. The end of the pipe is the app gone: it plays on.

The window keeps no settings: ``Snapshot`` answers as the app's settings did
when it opened, and what is changed in the window is forgotten with it. Only
what the player reads is sent (``for_window``), no source, no login of a
service, no token of a server. Where it got to is told by core/window_notes.py.
"""
from __future__ import annotations

import json
import os
import queue
import sys
import threading
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .log import log, register_secrets

#: The argument that makes the app such a window.
FLAG = "--own-window"
#: The most read from standard input: a packet is a few kilobytes.
PACKET_MAX = 4 * 1024 * 1024
#: What the window ends with when it could not show a picture at all.
CANNOT_SHOW = 3

#: The settings a window is given: the player's, the look's and the network
#: part of Nerd - by how their names begin.
_WANTED = ("nerd_", "sub_", "audio_", "video_", "hwdec_", "mac_picture", "aspect_", "night_", "cache_secs",
           "auto_reconnect_live", "seek_step", "volume", "equalizer", "eq_", "theme", "accent",
           "corner_style", "language", "keyboard_shortcuts", "live_rewind_", "rewind_bar_view",
           "autoplay_next_episode", "nextup_lead_secs")
#: ... and of those never these: other features' logins and lists.
_NEVER = ("token", "nerd_server", "nerd_remote", "nerd_share", "nerd_mqtt", "nerd_log",
          "nerd_channel_prefs", "strm_keys", "nerd_wg")


def for_window(key: str) -> bool:
    """Whether the setting *key* is one the window is given."""
    return key.startswith(_WANTED) and not any(word in key for word in _NEVER)


class Snapshot:
    """The app's settings as they were when the window opened, in QSettings'
    words. A change stays in this process."""

    def __init__(self, values: dict[str, Any] | None = None) -> None:
        self._values = dict(values or {})

    def value(self, key: str, default: Any = None, type: Any = None) -> Any:  # noqa: A002 - Qt's name
        got = self._values.get(key, default)
        if type is bool and isinstance(got, str):
            return got.strip().lower() in ("true", "1", "yes", "on")
        if type is not None and got is not None and not isinstance(got, type):
            try:
                return type(got)
            except (TypeError, ValueError):
                return default
        return got

    def setValue(self, key: str, value: Any) -> None:  # noqa: N802 - Qt's name
        self._values[key] = value

    def remove(self, key: str) -> None:
        self._values.pop(key, None)

    def contains(self, key: str) -> bool:
        return key in self._values

    def allKeys(self) -> list[str]:  # noqa: N802 - Qt's name
        return list(self._values)

    def sync(self) -> None:
        """Nothing is kept."""


def settings_for(settings: Any) -> dict[str, Any]:
    """What *settings* (a QSettings, or anything in its words) says that the
    window is given."""
    out: dict[str, Any] = {}
    try:
        keys = settings.allKeys()
    except Exception:  # noqa: BLE001 - no settings: the player's own defaults
        return out
    for key in keys:
        if isinstance(key, str) and for_window(key):
            value = settings.value(key)
            if isinstance(value, (str, int, float, bool)):
                out[key] = value
    return out


def packet(url: str, title: str, settings: Any, *, live: bool = False, outside: bool = False,
           web: bool = False, sound: str = "", headers: dict[str, str] | None = None,
           more: dict[str, Any] | None = None, own: str = "") -> bytes:
    """All the window needs to play *url* as the app would: *outside* an
    address that is not the source's (none of its headers, no route of its
    own), *web* a page yt-dlp resolved, with its *sound* apart and the
    *headers* its server wants. *more*: who and where it is in the app
    (ui/mw_own_window.py). *own*: the person's own player settings that
    count for it (own_settings.Settings.text_of) - these alone, and never a
    script: scripts run in the app's window only."""
    from . import nerd, offline
    kept = settings_for(settings)
    more = dict(more or {})
    chans = _chans(settings, [more])
    if chans:
        from .channel_prefs import STORE_KEY
        kept[STORE_KEY] = json.dumps(chans)
    if more.get("queue"):
        more.update(queue_told(more["queue"], settings))
    return line({
        **more, "url": url, "title": title, "live": bool(live), "outside": bool(outside), "web": bool(web),
        "sound": sound, "headers": dict(headers or {}),
        "source": None if outside or web else nerd.source(),
        **({"extras": None, "other_agent": False} if outside or web else _way(url)),
        "offline": offline.why() if offline.on() else None,
        "own": own, "settings": kept})


def _way(url: str) -> dict[str, Any]:
    """What the playlist and the servers said of how *url* is opened."""
    from . import agent_fallback, stream_extras
    extras = stream_extras.of(url, use=True)
    told = asdict(extras) if extras else None
    if told is not None:
        # A key server's keys were asked for by the app (_extras_gate): the
        # window never asks again.
        told["keys"] = list(stream_extras.keys_for(url) or told["keys"])
    return {"extras": told, "other_agent": bool(agent_fallback.agent_for(url))}


def _chans(settings: Any, items: list[dict[str, Any]]) -> dict[str, Any]:
    """The own settings (Nerd) of the channels in *items*, and no other's."""
    from .channel_prefs import ChannelPrefs
    if not any(i.get("chan") for i in items):
        return {}
    kept = ChannelPrefs(settings).entries()
    return {i["chan"]: kept[i["chan"]] for i in items if i.get("chan") in kept}


def queue_told(steps: dict[str, Any], settings: Any) -> dict[str, Any]:
    """The list a window steps through (ui/mw_own_window_list.py), with how
    each of its addresses is opened: in the packet, or on a line of its own."""
    items = [{**i, **_way(i["url"])} for i in steps["items"]]
    return {"queue": {**steps, "items": items, "chans": _chans(settings, items)}}


def line(what: dict[str, Any]) -> bytes:
    return json.dumps(what, default=str).encode("utf-8") + b"\n"


def _pairs(value: Any) -> tuple[tuple[str, str], ...]:
    return tuple((str(a), str(b)) for a, b in value or ())


def take(data: bytes) -> dict[str, Any]:
    """*data* read, and this process set up as the app was: Nerd's profile,
    the source, the stream's extras, offline mode. ValueError for anything
    that is no packet."""
    from . import nerd, offline, privacy
    try:
        got = json.loads(data)
        url = got["url"]
        if not isinstance(url, str) or not url:
            raise ValueError("no address")
        got["settings"] = Snapshot(got["settings"])
    except (KeyError, TypeError, ValueError) as e:
        # Never the words of the error: they may quote the packet.
        raise ValueError(f"nothing to play was handed over ({type(e).__name__})") from None
    mask(url)
    mask(got.get("sound") or "")
    # Watched privately in the app: here too, to the end of the window.
    privacy.set_private(bool(got.get("private", True)))
    if got.get("offline") is not None:
        offline.set_mode(offline.HAND, got["offline"])
    nerd.install(got["settings"])
    source = got.get("source")
    if isinstance(source, dict):
        options = {k: v for k, v in source.items() if k not in ("_kind", "_server")}
        nerd.set_source({"options": options, "kind": source.get("_kind"),
                         "server": source.get("_server")})
    set_way(got)
    return got


def set_way(got: dict[str, Any]) -> None:
    """How the address in *got* is opened, for the player to find."""
    from . import agent_fallback, stream_extras
    from .playlist_extras import Extras
    url, told = got["url"], got.get("extras")
    mask(url)
    if isinstance(told, dict):
        stream_extras.note(url, Extras(**{
            **told, **{k: _pairs(told.get(k)) for k in ("headers", "keys", "license_headers")}}))
        stream_extras.of(url, use=True)         # its keys and logins masked from now on
    if got.get("other_agent"):
        agent_fallback.choose(url)


def mask(url: str) -> None:
    """What in *url* may be a login - its path's parts and its query's
    values - never in a line this process writes."""
    from urllib.parse import parse_qsl, urlsplit

    from .player_exec import is_local_file
    if is_local_file(url):
        return
    try:
        parts = urlsplit(url)
        words = [parts.username, parts.password, *parts.path.split("/")[1:-1],
                 *(v for _k, v in parse_qsl(parts.query))]
    except ValueError:
        words = [url]
    for word in words:
        if word and len(word) > 3 and word not in ("live", "movie", "series", "timeshift"):
            register_secrets(word)


class Lines:
    """Standard input, a line at a time - by its descriptor: a Windows build
    without a console has no sys.stdin."""

    def __init__(self, fd: int = 0) -> None:
        self._fd = fd
        self._rest = b""

    def next(self) -> bytes:
        """The next line; b"" once the other end is gone."""
        while b"\n" not in self._rest:
            chunk = os.read(self._fd, 1 << 16)
            if not chunk:
                got, self._rest = self._rest, b""
                return got
            self._rest += chunk
            if len(self._rest) > PACKET_MAX:
                raise ValueError("too much was handed over")
        got, _nl, self._rest = self._rest.partition(b"\n")
        return got


def listen(lines: Lines, told: Callable[[dict[str, Any] | None], None]) -> None:
    """*told*, on a thread of its own: each line that follows the packet -
    where to go on, the list to step through - and None at the end of them,
    the app done or gone."""
    def read() -> None:
        while True:
            try:
                got = json.loads(lines.next() or b"null")
            except (OSError, ValueError):
                got = None
            told(got if isinstance(got, dict) else None)
            if got is None:
                return
    threading.Thread(target=read, name="own-window-app", daemon=True).start()


class Channel:
    """The window's way back to the app while it takes over what plays there:
    its standard output, which nothing else in this process writes to then."""

    def __init__(self) -> None:
        self._out = os.dup(1)
        nowhere = os.open(os.devnull, os.O_WRONLY)
        os.dup2(nowhere, 1)
        os.close(nowhere)

    def say(self, word: str) -> None:
        try:
            os.write(self._out, line({"say": word}))
        except OSError:
            log.info("own window: the app is gone")



# -- the app's side -------------------------------------------------------------------

def argv() -> list[str]:
    """This app as a window of its own: the frozen program or its AppImage
    itself, else Python on this very copy."""
    from .standby import app_argv
    cmd = app_argv(FLAG)
    if not getattr(sys, "frozen", False) and not Path(cmd[1]).is_file():
        return [cmd[0], "-m", "dopeiptv.launcher", FLAG]       # installed: no dopeiptv.py
    return cmd


def environment() -> dict[str, str]:
    """The window's environment: a program of its own, that outlives the
    app - never a part of this frozen copy's run, nor writing in its log."""
    from .standby import child_env
    env = child_env()
    env.pop("DOPEIPTV_LOG_FILE", None)
    if env.get("DOPE_SPELLOGG"):
        name, end = os.path.splitext(env["DOPE_SPELLOGG"])
        env["DOPE_SPELLOGG"] = f"{name}-fonster{end}"
    return env


class Outbox:
    """The window's standard input, written beside the caller, a line after
    the other: a pipe holds less than a packet on some systems. Closed once
    *lines* of them are written."""

    def __init__(self, pipe: Any, lines: int = 1) -> None:
        self._pipe, self._left = pipe, lines
        self._out: queue.SimpleQueue[bytes] = queue.SimpleQueue()
        self.thread = threading.Thread(target=self._write, name="own-window", daemon=True)
        self.thread.start()

    def put(self, data: bytes) -> None:
        """The next line; b"" for one that did not come to be."""
        self._out.put(data)

    def _write(self) -> None:
        try:
            while self._left > 0:
                self._left -= 1
                self._pipe.write(self._out.get())
                self._pipe.flush()
            self._pipe.close()
        except (OSError, ValueError) as e:
            log.info("own window: it did not take what to play (%s)", type(e).__name__)


def hand_over(pipe: Any, data: bytes, lines: int = 1) -> Outbox:
    """*data* on its way to the window, the first of *lines* lines."""
    out = Outbox(pipe, lines)
    out.put(data)
    return out
