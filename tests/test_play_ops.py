"""What the player tells mpv, word for word - written before
EmbeddedPlayer.play() was cut into steps, so the cut changes nothing.

A real EmbeddedPlayer with a stand-in mpv that notes every property set,
command and load in its order plays: a live channel with mpv's own
rewind, one from the app's rewind buffer, a film from where it got to, a
film after one played faster, a film with its tracks and a subtitle kept, a channel with subtitles off, a
web page (its own file options), a channel after it, an RTSP address of
no SAT>IP source (played as it is), a channel while muted, the demo's film
on a loop and a channel after it, an address that is no stream, a
stream whose certificate this core will not check, and no core at all -
and, with a settings store of the app's (nothing in it written), a channel
and a film: the defaults every stream is given, deinterlacing Off among
them as before, then a channel with Automatic chosen (core/deinterlace.py) -
and a web page yt-dlp resolved in the app (core/ytdlp.resolve): its sound
apart as a track of that file alone with the headers its server wants, a
web page and a channel after it with none of it, one whose sound is no
stream not opened, and what was armed taken by a channel that is no web
page, never by the web page after it; a pair on a libmpv that takes no
options for a file (not opened) and one stream on it (played plainly), a
channel after a sound that is no stream was armed (played), and a web
page's stream started again on the window's surface (its sound again).

tests/playback/play_ops.json holds what mpv was told. When a change to it
is meant - a new option, another order - write it again with
DOPEIPTV_WRITE_PLAY_OPS=1 and read the diff: every line of it reaches
every stream that plays.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
KEPT = ROOT / "tests" / "playback" / "play_ops.json"

_CHILD = r"""
import json, os, sys, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.pop("DOPEIPTV_HWDEC", None)
from PyQt6.QtCore import QSettings
tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tmp)
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])

from dopeiptv.media import embedded
from dopeiptv.media.embedded import EmbeddedPlayer

ops: list = []


import re

_BRIDGE = re.compile(r"http://dopeiptv:[^@/]+@127\.0\.0\.1:\d+")


def norm(v):
    # What differs from run to run: a float's last digits, the temporary
    # folder, the app's bridge's own key and port.
    if isinstance(v, float):
        return round(v, 3)
    if isinstance(v, str):
        return _BRIDGE.sub("@BRIDGE@", v.replace(tmp, "@TMP@"))
    return v


class FakeMpv(dict):
    def __init__(self):
        super().__init__()
        object.__setattr__(self, "_pause", False)
        # What a core reads for its sound output as it starts: mpv's own
        # choice (or the one it was made with), never a word told to it.
        dict.__setitem__(self, "ao", [])

    def __setitem__(self, k, v):
        # The certificate bundle is wherever this machine keeps it (the
        # system's, or certifi's): that one is set is what counts.
        ops.append(["set", k, "@CA@" if k == "tls-ca-file" and v else norm(v)])
        super().__setitem__(k, v)

    def __getattr__(self, n):
        if n == "pause":
            return object.__getattribute__(self, "_pause")
        return None

    def __setattr__(self, n, v):
        if n == "pause":
            ops.append(["pause", v])
            object.__setattr__(self, "_pause", v)
        else:
            object.__setattr__(self, n, v)

    def command(self, *a):
        ops.append(["command"] + [norm(x) for x in a])
        if self.no_options and a[:1] == ("loadfile",) and len(a) > 2:
            # A libmpv that takes no options for a file (load_with_options).
            raise SystemError("Invalid value for mpv parameter")

    def play(self, url):
        ops.append(["play", url])


p = EmbeddedPlayer()
p.video.mpv = FakeMpv()
p.vol.setValue(70)
dvr = {"url": None}
p._dvr_start = lambda url, key=None: dvr["url"]

out = {}


def run(label, url, title, start=0.0, before=None, **kw):
    ops.clear()
    if before is not None:
        before()
    ok = p.play(url, title, start, **kw)
    out[label] = {"ok": ok, "ops": list(ops), "refusal": p.refusal,
                  "current": p.current_url, "buffer": bool(p._local_buffer_enabled),
                  "args": [p._play_args[0], p._play_args[2], p._play_args[3]]
                  if getattr(p, "_play_args", None) else None}


