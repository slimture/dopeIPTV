"""The app's own player (dopeplayer) as a cast's converter.

It reads the stream, copies its picture or makes it H.264 (cast_picture.py),
and makes sound the TV has no decoder for into AAC - or, for one that takes
it, E-AC-3 with every channel left -, all inside the app: no other program
is started. Three
things here, for the Chromecast's bridge, the Apple TV's and the pieces of
an archive (cast_bridge.py, airplay_bridge.py, cast_feed.py):

- ``look``: what a stream holds - its tracks, numbered as the player numbers
  them, the picture's size, the length.
- ``Conversion``: one run, from an address or from bytes the app reads
  itself, to MP4 in one piece, to HLS or to MPEG-TS. It is asked and ended
  the way a process is (``poll``, ``wait``, ``terminate``).
- ``Folder``: the HLS files a run writes, with the playlist cut down to the
  sound and the subtitle that were chosen.

An http(s) address is read through the app's bridge (core/net_bridge
.hand_over), which guards where a playlist or a redirect may lead and adds
the login and the source's own headers. No address is ever logged here.
"""
from __future__ import annotations

import atexit
import os
import re
import subprocess
import threading
import time
import weakref
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

from ..core import net_bridge, own_convert
from ..core.log import log
from . import cast_picture

#: The names the rest of the app knows the formats by.
_CODECS = {"Mpeg2Video": "mpeg2video", "MPEG": "mp2", "MP3": "mp3", "AC-3": "ac3", "E-AC-3": "eac3", "PCM": "pcm_s16le", "DVB": "dvb_subtitle", "CEA-608": "eia_608", "CEA-708": "eia_708",
           "Teletext": "dvb_teletext", "SRT": "subrip", "Pgs": "hdmv_pgs_subtitle", "VobSub": "dvd_subtitle", "Tx3g": "mov_text"}
VIDEO, AUDIO, TEXT = 0, 1, 2
#: How long a look into a stream may take before the cast goes on without it.
LOOK_S = 25.0
_TICK = 0.05
_PACE_S = 20.0              # when a run says how fast it makes a picture

#: What a source may be: an address, a file, or bytes the app reads itself.
Source = "str | Callable[[int], bytes]"
#: Takes what is ready: (the file's name in HLS else None, its bytes - None
#: when it is to go away, the run's *stopping*). False ends the run.
Taker = Callable[["str | None", "bytes | None", threading.Event], bool]

_failed_said = False
_running: weakref.WeakSet[Conversion] = weakref.WeakSet()


def _module() -> Any:
    """dopeplayer, or None where it cannot be loaded."""
    global _failed_said
    try:
        import dopeplayer
        return dopeplayer
    except Exception as e:      # noqa: BLE001 - no library, or another version of it
        if not _failed_said:
            _failed_said = True
            log.warning("cast: the app's own player could not be loaded (%s) - nothing can be converted",
                        type(e).__name__)
        return None


def available() -> bool:
    return _module() is not None


def codec_name(raw: bytes) -> str:
    name = raw.decode("utf-8", "replace")
    return _CODECS.get(name, name.lower())


def _no_address(words: str) -> str:
    """The player's own *words* with the address in them, or what stands for
    it, taken out: they are logged."""
    return re.sub(r"\b[a-z][a-z0-9+.-]*://\S*?(?=:?(?:\s|$))", "the stream", words, flags=re.I)


# -- reaching a stream -----------------------------------------------------------

def _http(url: str) -> bool:
    return url.lower().startswith(("http://", "https://"))


def _reach(player: Any, url: str, way: net_bridge.Handoff | None, agent: str) -> str:
    """Set *player* up to read *url*; the address it is to open."""
    if not _http(url):
        return url
    if way is None or way.bridge is None:
        raise RuntimeError("no way to the stream")      # never the address itself
    player.set("proxy", way.bridge.address)
    if agent:
        player.set("user-agent", agent)
    return way.address


def empty() -> dict[str, Any]:
    return {"video": "", "audio": [], "subtitle": [], "duration": 0.0, "height": 0, "fps": 0.0}


