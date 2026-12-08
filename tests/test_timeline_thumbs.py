"""Pictures on the timeline: Jellyfin's trickplay tiles and Plex's index
pictures described by what loading the title brings anyway, read as from
outside; each tile, the BIF, fetched once per title and bounded, only the
thumbnail wanted decoded; nothing fetched for a private playback, a live
channel or once it failed; a recording's frames by ffmpeg, kept beside
Local files' frames, and one of the person's own videos' the same way -
never music, never a private playback, nothing of its file looked at on the
window's thread; the seek bar's tip draws the picture over its time.
"""
from __future__ import annotations

import os
import struct
import subprocess
import sys
from types import SimpleNamespace

import pytest

from dopeiptv.core import rec_view
from dopeiptv.core import trickplay as tp

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ITEM, SRC = "a" * 32, "b" * 32


def _info(width, count=300, interval=10000):
    return {"Width": width, "Height": width * 9 // 16, "TileWidth": 10, "TileHeight": 10,
            "ThumbnailCount": count, "Interval": interval, "Bandwidth": 1}


def bif(frames: list[bytes], step_ms: int = 2000) -> bytes:
    head = tp.BIF_MAGIC + struct.pack("<III", 0, len(frames), step_ms) + b"\0" * 44
    start = 64 + (len(frames) + 1) * 8
    table, body = b"", b""
    for i, f in enumerate(frames):
        table += struct.pack("<II", i, start + len(body))
        body += f
    table += struct.pack("<II", 0xFFFFFFFF, start + len(body))
    return head + table + body


def test_a_jellyfin_items_trickplay_is_read_as_from_outside():
    spec = tp.spec_jellyfin({SRC: {"320": _info(320), "160": _info(160), "x": "junk"}}, ITEM)
    assert spec == {"kind": "tiles", "item": ITEM, "source": SRC, "width": 320, "height": 180,
                    "cols": 10, "rows": 10, "count": 300, "interval": 10000}
    assert tp.spec_jellyfin({SRC: {"640": _info(640), "240": _info(240)}}, ITEM)["width"] == 240
    for bad in (None, [], {"nothex": {"320": _info(320)}}, {SRC: {"320": dict(_info(320), Width=9)}},
                {SRC: {"320": dict(_info(320), Interval=0)}}, {SRC: {"320": dict(_info(320), TileWidth=1e9)}}):
        assert tp.spec_jellyfin(bad, ITEM) is None, bad
    assert tp.spec_jellyfin({SRC: {"320": _info(320)}}, "../../etc") is None
    # A row's copy checked again.
    assert tp.clean_spec(spec) == spec and tp.clean_spec(dict(spec, item="x")) is None
    assert tp.clean_spec({"kind": "bif", "part": "12"}) == {"kind": "bif", "part": 12}
    assert tp.clean_spec({"kind": "bif", "part": -1}) is None and tp.clean_spec("x") is None


def test_where_a_moment_is_in_the_tiles():
    spec = tp.spec_jellyfin({SRC: {"320": _info(320, count=250)}}, ITEM)
    assert tp.tile_of(spec, 0) == tp.Tile(0, 0, 0, 320, 180)
    assert tp.tile_of(spec, 125) == tp.Tile(0, 2 * 320, 1 * 180, 320, 180)     # the 13th
    assert tp.tile_of(spec, 1005).n == 1                                  # the 101st
    assert tp.tile_of(spec, 10 ** 6).n == 2                               # past the last: the last
    assert tp.tile_of(spec, "x") is None and tp.tile_of(spec, -1) is None
    assert tp.tile_path(spec, 3) == (f"/Videos/{ITEM}/Trickplay/320/3.jpg", {"mediaSourceId": SRC})


def test_plexs_index_file_and_its_table():
    media = [{"Part": [{"id": 9, "key": "/library/parts/9/f.mkv", "indexes": "sd"}]}]
    spec = tp.spec_plex(media)
    assert spec == {"kind": "bif", "part": 9} and tp.bif_path(spec) == "/library/parts/9/indexes/sd"
    assert tp.spec_plex([{"Part": [{"id": 9}]}]) is None and tp.spec_plex("x") is None
    data = bif([b"one", b"two!", b"three"])
    got = tp.parse_bif(data)
    assert [(e.ms, data[e.start:e.end]) for e in got] == [(0, b"one"), (2000, b"two!"),
                                                         (4000, b"three")]
    assert tp.bif_frame(got, 3.9) == 1 and tp.bif_frame(got, 0) == 0 and tp.bif_frame(got, 99) == 2
    assert tp.bif_frame([], 3) is None
    # What is no BIF, or a table that leaves its bytes or goes back: nothing.
    assert tp.parse_bif(b"x" * 100) == [] and tp.parse_bif(None) == []
    assert tp.parse_bif(data[:-3]) == []
    back = bytearray(data)
    struct.pack_into("<I", back, 64 + 12, 0)      # the second frame's offset at 0
    assert tp.parse_bif(bytes(back)) == []
    later = bytearray(data)
    struct.pack_into("<I", later, 64 + 16, 0)     # the third earlier than the second
    assert tp.parse_bif(bytes(later)) == []
    huge = bytearray(data)
    struct.pack_into("<I", huge, 12, 10 ** 9)
    assert tp.parse_bif(bytes(huge)) == []


