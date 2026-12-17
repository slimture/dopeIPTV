"""An encrypted channel decrypted here, no Qt.

A ClearKey stream (its keys from the playlist or its key server, core/
stream_extras.py) is read by the app's own ffmpeg, its picture and sound
copied unchanged - decrypted - into MPEG-TS, and that is what the rewind
buffer takes in place of a provider's answer (``opener``: an Ingest's). So
such a channel rewinds, records from the buffer and is cast from it to a
Chromecast like any other - on the one connection ffmpeg holds; the player
plays the buffer and needs no key at all. A scheduled recording reads it
the same way (its own connection, core/recording.Feed; an HLS one through
``reader``). Server mode still hands no such channel to another device
(services/share.kept_out).

What opens the stream reaches ffmpeg none of it in its arguments, which
every account on a Linux computer reads (``reader``):

- the address: an alias through the app's bridge (core/net_bridge.py), the
  bridge's key in ffmpeg's environment alone, the channel's own headers and
  the person's added by the bridge;
- the keys: options of the stream's own reader in a private concat list
  (core/player_exec.private_file: 0600, deleted after HANDOFF_S) - as a
  recording of such a stream has always had them;
- one picture quality: picked by the bridge from the manifest it hands on
  (core/manifest_pick.py, the person's cap) - FFmpeg's concat reader opens
  the stream's reader with every version of it wanted, and a DASH channel's
  five qualities were all fetched.

FFmpeg 5 or later (the list's option lines; HLS segments' keys,
``seg_format_options``); several keys by key id from 8.1. Without one - no
ffmpeg, an older one, no key yet, a DRM nothing here opens - the channel
plays as before, straight from its server with its keys in the player and
no rewind buffer (``ready``). So does a finished file (a static DASH
manifest, an HLS playlist that ends - core/stream_extras.on_demand): the
buffer takes a stream to go on, and opened a 60-second clip again from its
start as it ended, the picture standing still; straight from its server
it seeks and has its length. Whether it is one is read before it plays
(``wants_look``: its manifest, once)."""
from __future__ import annotations

import re
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from .log import log
from .privacy import url_for_log

#: A private list's name, kept apart from the recorder's own.
LIST_PREFIX = "dopeiptv-decrypt-"
#: ffmpeg's read of the stream gives up after this long without a byte (µs),
#: so a stalled server ends the run and the buffer's reconnect takes over.
RW_TIMEOUT_US = 20_000_000

_DATED = re.compile(r"(\d{4})-\d{2}-\d{2}-git")

_lock = threading.Lock()
_versions: dict[str, str] = {}


def ffmpeg() -> str | None:
    """The app's ffmpeg: the one a packaged build bundles, else the
    system's (the recorder's own)."""
    from .recording import RecordingManager
    return RecordingManager.ffmpeg()