def look(url: str, way: net_bridge.Handoff | None = None, agent: str = "",
         timeout: float = LOOK_S) -> dict[str, Any]:
    """What the stream at *url* holds, read by *way*: its picture's codec,
    ``height`` and ``fps``, its length, and its sound tracks and subtitles.
    ``index`` counts a track among its own kind, as the player's track list
    does; a subtitle's ``number`` counts among those that are text, the only
    ones HLS gets. Empty on any failure: not knowing is a reason to offer no
    choice, never one to refuse a cast."""
    module = _module()
    if module is None:
        return empty()
    box: list[dict[str, Any]] = []

    def work() -> None:
        player = module.Player()
        try:
            contents, rows = player.look(_reach(player, url, way, agent))
            box.append(_listed(contents, rows))
        except Exception as e:      # noqa: BLE001 - whatever is wrong with the stream
            log.info("cast: could not look into the stream (%s)", _no_address(str(e)))
        finally:
            player.close()

    worker = threading.Thread(target=work, name="cast-look", daemon=True)
    worker.start()
    worker.join(timeout)
    if not box:
        return empty()
    log.info("cast: the stream is %s, with %d sound track(s) and %d subtitle(s)", box[0]["video"] or "without a picture",
             len(box[0]["audio"]), len(box[0]["subtitle"]))
    return box[0]


def _listed(contents: Any, rows: Any) -> dict[str, Any]:
    out = empty()
    out["duration"] = max(0.0, float(contents.seconds))
    for row in rows:
        codec = codec_name(row.codec)
        if row.kind == VIDEO:
            if not out["video"]:
                out.update(video=codec, height=int(row.height), fps=round(float(row.rate), 3))
            continue
        tracks = out["audio" if row.kind == AUDIO else "subtitle"]
        number = int(row.text_number) if row.kind == TEXT else int(getattr(row, "audio_number", len(tracks)))
        tracks.append({
            "index": len(tracks), "number": number, "codec": codec,
            "lang": row.language.decode("utf-8", "replace").strip(), "title": row.name.decode("utf-8", "replace").strip(),
            "default": bool(row.is_default), "described": bool(row.described), "forced": bool(getattr(row, "forced", 0)), "channels": int(row.channels)})
    return out


def lost_picture(name: str | None, data: bytes) -> bool:
    """Whether what the player hands over - HLS's master playlist, an MP4's
    opening - has no picture in it: one it was to make over and could not
    read (H.264 in 4:4:4) is left out, not said."""
    if name is None:
        return b"moov" in data[:4096] and not any(c in data for c in (b"avc1", b"avc3", b"hvc1", b"hev1"))
    return name == MASTER and b"main.m3u8" not in data


def number_texts(subtitles: list[dict[str, Any]]) -> None:
    """Give *subtitles* - every one a stream holds, in order - the
    ``number`` ``look`` gives them: -1 for one that is a picture."""
    count = 0
    for each in subtitles:
        text = str(each.get("codec") or "").lower() not in cast_picture.BITMAP_SUBS
        each["number"] = count if text else -1
        count += text


# -- one run ---------------------------------------------------------------------