def test_the_servers_bring_it_on_the_requests_that_load_the_title():
    from dopeiptv.providers import jellyfin, plex
    c = jellyfin.JellyfinClient("http://192.168.1.5:8096", "tok", "u1")
    asked = []

    def fake_json(path, params=None, timeout=None, method="GET", body=None):
        asked.append(dict(params or {}))
        return {"Items": [{"Id": ITEM, "Name": "Pilot", "RunTimeTicks": 26_000_000_000,
                           "Trickplay": {SRC: {"320": _info(320)}}}]}
    c.json = fake_json
    eps = c._episodes_of("s" * 32)
    assert "Trickplay" in asked[0]["Fields"] and eps[0]["trick"]["width"] == 320
    row = c._episode_row(eps[0])
    assert c.thumbs_of("episode", row["id"])["item"] == ITEM
    assert c.thumbs_of("episode", 12345) is None and c.thumbs_of("live", row["id"]) is None
    p = plex.PlexClient("http://192.168.1.6:32400", "tok")
    ep = p._episode({"ratingKey": "1", "title": "x", "duration": 60000,
                     "Media": [{"Part": [{"id": 4, "key": "/library/parts/4/f.mkv", "indexes": "sd"}]}]})
    assert ep["trick"] == {"kind": "bif", "part": 4}


def test_the_window_gives_none_for_live_or_a_private_playback(monkeypatch):
    from dopeiptv.core import privacy
    from dopeiptv.media import thumbs
    from dopeiptv.ui.mw_play_extras import _PlayExtrasMixin
    spec = tp.spec_jellyfin({SRC: {"320": _info(320)}}, ITEM)
    client = SimpleNamespace(thumbs_of=lambda k, key: spec, thumb_bytes=lambda *a: None)
    made = _PlayExtrasMixin._timeline_thumbs("http://x/1.mkv", 5, "movie", {}, client)
    assert isinstance(made, thumbs.TileThumbs)
    assert _PlayExtrasMixin._timeline_thumbs("http://x/1.ts", 5, "live", {}, client) is None
    monkeypatch.setattr(privacy, "playback_private", lambda kind, key: True)
    assert _PlayExtrasMixin._timeline_thumbs("http://x/1.mkv", 5, "movie", {}, client) is None


def test_a_local_video_gets_its_files_frames_never_music_or_a_private_one(monkeypatch, tmp_path):
    from dopeiptv.core import privacy
    from dopeiptv.media import thumbs
    from dopeiptv.providers import cast_bridge
    from dopeiptv.ui.mw_play_extras import _PlayExtrasMixin
    monkeypatch.setattr(cast_bridge, "ffmpeg_path", lambda: "ffmpeg")
    looked = []
    real_isfile = os.path.isfile
    monkeypatch.setattr(os.path, "isfile", lambda p: looked.append(p) or real_isfile(p))
    film = str(tmp_path / "Heat (1995).mkv")             # on a share, or gone: not looked at here
    made = _PlayExtrasMixin._timeline_thumbs(film, film, "local", {}, None, video=True)
    assert isinstance(made, thumbs.FileThumbs) and made.path == film
    assert film not in looked
    # Frames beside Local files' frames, in the app's cache.
    assert os.path.basename(made.thumbs_dir) == "thumbs"
    # Music - a local file that is no video by its name - has none.
    assert _PlayExtrasMixin._timeline_thumbs("/m/a.flac", "/m/a.flac", "local", {}, None) is None
    assert _PlayExtrasMixin._timeline_thumbs("/m/a.flac", "/m/a.flac", "local", {}, None,
                                             video=False) is None
    # No ffmpeg here: none.
    monkeypatch.setattr(cast_bridge, "ffmpeg_path", lambda: None)
    assert _PlayExtrasMixin._timeline_thumbs(film, film, "local", {}, None, video=True) is None
    monkeypatch.setattr(cast_bridge, "ffmpeg_path", lambda: "ffmpeg")
    # A private playback: none at all - and asked again before each fetch.
    private = {"on": False}
    monkeypatch.setattr(privacy, "playback_private",
                        lambda kind, key: private["on"] or (kind, key) == ("local", "/p.mkv"))
    assert _PlayExtrasMixin._timeline_thumbs("/p.mkv", "/p.mkv", "local", {}, None, video=True) is None
    made = _PlayExtrasMixin._timeline_thumbs(film, film, "local", {}, None, video=True)
    assert made.allowed()
    private["on"] = True
    assert not made.allowed()


