"""Every file and folder the person picks, one way (`folder`, `open_file`,
`open_files`, `save_file`) - never QFileDialog's own static functions
(tests/test_file_pick.py reads the code base for them).

On macOS and Windows the system's own dialog. On Linux Qt's own, the
same everywhere (`options`): a bundled Qt may not reach the desktop's
portal or its GTK dialog, and Qt's follows the theme. Two things more
there, both for a dialog that aborted the app as Add folder opened it
(Qt 6.12, X11, a GTK desktop - in GLib, below Qt, so Qt said nothing):

- Qt builds no dialog of the desktop's at all (`own_dialogs_only`, before
  QApplication): a dialog asked for as Qt's own was still made the GTK
  way first, before its options were read, and GTK's file chooser gives
  up the whole process when its settings schema is missing - as it can
  be for a bundle.
- Its icons are the app's style's (`PlainIcons`), never the desktop's:
  Qt's GTK theme asks GIO for every file's icon as a folder is listed
  (g_file_query_info), and GIO loading the system's own modules beside a
  bundle's GLib can end the process too.
"""
from __future__ import annotations

import os
import sys

from PyQt6.QtCore import QCoreApplication, QFileInfo, Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication, QDialog, QFileDialog, QFileIconProvider, QStyle, QWidget

LINUX = sys.platform.startswith("linux")


def own_dialogs_only() -> None:
    """Before QApplication: on Linux no dialog is ever the desktop's own -
    Qt's file, colour and font dialogs alone."""
    if LINUX:
        QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs, True)


def options(*extra: QFileDialog.Option) -> QFileDialog.Option:
    """The dialog's options: *extra*, and on Linux Qt's own dialog."""
    opts = QFileDialog.Option(0)
    for o in extra:
        opts |= o
    if LINUX:
        opts |= QFileDialog.Option.DontUseNativeDialog
        opts |= QFileDialog.Option.DontUseCustomDirectoryIcons
    return opts


_KINDS = {
    QFileIconProvider.IconType.Computer: QStyle.StandardPixmap.SP_ComputerIcon,
    QFileIconProvider.IconType.Desktop: QStyle.StandardPixmap.SP_DesktopIcon,
    QFileIconProvider.IconType.Trashcan: QStyle.StandardPixmap.SP_TrashIcon,
    QFileIconProvider.IconType.Network: QStyle.StandardPixmap.SP_DriveNetIcon,
    QFileIconProvider.IconType.Drive: QStyle.StandardPixmap.SP_DriveHDIcon,
    QFileIconProvider.IconType.Folder: QStyle.StandardPixmap.SP_DirIcon,
    QFileIconProvider.IconType.File: QStyle.StandardPixmap.SP_FileIcon,
}


class PlainIcons(QFileIconProvider):
    """A folder's and a file's icon from the app's style, made once on the
    window's thread - the dialog may ask from a thread of its own - and
    never the desktop's (nothing asked of GIO or GTK)."""

    def __init__(self) -> None:
        super().__init__()
        style = QApplication.style()
        self._icons = {kind: (style.standardIcon(sp) if style is not None else QIcon())
                       for kind, sp in _KINDS.items()}

    def icon(self, what):                           # type: ignore[override]
        if isinstance(what, QFileInfo):
            what = (QFileIconProvider.IconType.Folder if what.isDir()
                    else QFileIconProvider.IconType.File)
        return QIcon(self._icons.get(what) or self._icons[QFileIconProvider.IconType.File])


def _run(parent: QWidget | None, title: str, start: str, filters: str,
         mode: QFileDialog.FileMode, save: bool = False,
         extra: tuple[QFileDialog.Option, ...] = ()) -> list[str]:
    # No folder given to the constructor: nothing is listed before the
    # icons are the plain ones.
    dlg = QFileDialog(parent)
    dlg.setOptions(options(*extra))
    if LINUX:
        icons = PlainIcons()
        dlg.setIconProvider(icons)
        dlg._plain_icons = icons                    # type: ignore[attr-defined]
    dlg.setWindowTitle(title)
    dlg.setFileMode(mode)
    dlg.setAcceptMode(QFileDialog.AcceptMode.AcceptSave if save
                      else QFileDialog.AcceptMode.AcceptOpen)
    if filters:
        dlg.setNameFilters(filters.split(";;"))
    if start:
        folder, name = os.path.split(start) if save else (start, "")
        if save and not folder:
            name = start
        if folder:
            dlg.setDirectory(folder)
        if name:
            dlg.selectFile(name)
    if dlg.exec() != QDialog.DialogCode.Accepted:
        return []
    return [f for f in dlg.selectedFiles() if f]


def folder(parent: QWidget | None, title: str, start: str = "") -> str:
    """A folder picked, "" when none."""
    got = _run(parent, title, start, "", QFileDialog.FileMode.Directory,
               extra=(QFileDialog.Option.ShowDirsOnly,))
    return got[0] if got else ""


def open_file(parent: QWidget | None, title: str, start: str = "", filters: str = "",
              details: bool = True) -> str:
    """A file to open, "" when none; *filters* as Qt writes them,
    "Name (*.a *.b);;Other (*)" - without their patterns shown when not
    *details* (a long list of a video's endings)."""
    extra = () if details else (QFileDialog.Option.HideNameFilterDetails,)
    got = _run(parent, title, start, filters, QFileDialog.FileMode.ExistingFile, extra=extra)
    return got[0] if got else ""


def open_files(parent: QWidget | None, title: str, start: str = "",
               filters: str = "") -> list[str]:
    """Files to open, none when none."""
    return _run(parent, title, start, filters, QFileDialog.FileMode.ExistingFiles)


def save_file(parent: QWidget | None, title: str, start: str = "", filters: str = "") -> str:
    """Where to save, "" when nowhere; *start* a folder, a name or a path."""
    got = _run(parent, title, start, filters, QFileDialog.FileMode.AnyFile, save=True)
    return got[0] if got else ""