class Conversion:
    """*source* made into *form* ("mp4", "hls" or "ts") and handed to *to*
    until it ends or ``terminate``. Raises when it cannot begin. *track*:
    the one sound to take, by its number in the stream. *let_go*:
    makes a *source* that is waiting for bytes answer, called as it stops.
    *at_end*: told how it went (0 when all there was of it was made, the player's
    words, its DOPE_REASON and ``missing``) by a run that ended by itself, before
    ``poll`` says so. ``missing``: pieces of an HLS film its server did not
    have, which were left out. *live*: a broadcast (cast_picture.ask).
    *most*: no HLS piece is longer, cut between key frames where it must."""

    pid = 0

    def __init__(self, source: Any, to: Taker, form: str, *, sound: str = "copy", segment: float = 6.0,
                 window: int = 0, start: float = 0.0, language: str = "", agent: str = "",
                 way: net_bridge.Handoff | None = None, picture: cast_picture.Picture | None = None,
                 track: int | None = None, let_go: Callable[[], None] | None = None,
                 at_end: Callable[[int, str, int, int], None] | None = None, live: bool | None = None,
                 most: float = 0.0) -> None:
        module = _module()
        if module is None:
            raise RuntimeError("no player of the app's own")
        self.returncode: int | None = None
        #: Why it ended or waits, in the player's words (never an address).
        self.error = ""
        self.seconds = 0.0
        self.joined = self.reason = self.missing = 0
        self.stopping = threading.Event()
        self._ended = threading.Event()
        self._let_go, self._at_end = let_go, at_end
        self._began, self._told, self._made = time.monotonic(), 0, picture is not None
        self._player = player = module.Player()
        try:
            for name, value in (("record-format", form), ("record-audio", sound), ("record-segment", segment),
                                ("record-window", window), ("audio-language", language)):
                player.set(name, value)
            if most:
                player.set("record-segment-most", most)
            if track is not None:
                player.set("record-audio-track", track)
            cast_picture.ask(player, picture, live)
            opened = source if callable(source) else _reach(player, source, way, agent)
            if not player.convert(opened, self._taking(to), start=start):
                raise OSError(_no_address(player.record_error or "the player did not begin"))
        except BaseException:
            player.close()
            raise
        _running.add(self)
        threading.Thread(target=self._watch, name="cast-converter", daemon=True).start()

    def _taking(self, to: Taker) -> Callable[[str | None, bytes | None], bool]:
        stopping = self.stopping

        def take(name: str | None, data: bytes | None) -> bool:
            try:
                return not stopping.is_set() and to(name, data, stopping)
            except Exception as e:      # noqa: BLE001 - a full disk, a folder gone
                if not stopping.is_set():
                    log.warning("cast: what was made could not be kept (%s)", getattr(e, "strerror", None) or type(e).__name__)
                return False
        return take

    def _watch(self) -> None:
        player, code = self._player, 1
        try:
            while True:
                now = player.recording
                self.seconds, self.joined = now.seconds, now.joined
                self.reason, self.missing = int(getattr(now, "reason", 0)), int(getattr(now, "missing", 0))
                self.error = _no_address(player.record_error or "")
                self._say(player)
                if now.state not in (1, 2):
                    code = 0 if own_convert.made_all(now.state, self.reason, self.error) else 1
                    break
                if self.stopping.wait(_TICK):
                    break
        except Exception as e:      # noqa: BLE001 - said, and the run is over
            self.error = type(e).__name__
        finally:
            asked = self.stopping.is_set()
            self.stopping.set()
            if self._let_go is not None:
                self._let_go()
            player.close()                      # the connection is closed when it returns
            if self.missing:
                log.info("cast: %d piece(s) of the stream were not on its server and were left out", self.missing)
            if self._at_end is not None and not asked:
                self._at_end(code, self.error, self.reason, self.missing)
            self.returncode = code
            self._ended.set()

    def _say(self, player: Any) -> None:
        """What the player tells of the run, and once how fast a picture is
        made: less than the film's own pace is a TV that stands still."""
        for number, words in player.events(self._told) if hasattr(player, "events") else ():
            self._told = number
            log.info("cast converter: %s", _no_address(words))
        ran = time.monotonic() - self._began
        if self._made and ran >= _PACE_S:
            self._made = False
            log.info("cast converter: %.0f s of picture made in %.0f s", self.seconds, ran)

    def poll(self) -> int | None:
        return self.returncode if self._ended.is_set() else None

    def wait(self, timeout: float | None = None) -> int:
        if not self._ended.wait(timeout):
            raise subprocess.TimeoutExpired("dopeplayer", timeout or 0.0)
        return self.returncode or 0

    def terminate(self) -> None:
        self.stopping.set()
        if self._let_go is not None:
            self._let_go()

    kill = terminate


@atexit.register
def _end_all() -> None:
    """No run may call back into a Python that is going away."""
    runs = list(_running)
    for run in runs:
        run.terminate()
    end = time.monotonic() + 2.0
    for run in runs:
        run._ended.wait(max(0.0, end - time.monotonic()))