def test_the_window_hands_a_local_video_its_pictures_and_music_none(monkeypatch, tmp_path):
    from dopeiptv.media import thumbs
    from dopeiptv.providers import cast_bridge
    from dopeiptv.ui import mw_play_extras as mpe
    monkeypatch.setattr(cast_bridge, "ffmpeg_path", lambda: "ffmpeg")
    monkeypatch.setattr(mpe, "run_async", lambda *a, **k: None)
    got = []
    w = SimpleNamespace(player=SimpleNamespace(set_thumbs=got.append, set_skip_marks=lambda m: None),
                        client=None, rec=None, pool=None,
                        _is_video=lambda u: u.lower().endswith((".mkv", ".mp4")))
    w._timeline_thumbs = mpe._PlayExtrasMixin._timeline_thumbs
    run = mpe._PlayExtrasMixin._player_extras.__get__(w)
    run("/v/Heat (1995).mkv", "/v/Heat (1995).mkv", "local", {"_kind": "local"})
    assert len(got) == 1 and isinstance(got[0], thumbs.FileThumbs)
    run("/m/Song.mp3", "/m/Song.mp3", "local", {"_kind": "local"})
    assert len(got) == 1


def test_a_file_that_gives_no_frame_is_given_up_and_one_gone_at_once(monkeypatch, tmp_path):
    from dopeiptv.media import thumbs
    asked = []

    def thumb_at(ff, tdir, path, secs, run=None):
        asked.append(secs)
        return ""
    monkeypatch.setattr(rec_view, "thumb_at", thumb_at)
    film = tmp_path / "a.mkv"
    film.write_bytes(b"x")
    # Three in a row, each through the worker, and nothing more is asked.
    src = thumbs.FileThumbs(str(film), "ffmpeg", str(tmp_path / "thumbs"))
    for i, at in enumerate((5, 15, 25, 35, 45)):
        src.want(at)
        _until(lambda n=min(i + 1, 3): len(asked) >= n)
    assert _until(lambda: src._given_up)
    assert asked == [0.0, 10.0, 20.0] and len(asked) == thumbs.FILE_FAILS_MAX
    src.close()
    # A file not there (a share away): found out on the worker, asked no more.
    gone = thumbs.FileThumbs(str(tmp_path / "gone.mkv"), "ffmpeg", str(tmp_path / "thumbs"))
    asked.clear()
    assert gone.fetch(0) is None and gone._given_up and asked == []
    gone.want(10)
    assert gone._thread is None


def test_a_frame_made_between_failures_starts_the_count_again(monkeypatch, tmp_path):
    from dopeiptv.media import thumbs
    answers = iter([b"", b"", b"pic", b"", b"", b"pic", b"", b"", b""])
    calls = []
    src = thumbs.FileThumbs(str(tmp_path / "a.mkv"), "ffmpeg", str(tmp_path))
    src.fetch = lambda key: calls.append(key) or next(answers)
    src.cut = lambda blob, thumb: SimpleNamespace(isNull=lambda: False)
    for n in range(9):
        src.want(n * 10)
        assert _until(lambda n=n: len(calls) > n)
        if n < 8:
            import time as _time
            _time.sleep(0.05)
            assert not src._given_up, n
    assert _until(lambda: src._given_up)
    src.close()


def _until(cond, s: float = 5.0) -> bool:
    """*cond* came true within *s* seconds (the worker is a thread)."""
    import time as _time
    deadline = _time.monotonic() + s
    while _time.monotonic() < deadline:
        if cond():
            return True
        _time.sleep(0.01)
    return bool(cond())


