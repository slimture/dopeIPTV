"""The last 30 seconds as a clip: only while the app's rewind buffer holds
them in one run (never across a reconnect), copied out of it with no
connection of its own into a file made there alone, named as a recording,
its sidecar - none while watching privately, which asks first - and an MP4
through the recordings' remux; offered in the picture's group of the
options menu and on a rebindable key only while it can be had.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

from dopeiptv.core import dvr_clip, rec_mp4, shortcut_keys
from dopeiptv.core.dvr_store import SegmentStore

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def packets(n: int, fill: int) -> bytes:
    return (b"\x47\x01\x00\x10" + bytes([fill]) * 184) * n


def store_with(tmp_path, seconds: int, clock: Clock) -> SegmentStore:
    s = SegmentStore(tmp_path / "buf", 600, 1 << 30, clock=clock, min_free=0)
    for i in range(seconds * 2):
        s.append(packets(4, i % 256))
        clock.t += 0.5
    return s


def test_only_what_one_run_holds(tmp_path):
    clock = Clock()
    s = store_with(tmp_path, 20, clock)
    assert not dvr_clip.held(s, clock.t)                     # 20 s: too little
    for _ in range(30):
        s.append(packets(4, 1))
        clock.t += 0.5
    assert dvr_clip.held(s, clock.t)                         # 35 s now
    assert not dvr_clip.held(s, 1005.0)                      # before it there is too little
    assert not dvr_clip.held(None, clock.t) and not dvr_clip.held(s, None)
    # A reconnect: the run after it has too little of its own yet.
    s.new_run()
    clock.t += 5
    s.append(packets(4, 2))
    clock.t += 1
    assert not dvr_clip.held(s, clock.t)
    s.close()
    assert not dvr_clip.held(s, 1030.0)


def test_the_clip_is_copied_into_a_file_made_there_alone(tmp_path):
    clock = Clock()
    s = store_with(tmp_path, 60, clock)
    out = tmp_path / "clip.ts"
    n = dvr_clip.save(s, out, clock.t)
    data = out.read_bytes()
    assert n == len(data) and len(data) % 188 == 0
    # About 30 s (+ the key frame's lead and a segment either side) of
    # the 60 held - from the end, not the start.
    per_second = 8 * 188
    assert 30 * per_second <= len(data) <= 38 * per_second
    assert data[-188:] == packets(1, (60 * 2 - 1) % 256)
    with pytest.raises(FileExistsError):
        dvr_clip.save(s, out, clock.t)                       # never over a file there
    with pytest.raises(ValueError):
        dvr_clip.save(s, tmp_path / "early.ts", 1010.0)      # not held
    s.close()


def test_its_key_and_its_entry_only_where_it_applies():
    assert shortcut_keys.DEFAULTS["clip"] == "C"
    assert shortcut_keys.reserved("C") is None
    from dopeiptv.ui.mw_player_tools import TOOL_ACTIONS, _PlayerToolsMixin
    assert "clip" in TOOL_ACTIONS
    p = SimpleNamespace(clip_source=lambda: None)
    w = SimpleNamespace(player=p, _player_up=lambda: True)
    applies = _PlayerToolsMixin._player_tool_applies.__get__(w)
    assert not applies("clip")
    p.clip_source = lambda: ("store", 1.0)
    assert applies("clip")


def _window(tmp_path, monkeypatch, store, until, private=False, answer=0):
    from dopeiptv.core import privacy
    from dopeiptv.ui import mw_player_tools as mpt
    monkeypatch.setattr(mpt, "run_async", lambda pool, fn, done, fail: done(fn()))
    monkeypatch.setattr(privacy, "playing_private", lambda: private)
    rec_dir = tmp_path / "recordings"
    rec_dir.mkdir(exist_ok=True)
    infos, said, asked = [], [], []
    rec = SimpleNamespace(
        directory=lambda: str(rec_dir),
        build_path=lambda title, folder="", channel="": str(rec_dir / f"{title} 2026.ts"),
        ffmpeg=lambda: "",
        write_info=lambda path, title, desc, icon=None, channel=None, start=None:
            infos.append((os.path.basename(path), title, icon, channel)))
    p = SimpleNamespace(clip_source=lambda: (store, until), current_url="http://x/1.ts",
                        title_lbl=SimpleNamespace(text=lambda: "Match"),
                        show_number_entry=lambda text, ms: said.append(text))
    w = SimpleNamespace(player=p, rec=rec, pool=None, _rec_reload=lambda: said.append("reload"),
                        _playing_item={"name": "Sport 1", "stream_icon": "http://x/logo.png"},
                        _choice_dialog=lambda *a: asked.append(a) or answer,
                        _show_action_toast=lambda *a, **k: said.append(("toast", a[0])),
                        _flash_status=lambda t: said.append(("flash", t)))
    for name in ("_save_clip", "_clip_saved", "_clip_failed"):
        setattr(w, name, getattr(mpt._PlayerToolsMixin, name).__get__(w))
    return w, rec_dir, infos, said, asked


def test_the_window_names_it_as_a_recording_with_its_sidecar(tmp_path, monkeypatch):
    from dopeiptv.i18n import tr
    clock = Clock()
    s = store_with(tmp_path, 40, clock)
    w, rec_dir, infos, said, asked = _window(tmp_path, monkeypatch, s, clock.t)
    w._save_clip()
    name = tr("clip_name", title="Match")
    assert (rec_dir / f"{name} 2026.ts").stat().st_size > 0
    assert infos == [(f"{name} 2026.ts", name, "http://x/logo.png", "Sport 1")]
    assert tr("clip_saved") in said and "reload" in said and asked == []
    s.close()


def test_private_viewing_asks_first_and_names_nothing(tmp_path, monkeypatch):
    from dopeiptv.i18n import tr
    clock = Clock()
    s = store_with(tmp_path, 40, clock)
    w, rec_dir, infos, said, asked = _window(tmp_path, monkeypatch, s, clock.t, private=True,
                                             answer=1)
    w._save_clip()
    assert len(asked) == 1 and list(rec_dir.iterdir()) == []      # Cancel: nothing
    w, rec_dir, infos, said, asked = _window(tmp_path, monkeypatch, s, clock.t, private=True,
                                             answer=0)
    w._save_clip()
    files = [f.name for f in rec_dir.iterdir()]
    assert files == [f"{tr('clip_name_private')} 2026.ts"] and infos == []
    s.close()


_CHILD = r"""
import os, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QMenu
app = QApplication.instance() or QApplication([])
s = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
from types import SimpleNamespace
from dopeiptv.core.dvr_store import SegmentStore
from dopeiptv.i18n import tr
from dopeiptv.media.embedded import EmbeddedPlayer

