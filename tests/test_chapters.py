"""A title's chapters: mpv's list read as from outside, the one on screen,
where the keys go (next; back to this one's start, or the one before just
after it began), the ticks on the seek bars, the options menu's "Chapters"
only where there are some (never for a live channel), read once per stream
- and, with libmpv and ffmpeg here, a real file's chapters.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

from dopeiptv.core import chapters as ch
from dopeiptv.core import shortcut_keys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = [{"title": "Opening", "time": -0.023}, {"title": "Middle\x1b & more\n", "time": 120.0},
       {"time": 300.0}, {"title": "Credits", "time": 5300.0}]


def test_mpvs_list_is_read_as_from_outside():
    got = ch.parse(RAW, 5400.0)
    assert [(c.place, c.start, c.title) for c in got] == [
        (0, 0.0, "Opening"), (1, 120.0, "Middle & more"), (2, 300.0, ""), (3, 5300.0, "Credits")]
    bad = [{"time": "x"}, {"time": float("nan")}, {"time": True}, "x", {"time": 9999.0},
           {"time": 10.0, "title": "t" * 5000}]
    got = ch.parse(bad, 600)
    assert [(c.place, c.start) for c in got] == [(5, 10.0)] and len(got[0].title) == ch.TITLE_MAX
    assert ch.parse("nope") == [] and ch.parse(None) == []
    assert len(ch.parse([{"time": float(i)} for i in range(5000)])) == ch.CHAPTERS_MAX
    # Out of order in the list: in the order of their starts, mpv's place kept.
    got = ch.parse([{"time": 50.0}, {"time": 10.0}])
    assert [(c.place, c.start) for c in got] == [(1, 10.0), (0, 50.0)]


def test_the_one_on_screen_and_where_the_keys_go():
    chs = ch.parse(RAW, 5400.0)
    assert ch.current(chs, 200).title == "Middle & more"
    assert ch.current(chs, 119.9).place == 1          # a hair before counts
    assert ch.current([], 5) is None and ch.current(chs, "x") is None
    assert ch.target(chs, 200, 1).place == 2
    assert ch.target(chs, 5350, 1) is None            # past the last
    assert ch.target(chs, 200, -1).place == 1         # well into it: its start
    assert ch.target(chs, 121, -1).place == 0         # just after it began: the one before
    assert ch.target(chs, 1, -1).place == 0           # the first: its start
    assert ch.target([], 10, 1) is None and ch.target(chs, 10, 0) is None
    assert ch.fractions(chs, 5400.0) == [120 / 5400, 300 / 5400, 5300 / 5400]
    assert ch.fractions(chs, None) == [] and ch.fractions(chs, 0.5) == []


def test_its_keys_leave_the_lists_their_paging():
    assert shortcut_keys.DEFAULTS["chapter_prev"] == "Alt+Left"
    assert shortcut_keys.DEFAULTS["chapter_next"] == "Alt+Right"
    for sid in ("chapter_prev", "chapter_next"):
        assert shortcut_keys.reserved(shortcut_keys.DEFAULTS[sid]) is None
        assert shortcut_keys.reserved(shortcut_keys.DEFAULTS[sid], "darwin") is None
    assert "PgDown" not in shortcut_keys.DEFAULTS.values()


_CHILD = r"""
import os, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QMenu
app = QApplication.instance() or QApplication([])
s = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
from dopeiptv.i18n import tr
from dopeiptv.media.embedded import EmbeddedPlayer

RAW = [{"title": "Opening", "time": 0.0}, {"title": "Middle & more", "time": 120.0},
       {"time": 300.0}]


class Core(dict):
    def __init__(self):
        super().__init__()
        for k, v in (("reads", 0), ("pause", False), ("duration", 600.0),
                     ("playback_time", 200.0), ("chapter", None)):
            object.__setattr__(self, k, v)
    @property
    def chapter_list(self):
        object.__setattr__(self, "reads", self.reads + 1)
        return RAW
    def __getattr__(self, name):
        return None
    def command(self, *a):
        pass
    def play(self, url):
        pass


p = EmbeddedPlayer(settings=s)
core = Core()
p.video.mpv = core
assert p.play("http://h/movie/1.mkv", "One", buffer_key="movie:1")
assert p.seek._markers == []
p._poll_position()
p._poll_position()
assert core.reads == 1, core.reads                      # once per stream
assert p.seek._markers == [120 / 600, 300 / 600] == p.fs_seek._markers
MENUS = []