def test_a_recordings_frame_at_a_moment_is_kept_beside_local_files_frames(tmp_path):
    ran = []

    def run(argv, timeout):
        ran.append(argv)
        with open(argv[-1], "wb") as fh:
            fh.write(b"jpeg")
        return 0, ""
    rec = str(tmp_path / "rec.ts")
    got = rec_view.thumb_at("ffmpeg", str(tmp_path / "thumbs"), rec, 120.0, run=run)
    assert got == rec_view.thumb_path(str(tmp_path / "thumbs"), rec, 120.0)
    assert os.path.dirname(got) == os.path.dirname(rec_view.frame_path(str(tmp_path / "thumbs"), rec))
    assert ran[0][ran[0].index("-ss") + 1] == "120" and ran[0][ran[0].index("-i") + 1] == rec
    # Files alone, whatever the recording's bytes turn out to be - said before
    # the input it is for.
    at = ran[0].index("-protocol_whitelist")
    assert ran[0][at + 1] == "file" and at < ran[0].index("-i")
    assert rec_view.thumb_at("ffmpeg", str(tmp_path / "thumbs"), rec, 120.0, run=run) == got
    assert len(ran) == 1                          # kept: not taken again
    assert rec_view.thumb_at("", str(tmp_path), rec, 1.0, run=run) == ""


_CHILD = r"""
import os, struct, tempfile, threading, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, QPoint, QPointF, QSettings, Qt
from PyQt6.QtGui import QColor, QImage, QMouseEvent
from PyQt6.QtWidgets import QApplication, QWidget
app = QApplication.instance() or QApplication([])
from dopeiptv.core import trickplay as tp
from dopeiptv.media import thumbs
from dopeiptv.media.seek_slider import _SeekSlider

ITEM, SRC = "a" * 32, "b" * 32


def png(img):
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(ba)


def tile(colors, w=32, h=18, cols=2, rows=2):
    img = QImage(w * cols, h * rows, QImage.Format.Format_RGB32)
    for i, c in enumerate(colors):
        for y in range((i // cols) * h, (i // cols + 1) * h):
            for x in range((i % cols) * w, (i % cols + 1) * w):
                img.setPixelColor(x, y, QColor(c))
    return png(img)


def wait_for(cond, s=5.0):
    end = time.monotonic() + s
    while time.monotonic() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


spec = tp.clean_spec({"kind": "tiles", "item": ITEM, "source": SRC, "width": 32, "height": 18,
                      "cols": 2, "rows": 2, "count": 8, "interval": 10000})
asked = []
tiles = {0: tile(["#ff0000", "#00ff00", "#0000ff", "#ffffff"]),
         1: tile(["#808080", "#000000", "#ffff00", "#00ffff"])}


def get(path, query, most):
    asked.append((path, query, most))
    n = int(path.rsplit("/", 1)[1].split(".")[0])
    return tiles.get(n)


ready = []
src = thumbs.TileThumbs(spec, get)
src.on_ready = lambda: ready.append(1)
assert src.image(25) is None and not src.held(25)
src.want(25)                                     # the third: blue
assert wait_for(lambda: src.image(25) is not None)
img = src.image(25)
assert (img.width(), img.height()) == (32, 18) and img.pixelColor(5, 5).name() == "#0000ff"
assert src.held(5) and asked == [(f"/Videos/{ITEM}/Trickplay/32/0.jpg", {"mediaSourceId": SRC},
                                  tp.TILE_MAX)]
src.want(5)                                      # the same tile: cut, never fetched again
assert wait_for(lambda: src.image(5) is not None)
assert src.image(5).pixelColor(1, 1).name() == "#ff0000" and len(asked) == 1
src.want(45)                                     # the next tile
assert wait_for(lambda: src.image(45) is not None) and len(asked) == 2
src.close()

# Not allowed (a private playback): nothing fetched at all.
asked.clear()
src = thumbs.TileThumbs(spec, get, allowed=lambda: False)
src.want(25)
time.sleep(0.3)
assert asked == [] and src.image(25) is None
src.close()

# A tile that does not come is not asked again for this title.
src = thumbs.TileThumbs(spec, lambda *a: asked.append(a) or None)
src.want(25)
time.sleep(0.3)
src.want(25)
time.sleep(0.3)
assert len(asked) == 1
src.close()

# Plex's index file: fetched once, each picture its own.
frames = [png(QImage(24, 14, QImage.Format.Format_RGB32)) for _ in range(3)]
for i, f in enumerate(frames):
    im = QImage(24, 14, QImage.Format.Format_RGB32)
    im.fill(QColor(["#ff0000", "#00ff00", "#0000ff"][i]))
    frames[i] = png(im)
head = tp.BIF_MAGIC + struct.pack("<III", 0, 3, 2000) + b"\0" * 44
start = 64 + 4 * 8
table, body = b"", b""
for i, f in enumerate(frames):
    table += struct.pack("<II", i, start + len(body))
    body += f
table += struct.pack("<II", 0xFFFFFFFF, start + len(body))
data = head + table + body
bif_asked = []
src = thumbs.BifThumbs({"kind": "bif", "part": 7}, lambda p, q, m: bif_asked.append(p) or data)
src.want(2.5)
assert wait_for(lambda: src.image(2.5) is not None)
assert src.image(2.5).pixelColor(1, 1).name() == "#00ff00"
src.want(4.5)
assert wait_for(lambda: src.image(4.5) is not None)
assert src.image(4.5).pixelColor(1, 1).name() == "#0000ff"
assert bif_asked == ["/library/parts/7/indexes/sd"]
src.close()

# The seek bar's tip: the picture over its time, above the bar.
win = QWidget()
win.resize(600, 400)
bar = _SeekSlider(win)
bar.setGeometry(20, 300, 560, 24)
bar.setRange(0, 600)
bar.set_time_provider(lambda f: "1:00")
pic = QImage(320, 180, QImage.Format.Format_RGB32)
pic.fill(QColor("#123456"))
bar.set_picture_provider(lambda f: pic)
win.show()
app.processEvents()
ev = QMouseEvent(QMouseEvent.Type.MouseMove, QPointF(100, 10), QPointF(100, 10),
                 Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
bar.mouseMoveEvent(ev)
lbl = bar._hover_tip
assert lbl.isVisible() and lbl.pixmap() is not None and not lbl.pixmap().isNull()
assert lbl.pixmap().width() == 192
assert lbl.geometry().bottom() < bar.geometry().top(), (lbl.geometry(), bar.geometry())
# No picture: the time alone, below the bar as before.
bar.set_picture_provider(lambda f: None)
bar.mouseMoveEvent(ev)
assert lbl.text() == "1:00" and lbl.geometry().top() > bar.geometry().top()
print("THUMBS_OK", flush=True)
"""