run("live", "http://192.0.2.1/live/u/p/1.ts", "One", local_buffer=True,
    buffer_key="live:1", before=lambda: p._settings.setValue("live_rewind_minutes", 0)
    if p._settings is not None else None)
dvr["url"] = "http://127.0.0.1:41000/live.ts?t=x"
run("live_buffer", "http://192.0.2.1/live/u/p/2.ts", "Two", local_buffer=True,
    buffer_key="live:2", before=lambda: p._settings.setValue("live_rewind_minutes", 30)
    if p._settings is not None else None)
dvr["url"] = None
run("movie_resume", "http://192.0.2.1/movie/u/p/9.mp4", "Film", 600.0, buffer_key="movie:9")


def faster():
    # The film played at 1.5x (media/speed.py): the next stream starts at
    # normal speed again - the one word more it is told.
    object.__setattr__(p.video.mpv, "duration", 5400.0)
    assert p.set_speed(1.5)
    object.__delattr__(p.video.mpv, "duration")


run("speed", "http://192.0.2.1/movie/u/p/10.mp4", "Film 2", 0.0, buffer_key="movie:10",
    before=faster)


def prefs():
    p.set_track_prefs(2, 3)
    sub = os.path.join(tmp, "film.srt")
    open(sub, "w").write("1\n00:00:01,000 --> 00:00:02,000\nhi\n")
    p.set_sub_files([sub])


run("tracks", "http://192.0.2.1/movie/u/p/9.mp4", "Film", 0.0, buffer_key="movie:9",
    before=prefs)
run("subs_off_live", "http://192.0.2.1/live/u/p/1.ts", "One", local_buffer=True,
    buffer_key="live:1", before=lambda: p.set_track_prefs(None, "no"))
run("web", "https://www.youtube.com/watch?v=x", "Clip", web=True,
    buffer_key="web:https://www.youtube.com/watch?v=x")
run("after_web", "http://192.0.2.1/live/u/p/1.ts", "One", local_buffer=True, buffer_key="live:1")
run("rtsp", "rtsp://192.168.1.5:554/?src=1&freq=11494", "SAT", local_buffer=False,
    buffer_key="live:sat")


def mute():
    if not p._muted:
        p.toggle_mute()


run("muted", "http://192.0.2.1/live/u/p/1.ts", "One", local_buffer=True, buffer_key="live:1",
    before=mute)
run("no_stream", "av://lavfi:anullsrc", "x")


def unchecked():
    from dopeiptv.core import nerd
    real = nerd.apply_stream

    def boom(*a, **k):
        raise embedded.CertificateUnchecked("refused")
    nerd.apply_stream = boom
    unchecked.real = real


run("unchecked", "https://example.com/live/1.m3u8", "TLS", local_buffer=True,
    buffer_key="live:tls", before=unchecked)
from dopeiptv.core import nerd  # noqa: E402
nerd.apply_stream = unchecked.real
saved = p.video.mpv
p.video.mpv = None
p.video.ensure_started = None
run("no_core", "http://192.0.2.1/live/u/p/1.ts", "One", local_buffer=True, buffer_key="live:1")
p.video.mpv = saved
# The demo's film on a loop (main_window._loop_arm): mpv loops that file,
# no rewind buffer even with one to be had - and the next stream as ever.
dvr["url"] = "http://127.0.0.1:41000/live.ts?t=loop"
run("loop", "https://example.com/films/bbb.mp4", "Loop", local_buffer=True,
    buffer_key="live:loop", before=p.loop_next)
run("after_loop", "http://192.0.2.1/live/u/p/2.ts", "Two", local_buffer=True,
    buffer_key="live:2")


def with_settings():
    # A settings store as the app has one, nothing written in it: the
    # defaults every stream is given (apply_default_options) are told too.
    p._settings = QSettings(os.path.join(tmp, "app.ini"), QSettings.Format.IniFormat)


dvr["url"] = None
run("settings_live", "http://192.0.2.1/live/u/p/1.ts", "One", local_buffer=True,
    buffer_key="live:1", before=with_settings)
