"""A picture of what plays, saved: where it goes (the platform's pictures
folder, the app's own folder in it made 0700 only when new), what it is
called (the title and the time, without the title while private), never
written over another nor through a link, the player's menu entry only for
something with a picture, mpv asked for the video alone, the window's
question while private and what it says after - and, with libmpv here, a
real core writing a real PNG.
"""
from __future__ import annotations

import os
import stat
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from dopeiptv.core import shortcut_keys
from dopeiptv.core import snapshot as sn

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_the_pictures_folder_of_each_platform(tmp_path):
    home = str(tmp_path)
    assert sn.folder("linux", home, env={"XDG_PICTURES_DIR": "$HOME/Bilder"}) == \
        os.path.join(home, "Bilder", "dopeIPTV")
    conf = tmp_path / ".config"
    conf.mkdir()
    (conf / "user-dirs.dirs").write_text('XDG_PICTURES_DIR="$HOME/Kuvat"\n', encoding="utf-8")
    assert sn.folder("linux", home, env={}) == os.path.join(home, "Kuvat", "dopeIPTV")
    # The home folder itself, or a relative one, is no pictures folder.
    (conf / "user-dirs.dirs").write_text('XDG_PICTURES_DIR="$HOME"\n', encoding="utf-8")
    assert sn.folder("linux", home, env={}) == os.path.join(home, "Pictures", "dopeIPTV")
    assert sn.folder("linux", home, env={"XDG_PICTURES_DIR": "pics"}) == \
        os.path.join(home, "Pictures", "dopeIPTV")
    assert sn.folder("darwin", home) == os.path.join(home, "Pictures", "dopeIPTV")
    known = os.path.join(home, "OneDrive", "Pictures")
    assert sn.folder("win32", home, known=known) == os.path.join(known, "dopeIPTV")
    assert sn.folder("win32", home, known="") == os.path.join(home, "Pictures", "dopeIPTV")


def test_its_name_is_the_title_and_the_time_and_none_while_private():
    when = time.mktime((2026, 12, 6, 21, 3, 4, 0, 0, -1))
    assert sn.file_name("Dune", when) == "Dune 2026-12-06 21.03.04.png"
    # No path, no control character, nothing a file system refuses.
    name = sn.file_name("../a/b:c\x00*?", when)
    assert "/" not in name and "\x00" not in name and ":" not in name and "*" not in name
    assert sn.file_name("Dune", when, private=True) == "dopeIPTV 2026-12-06 21.03.04.png"
    assert sn.file_name("  ", when) == "dopeIPTV 2026-12-06 21.03.04.png"


def test_the_apps_folder_is_made_0700_and_one_there_is_left_as_it_is(tmp_path):
    new = tmp_path / "Pictures" / "dopeIPTV"            # neither is there yet
    assert sn.ensure_folder(str(new))
    if os.name == "posix":
        assert stat.S_IMODE(new.stat().st_mode) == 0o700
    there = tmp_path / "mine"
    there.mkdir(mode=0o755)
    os.chmod(there, 0o755)
    assert sn.ensure_folder(str(there))
    if os.name == "posix":
        assert stat.S_IMODE(there.stat().st_mode) == 0o755    # not the app's to narrow
    (tmp_path / "a-file").write_text("x")
    assert not sn.ensure_folder(str(tmp_path / "a-file"))
    if hasattr(os, "symlink"):
        os.symlink(str(there), str(tmp_path / "link"))
        assert not sn.ensure_folder(str(tmp_path / "link"))   # never written into a link


def test_a_name_is_taken_never_written_over_nor_through_a_link(tmp_path):
    first = sn.reserve(str(tmp_path), "Dune 2026.png")
    assert first == str(tmp_path / "Dune 2026.png") and os.path.getsize(first) == 0
    (tmp_path / "Dune 2026.png").write_bytes(b"a picture")
    second = sn.reserve(str(tmp_path), "Dune 2026.png")
    assert second == str(tmp_path / "Dune 2026 (2).png")
    assert (tmp_path / "Dune 2026.png").read_bytes() == b"a picture"
    if hasattr(os, "symlink"):
        target = tmp_path / "elsewhere.txt"
        target.write_text("keep")
        os.symlink(str(target), str(tmp_path / "Clip.png"))
        got = sn.reserve(str(tmp_path), "Clip.png")
        assert got == str(tmp_path / "Clip (2).png") and target.read_text() == "keep"
    assert sn.reserve(str(tmp_path / "missing"), "x.png") is None
    # A reservation mpv never wrote into goes; a picture never does.
    sn.drop(second)
    assert not os.path.exists(second)
    sn.drop(first)
    assert (tmp_path / "Dune 2026.png").read_bytes() == b"a picture"