def test_sources_fetch_once_and_the_tip_draws_the_picture():
    pytest.importorskip("PyQt6.QtWidgets")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                         capture_output=True, text=True, timeout=180)
    assert "THUMBS_OK" in out.stdout, out.stdout + out.stderr[-3000:]


_PLAYER = r"""
import os, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])
s = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
from dopeiptv.media import thumbs
from dopeiptv.media.embedded import EmbeddedPlayer


class Core(dict):
    def __getattr__(self, name):
        return None
    def command(self, *a):
        pass
    def play(self, url):
        pass


class Src(thumbs.ThumbSource):
    def __init__(self):
        super().__init__()
        self.wanted, self.closed = [], False
    def where(self, secs):
        return (int(secs // 100), int(secs // 10))
    def want(self, secs):
        self.wanted.append(secs)
    def close(self):
        self.closed = True
        super().close()


p = EmbeddedPlayer(settings=s)
p.video.mpv = Core()
assert p.play("http://h/movie/1.mkv", "One", buffer_key="movie:1")
p.set_seek_mode("vod")
src = Src()
p.set_thumbs(src)
p.seek.setRange(0, 1000)
assert p._thumb_at(p.seek, 0.5) is None
assert src.wanted == [] and p._thumbs_timer.isActive()   # a fetch waits for the pointer to rest
p._thumbs_timer.timeout.emit()
assert src.wanted == [500.0]
img = QImage(8, 8, QImage.Format.Format_RGB32)
src._thumbs[50] = img
assert p._thumb_at(p.seek, 0.5) is img
# Never on a live channel's bar.
p.set_seek_mode("live")
assert p._thumb_at(p.seek, 0.5) is None
p.set_seek_mode("vod")
# Never for sound alone, nor a bar with no length: nothing asked.
src.wanted.clear()
p._thumbs_timer.stop()
p._thumbs_at = None
p._ao_now = True
assert p.audio_only() and p._thumb_at(p.seek, 0.7) is None
p._ao_now = False
p.seek.setRange(0, 0)
assert p._thumb_at(p.seek, 0.7) is None
assert not p._thumbs_timer.isActive() and p._thumbs_at is None and src.wanted == []
p.seek.setRange(0, 1000)
# A new title or Stop: the last one's let go.
p.stop()
assert src.closed and p._thumbs is None and p._thumb_at(p.seek, 0.5) is None
print("PLAYER_OK", flush=True)
"""


def test_the_player_asks_only_for_a_title_with_a_length():
    pytest.importorskip("PyQt6.QtWidgets")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", _PLAYER], cwd=_REPO_ROOT, env=env,
                         capture_output=True, text=True, timeout=180)
    assert "PLAYER_OK" in out.stdout, out.stdout + out.stderr[-3000:]
