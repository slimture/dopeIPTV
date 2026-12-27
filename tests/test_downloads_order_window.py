"""The download queue's order in the window (ui/mw_downloads.py): a queued
download's menu in Downloading offers Download next, Move up and Move down
only where each would move it - never for the one running, Download next not
for one paused or failed -, a title's own menu Download next alone; a move
is kept in the settings at once; Alt+Up and Alt+Down on a card move its
download (``_OrderKeys``)."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtCore import QEvent, Qt  # noqa: E402
from PyQt6.QtGui import QKeyEvent  # noqa: E402
from PyQt6.QtWidgets import QApplication, QMenu  # noqa: E402

from dopeiptv.core import downloads as dl  # noqa: E402
from dopeiptv.core import privacy  # noqa: E402
from dopeiptv.i18n import set_language, tr  # noqa: E402
from dopeiptv.ui import mw_downloads  # noqa: E402
from dopeiptv.ui.media_cards import Card, CardStrip  # noqa: E402
from dopeiptv.ui.mw_connections import _ConnectionsMixin  # noqa: E402
from dopeiptv.ui.mw_downloads import _DownloadsMixin  # noqa: E402

app = QApplication.instance() or QApplication([])
NEXT, UP, DOWN = "Download next", "Move up", "Move down"


class Settings(dict):
    def value(self, key, default=None):
        return self.get(key, default)

    def setValue(self, key, value):  # noqa: N802 - Qt's name
        self[key] = value


class Store:
    active_id = "a1b2c3d4"

    def playlists(self):
        return [{"id": "a1b2c3d4", "name": "Pirat", "kind": "xtream", "server": "http://192.0.2.1",
                 "username": "kund", "password": "hemligt"}]


class W(_DownloadsMixin, _ConnectionsMixin):
    """The window's parts the downloads ask of it, nothing more."""

    def __init__(self, tmp_path):
        self.settings = Settings({dl.DIR_KEY: str(tmp_path)})
        self.downloads = dl.Downloads(self.settings, gated=True)
        self.playlist_store = Store()
        self.client = SimpleNamespace(max_connections=None)
        self.player = SimpleNamespace(current_url=None, _dvr=None, _dvr_pool=None)
        self._playing_group = None
        self._last_playback = None
        self._dl_born = -1e9
        self._dl_done_ids = set()

    def _stoppable(self):
        return False

    def _show_toast(self, text, ms=0):
        pass


@pytest.fixture(autouse=True)
def _english():
    set_language("en")
    privacy.set_private(False)
    yield
    privacy.set_private(False)


def _jobs(w: W, n: int = 4) -> list[dl.Job]:
    out = []
    for i in range(n):
        job = w.downloads.add("movie", "a1b2c3d4", 9001 + i, title=chr(ord("A") + i))
        assert job is not None
        out.append(job)
    return out


def _menu(w: W, job: dl.Job) -> list[str]:
    m = QMenu()
    w._dl_job_actions(m, w.downloads.job(job.id))
    return [a.text() for a in m.actions() if a.text()]


def _order(w: W) -> str:
    return "".join(j.title for j in w.downloads.jobs())


def test_each_entry_only_where_it_would_move_the_download(tmp_path):
    w = W(tmp_path)
    a, b, c, d = _jobs(w)
    menu = _menu(w, a)
    assert DOWN in menu and UP not in menu and NEXT not in menu     # next already
    assert {NEXT, UP, DOWN} <= set(_menu(w, b))
    menu = _menu(w, d)
    assert NEXT in menu and UP in menu and DOWN not in menu         # the last
    assert menu.index("Pause download") < menu.index(NEXT) < menu.index("Cancel download")
    w.downloads.pause(c.id)
    menu = _menu(w, c)
    assert UP in menu and DOWN in menu and NEXT not in menu         # paused: would not start
    assert "Resume download" in menu
    w.downloads.set_holds({j.id: "" for j in (a, b, c, d)})
    assert w.downloads._next().id == a.id                           # A runs
    menu = _menu(w, a)
    assert not {NEXT, UP, DOWN} & set(menu)                         # never the one running
    menu = _menu(w, b)
    assert DOWN in menu and UP not in menu and NEXT not in menu     # next after it


def test_a_move_from_the_menu_is_kept_at_once(tmp_path):
    w = W(tmp_path)
    a, b, c, d = _jobs(w)
    w._dl_tick()
    m = QMenu()
    w._dl_job_actions(m, w.downloads.job(d.id))
    next(x for x in m.actions() if x.text() == NEXT).trigger()
    assert _order(w) == "DABC"
    assert [k["id"] for k in json.loads(w.settings[dl.QUEUE_KEY])] == [d.id, a.id, b.id, c.id]
    m = QMenu()
    w._dl_job_actions(m, w.downloads.job(a.id))
    next(x for x in m.actions() if x.text() == DOWN).trigger()
    assert _order(w) == "DBAC" and not w.downloads.dirty
    assert [k["id"] for k in json.loads(w.settings[dl.QUEUE_KEY])] == [d.id, b.id, a.id, c.id]


def test_a_titles_own_menu_offers_download_next_alone(tmp_path):
    w = W(tmp_path)
    a, b, c, _d = _jobs(w)
    menu = QMenu()
    w._dl_title_actions(menu, "movie", {"stream_id": 9003, "name": "C"})
    words = [x.text() for x in menu.actions() if x.text()]
    assert words == ["Pause download", NEXT, "Cancel download"]
    menu = QMenu()
    w._dl_title_actions(menu, "movie", {"stream_id": 9001, "name": "A"})
    assert [x.text() for x in menu.actions() if x.text()] == ["Pause download", "Cancel download"]


def test_alt_up_and_alt_down_on_a_card_move_its_download(tmp_path):
    strip = CardStrip()
    jobs = [dl.Job(id=f"j{i}", kind="movie", source="s", stream_id=str(i), key=str(i),
                   title=f"T{i}") for i in range(3)]
    strip.set_items([Card(key="job:" + j.id, title=j.title, data=j) for j in jobs])
    asked = []
    keys = mw_downloads._OrderKeys(strip, lambda *a: asked.append(a))
    strip.setCurrentIndex(strip.model_.index(1, 0))
    alt = Qt.KeyboardModifier.AltModifier
    for key, mods in ((Qt.Key.Key_Up, alt), (Qt.Key.Key_Down, alt),
                      (Qt.Key.Key_Down, Qt.KeyboardModifier.NoModifier),
                      (Qt.Key.Key_Up, alt | Qt.KeyboardModifier.ControlModifier)):
        QApplication.sendEvent(strip, QKeyEvent(QEvent.Type.KeyPress, key, mods))
    assert asked == [("j1", dl.UP, True), ("j1", dl.DOWN, True)]
    assert keys.parent() is strip


def test_a_film_with_parts_missing_says_so(tmp_path):
    w, said = W(tmp_path), []
    w._show_toast = lambda text, ms=0: said.append(text)
    w._dl_notice_job, w._dl_jobs_seen = "", lambda _jobs: True
    for missing in (0, 6):
        job = dl.Job("1", "movie", "s1", "9", "movie:9", "Film", missing=missing)
        w._dl_announce("done", job, None)
    assert said == ["Downloaded: Film", "Downloaded: Film\n" + tr("dl_done_gaps")]
