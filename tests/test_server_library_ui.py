"""Your files on Settings > Home server (ui/set_library.py): shown while
server mode is on, asked about before it is turned on (No the default), each
folder kept with "Also for kids" off, a disk's root never kept, a folder
removed, and what the server found said in a line."""
from __future__ import annotations

import os
from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QApplication, QLabel, QProgressBar

from dopeiptv import i18n
from dopeiptv.services import home_server as hs
from dopeiptv.services import server_library as sl
from tests.test_home_run import _card, _ini


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _put(settings, wrote):
    def put(k, v):
        wrote[k] = v
        settings.setValue(k, v)
    return put


def test_the_card_only_while_the_server_runs_and_never_for_kids(app, tmp_path, monkeypatch):
    from dopeiptv.ui import message_box
    monkeypatch.setattr(message_box, "confirm", lambda *_a, **_k: True)  # the server's question
    page, commit, _l, shell = _card(_ini(tmp_path))
    shell.show()
    app.processEvents()
    lib = commit.library
    assert not lib.switch.isVisibleTo(page), "the server is off: nothing to share through"
    commit.switch.setChecked(True)
    page.select_section(2)
    app.processEvents()
    assert lib.switch.isVisibleTo(page)
    assert not lib.add.isVisibleTo(page), "its folders once it is on"
    assert not any(step.isVisibleTo(page) for step in lib.limits.values())
    shell.close()
    _page, kids, _l, shell = _card(_ini(tmp_path, "k.ini", **{hs.K_ON: "true"}), kids=True)
    assert kids is None, "a kids profile shares nothing"
    shell.close()


def test_turned_on_only_after_a_yes_and_folders_kept_with_kids_off(
        app, tmp_path, monkeypatch):
    from dopeiptv.ui import file_pick, message_box
    settings = _ini(tmp_path, **{hs.K_ON: "true", hs.K_ON_MOVED: "true"})
    page, commit, _l, shell = _card(settings)
    shell.show()
    page.select_section(2)
    lib = commit.library
    asked: list = []
    answer = [False]
    monkeypatch.setattr(message_box, "confirm",
                        lambda *a, **k: asked.append((a, k)) or answer[0])
    wrote: dict = {}
    put = _put(settings, wrote)
    lib.switch.setChecked(True)
    assert len(asked) == 1 and asked[0][1].get("default_yes") is False, "No the default"
    assert not lib.switch.isChecked()
    lib(put)
    assert sl.K_ON not in wrote
    answer[0] = True
    lib.switch.setChecked(True)
    lib(put)
    assert wrote[sl.K_ON] == "true"
    app.processEvents()
    assert lib.add.isVisibleTo(page)
    from dopeiptv.services import server_transcode as st
    assert all(step.isVisibleTo(page) for step in lib.limits.values())
    assert {k: step.spin.value() for k, step in lib.limits.items()} == st.DEFAULTS
    assert {k: step.spin.value() for k, step in lib.file_limits.items()} == sl.DEFAULT_LIMITS
    assert not lib.file_limits[sl.K_TRACK_LIMIT].isVisibleTo(page)
    assert lib.file_limits[sl.K_VIDEO_LIMIT].isVisibleTo(page)
    lib.file_limits[sl.K_VIDEO_LIMIT].spin.setValue(35000)
    lib.limits[st.K_CONVERT].spin.setValue(4)
    lib.limits[st.K_REMUX].spin.setValue(6)
    assert lib(put) and not lib(put)
    assert sl.file_limit(settings, sl.K_VIDEO_LIMIT) == 35000
    assert st.job_limit(settings, st.K_CONVERT) == 4 and st.job_limit(settings, st.K_REMUX) == 6
    assert lib.state.text() == i18n.tr("srv_lib_none")
    assert not lib.rows.isVisibleTo(page)

    films = tmp_path / "Films"
    kids = tmp_path / "Kids"
    films.mkdir()
    kids.mkdir()
    picks = iter([str(films), str(kids), str(films)])
    monkeypatch.setattr(file_pick, "folder", lambda *a, **k: next(picks))
    lib.add.click()
    assert lib.rows.isVisibleTo(page)
    lib.add.click()
    lib.add.click()                   # the same folder again: once
    assert [f.path for f in lib.rows.folders] == [str(films), str(kids)]
    assert not any(f.kids for f in lib.rows.folders), "Also for kids is off until ticked"
    lib.rows.lines()[1].kids.setChecked(True)
    wrote.clear()
    lib(put)
    kept = sl.shared_of(settings)
    assert [(f.path, f.kids) for f in kept] == [(str(films), False), (str(kids), True)]
    wrote.clear()
    lib(put)
    assert not wrote, "nothing changed: nothing written"

    lib.rows.lines()[0].remove.click()
    app.processEvents()
    app.processEvents()
    lib(put)
    assert [f.path for f in sl.shared_of(settings)] == [str(kids)]
    lib.rows.lines()[0].remove.click()
    app.processEvents()
    assert not lib.rows.isVisibleTo(page)
    shell.close()


