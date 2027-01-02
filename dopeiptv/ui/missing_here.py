"""What is missing on this computer, told and easy to put right (core/missing.py):
a notice once (`tell`), a card first in Settings > General (`add_card`) and the
box as YouTube is opened with no yt-dlp (`offer_ytdlp`). Only for a copy built
from source on Linux, and nothing is shown when nothing is missing."""
from __future__ import annotations

from typing import Any, Callable

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QGuiApplication, QImageReader
from PyQt6.QtWidgets import QHBoxLayout, QLineEdit, QPushButton, QWidget

from ..core import missing, ytdlp
from ..core.log import log
from ..core.workers import run_async
from ..i18n import tr
from ..services.coverart import OFF, tmdb_choice
from . import message_box
from .home_connect import copy_button
from .notices import hub_of

_NAMES = {
    missing.YTDLP: "ytdlp_card", missing.GPU: "missing_gpu", missing.SVG: "missing_svg",
    missing.WEBP: "missing_webp", missing.CRYPTO: "missing_crypto", missing.TMDB: "missing_tmdb",
}


def _tmdb_ready(settings: Any) -> bool:
    """A key for TMDB is there, or the person chose to do without TMDB."""
    source, key = tmdb_choice(settings)
    return bool(key) or (source in (OFF, "playlist") and bool(settings.value("metadata_source", "")))


def _look(win: Any, then: Callable[[list[str]], None] | None = None) -> None:
    """The look, off the window's thread (it opens libraries and reads
    folders): kept as ``win._missing_keys`` for Settings, then *then*."""
    managed = win.settings.value(ytdlp.SETTING_MANAGED, "true") == "true"
    formats = [bytes(f.data()).decode("ascii", "replace")
               for f in QImageReader.supportedImageFormats()]
    tmdb = _tmdb_ready(win.settings)

    def work() -> list[str]:
        missing.family()        # read once, here
        return missing.look(ytdlp_managed=managed, formats=formats, tmdb_key=tmdb)

    def found(keys: list[str]) -> None:
        win._missing_keys = keys
        if then is not None:
            then(keys)

    run_async(win.pool, work, found,
              lambda msg: log.warning("what is missing could not be read: %s", msg))


def tell(win: Any) -> None:
    """Said once after the start, and again only when something more is
    missing. Never in a child's profile."""
    if not missing.applies():
        return

    def found(keys: list[str]) -> None:
        if win._profile_kids():
            return
        told = str(win.settings.value(missing.SETTING_TOLD, "") or "")
        now = ",".join(keys)
        if now != told:
            win.settings.setValue(missing.SETTING_TOLD, now)
        if missing.news(keys, told):
            hub_of(win).post(
                tr("missing_notice", what=" · ".join(tr(_NAMES[k]) for k in keys)),
                title=tr("missing_title"), key="missing", action_label=tr("sync_show"),
                action=lambda: win.open_settings_at("general"))

    _look(win, found)


def _command_field(line: str) -> QLineEdit:
    field = QLineEdit(line)
    field.setReadOnly(True)
    field.setCursorPosition(0)
    field.setLayoutDirection(Qt.LayoutDirection.LeftToRight)     # a command, in any language
    field.setMinimumHeight(32)
    return field


def add_card(page: Any, win: Any, show_page: Callable[[str], None]) -> None:
    """The card in Settings > General, when something is missing: what the
    last look found, and a new one begun for the next time."""
    if not missing.applies() or win._profile_kids():
        return
    keys = [k for k in getattr(win, "_missing_keys", None) or ()
            if k != missing.TMDB or not _tmdb_ready(win.settings)]
    _look(win)
    if not keys:
        return
    c = page.card(tr("missing_title"))
    for key in keys:
        if key == missing.TMDB:
            continue
        hint = tr("missing_needs", packages=", ".join(missing.packages([key])))
        if key == missing.GPU:
            hint += " " + tr("missing_gpu_hint")
        c.row(tr(_NAMES[key]), None, hint, search="missing install packages")
    line = missing.command(keys)
    if line:
        below = QWidget()
        h = QHBoxLayout(below)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        h.addWidget(_command_field(line), 1)
        h.addWidget(copy_button(lambda: line, tr("missing_install")))
        c.row(tr("missing_install"), None, tr("missing_install_hint"), below=below,
              search="terminal command packages")
    elif missing.packages(keys):
        c.note(tr("missing_install_names"))
    if missing.TMDB in keys:
        btn = QPushButton(tr("missing_tmdb_add"))
        btn.clicked.connect(lambda _c=False: show_page("metadata"))
        c.row(tr("missing_tmdb"), btn, tr("missing_tmdb_hint"), search="tmdb api key")


def offer_ytdlp(win: Any) -> bool:
    """The box with the command, as a page needs yt-dlp. False where this
    copy of the app is not one that asks for it: nothing was shown."""
    if not missing.applies():
        return False
    line = missing.command([missing.YTDLP])
    title = tr("missing_ytdlp_title")
    if not line:
        win._choice_dialog(title, tr("missing_ytdlp_names"), [(tr("common_ok"), "primary")])
        return True
    text = tr("missing_ytdlp")
    if getattr(win, "_phone_ask_hook", None) is not None or getattr(win, "_tv_on", False):
        # The phone and TV mode show words alone, and paste nowhere.
        win._choice_dialog(title, f"{text}\n\n{line}", [(tr("common_ok"), "primary")])
        return True
    d = message_box.MessageDialog(
        win, title, text, escape=1,
        options=[(tr("missing_copy_command"), "primary"), (tr("common_close"), "normal")])
    d.add_field(_command_field(line), tr("missing_install"))
    if message_box.run(d) == 0:
        QGuiApplication.clipboard().setText(line)
        win._show_toast(tr("srv_copied"), 2500)
    return True
