"""Songs without a pause between them (media/gapless.py): a real
EmbeddedPlayer with a stand-in mpv. The next song of one's own music is
appended with options of its own once the song that plays has started;
mpv moving on to it is said, and the window's play() of it then loads
nothing. A channel, a film or a stream never gets anything appended, and
any other play or a stop lets the next song go."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

_CHILD = r"""
import json, os, sys, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tmp)
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])
from dopeiptv.media.embedded import EmbeddedPlayer

ops = []


class FakeMpv(dict):
    def __init__(self):
        super().__init__()
        object.__setattr__(self, "path", None)
        object.__setattr__(self, "duration", 200.0)
        object.__setattr__(self, "playback_time", 1.0)
        object.__setattr__(self, "no_options", False)
        dict.__setitem__(self, "ao", [])

    def __setitem__(self, k, v):
        super().__setitem__(k, v)

    def __getattr__(self, n):
        return None

    def command(self, *a):
        if a[:1] == ("loadfile",) and self.no_options and len(a) > 2:
            raise SystemError("Invalid value for mpv parameter")
        ops.append(list(a))
        if a[:1] == ("loadfile",) and len(a) > 1 and a[2:3] == ("replace",):
            object.__setattr__(self, "path", a[1])
        if a[:1] == ("stop",):
            object.__setattr__(self, "path", None)

    def play(self, url):
        ops.append(["play", url])
        object.__setattr__(self, "path", url)


songs = json.loads(sys.argv[1])
p = EmbeddedPlayer()
m = p.video.mpv = FakeMpv()
moved = []
p.gapless_moved.connect(moved.append)
queue = {"next": (songs[1], "Two")}
p.next_song = lambda: queue["next"]
out = {}

# A song plays: nothing appended before mpv plays it, then the next one.
p.play(songs[0], "One")
ops.clear()
p._gl_poll(m)
out["first_look"] = ops[:]
p._gl_poll(m)
out["asked_once"] = len([o for o in ops if o[:1] == ["loadfile"]])
# mpv moves on by itself: said, and the window's play of it loads nothing.
object.__setattr__(m, "path", songs[1])
ops.clear()
p._gl_poll(m)
out["moved"] = moved[:]
out["took"] = p.play(songs[1], "Two")
out["loaded_on_take"] = [o for o in ops if o[:1] in (["loadfile"], ["play"])]
out["current"] = p.current_url
# The queue changes: the next song asked again, the old one taken back.
queue["next"] = (songs[2], "Three")
p._gl_poll(m)
queue["next"] = (songs[4], "Four")
p.renew_next()
ops.clear()
p._gl_poll(m)
out["renewed"] = ops[:]
# Another play lets it go: a plain load, and nothing appended to a stream.
ops.clear()
p.play("http://example.com/live/1.ts", "Channel")
object.__setattr__(m, "path", "http://example.com/live/1.ts")
p._gl_poll(m)
out["stream"] = [o for o in ops if o[:1] == ["loadfile"] and "append" in o]
out["stream_took"] = p._gl_now
# A film of one's own (video) gets nothing appended either.
ops.clear()
p.play(songs[3], "Film")
object.__setattr__(m, "path", songs[3])
p._gl_poll(m)
out["film"] = [o for o in ops if "append" in o]
# Stop forgets it.
p.play(songs[0], "One")
object.__setattr__(m, "path", songs[0])
queue["next"] = (songs[1], "Two")
p._gl_poll(m)
p.stop()
out["after_stop"] = [p._gl_next, p._gl_now, p._gl_asked]
# A libmpv that takes no options for a file gets nothing appended.
p.play(songs[0], "One")
object.__setattr__(m, "path", songs[0])
m.no_options = True
ops.clear()
p._gl_poll(m)
out["no_options"] = [o for o in ops if o[:1] == ["loadfile"]]
out["no_options_next"] = p._gl_next
m.no_options = False
# The end of the song before is no end of the queue's, whichever comes
# first: mpv's end of the file, or the poll that sees mpv moved on.
ended = []
p.finished.connect(lambda: ended.append(p.current_url))
for order in ("eof_first", "poll_first"):
    p.stop()
    queue["next"] = (songs[1], "Two")
    p.play(songs[0], "One")
    object.__setattr__(m, "path", songs[0])
    p._gl_poll(m)
    if order == "eof_first":
        p._on_mpv_eof()
    object.__setattr__(m, "path", songs[1])
    p._gl_poll(m)
    p.play(songs[1], "Two")
    if order == "poll_first":
        p._on_mpv_eof()
    out[order] = ended[:]
    p._on_mpv_eof()                       # the second song's own end
    out[order + "_then"] = ended[:]
    ended.clear()
print("RESULT" + json.dumps(out))
"""


def _run(tmp_path):
    import json
    songs = []
    for name in ("01 One.flac", "02 Two.mp3", "03 Three.ogg", "film.mkv", "04 Four.flac"):
        f = tmp_path / name
        f.write_bytes(b"x")
        songs.append(str(f))
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    done = subprocess.run([sys.executable, "-c", _CHILD, json.dumps(songs)], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=120)
    line = [x for x in done.stdout.splitlines() if x.startswith("RESULT")]
    assert line, done.stderr[-3000:]
    return songs, json.loads(line[-1][6:])


def test_the_next_song_follows_without_a_pause_and_nothing_else_does(tmp_path):
    songs, out = _run(tmp_path)
    first = out["first_look"]
    assert first[0] == ["playlist-clear"]
    assert first[1][:2] == ["loadfile", songs[1]] and "append" in first[1]
    assert first[1][-1] == "start=0,force-media-title=Two"
    assert out["asked_once"] == 1
    assert out["moved"] == [songs[1]]
    assert out["took"] is True and out["loaded_on_take"] == [] and out["current"] == songs[1]
    renewed = out["renewed"]
    assert ["playlist-clear"] in renewed
    assert any(o[:2] == ["loadfile", songs[4]] for o in renewed)
    assert out["stream"] == [] and out["stream_took"] is None
    assert out["film"] == []
    assert out["after_stop"] == [None, None, None]
    assert all("append" in o for o in out["no_options"]) is True
    assert out["no_options_next"] is None
    for order in ("eof_first", "poll_first"):
        assert out[order] == [], order
        assert out[order + "_then"] == [songs[1]], order