def test_music_progress_and_totals_on_the_server_computer(app, tmp_path):
    settings = _ini(tmp_path, **{hs.K_ON: "true", hs.K_ON_MOVED: "true", sl.K_ON: "true",
                                sl.K_FOLDERS: sl.folders_text([sl.Shared(str(tmp_path), False)]),
                                sl.K_MUSIC: "true"})
    scan = {"walking": True, "folder": 2, "folders": 3, "read": 25, "total": 100}
    rescans = []
    shelf = SimpleNamespace(summary=lambda: {"on": True, "walking": scan["walking"], "music": scan},
                            look=lambda: rescans.append(True), walk_step=lambda: (40, 100))
    home = SimpleNamespace(api=SimpleNamespace(library=shelf, router_state=lambda: None))
    page, commit, _, shell = _card(settings, win_extra={"_home": home})
    shell.show()
    page.select_section(2)
    app.processEvents()
    bar = next(b for b in page.findChildren(QProgressBar) if b.accessibleName() == "Music")
    songs = commit.library.file_limits[sl.K_TRACK_LIMIT]
    assert songs.isVisibleTo(page) and songs.spin.maximum() == 200000
    songs.spin.setValue(150000)
    commit.library(lambda k, v: settings.setValue(k, v))
    assert sl.file_limit(settings, sl.K_TRACK_LIMIT) == 150000
    assert rescans == [True]
    label = bar.parentWidget().findChild(QLabel)
    assert bar.isVisibleTo(page) and bar.value() == 25 and bar.maximum() == 100
    assert "2/3" in label.text() and "25/100" in label.text()
    scan.update(walking=False, failed=False, tracks=220, albums=10, artists=1)
    commit.library.switch.setChecked(False)
    commit.library.switch.setChecked(True)
    assert not bar.isVisibleTo(page)
    assert label.text() == "1 artist · 10 albums · 220 songs"
    shell.close()


def test_a_disk_s_root_is_never_kept(app, tmp_path, monkeypatch):
    from dopeiptv.ui import file_pick, message_box
    settings = _ini(tmp_path, **{hs.K_ON: "true", hs.K_ON_MOVED: "true", sl.K_ON: "true"})
    page, commit, _l, shell = _card(settings)
    shell.show()
    page.select_section(2)
    monkeypatch.setattr(message_box, "confirm", lambda *a, **k: True)
    root = os.path.abspath(os.sep)
    monkeypatch.setattr(file_pick, "folder", lambda *a, **k: root)
    lib = commit.library
    lib.add.click()
    app.processEvents()
    assert lib.rows.folders == []
    assert lib.said.text() == i18n.tr("srv_lib_root") and lib.said.isVisibleTo(page)
    shell.close()


def test_what_the_server_found_in_plain_words():
    from dopeiptv.ui.set_library import state_text
    i18n.set_language("en")
    found = {"on": True, "walking": False, "films": 4, "series": 2, "videos": 1}
    assert state_text(found, 0) == i18n.tr("srv_lib_none")
    assert state_text(None, 2) == i18n.tr("srv_lib_starting")
    assert state_text(found, 2) == i18n.tr("srv_lib_found", films=4, series=2, videos=1)
    assert state_text({**found, "walking": True}, 2) == \
        i18n.tr("srv_lib_walking", films=4, series=2, videos=1)


def test_a_walk_under_way_counts_its_folders_and_songs(tmp_path):
    from dopeiptv.core import music
    from dopeiptv.ui.mw_music import walk_words
    from dopeiptv.ui.set_library import music_text, state_text
    i18n.set_language("en")
    st = {"on": True, "walking": True, "films": 0, "series": 0, "videos": 0}
    assert "1500 folders" in state_text({**st, "step": (1500, 7)}, 1)
    scan = {"walking": True, "folders": 1, "folder": 1, "read": 0, "total": 0}
    assert music_text(scan) == i18n.tr("music_walking")
    assert music_text(scan, (1500, 7)).endswith("1500 folders · 7 songs")
    assert music_text({**scan, "read": 3, "total": 9}, (1500, 9)).endswith("3/9")
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "one.flac").write_bytes(b"sample")
    walk = music.Scan([str(tmp_path)])
    assert walk_words(walk) == i18n.tr("music_walking")
    while not walk.step():
        pass
    assert walk_words(walk).endswith("3 folders · 2 songs")


def test_a_path_keeps_its_first_slash_first_in_a_right_to_left_window(app):
    """Read right to left, "/srv/Films" was drawn as "srv/Films/"."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QImage

    from dopeiptv.ui.set_library import _PathLabel
    was = app.layoutDirection()
    try:
        app.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        label = _PathLabel("////WWWW")      # thin first, wide after: where the ink is, is the order
        label.resize(label.sizeHint())
        picture = label.grab().toImage().convertToFormat(QImage.Format.Format_Grayscale8)
    finally:
        app.setLayoutDirection(was)
    paper, half = picture.pixelColor(0, 0).value(), picture.width() // 3

    def ink(columns):
        return sum(abs(picture.pixelColor(x, y).value() - paper)
                   for x in columns for y in range(picture.height()))

    wide = ink(range(picture.width() - half, picture.width()))
    assert wide > 1.3 * ink(range(half)) > 0


def test_the_downloads_row_keeps_its_switch_at_the_edge_at_any_width(app, tmp_path, monkeypatch):
    """"Also for kids" stands under the switch's row: beside the switch, the
    two fell below a long language's words, in the middle of the row."""
    settings = _ini(tmp_path, **{hs.K_ON: "true", hs.K_ON_MOVED: "true", sl.K_ON: "true"})
    page, commit, _l, shell = _card(settings)
    shell.show_page("home_server")
    shell.show()
    page.select_section(2)
    got, kids = commit.library.downloads
    app.processEvents()
    assert got.isVisible()
    for width in (560, 680, 760, 1100):
        shell.resize(width, 700)
        app.processEvents()
        ends = [w.mapTo(shell, w.rect().topRight()).x() for w in (got, commit.library.dlna)]
        assert ends[0] == ends[1], f"{width}: {ends}"
        assert kids.mapTo(shell, kids.rect().topLeft()).y() > got.mapTo(shell, got.rect().bottomLeft()).y()
    shell.close()