def version_of(exe: str) -> str:
    """*exe*'s version word ("8.1.4", "n7.1", "N-118000-g..."), asked once;
    "" for one that says nothing."""
    with _lock:
        if exe in _versions:
            return _versions[exe]
    from .player_exec import NO_WINDOW
    word = ""
    try:
        out = subprocess.run([exe, "-hide_banner", "-version"], capture_output=True, text=True,
                             timeout=10, creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
        word = (out.stdout.split() + ["", "", ""])[2]
    except (OSError, ValueError, subprocess.SubprocessError):
        word = ""
    with _lock:
        _versions[exe] = word
    return word


def can_read(version: str) -> bool:
    """Whether an ffmpeg of *version* reads keys from a concat list's option
    lines: 5.0 and later, and a build from FFmpeg's git - one dated from 2022
    on too, as Windows' builds name theirs ("2025-01-02-git-...")."""
    text = str(version or "").strip()
    if text.startswith(("N-", "git")):
        return True
    dated = _DATED.match(text)
    if dated:
        return int(dated.group(1)) >= 2022
    head = text.lstrip("nN").split(".", 1)[0]
    return head.isdecimal() and int(head) >= 5


def ready(url: str) -> bool:
    """Whether *url* is an encrypted channel the app's own ffmpeg decrypts
    into the rewind buffer: ClearKey with its keys at hand (no DRM nothing
    here opens), an http(s) address, an ffmpeg that can. A cheap answer -
    the ffmpeg's version is asked once."""
    from . import stream_extras
    extras = stream_extras.of(url)
    if extras is None or not extras.encrypted or extras.protected:
        return False
    if not str(url).lower().startswith(("http://", "https://")):
        return False
    # A finished file plays straight from its server (the module's docstring).
    if stream_extras.on_demand(url):
        return False
    if not stream_extras.keys_for(url, extras):
        return False
    exe = ffmpeg()
    if not exe or not can_read(version_of(exe)):
        return False
    kind = reader_kind(url)
    from . import media_check
    if kind and not media_check.ffmpeg_reads(exe, kind):
        _say_once(f"no-{kind}", "decrypt here: this ffmpeg (%s) has no %s reader - "
                  "the channel plays straight from its server", version_of(exe) or "?", kind)
        return False
    return True


def wants_look(url: str) -> bool:
    """Whether *url*'s manifest is to be read before it plays: a stream the
    app would decrypt into the buffer (``ready``) whose kind is not known -
    a finished file plays straight from its server instead
    (core/stream_extras.look_on_demand, on a worker)."""
    from . import stream_extras
    return not stream_extras.kind_known(url) and ready(url)


def reader_kind(url: str) -> str:
    """The ffmpeg reader an encrypted stream at *url* needs: "dash" for a
    DASH manifest, "hls" for an HLS playlist, "" for anything else."""
    from . import stream_extras
    if stream_extras.is_dash(url):
        return "dash"
    try:
        path = urlsplit(url).path.lower()
    except ValueError:
        return ""
    return "hls" if path.endswith(".m3u8") else ""


_said: set[str] = set()


def _say_once(key: str, msg: str, *args: Any) -> None:
    with _lock:
        if key in _said:
            return
        _said.add(key)
    log.info(msg, *args)


#: Why the buffer gives an encrypted channel up (NotAStream's words): the
#: app's ffmpeg sent nothing of it - the player plays it as before.
NOT_DECRYPTED = "an encrypted stream the app's ffmpeg could not read"


@dataclass
class Reader:
    """How ffmpeg reads an encrypted stream (``reader``): *args* its input
    (the private list and what may read it), *env* its environment (the
    bridge's key), ``close`` once it is done - the alias answers no more,
    the list is gone."""

    args: list[str] = field(repr=False)
    env: dict[str, str] | None = field(repr=False)
    _done: list[Callable[[], None]] = field(default_factory=list, repr=False)

    def close(self) -> None:
        done, self._done = self._done, []
        for fn in done:
            try:
                fn()
            except Exception as e:          # never in the way of stopping
                log.debug("decrypt here: letting go: %s", e)


def _headers(src: dict | None, url: str, extras: Any) -> tuple[dict[str, str], str]:
    """(the headers the bridge adds, the user agent ffmpeg sends): the
    channel's own (its playlist's), the person's own over them, as the
    player and a recording send them (core/stream_extras.merged)."""
    from . import agent_fallback, nerd, stream_extras
    from .dvr_ingest import USER_AGENT
    n = nerd.current()
    theirs = extras.header_dict() if extras is not None and extras.http else {}
    headers = stream_extras.merged(n.headers(src) if n.on else {}, theirs)
    named = next((v for k, v in headers.items() if k.lower() == "user-agent"), "")
    headers = {k: v for k, v in headers.items() if k.lower() != "user-agent"}
    agent = ((n.own_user_agent(src) if n.on else "") or named
             or (n.user_agent(src, url) if n.on else agent_fallback.agent(url, USER_AGENT)))
    return headers, agent


def reader(src: dict | None, url: str, exe: str, *, extra: list[str] | None = None) -> Reader | None:
    """How *exe* reads the encrypted stream of source *src* at *url* -
    nothing of its address or keys in its arguments (the module's
    docstring) - or None when it cannot be handed over so (no bridge, no
    private file, no keys): nothing is started then. *extra*: more of the
    reader's options for the list (["-key", "value", ...])."""
    from . import manifest_pick, nerd, net_bridge, stream_extras
    from .player_exec import BRIDGED_PROTOCOLS, concat_list, drop_file, private_file
    extras = stream_extras.of(url, use=True)
    keys = stream_extras.keys_for(url, extras)
    if not keys:
        return None
    headers, agent = _headers(src, url, extras)
    # What the player plays: within the person's cap.
    way = net_bridge.hand_over(src, url, headers,
                               pick=manifest_pick.picker(nerd.current().hls_cap()))
    if way is None or not way.bridged:
        if way is not None:
            way.close()
        return None
    many = stream_extras.takes_many(version_of(exe))
    opts = ["-user_agent", agent, "-rw_timeout", str(RW_TIMEOUT_US), *(extra or [])]
    for k, v in stream_extras.lavf_keys(keys, many,
                                        hls=not stream_extras.is_dash(url)).items():
        opts += [f"-{k}", v]
    listed = private_file(concat_list(way.address, opts), LIST_PREFIX, ".ffconcat")
    if not listed:
        way.close()
        return None
    if len([1 for kid, _k in keys if kid]) > 1 and not many:
        log.info("decrypt here: this ffmpeg (%s) takes one key - the stream's other tracks "
                 "may not play", version_of(exe) or "unknown")
    return Reader(["-f", "concat", "-safe", "0", "-protocol_whitelist",
                   "file," + BRIDGED_PROTOCOLS, "-i", listed], way.env,
                  [way.close, lambda: drop_file(listed)])


def open_stream(src: dict | None, url: str, exe: str | None = None) -> Any:
    """(an Ingest opener's answer) ffmpeg's decrypted MPEG-TS of the stream
    at *url*, read as a provider's answer is (core/restream._Piped) - the one
    connection to the provider is ffmpeg's, closed with it. NotAStream when
    it cannot be read so: the buffer gives up on it and the player plays it
    as before."""
    from . import offline
    from .dvr_ingest import NotAStream
    from .player_exec import NO_WINDOW
    from .restream import NO_PRIVATE_WAY
    if offline.stream_refusal(url):
        raise NotAStream("offline mode: not on the internet")
    exe = exe or ffmpeg()
    if not exe:
        raise NotAStream("no ffmpeg to decrypt it")
    way = reader(src, url, exe)
    if way is None:
        raise NotAStream(NO_PRIVATE_WAY)
    cmd = [exe, "-nostdin", "-hide_banner", "-loglevel", "error", *way.args,
           "-map", "0:v?", "-map", "0:a?", "-c", "copy", "-f", "mpegts", "pipe:1"]
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=way.env, creationflags=NO_WINDOW)
    except BaseException:
        way.close()
        raise
    log.info("decrypt here: %s - read by ffmpeg through the bridge, its keys in a private list",
             url_for_log(url))
    return _decrypted(proc, way.close, Said(proc.stderr))


