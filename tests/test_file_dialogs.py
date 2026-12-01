"""Every file and folder the person picks goes through ui/file_pick.py:
the system's own dialog on macOS and Windows, Qt's own on Linux - built
without the desktop's (AA_DontUseNativeDialogs) and with icons of the
app's own style, never asked of GTK or GIO. A dialog of 1.7.1's aborted
the app as Add folder listed a folder on a GTK desktop (Qt 6.12, X11)."""
from __future__ import annotations

import pathlib
import re

import pytest

pytest.importorskip("PyQt6")

from PyQt6.QtCore import QFileInfo  # noqa: E402
from PyQt6.QtWidgets import QApplication, QFileDialog, QFileIconProvider  # noqa: E402

from dopeiptv.ui import file_pick  # noqa: E402

_ROOT = pathlib.Path(__file__).resolve().parent.parent / "dopeiptv"


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_the_systems_own_dialog_on_macos_and_windows(monkeypatch):
    monkeypatch.setattr(file_pick, "LINUX", False)
    opts = file_pick.options(QFileDialog.Option.ShowDirsOnly)
    assert not opts & QFileDialog.Option.DontUseNativeDialog
    assert opts & QFileDialog.Option.ShowDirsOnly


def test_qts_own_dialog_on_linux(monkeypatch):
    monkeypatch.setattr(file_pick, "LINUX", True)
    opts = file_pick.options()
    assert opts & QFileDialog.Option.DontUseNativeDialog
    assert opts & QFileDialog.Option.DontUseCustomDirectoryIcons


def test_no_dialog_of_the_desktops_is_ever_built_on_linux(monkeypatch):
    from PyQt6.QtCore import QCoreApplication, Qt
    set_to = []
    monkeypatch.setattr(QCoreApplication, "setAttribute",
                        staticmethod(lambda attr, on=True: set_to.append((attr, on))))
    monkeypatch.setattr(file_pick, "LINUX", False)
    file_pick.own_dialogs_only()
    assert set_to == []
    monkeypatch.setattr(file_pick, "LINUX", True)
    file_pick.own_dialogs_only()
    assert set_to == [(Qt.ApplicationAttribute.AA_DontUseNativeDialogs, True)]
    app_py = (_ROOT / "app.py").read_text(encoding="utf-8")
    assert app_py.index("file_pick.own_dialogs_only()") < app_py.index("app = QApplication(")


def test_the_icons_are_the_styles_and_nothing_is_asked_of_the_desktop(app, tmp_path):
    icons = file_pick.PlainIcons()
    folder = QFileInfo(str(tmp_path))
    afile = tmp_path / "a.mkv"
    afile.write_bytes(b"")
    assert not icons.icon(folder).isNull() and not icons.icon(QFileInfo(str(afile))).isNull()
    assert icons.icon(folder).cacheKey() != icons.icon(QFileInfo(str(afile))).cacheKey()
    for kind in QFileIconProvider.IconType:
        assert not icons.icon(kind).isNull(), kind
    # Made once, on the window's thread: the same icon whoever asks.
    assert icons.icon(folder).cacheKey() == icons.icon(folder).cacheKey()


def test_a_dialog_is_built_with_the_plain_icons_on_linux(app, monkeypatch, tmp_path):
    seen = {}

    def run(dlg):
        seen["icons"] = dlg.iconProvider()
        seen["dir"] = dlg.directory().absolutePath()
        seen["mode"] = dlg.fileMode()
        seen["opts"] = dlg.options()
        return 0
    monkeypatch.setattr(file_pick, "LINUX", True)
    monkeypatch.setattr(QFileDialog, "exec", run)
    assert file_pick.folder(None, "Pick", str(tmp_path)) == ""
    assert isinstance(seen["icons"], file_pick.PlainIcons)
    assert seen["dir"] == str(tmp_path) and seen["mode"] == QFileDialog.FileMode.Directory
    assert seen["opts"] & QFileDialog.Option.ShowDirsOnly
    assert file_pick.save_file(None, "Save", "x.json", "JSON (*.json)") == ""


def test_no_file_dialog_but_through_file_pick():
    """QFileDialog's static functions anywhere else would be a dialog with
    the desktop's icons, built the desktop's way first."""
    found = []
    for path in _ROOT.rglob("*.py"):
        if path.name == "file_pick.py":
            continue
        text = path.read_text(encoding="utf-8")
        if re.search(r"QFileDialog\s*\.\s*get|QFileDialog\s*\(", text):
            found.append(str(path.relative_to(_ROOT)))
    assert not found, found