run("settings_film", "http://192.0.2.1/movie/u/p/9.mp4", "Film", 0.0, buffer_key="movie:9")
run("settings_auto", "http://192.0.2.1/live/u/p/1.ts", "One", local_buffer=True,
    buffer_key="live:1", before=lambda: p._settings.setValue("video_deinterlace", "auto"))
p._settings = None
# A web page the window asked yt-dlp for itself (core/ytdlp.resolve; the
# window arms it, main_window._play_open): the picture's address loaded
# with the sound's as an external track and the headers yt-dlp named, for
# that file alone - a comma, a colon or an equals sign in them their own.
SOUND = "https://rr1.example.invalid/videoplayback?itag=140&sig=a,b=c:d"
import logging  # noqa: E402

said: list = []


class Said(logging.Handler):
    # Every word the app logs from here on, at every level, as it was
    # asked to be said (before any mask): neither address may be in it.
    def emit(self, record):
        try:
            said.append(record.getMessage())
        except Exception:
            said.append(str(record.msg))


logging.getLogger("dopeiptv").addHandler(Said(logging.DEBUG))
logging.getLogger("dopeiptv").setLevel(logging.DEBUG)
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Gecko/1, like it",
           "Referer": "https://www.youtube.com/", "Accept": "*/*", "Cookie": "SID=no"}
run("web_split", "https://rr1.example.invalid/videoplayback?itag=137&sig=e,f", "Split",
    web=True, buffer_key="web:https://www.youtube.com/watch?v=y",
    before=lambda: p.set_web_file(SOUND, HEADERS))
run("web_after_split", "https://rr1.example.invalid/videoplayback?itag=22", "Next",
    web=True, buffer_key="web:https://www.youtube.com/watch?v=z")
run("split_refused", "https://rr1.example.invalid/videoplayback?itag=137", "Refused",
    web=True, buffer_key="web:https://www.youtube.com/watch?v=y",
    before=lambda: p.set_web_file("-o/etc/x", {}))
run("channel_after_arm", "http://192.0.2.1/live/u/p/1.ts", "One", local_buffer=True,
    buffer_key="live:1", before=lambda: p.set_web_file(SOUND, HEADERS))
run("web_after_channel", "https://rr1.example.invalid/videoplayback?itag=22", "Next",
    web=True, buffer_key="web:https://www.youtube.com/watch?v=z")
# A libmpv that takes no options for a file: a picture with its sound apart
# not opened at all (the window hands the page to an external mpv) - one
# stream alone played as it is, without them, as before.
object.__setattr__(p.video.mpv, "no_options", True)
run("split_no_options", "https://rr1.example.invalid/videoplayback?itag=137&sig=e,f", "Split",
    web=True, buffer_key="web:https://www.youtube.com/watch?v=y",
    before=lambda: p.set_web_file(SOUND, HEADERS))
run("web_no_options", "https://rr1.example.invalid/videoplayback?itag=22", "Next",
    web=True, buffer_key="web:https://www.youtube.com/watch?v=z")
object.__setattr__(p.video.mpv, "no_options", False)
# A web page's address with the person's own IP address and a token in it,
# as googlevideo's carry them: a certificate this core will not check, then
# the file's end as mpv says it and as the poll finds it - each line names
# the address by its scheme and host alone (core/log.web_site).
TOKENS = "https://rr2.example.invalid/videoplayback?expire=1&ip=203.0.113.9&sig=g,h"
run("web_unchecked", TOKENS, "TLS", web=True, buffer_key="web:https://www.youtube.com/watch?v=t",
    before=unchecked)
nerd.apply_stream = unchecked.real
run("web_tokens", TOKENS, "Ends", web=True, buffer_key="web:https://www.youtube.com/watch?v=t")
p._eof_seen = False
p._on_mpv_eof()
p._eof_seen = False
object.__setattr__(p.video.mpv, "eof_reached", True)
p._poll_position()
object.__delattr__(p.video.mpv, "eof_reached")
# What was armed is a web page's alone: a sound that is no stream armed
# before a channel never keeps the channel from playing.
run("channel_after_bad_arm", "http://192.0.2.1/live/u/p/1.ts", "One", local_buffer=True,
    buffer_key="live:1", before=lambda: p.set_web_file("-o/etc/x", {}))