def chapter_menu():
    menu = QMenu()
    MENUS.append(menu)
    p.populate_options_menu(menu)
    hit = [a for a in menu.actions() if a.text() == tr("opt_chapters")]
    return (hit[0].menu().actions() if hit else None), [a.text() for a in menu.actions()]


acts, texts = chapter_menu()
assert [a.text() for a in acts] == ["Opening\t0:00", "Middle && more\t2:00",
                                    tr("chapter_n", n=3) + "\t5:00"], [a.text() for a in acts]
assert [a.isChecked() for a in acts] == [False, True, False]
assert texts.index(tr("opt_chapters")) + 1 == texts.index(tr("opt_sleep_timer")), texts
acts[2].trigger()
assert core.chapter == 2
# The keys: next, and back to this one's start.
object.__setattr__(core, "playback_time", 310.0)
assert p.chapter_step(1) is None                       # past the last
got = p.chapter_step(-1)
assert got is not None and got.place == 2 and core.chapter == 2
assert p.chapter_label(got) == tr("chapter_n", n=3)

# A new stream: nothing of the last one's until mpv lists its own.
object.__setattr__(core, "duration", None)
assert p.play("http://h/movie/2.mkv", "Two", buffer_key="movie:2")
assert p.seek._markers == [] and not p._chapters_read
# A live channel: none at all.
object.__setattr__(core, "duration", 600.0)
p.set_seek_mode("live")
p._poll_position()
assert chapter_menu()[0] is None and p.seek._markers == []
# None in the file: no entry.
p.set_seek_mode("vod")
RAW.clear()
assert chapter_menu()[0] is None and p.chapter_step(1) is None
p.stop()
assert p.seek._markers == []
print("CHAPTERS_OK", flush=True)
"""


def test_the_player_lists_marks_and_goes_to_them_only_where_there_are_some():
    pytest.importorskip("PyQt6.QtWidgets")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                         capture_output=True, text=True, timeout=180)
    assert "CHAPTERS_OK" in out.stdout, out.stdout + out.stderr[-3000:]


def test_the_keys_say_where_they_went():
    from dopeiptv.ui.mw_player_tools import _PlayerToolsMixin
    said, steps = [], []
    first = ch.Chapter(1, 120.0, "Middle")
    p = SimpleNamespace(chapter_step=lambda d: steps.append(d) or (first if d > 0 else None),
                        chapter_label=lambda c: c.title, chapter_list=lambda: [first],
                        show_number_entry=lambda text, ms: said.append(text))
    w = SimpleNamespace(player=p, _typing=lambda: False, _player_up=lambda: True)
    for name in ("_shortcut_chapter", "_shortcut_chapter_prev", "_shortcut_chapter_next",
                 "_player_tool_applies"):
        setattr(w, name, getattr(_PlayerToolsMixin, name).__get__(w))
    w._shortcut_chapter_next()
    w._shortcut_chapter_prev()
    assert steps == [1, -1] and said == ["Middle"]
    assert w._player_tool_applies("chapter_next")
    p.chapter_list = list
    assert not w._player_tool_applies("chapter_next")


def test_a_real_files_chapters(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("no ffmpeg here")
    try:
        import locale

        import mpv
        locale.setlocale(locale.LC_NUMERIC, "C")
        m = mpv.MPV(vo="null", ao="null", terminal=False, idle=True)
    except Exception as e:            # no libmpv on this machine
        pytest.skip(f"libmpv not here: {e}")
    meta = tmp_path / "meta.txt"
    meta.write_text(";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=2000\ntitle=One\n"
                    "[CHAPTER]\nTIMEBASE=1/1000\nSTART=2000\nEND=4000\ntitle=Two\n",
                    encoding="utf-8")
    clip = tmp_path / "chap.mkv"
    made = subprocess.run([ffmpeg, "-loglevel", "error", "-y", "-f", "lavfi", "-t", "4", "-i",
                           "testsrc=size=64x48:rate=10", "-i", str(meta),
                           "-map", "0", "-map_metadata", "1", "-map_chapters", "1",
                           "-t", "4", str(clip)], capture_output=True, timeout=120)
    if made.returncode != 0:
        m.terminate()
        pytest.skip("ffmpeg could not make the file")
    try:
        m.play(str(clip))
        m.wait_until_playing(timeout=20)
        got = ch.parse(m.chapter_list, m.duration)
        assert [c.title for c in got] == ["One", "Two"] and got[1].start == pytest.approx(2.0, abs=0.1)
        target = ch.target(got, m.playback_time, 1)
        assert target is not None and target.place == 1
        m.chapter = target.place
        assert m.chapter == 1
    finally:
        m.terminate()