def cut_short(code: int, reason: int, missing: int) -> str:
    """Why a run that says it is done (*code* 0) is not the whole stream, ""
    when it is: the player leaves out what the server no longer has and ends
    as if all were made, its DOPE_REASON and the pieces *missing* telling. A
    track the format had no place for (10) is no such thing, but hides one."""
    return "not all of it was on its server" if not code and (
        missing or reason not in (0, own_convert.FORMAT)) else ""


_REFUSED = re.compile(r"^(\w+) kan inte sparas i ")


def unfit_picture(error: str) -> str:
    """The codec of a picture the player said it cannot put in the format
    asked for, "" for any other *error*."""
    hit = _REFUSED.match(error or "")
    return codec_name(hit.group(1).encode()) if hit else ""


# -- the HLS files -----------------------------------------------------------------

MASTER = "master.m3u8"


class Wanted(NamedTuple):
    """A track as it was chosen: where it stands among its kind and what is
    known of it, so that another is never taken in its place."""

    number: int
    lang: str = ""
    title: str = ""
    described: bool = False

    @classmethod
    def of(cls, track: dict[str, Any] | None) -> Wanted | None:
        if track is None:
            return None
        number = track.get("number")
        number = track.get("index") if number is None else number
        # The player's track list says of a teletext page that it is one.
        title = str(track.get("title") or "").removeprefix("teletext").strip()
        return cls(int(number or 0), str(track.get("lang") or ""), title,
                   bool(track.get("described")))


_ATTRIBUTE = re.compile(r'([A-Z0-9-]+)=("[^"]*"|[^,"]*)')


def find(entries: list[dict[str, str]], want: Wanted) -> dict[str, str] | None:
    """The rendition *want* is. By its number when its language agrees; a
    track that had nothing to say when the playlist was made is not in it,
    and then the only one of the language (and the name) is meant."""
    spoken = [e for e in entries if e.get("LANGUAGE", "") == want.lang and ("describes-video" in e.get("CHARACTERISTICS", "")) == want.described]
    if 0 <= want.number < len(entries) and (entries[want.number] in spoken or not want.lang):
        return entries[want.number]
    named = [e for e in spoken if want.title and e.get("NAME") == want.title] or spoken
    return named[0] if len(named) == 1 else None


def subtitles_in(master: str) -> list[dict[str, str]]:
    """The subtitles an HLS playlist lists, in their order."""
    rows = ({k: v.strip('"') for k, v in _ATTRIBUTE.findall(line.partition(":")[2])}
            for line in master.splitlines() if line.startswith("#EXT-X-MEDIA:"))
    return [row for row in rows if row.get("TYPE") == "SUBTITLES"]


SURROUND = frozenset({"ac3", "eac3"})


def sound_for(takes: bool, track: dict[str, Any] | None, codecs: list[str] | tuple[str, ...] = ()) -> str:
    """How the sound goes ("record-audio"): "eac3" to a receiver that *takes*
    AC-3 and E-AC-3 - both left as they are, any other with more than two
    channels made E-AC-3 with all of them -, where the *track* chosen, or
    else the stream (its *codecs*), is such a one; else "aac", in stereo."""
    if not takes:
        return "aac"
    if track is not None and track.get("codec"):
        many = int(track.get("channels") or 0) > 2
        return "eac3" if many or str(track["codec"]).lower() in SURROUND else "aac"
    return "eac3" if SURROUND.intersection(codecs) else "aac"


#: The sound a CODECS names, by what starts its name.
SOUNDS = ("mp4a", "ac-3", "ec-3", "opus", "flac", "alac", "dts", "mlpa")


def sound_in(init: bytes) -> str:
    """The sound an MP4's opening announces, as a CODECS name starts."""
    at = init.find(b"stsd")
    while at >= 0:
        name = init[at + 16:at + 20].decode("latin-1").lower()
        if name in SOUNDS:
            return name
        at = init.find(b"stsd", at + 4)
    return ""