# The picture's own thread could not draw (media/video_thread.py): the
# window's surface plays the stream that was starting again - a web page's
# with its sound and headers again (one-shot).
run("fallback_before", "https://rr1.example.invalid/videoplayback?itag=137&sig=e,f", "Split",
    web=True, buffer_key="web:https://www.youtube.com/watch?v=y",
    before=lambda: p.set_web_file(SOUND, HEADERS))
embedded.swap_for_fallback = lambda old, wire: old
p.video.threaded = True
ops.clear()
p._video_fallback("the picture's thread could not draw")
app.processEvents()
out["fallback"] = {"ok": True, "ops": list(ops), "refusal": p.refusal,
                   "current": p.current_url, "buffer": bool(p._local_buffer_enabled),
                   "args": [p._play_args[0], p._play_args[2], p._play_args[3]]}
# A known HLS reply at a .ts address (#78). Exercise the real fallback,
# then a live channel skipping the DVR altogether on the same core.
from dopeiptv.core.dvr_ingest import NotAStream
from types import SimpleNamespace


def refused(*args, **kwargs):
    raise NotAStream("a playlist", hls=True)


with_settings()
p._settings.setValue("live_rewind_minutes", 2)
del p._dvr_start
p._dvr_pool = SimpleNamespace(configure=lambda *_: None, open=refused, shared=False)
url = "http://192.0.2.1/live/u/p/78.ts"
ops.clear()
assert p.play(url, "HLS", 0.0, local_buffer=True, buffer_key="live:78")
assert [op for op in ops if op[0] == "play" or op[:2] == ["command", "loadfile"]] == [
    ["command", "loadfile", url, "replace", "-1", "demuxer-lavf-format=hls"]], ops
ops.clear()
other = "http://192.0.2.1/live/u/p/79.ts"
assert p.play(other, "TS", 0.0, local_buffer=True, buffer_key="live:79", own_buffer=False)
assert ["play", other] in ops and "demuxer-lavf-format" not in str(ops), ops
print("RESULT" + json.dumps(out), flush=True)
print("LOGGED" + json.dumps({
    "leaks": [w for w in ("videoplayback", "itag=", "sig=", "ip=", "203.0.113.9")
              if any(w in m for m in said)],
    "lines": [w for w in ("certificate cannot be checked", "eof event", "eof reached")
              if any(w in m and "https://rr2.example.invalid" in m for m in said)]}), flush=True)