def test_its_key_is_s_and_rebindable():
    assert shortcut_keys.DEFAULTS["snapshot"] == "S"
    assert shortcut_keys.reserved("S") is None
    over, lost = shortcut_keys.assign({}, "snapshot", "Ctrl+Alt+S")
    assert shortcut_keys.effective(over)["snapshot"] == "Ctrl+Alt+S" and not lost


# -- the player -------------------------------------------------------------------

class _Fut:
    def __init__(self, error=None):
        self.error = error

    def exception(self):
        return self.error

    def add_done_callback(self, fn):
        fn(self)


class _Core:
    def __init__(self, tracks, error=None):
        self.track_list = tracks
        self.asked: list[tuple] = []
        self.error = error

    def command_async(self, *a):
        self.asked.append(a)
        return _Fut(self.error)


_VIDEO = [{"type": "video", "id": 1}, {"type": "audio", "id": 1}]
_COVER = [{"type": "video", "id": 1, "albumart": True}, {"type": "audio", "id": 1}]


def _player(core, audio_only=False):
    from dopeiptv.media.snapshot import SnapshotMixin
    taken: list = []
    p = SimpleNamespace(video=SimpleNamespace(mpv=core), current_url="http://h/movie/1.mkv",
                        audio_only=lambda: audio_only,
                        picture_taken=SimpleNamespace(emit=lambda *a: taken.append(a)))
    for name in ("_snapshot_init", "picture_offered", "take_picture", "_picture_entry"):
        setattr(p, name, getattr(SnapshotMixin, name).__get__(p))
    p._snapshot_init()
    return p, taken


def test_only_something_with_a_picture_has_one_to_save():
    assert _player(_Core(_VIDEO))[0].picture_offered()
    assert not _player(_Core(_COVER))[0].picture_offered()          # music with its cover
    assert not _player(_Core(_VIDEO), audio_only=True)[0].picture_offered()
    assert not _player(None)[0].picture_offered()
    p, _t = _player(_Core(_VIDEO))
    p.current_url = None
    assert not p.picture_offered()


def test_mpv_is_asked_for_the_video_alone_and_says_how_it_went():
    core = _Core(_VIDEO)
    p, taken = _player(core)
    assert p.take_picture("/x/Dune.png")
    assert core.asked == [("screenshot-to-file", "/x/Dune.png", "video")]
    assert taken == [("/x/Dune.png", True)]
    p, taken = _player(_Core(_VIDEO, error=SystemError("no")))
    assert p.take_picture("/x/a.png") and taken == [("/x/a.png", False)]


_CHILD = r"""
import os, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QMenu
app = QApplication.instance() or QApplication([])
s = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
from dopeiptv.i18n import tr
from dopeiptv.media.embedded import EmbeddedPlayer


class Core(dict):
    def __getattr__(self, name):
        return None


p = EmbeddedPlayer(settings=s)
core = Core()
object.__setattr__(core, "track_list", [{"type": "video", "id": 1}])
p.video.mpv = core
p.current_url = "http://h/movie/1.mkv"
asked = []
p.picture_key = lambda: "S"


def entries():
    menu = QMenu()
    p.populate_options_menu(menu)
    return [a for a in menu.actions() if a.text().split("\t")[0] == tr("snap_save")], menu


got, menu = entries()
assert got == [], "not offered without the window's action"
p.save_picture = lambda: asked.append(1)
got, menu = entries()
assert len(got) == 1 and got[0].text().endswith("\tS")
# In the picture's group: after Video.
texts = [a.text().split("\t")[0] for a in menu.actions()]
assert texts.index(tr("opt_video")) + 1 == texts.index(tr("snap_save")), texts
got[0].trigger()
assert asked == [1]
object.__setattr__(core, "track_list", [{"type": "audio", "id": 1}])
assert entries()[0] == []
print("SNAP_OK", flush=True)
"""


def test_the_options_menu_offers_it_in_the_pictures_group():
    pytest.importorskip("PyQt6.QtWidgets")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                         capture_output=True, text=True, timeout=180)
    assert "SNAP_OK" in out.stdout, out.stdout + out.stderr[-3000:]


# -- the window -------------------------------------------------------------------

class _WinPlayer:
    def __init__(self, offered=True, title="Dune: Part Two", ok=True):
        self.offered, self.ok = offered, ok
        self.title_lbl = SimpleNamespace(text=lambda: title)
        self.current_url = "http://h/movie/1.mkv"
        self.paths: list[str] = []
        self.said: list[str] = []
        self.window = None

    def picture_offered(self):
        return self.offered

    def take_picture(self, path):
        self.paths.append(path)
        with open(path, "wb") as fh:
            fh.write(b"\x89PNG picture")
        self.window._picture_taken(path, self.ok)
        return True

    def show_number_entry(self, text, ms):
        self.said.append(text)