def choose(master: str, audio: Wanted | None, subs: Wanted | None,
           sound: Callable[[str], str] = lambda _uri: "") -> tuple[str, set[str], bool]:
    """*master* with only the sound and the subtitle to be played: no more
    than one rendition of each is left for a TV to pick wrongly from, and the
    subtitle is asked to be shown. *sound* tells what a sound's playlist
    holds (``sound_in``), so that CODECS names no other. Sounds of different
    formats are groups of their own, each with a line for the picture: only
    the kept sound's is left. Returns it, the playlists it names and
    whether every wish was met."""
    lines, met, named = master.splitlines(), True, set()
    media = {line: {k: v.strip('"') for k, v in _ATTRIBUTE.findall(line.partition(":")[2])}
             for line in lines if line.startswith("#EXT-X-MEDIA:")}
    keep: dict[str, dict[str, str]] = {}
    for kind, want in (("AUDIO", audio), ("SUBTITLES", subs)):
        entries = [e for e in media.values() if e.get("TYPE") == kind]
        found = find(entries, want) if want is not None else None
        met = met and (want is None or found is not None or kind == "AUDIO" and not entries)
        if kind == "AUDIO" and found is None and entries:
            found = next((e for e in entries if e.get("DEFAULT") == "YES"), entries[0])
        if found is not None:
            keep[kind] = found
    out: list[str] = []
    group = keep.get("AUDIO", {}).get("GROUP-ID", "")
    own_group = f'AUDIO="{group}"'
    several = any(own_group in line for line in lines if line.startswith("#EXT-X-STREAM-INF:"))
    skip = False
    for line in lines:
        if skip:                            # the address of a line left out
            skip = False
            continue
        if several and line.startswith("#EXT-X-STREAM-INF:") and own_group not in line:
            skip = True
            continue
        entry = media.get(line)
        if entry is not None:
            if entry is not keep.get(entry.get("TYPE", "")):
                continue
            named.add(entry["URI"])
            line = line.replace("DEFAULT=NO", "DEFAULT=YES")
            if entry["TYPE"] == "SUBTITLES" and "FORCED=" not in line:
                line += ",FORCED=NO"
        elif line.startswith("#EXT-X-STREAM-INF:"):
            if "SUBTITLES" not in keep:
                line = re.sub(r',SUBTITLES="[^"]*"', "", line)
            own = sound(keep["AUDIO"]["URI"]) if "AUDIO" in keep else ""
            if own:
                line = re.sub(r'CODECS="([^"]*)"', lambda m, own=own: 'CODECS="' + ",".join(
                    c for c in m.group(1).split(",") if not c.lower().startswith(SOUNDS)
                    or c.lower().startswith(own)) + '"', line)
        elif line and not line.startswith("#"):
            named.add(line)
        out.append(line)
    return "\n".join(out) + "\n", named, met


def start_at_beginning(playlist: bytes) -> bytes:
    """A playlist without its end yet reads as live to a player, which
    starts at its newest segments: the moment asked for is its first one.
    EXT-X-START says so (RFC 8216 4.3.5.2)."""
    if b"#EXT-X-START" in playlist or not playlist.startswith(b"#EXTM3U"):
        return playlist
    head, sep, rest = playlist.partition(b"\n")
    return head + sep + b"#EXT-X-START:TIME-OFFSET=0,PRECISE=YES\n" + rest


def start_behind(playlist: bytes, seconds: float) -> bytes:
    """A channel's playlist that has the TV begin *seconds* before its end -
    at its beginning when it is shorter - so that what the TV has not played
    is a reserve, not the three segments a player takes by itself."""
    if b"#EXT-X-START" in playlist or not playlist.startswith(b"#EXTM3U"):
        return playlist
    head, sep, rest = playlist.partition(b"\n")
    return head + sep + b"#EXT-X-START:TIME-OFFSET=-%.1f\n" % seconds + rest


_SEGMENT = re.compile(r"^(.+)-(\d+)\.(m4s|vtt)$")