os._exit(0)
"""


@pytest.fixture(scope="module")
def child(tmp_path_factory):
    pytest.importorskip("PyQt6.QtWidgets")
    home = tmp_path_factory.mktemp("play-ops")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    env.pop("DOPEIPTV_HWDEC", None)
    for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME",
                "XDG_RUNTIME_DIR"):
        (home / var.lower()).mkdir(mode=0o700)
        env[var] = str(home / var.lower())
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=str(ROOT), env=env,
                         capture_output=True, text=True, timeout=300)
    line = next((ln for ln in out.stdout.splitlines() if ln.startswith("RESULT")), None)
    assert line, out.stdout[-2000:] + out.stderr[-4000:]
    got = json.loads(line[6:])
    if os.environ.get("DOPEIPTV_WRITE_PLAY_OPS") == "1":
        KEPT.write_text(json.dumps(got, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    logged = next((ln for ln in out.stdout.splitlines() if ln.startswith("LOGGED")), None)
    assert logged, out.stdout[-2000:]
    return {"told": got, "logged": json.loads(logged[6:])}


@pytest.fixture(scope="module")
def told(child):
    return child["told"]


def test_neither_address_of_a_web_page_is_logged(child):
    """A web page yt-dlp resolved in the app: nothing of the picture's or
    the sound's address but their scheme and host - googlevideo's carry
    tokens and the person's own IP address - in any word the app logs while
    it plays, is refused, comes to its end or the next plays: the lines
    that name it (a certificate refused, the end of file as mpv says it and
    as the poll finds it) said, by the host alone."""
    assert child["logged"]["leaks"] == []
    assert child["logged"]["lines"] == ["certificate cannot be checked", "eof event", "eof reached"]


def kept() -> dict:
    return json.loads(KEPT.read_text(encoding="utf-8"))


@pytest.mark.parametrize("way", sorted(json.loads(KEPT.read_text(encoding="utf-8"))))
def test_mpv_is_told_what_it_was_told(told, way):
    want, got = kept()[way], told[way]
    assert got["ops"] == want["ops"], (way, "\n".join(
        f"{i}: {a} | {b}" for i, (a, b) in enumerate(zip(got["ops"] + [None] * 40,
                                                           want["ops"] + [None] * 40,
                                                           strict=False))
        if a != b)[:3000])
    for k in ("ok", "refusal", "current", "buffer", "args"):
        assert got[k] == want[k], (way, k, got[k], want[k])


def test_what_the_record_says_holds():
    """The record itself, read for what matters, so a rewrite cannot keep
    a wrong one: each stream unpaused after its load, the app's buffer
    played from this computer, a web page by its own file options, an address that is no stream and an unchecked certificate
    never loaded."""
    k = kept()
    for way in ("live", "live_buffer", "movie_resume", "tracks", "web", "rtsp", "muted"):
        ops = k[way]["ops"]
        assert ops[-1] == ["pause", False], way
        loads = [o for o in ops if o[0] == "play" or (o[0] == "command" and o[1] == "loadfile")]
        assert len(loads) == 1, (way, loads)
    assert ["play", "http://127.0.0.1:41000/live.ts?t=x"] in k["live_buffer"]["ops"]
    assert ["set", "start", "600.0"] in k["movie_resume"]["ops"]
    assert ["set", "aid", 2] in k["tracks"]["ops"] and ["set", "sid", 3] in k["tracks"]["ops"]
    assert any(o[0] == "command" and o[1] == "loadfile" for o in k["web"]["ops"])
    # RTSP's transport options are a SAT>IP source's alone (core/rtsp.py).
    assert ["play", "rtsp://192.168.1.5:554/?src=1&freq=11494"] in k["rtsp"]["ops"]
    assert ["set", "mute", True] in k["muted"]["ops"]
    for way in ("no_stream", "no_core"):
        assert not k[way]["ok"] and k[way]["ops"] == [], way
    # A film on a loop: loop-file for that file alone, never through the
    # rewind buffer; the stream after it plays as ever (buffer and all).
    loop = k["loop"]
    loads = [o for o in loop["ops"] if o[0] == "command" and o[1] == "loadfile"]
    assert len(loads) == 1 and any("loop-file=inf" in str(x) for x in loads[0]), loop["ops"]
    assert not loop["buffer"] and not any("127.0.0.1:41000" in str(o) for o in loop["ops"])
    for way, rec in k.items():
        if way != "loop":
            assert not any("loop-file" in str(o) for o in rec["ops"]), way
    assert k["after_loop"]["buffer"]
    assert ["play", "http://127.0.0.1:41000/live.ts?t=loop"] in k["after_loop"]["ops"]
    # With the app's settings, never written: deinterlacing Off - "no", as
    # the old switch's false was - for a channel and a film alike; nothing
    # changes for anyone who does not choose it (core/deinterlace.py).
    for way in ("settings_live", "settings_film"):
        ops = k[way]["ops"]
        assert [o for o in ops if o[:2] == ["set", "deinterlace"]] == [
            ["set", "deinterlace", "no"]], way
    # Automatic chosen: mpv's "auto", only frames flagged interlaced - told
    # once, and otherwise the same words as the channel with it Off.
    auto = k["settings_auto"]["ops"]
    assert [o for o in auto if o[:2] == ["set", "deinterlace"]] == [
        ["set", "deinterlace", "auto"]]
    def _rest(ops):
        return [o for o in ops if o[:2] != ["set", "deinterlace"] and o[0] != "play"]
    assert _rest(auto) == _rest(k["settings_live"]["ops"])
    # Without a settings store nothing of the defaults is told at all.
    for way in ("live", "movie_resume", "tracks"):
        assert not any(o[:2] == ["set", "deinterlace"] for o in k[way]["ops"]), way
    for way in ("unchecked", "web_unchecked"):
        u = k[way]
        assert not u["ok"] and u["refusal"] and ["command", "stop"] in u["ops"], way
        assert not any(o[0] == "play" or o[:2] == ["command", "loadfile"] for o in u["ops"]), way
    # A film after one played faster starts at normal speed, before its
    # load; no other stream is told a speed at all.
    sp = k["speed"]["ops"]
    assert sp.index(["set", "speed", 1.0]) < next(i for i, o in enumerate(sp) if o[0] == "play")
    for way, rec in k.items():
        if way != "speed":
            assert not any(o[:2] == ["set", "speed"] for o in rec["ops"]), way
    # A web page yt-dlp resolved in the app: one load of the picture's
    # address with the web page's file options, the sound's address as an
    # external track and the user agent and referrer yt-dlp named - each
    # holding a comma, an equals sign or a space quoted by its length, so
    # nothing in it is read as loadfile's own - and
    # neither the cookie nor any other header; never an edit list.
    split = k["web_split"]
    loads = [o for o in split["ops"] if o[0] == "command" and o[1] == "loadfile"]
    assert split["ok"] and len(loads) == 1, split["ops"]
    url, opts = loads[0][2], loads[0][-1]
    assert url == "https://rr1.example.invalid/videoplayback?itag=137&sig=e,f"
    sound = "https://rr1.example.invalid/videoplayback?itag=140&sig=a,b=c:d"
    agent = "Mozilla/5.0 (X11; Linux x86_64) Gecko/1, like it"
    assert f"audio-files-append=%{len(sound)}%{sound}" in opts
    assert f"user-agent=%{len(agent)}%{agent}" in opts
    assert "referrer=https://www.youtube.com/" in opts      # nothing of loadfile's own in it
    assert "demuxer-lavf-o=" in opts and "SID" not in opts and "Accept" not in opts
    assert not any("edl://" in str(o) for o in split["ops"])
    assert split["ops"][-1] == ["pause", False]
    # Its sound no stream: neither is opened. What was armed is taken by
    # the next play() whatever it opens - a channel too, which uses none of
    # it -, and no stream after it hears of the sound or the headers.
    assert not k["split_refused"]["ok"] and k["split_refused"]["ops"] == []
    # A libmpv that takes no options for a file: the picture with its sound
    # apart is not opened alone - both loads refused, the stream before
    # stopped, no plain play; play() says so and the window hands the page
    # to an external mpv. One stream alone plays without them, as before.
    # The stream starting again on the window's surface: the web page's
    # sound and headers with it, as they were.
    again = [o for o in k["fallback"]["ops"] if o[:2] == ["command", "loadfile"]]
    first = [o for o in k["fallback_before"]["ops"] if o[:2] == ["command", "loadfile"]]
    assert len(again) == 1 and again == first and "audio-files-append=" in again[0][-1]
    # A sound that is no stream armed before a channel: the channel plays.
    bad = k["channel_after_bad_arm"]
    assert bad["ok"] and ["play", "http://192.0.2.1/live/u/p/1.ts"] in bad["ops"]
    nop = k["split_no_options"]
    tries = [o for o in nop["ops"] if o[:2] == ["command", "loadfile"]]
    assert not nop["ok"] and nop["current"] is None and nop["refusal"] == ""
    assert len(tries) == 2 and all("audio-files-append=" in o[-1] for o in tries)
    assert nop["ops"][-1] == ["command", "stop"]
    assert not any(o[0] == "play" for o in nop["ops"])
    one = k["web_no_options"]
    assert one["ok"] and one["ops"][-2:] == [
        ["play", "https://rr1.example.invalid/videoplayback?itag=22"], ["pause", False]]
    for way, rec in k.items():
        if way not in ("web_split", "split_no_options", "fallback_before", "fallback"):
            assert not any("audio-files" in str(o) or "rr1.example.invalid/videoplayback?itag=140"
                           in str(o) for o in rec["ops"]), way
            assert not any("user-agent=" in str(o) or "referrer=" in str(o)
                           for o in rec["ops"] if o[:2] == ["command", "loadfile"]), way
    for way in ("web_after_split", "web_after_channel"):
        loads = [o for o in k[way]["ops"] if o[:2] == ["command", "loadfile"]]
        assert len(loads) == 1 and "demuxer-lavf-o=" in loads[0][-1], way