#: How much of what ffmpeg says is kept for the log (its last words).
SAID_MAX = 2000
_ALIAS = re.compile(r"[\w.-]*\.stream\.invalid\S*")


class Said:
    """What ffmpeg writes to its error output, drained on a thread of its own
    (a full pipe would stop it) and its last ``SAID_MAX`` characters kept -
    for the log when it ended without a byte: why the channel could not be
    read, which the log never said ("could not read" alone). The bridge's
    alias in it is left out (``words``); the keys the log masks itself."""

    def __init__(self, pipe: Any) -> None:
        self._tail = ""
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        if pipe is not None:
            self._thread = threading.Thread(target=self._drain, args=(pipe,), daemon=True,
                                            name="decrypt-said")
            self._thread.start()

    def _drain(self, pipe: Any) -> None:
        try:
            for chunk in iter(lambda: pipe.read(4096), b""):
                text = chunk.decode("utf-8", "replace")
                with self._lock:
                    self._tail = (self._tail + text)[-SAID_MAX:]
        except (OSError, ValueError):
            pass

    def words(self, wait: float = 1.0) -> str:
        """The last of what ffmpeg said, on one line, the alias left out."""
        if self._thread is not None:
            self._thread.join(wait)
        with self._lock:
            text = self._tail
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        return _ALIAS.sub("<the stream>", " | ".join(lines))[-SAID_MAX:]


def _decrypted(proc: Any, done: Callable[[], None], said: Said | None = None) -> Any:
    """ffmpeg's output as the Ingest reads a provider's answer, which says
    NotAStream when ffmpeg ended without a byte and an error: its keys or
    its stream it could not read. On a first try the buffer then gives the
    channel up and the player plays it as before (core/dvr_pool's refusal);
    after a stream it is a failed try like any."""
    from .dvr_ingest import NotAStream
    from .restream import _Piped

    class Decrypted(_Piped):
        def iter_content(self, size: int) -> Any:
            got = False
            for data in super().iter_content(size):
                got = True
                yield data
            if got:
                return
            try:
                code = self.proc.wait(5.0)
            except subprocess.TimeoutExpired:
                return
            if code not in (0, None):
                words = said.words() if said is not None else ""
                log.info("decrypt here: ffmpeg ended (%s) without a byte: %s", code,
                         words or "it said nothing")
                raise NotAStream(NOT_DECRYPTED)

    return Decrypted(proc, done)


def opener(src: dict | None, then: Callable[..., Any]) -> Callable[..., Any]:
    """An Ingest opener for source *src*: an encrypted channel the app
    decrypts (``ready``) read through ``open_stream``, every other one by
    *then* as before."""
    def open_it(url: str, **kw: Any) -> Any:
        if ready(url):
            return open_stream(src, url)
        return then(url, **kw)
    return open_it