class Folder:
    """The files of one HLS run, in *path*. ``put`` takes them from the run:
    each whole at once, a playlist never half written. With *cap*, the run
    waits while more than that many bytes lie ahead of the TV: a film is not
    fetched faster than somebody might see it, and a pause costs no more.
    With *room* - all that a private cast may take in memory - what the TV is
    well past goes as that fills, and the run waits when nothing more can."""

    def __init__(self, path: str, audio: dict[str, Any] | None = None, subs: dict[str, Any] | None = None,
                 from_start: bool = False, cap: int = 0, room: int = 0) -> None:
        self.path, self.cap, self.from_start = path, cap, from_start
        self._audio, self._subs = Wanted.of(audio), Wanted.of(subs)
        self._lists: set[str] | None = None     # the playlists that are kept, once chosen
        self._segments: dict[int, int] = {}     # number -> bytes, of what the TV counts by
        self._asked = -1                        # the furthest segment the TV has asked for
        self._seconds, self.count, self.ended = 0.0, 0, False
        self._leading = ""
        self.room, self.first = room, 0         # the first segment there still is
        self._have: dict[str, dict[int, int]] = {}      # with a room: playlist -> number -> bytes
        self._at: dict[str, int] = {}           # ... and the segment the TV asked it for last
        self._lengths: list[float] = []         # ... and the seconds of each
        self._changed = threading.Condition()
        os.makedirs(path, exist_ok=True)

    # -- from the run

    def put(self, name: str | None, data: bytes | None, stopping: threading.Event) -> bool:
        if name is None:
            return False
        file = Path(self.path, name)
        if data is None:
            file.unlink(missing_ok=True)
            hit = _SEGMENT.match(name)
            if hit:
                with self._changed:             # gone from a window: not ahead of anybody
                    self._have.get(hit.group(1), {}).pop(int(hit.group(2)), None)
                    if hit.group(1) == self._leading:
                        self._segments.pop(int(hit.group(2)), None)
            return True
        hit = _SEGMENT.match(name)
        listed = hit.group(1) if hit else name.partition("-init")[0].removesuffix(".m3u8")
        if name == MASTER:
            data = self._chosen(data)
        elif self._lists is not None and listed + ".m3u8" not in self._lists:
            return True                         # a track nobody chose
        leads = listed == (self._leading or "main") or not self._leading and listed.startswith("audio")
        if name.endswith(".m3u8") and name != MASTER:
            if leads:
                self._read(data)
            if self.from_start:
                data = start_at_beginning(data)
        if hit and leads:
            self._wait(listed, int(hit.group(2)), len(data), stopping)
        if hit and self.room:
            with self._changed:
                self._have.setdefault(listed, {})[int(hit.group(2))] = len(data)
        half = file.with_name(name + ".tmp")
        half.write_bytes(data)
        os.replace(half, file)
        return not stopping.is_set()

    def _chosen(self, data: bytes) -> bytes:
        text, self._lists, met = choose(data.decode("utf-8", "replace"), self._audio, self._subs, self._sound)
        self._leading = "main" if "main.m3u8" in self._lists else min(self._lists).removesuffix(".m3u8")
        if not met:
            log.info("cast: a chosen track is not in the stream any more - playing without it")
        for each in os.listdir(self.path):
            hit = _SEGMENT.match(each)
            listed = hit.group(1) if hit else each.partition("-init")[0].removesuffix(".m3u8")
            if listed + ".m3u8" not in self._lists and each != MASTER:
                Path(self.path, each).unlink(missing_ok=True)
                self._have.pop(listed, None)
        return text.encode()

    def _sound(self, uri: str) -> str:
        try:
            return sound_in(Path(self.path, uri.removesuffix(".m3u8") + "-init.mp4").read_bytes())
        except OSError:
            return ""

    def _read(self, playlist: bytes) -> None:
        with self._changed:
            self._seconds = written(playlist)
            self.count = sum(1 for line in playlist.splitlines() if line.strip() and not line.startswith(b"#"))
            self.ended = b"#EXT-X-ENDLIST" in playlist
            if self.room:
                self._lengths = lengths(playlist)
            self._changed.notify_all()

    def _wait(self, listed: str, number: int, size: int, stopping: threading.Event) -> None:
        with self._changed:
            self._segments[number] = size
            while not stopping.is_set() and (self.cap and self.ahead() - size >= self.cap
                                             or self.room and not self._fits(listed, size)):
                self._changed.wait(0.2)

    #: Segments kept behind the TV for as long as there is room for them.
    KEEP = 3
    #: How many a TV may need ahead of it before it begins.
    TO_BEGIN = 3

    def _fits(self, listed: str, size: int) -> bool:
        """Whether *size* more goes in the room, what the TV is past let go
        of for it. Three quarters of it are used, so that the converter waits
        well before the bridge has to stop it - but a TV with nothing new to
        ask for would wait for ever, and one that begins wants a few."""
        line = self.room * 3 // 4
        over = self._held() + size - line
        if over > 0:
            over -= self._let_go(listed, over)
        if over <= 0:
            return True
        at = self._at.get(listed, -1)
        new = sum(1 for n in self._have.get(listed, {}) if n > at)
        return not new or new < self.TO_BEGIN and line + over <= self.room * 15 // 16

    def _held(self) -> int:
        return sum(sum(have.values()) for have in self._have.values())

    def _let_go(self, listed: str, wanted: int) -> int:
        """The oldest segments gone, in every playlist, until *wanted* bytes
        are: those well behind what the TV asks for, then all behind it. The
        bytes that went."""
        at, gone = self._at.get(listed, -1), 0
        for keep in (self.KEEP, 0):
            for number in sorted({n for have in self._have.values() for n in have if n < at - keep}):
                if gone >= wanted:
                    return gone
                for name, have in self._have.items():
                    if number in have and number < self._at.get(name, at) - keep:
                        size = have[number]
                        gone += size if self._drop(name, number) else 0
                self.first = max(self.first, min(self._have.get(listed) or [0]))
        return gone

    def _drop(self, name: str, number: int) -> bool:
        """The segment's file gone (Windows keeps one that is being read)."""
        kind = "vtt" if name.startswith("text") else "m4s"
        try:
            Path(self.path, f"{name}-{number:05d}.{kind}").unlink(missing_ok=True)
        except OSError:
            return False
        self._have.get(name, {}).pop(number, None)
        return True

    # -- for the TV

    def asked(self, name: str) -> None:
        """The TV asks for the file *name*."""
        hit = _SEGMENT.match(name)
        if hit and self.room and int(hit.group(2)) >= self.first:
            with self._changed:
                self._at[hit.group(1)] = int(hit.group(2))
                self._changed.notify_all()
        if hit and hit.group(1) == self._leading:
            with self._changed:
                self._asked = max(self._asked, int(hit.group(2)))
                self._segments = {n: size for n, size in self._segments.items() if n > self._asked}
                self._changed.notify_all()

    def ahead(self) -> int:
        """Bytes of the picture written but not asked for yet."""
        return sum(self._segments.values())

    @property
    def seconds(self) -> float:
        """How long the playlist is."""
        return self._seconds

    def gone(self) -> float:
        """Seconds at the beginning that are not there any more."""
        with self._changed:
            return sum(self._lengths[:self.first]) if self.from_start else 0.0

    def ready(self, lead: int, seconds: float = 0.0) -> bool:
        """Whether the TV can be handed the playlist: *lead* segments of it,
        *seconds* of it - a segment is as long as the picture is from one key
        frame to the next -, or all there is of something shorter."""
        return self._lists is not None and (
            self.count >= lead or self.count > 0 and (self.ended or self._seconds >= seconds > 0)) \
            and os.path.exists(os.path.join(self.path, MASTER))


def lengths(playlist: bytes) -> list[float]:
    """The seconds of each segment an HLS playlist lists (its EXTINFs)."""
    out = []
    for line in playlist.splitlines():
        if line.startswith(b"#EXTINF:"):
            try:
                out.append(float(line[8:].split(b",", 1)[0]))
            except ValueError:
                continue
    return out


def written(playlist: bytes) -> float:
    """Seconds of media an HLS playlist lists."""
    return sum(lengths(playlist))