def _window(tmp_path, player, answer=0, monkeypatch=None):
    from dopeiptv.ui import mw_player_tools
    from dopeiptv.ui.mw_player_tools import _PlayerToolsMixin
    asked, toasts, opened = [], [], []
    w = SimpleNamespace(player=player, _typing=lambda: False, _player_up=lambda: True,
                        _flash_status=toasts.append,
                        _choice_dialog=lambda *a, **k: asked.append(a) or answer,
                        _show_action_toast=lambda text, ms, fn, label=None, key=None:
                        toasts.append((text, label, key, fn)))
    for name in ("_shortcut_snapshot", "_picture_private_ok", "_save_picture",
                 "_picture_taken", "_picture_failed"):
        setattr(w, name, getattr(_PlayerToolsMixin, name).__get__(w))
    w._picture_folder = lambda: str(tmp_path / "Pictures" / "dopeIPTV")
    player.window = w
    if monkeypatch is not None:
        monkeypatch.setattr(mw_player_tools, "open_folder", opened.append)
    return w, asked, toasts, opened


def test_the_window_saves_it_says_where_and_offers_the_folder(tmp_path, monkeypatch):
    from dopeiptv.core import privacy
    from dopeiptv.i18n import tr
    monkeypatch.setattr(privacy, "playing_private", lambda: False)
    p = _WinPlayer()
    w, asked, toasts, opened = _window(tmp_path, p, monkeypatch=monkeypatch)
    w._shortcut_snapshot()
    assert asked == [] and len(p.paths) == 1
    name = os.path.basename(p.paths[0])
    assert name.startswith("Dune Part Two ") and name.endswith(".png")
    assert p.said == [tr("snap_saved")]
    text, label, key, fn = toasts[0]
    assert text == tr("snap_saved_in", folder=os.path.join("Pictures", "dopeIPTV"))
    assert label == tr("btn_open_folder") and key == "snapshot"
    fn()
    assert opened == [str(tmp_path / "Pictures" / "dopeIPTV")]
    w._shortcut_snapshot()                      # a second one in the same second
    assert len(set(p.paths)) == 2 and all(os.path.getsize(x) for x in p.paths)


def test_while_private_it_is_asked_first_and_named_without_the_title(tmp_path, monkeypatch):
    from dopeiptv.core import privacy
    from dopeiptv.i18n import tr
    monkeypatch.setattr(privacy, "playing_private", lambda: True)
    p = _WinPlayer()
    w, asked, _toasts, _o = _window(tmp_path, p, answer=None, monkeypatch=monkeypatch)
    w._save_picture()
    assert asked and asked[0][0] == tr("snap_private_title") and p.paths == []
    assert not (tmp_path / "Pictures").exists()          # nothing made at all
    p = _WinPlayer()
    w, asked, _toasts, _o = _window(tmp_path, p, answer=0, monkeypatch=monkeypatch)
    w._save_picture()
    assert asked and len(p.paths) == 1
    assert os.path.basename(p.paths[0]).startswith("dopeIPTV ") and "Dune" not in p.paths[0]


def test_nothing_for_sound_alone_and_a_failure_is_said_and_cleaned_up(tmp_path, monkeypatch):
    from dopeiptv.core import privacy
    from dopeiptv.i18n import tr
    monkeypatch.setattr(privacy, "playing_private", lambda: False)
    p = _WinPlayer(offered=False)
    w, _a, toasts, _o = _window(tmp_path, p, monkeypatch=monkeypatch)
    w._shortcut_snapshot()
    assert p.paths == [] and toasts == []
    p = _WinPlayer(ok=False)
    w, _a, toasts, _o = _window(tmp_path, p, monkeypatch=monkeypatch)

    def empty(path):                              # mpv wrote nothing
        p.paths.append(path)
        w._picture_taken(path, False)
        return True
    p.take_picture = empty
    w._save_picture()
    assert p.said == [tr("snap_failed")] and not os.path.exists(p.paths[0]) and toasts == []


def test_a_real_core_writes_the_frame_as_a_png(tmp_path):
    try:
        import locale

        import mpv
        locale.setlocale(locale.LC_NUMERIC, "C")
        m = mpv.MPV(vo="null", ao="null", terminal=False, idle=True)
    except Exception as e:            # no libmpv on this machine
        pytest.skip(f"libmpv not here: {e}")
    try:
        m.play("av://lavfi:testsrc=size=160x120:rate=25")
        m.wait_until_playing(timeout=20)
        p, taken = _player(m)
        assert p.picture_offered()
        path = sn.reserve(str(tmp_path), "frame.png")
        assert p.take_picture(path)
        deadline = time.monotonic() + 20
        while not taken and time.monotonic() < deadline:
            time.sleep(0.05)
        assert taken == [(path, True)]
        with open(path, "rb") as fh:
            assert fh.read(8) == b"\x89PNG\r\n\x1a\n"
    finally:
        m.terminate()