t = [1000.0]
store = SegmentStore(__import__("pathlib").Path(tempfile.mkdtemp()), 600, 1 << 30,
                     clock=lambda: t[0], min_free=0)
for i in range(80):
    store.append(b"\x47" + b"\0" * 187)
    t[0] += 0.5


class Core(dict):
    def __getattr__(self, name):
        return None
    def command(self, *a):
        pass
    def play(self, url):
        pass


p = EmbeddedPlayer(settings=s)
p.video.mpv = Core()
assert p.play("http://h/live/1.ts", "One", buffer_key="live:1")
saved = []
p.save_clip = lambda: saved.append(1)
p.clip_key = lambda: "C"


def entries():
    m = QMenu()
    p.populate_options_menu(m)
    return [a.text() for a in m.actions()]


assert p.clip_source() is None and not any(tr("clip_save") in e for e in entries())
p._dvr = SimpleNamespace(store=store)
p._dvr_wall_now = lambda: t[0]
assert p.clip_source() == (store, t[0])
texts = entries()
assert tr("clip_save") + "\tC" in texts
assert texts.index(tr("clip_save") + "\tC") > texts.index(tr("opt_video"))
p._dvr_wall_now = lambda: 1010.0           # back where the buffer holds too little before
assert p.clip_source() is None
p._dvr = None
store.close()
print("CLIP_OK", flush=True)
"""


def test_the_player_offers_it_only_while_the_buffer_holds_it():
    pytest.importorskip("PyQt6.QtWidgets")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                         capture_output=True, text=True, timeout=180)
    assert "CLIP_OK" in out.stdout, out.stdout + out.stderr[-3000:]


def test_a_real_channels_last_30_seconds_become_an_mp4(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("no ffmpeg here")
    src = tmp_path / "live.ts"
    made = subprocess.run([ffmpeg, "-loglevel", "error", "-y", "-f", "lavfi", "-t", "45", "-i",
                           "testsrc=size=64x48:rate=10", "-c:v", "mpeg2video", "-g", "10",
                           "-f", "mpegts", str(src)], capture_output=True, timeout=120)
    if made.returncode != 0:
        pytest.skip("ffmpeg could not make the stream")
    data = src.read_bytes()
    clock = Clock()
    store = SegmentStore(tmp_path / "buf", 600, 1 << 30, clock=clock, min_free=0)
    step = len(data) // 90 // 188 * 188
    for i in range(0, len(data), step):
        store.append(data[i:i + step])
        clock.t += 0.5
    out = tmp_path / "rec" / "clip.ts"
    out.parent.mkdir()
    assert dvr_clip.save(store, out, clock.t) > 0
    res = rec_mp4.remux(str(out), ffmpeg)
    store.close()
    assert res.ok and res.path.endswith(".mp4") and not out.exists(), res
    _code, said = rec_mp4._run(rec_mp4.probe_command(ffmpeg, res.path), 60)
    probe = rec_mp4.parse_probe(said)
    assert "video" in probe.kinds and 25 <= (probe.duration or 0) <= 36, probe
