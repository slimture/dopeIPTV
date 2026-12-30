"""A stand-in for dopeplayer where a cast converts (providers/cast_player.py):
the module as the app loads it, with a player that makes what a test tells it
to - no library, no stream, no program."""
from __future__ import annotations

import sys
import threading
import time
from types import SimpleNamespace

MOOV = b"\x00\x00\x00\x18ftypiso5" + b"\x00\x00\x00\x10moovavc1"


def mp4(size=2_000_000, fill=b"x", then=0.0):
    """One MP4 of *size* bytes after its opening, then *then* seconds more."""
    def make(player):
        player.give(None, MOOV)
        for at in range(0, size, 65536):
            player.give(None, fill * min(65536, size - at))
        player.hold(then)
    return make


def hls(segments=4, texts=0, end=True, seconds=4.0, then=0.0):
    """An HLS set as the player hands it over: a picture with its sound, and
    *texts* subtitles (swe, eng, ...)."""
    langs = ("swe", "eng", "fin")
    sets = ["main", *(f"text{i + 1}" for i in range(texts))]

    def playlist(name, count, ended):
        ext = "vtt" if name != "main" else "m4s"
        return ("#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-TARGETDURATION:4\n"
                + ("#EXT-X-PLAYLIST-TYPE:VOD\n" if ended else "#EXT-X-PLAYLIST-TYPE:EVENT\n")
                + ('#EXT-X-MAP:URI="main-init.mp4"\n' if name == "main" else "")
                + "".join(f"#EXTINF:{seconds:.5f},\n{name}-{i:05d}.{ext}\n" for i in range(count))
                + ("#EXT-X-ENDLIST\n" if ended else "")).encode()

    def make(player):
        player.give("main-init.mp4", MOOV)
        master = "#EXTM3U\n" + "".join(
            f'#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="text",NAME="{langs[i]}",LANGUAGE="{langs[i]}",'
            f'DEFAULT=NO,AUTOSELECT=YES,URI="text{i + 1}.m3u8"\n' for i in range(texts))
        master += '#EXT-X-STREAM-INF:BANDWIDTH=1,CODECS="avc1.4d401e,mp4a.40.2"' + (
            ',SUBTITLES="text"' if texts else "") + "\nmain.m3u8\n"
        for n in range(segments):
            for name in sets:
                player.give(f"{name}-{n:05d}." + ("m4s" if name == "main" else "vtt"),
                            b"moof" * 50 if name == "main" else b"WEBVTT\n")
                player.give(f"{name}.m3u8", playlist(name, n + 1, end and n + 1 == segments))
            player.seconds = (n + 1) * seconds
            if n == 0:
                player.give("master.m3u8", master.encode())
        player.hold(then)
    return make


def fails(why, after=0, reason=0):
    """Gives *after* bytes and stops with the player's words *why* and its
    DOPE_REASON *reason*."""
    def make(player):
        if after:
            player.give(None, b"y" * after)
        error = OSError(why)
        error.reason = reason
        raise error
    return make


def pieces(seconds=30.0):
    """What a feed needs (cast_feed): a piece copied to MPEG-TS, *seconds*
    long when there is anything in it, and the converter that makes a
    segment of every piece it reads."""
    def make(player):
        if player.options["record-format"] == "ts":
            got = b""
            while data := player.source(65536):
                got += data
            if not got:
                raise OSError("There is nothing to save")
            player.give(None, got)
            player.seconds = seconds
            return
        names = []

        def listed(end=b""):
            player.give("main.m3u8", b"#EXTM3U\n#EXT-X-PLAYLIST-TYPE:EVENT\n" + b"".join(
                b"#EXTINF:%.1f,\n%s\n" % (seconds, n.encode()) for n in names) + end)
        player.give("main-init.mp4", MOOV)
        while data := player.source(65536):
            names.append(f"main-{len(names):05d}.m4s")
            player.give(names[-1], data)
            listed()
            if len(names) == 1:
                player.give("master.m3u8", b'#EXTM3U\n#EXT-X-STREAM-INF:CODECS="avc1.4d401e"\nmain.m3u8\n')
        listed(b"#EXT-X-ENDLIST\n")
    return make


class Stopped(Exception):
    pass


class StandIn:
    """The module. ``make``: what the next conversions do, one after the
    other (the last again and again); ``runs``: the players that converted;
    ``coder``: whether it has an encoder for pictures, as the older ones
    have not."""

    def __init__(self):
        self.make = [mp4()]
        self.runs = []
        self.coder = True
        self.contents = SimpleNamespace(seconds=0.0)
        self.rows = []
        self.looked = []
        module = self

        class Player:
            def __init__(self):
                self.options, self.state, self.error, self.reason = {}, 0, None, 0
                self.seconds, self.source, self.start = 0.0, None, 0.0
                self.stopped, self.closed, self.missing = threading.Event(), False, 0
                self.thread = None

            def set(self, name, value):
                if not module.coder and name.startswith(("record-video", "record-burn", "record-live")):
                    raise ValueError(name)
                self.options[name] = value

            def look(self, address):
                module.looked.append((address, dict(self.options)))
                return module.contents, module.rows

            def convert(self, source, to, start=0):
                make = module.make.pop(0) if len(module.make) > 1 else module.make[0]
                module.runs.append(self)
                self.source, self.to, self.start, self.state = source, to, start, 2
                self.thread = threading.Thread(target=self._run, args=(make,), daemon=True)
                self.thread.start()
                return True

            def _run(self, make):
                try:
                    make(self)
                    self.state = 3
                except Stopped:
                    self.state = 4
                except OSError as e:
                    self.error, self.reason = str(e.args[0]), getattr(e, "reason", 0)
                    self.state = 4

            def give(self, name, data):
                if self.stopped.is_set() or self.to(name, data) is False:
                    raise Stopped

            def hold(self, seconds):
                end = time.monotonic() + seconds
                while time.monotonic() < end:
                    if self.stopped.wait(0.02):
                        raise Stopped

            @property
            def recording(self):
                return SimpleNamespace(state=self.state, seconds=self.seconds, joined=0, bytes=0, reconnects=0,
                                       started=-1.0, missing=self.missing, dropped=0, reason=self.reason)

            @property
            def record_error(self):
                return self.error

            def close(self):
                self.closed = True
                self.stopped.set()
                if self.thread is not None:
                    self.thread.join(5)

        self.Player = Player

    @property
    def going(self):
        return [r for r in self.runs if not r.closed]


def stand_in(monkeypatch):
    """A test file's ``player = pytest.fixture(stand_in)``."""
    module = StandIn()
    monkeypatch.setitem(sys.modules, "dopeplayer", module)
    return module
