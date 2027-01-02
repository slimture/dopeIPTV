"""Settings > Home server's "Your files" (services/server_library.py): the
folders of this computer the server shares with the devices paired with it,
as Local files sorts them - and, with "Share with TVs by DLNA" (asked about
first, this computer's alone), with the devices let use the tuner without
its token through their own media app (services/server_dlna.py), its hint
saying who that is now. Outside Nerd, shown while server mode's switch is
on, never for a kids profile (ui/set_home_run.py builds it). The switch is
asked about first (No the default) and is this computer's alone - never
synced, never in a backup -, as are the folders: each a folder here, never a
disk's root, each with "Also for kids", off - a kids device sees only those.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any, Callable

from PyQt6 import sip
from PyQt6.QtCore import QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFontMetrics, QPainter
from PyQt6.QtWidgets import (
    QCheckBox, QHBoxLayout, QLabel, QProgressBar, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from ..i18n import tr
from . import file_pick
from .settings_ui import Stepper, ToggleSwitch, hbox
from .widgets import plain_text

if TYPE_CHECKING:
    from .mw_settings import SettingsContext

#: How often the line under the switch looks at the server.
LOOK_MS = 2000


def state_text(st: dict[str, Any] | None, shared: int) -> str:
    """What the server has of the folders, in a line: none chosen yet, being
    read with what it found so far, or what it found."""
    if shared == 0:
        return tr("srv_lib_none")
    if not st or not st.get("on"):
        return tr("srv_lib_starting")
    counts = {k: int(st.get(k) or 0) for k in ("films", "series", "videos")}
    if st.get("walking"):
        return " · ".join([tr("srv_lib_walking", **counts), *walked_words(st)])
    text = tr("srv_lib_found", **counts)
    return text + ("\n" + tr("srv_video_limited") if st.get("video_limited") else "")


def dlna_text(settings: Any) -> str:
    """What DLNA does, and whom it answers now: the tuner's door
    (home_server.open_mode_of) - nobody, the devices listed, or every
    device of this computer's networks."""
    from ..services import home_server as hs
    mode = hs.open_mode_of(settings)
    hosts = hs.parse_open_hosts(settings.value(hs.K_OPEN_HOSTS, ""))[0]
    if mode == hs.OPEN_HOME:
        door = tr("srv_dlna_home")
    elif mode == hs.OPEN_DEVICES and hosts:
        door = tr("srv_dlna_devices", hosts=", ".join(hosts))
    else:
        door = tr("srv_dlna_off")
    return tr("srv_dlna_hint") + "\n" + door


def walked_words(st: dict[str, Any]) -> list[str]:
    """The folders the walk has looked in, once there are some: a large
    share takes minutes, and a line that stands still looks stuck."""
    dirs = (st.get("step") or (0, 0))[0]
    return [tr("local_n_folders", n=dirs)] if dirs > 1 else []


def music_text(scan: dict[str, Any], step: tuple[int, int] = (0, 0)) -> str:
    if scan["walking"]:
        steps = [tr("music_walking")]
        if not scan["total"]:
            steps += walked_words({"step": step})
            if step[1]:
                steps.append(tr("music_count_songs_one" if step[1] == 1 else "music_count_songs", n=step[1]))
        if scan["folders"] > 1:
            steps.append(f"{tr('set_card_folder')} {scan['folder']}/{scan['folders']}")
        if scan["total"]:
            steps.append(f"{tr('music_songs')} {scan['read']}/{scan['total']}")
        return " · ".join(steps)
    problem = tr("srv_music_limited" if scan.get("limited") else "srv_music_failed") if scan["failed"] else ""
    if scan.get("left_out"):
        problem += ("\n" if problem else "") + tr("srv_left_out", n=scan["left_out"])
    if not scan["tracks"]:
        return problem or tr("srv_music_empty")
    counts = [tr("music_count_" + key + ("_one" if n == 1 else ""), n=n)
              for key, n in (("artists", scan["artists"]), ("albums", scan["albums"]),
                             ("songs", scan["tracks"]))]
    return " · ".join(counts) + ("\n" + problem if problem else "")


class _PathLabel(QLabel):
    """A folder's path on one line, cut in its middle where its room ends -
    its last name stays in sight; the whole of it in its tooltip."""

    def __init__(self, path: str) -> None:
        super().__init__(path)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setToolTip(path)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def minimumSizeHint(self) -> QSize:               # noqa: N802 - Qt hook
        return QSize(0, super().minimumSizeHint().height())

    def paintEvent(self, _event) -> None:             # noqa: N802 - Qt hook
        p = QPainter(self)
        try:
            r = self.contentsRect()
            text = QFontMetrics(self.font()).elidedText(
                self.text(), Qt.TextElideMode.ElideMiddle, r.width())
            rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
            p.setPen(self.palette().color(self.foregroundRole()))
            # A path, in any language: read right to left its first "/" went last.
            p.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
            p.drawText(r, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignAbsolute
                              | (Qt.AlignmentFlag.AlignRight if rtl
                                 else Qt.AlignmentFlag.AlignLeft)), text)
        finally:
            p.end()


class FolderRows(QWidget):
    """The folders shared, one line each: its path, "Also for kids" and
    Remove. ``changed`` after a tick or a removal."""

    changed = pyqtSignal()

    def __init__(self, folders: list[Any]) -> None:
        super().__init__()
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(6)
        self.folders: list[Any] = []
        self.set_folders(folders)

    def set_folders(self, folders: list[Any]) -> None:
        from ..services import server_library as sl
        self.folders = [sl.Shared(f.path, bool(f.kids)) for f in folders]
        while self._lay.count():
            item = self._lay.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()
        for i, f in enumerate(self.folders):
            self._lay.addWidget(self._line(i, f))

    def _line(self, i: int, f: Any) -> QWidget:
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(12)
        h.addWidget(_PathLabel(f.path), 1)
        kids = QCheckBox(tr("srv_lib_kids"))
        kids.setChecked(bool(f.kids))
        kids.setAccessibleName(tr("srv_lib_kids_of", folder=f.path))
        kids.toggled.connect(lambda on, i=i: self._kids(i, on))
        h.addWidget(kids)
        remove = QPushButton(tr("btn_remove"))
        remove.setAccessibleName(tr("srv_lib_remove_of", folder=f.path))
        remove.clicked.connect(lambda _c=False, i=i: self._remove(i))
        h.addWidget(remove)
        w.kids = kids          # type: ignore[attr-defined]
        w.remove = remove      # type: ignore[attr-defined]
        return w

    def lines(self) -> list[QWidget]:
        return [self._lay.itemAt(i).widget() for i in range(self._lay.count())]

    def _kids(self, i: int, on: bool) -> None:
        from ..services import server_library as sl
        if 0 <= i < len(self.folders):
            self.folders[i] = sl.Shared(self.folders[i].path, on)
            self.changed.emit()

    def _remove(self, i: int) -> None:
        if 0 <= i < len(self.folders):
            rest = self.folders[:i] + self.folders[i + 1:]
            # A moment later: the button that was clicked goes with its line.
            QTimer.singleShot(0, lambda: self._removed(rest))

    def _removed(self, rest: list[Any]) -> None:
        if sip.isdeleted(self):
            return
        self.set_folders(rest)
        self.changed.emit()


def card(ctx: SettingsContext, page: Any,
         server_on: ToggleSwitch, *, section: int = 0
         ) -> Callable[[Callable[[str, str], Any]], bool]:
    """The card on *page*, its rows shown while *server_on* is; its commit
    (put) -> whether anything was written."""
    from ..services import server_dlna as sd
    from ..services import server_downloads as sdl
    from ..services import server_library as sl
    from ..services import server_transcode as st
    win = ctx.win
    settings = win.settings
    c = page.card(tr("srv_lib_card"), section=section)

    def api_of() -> Any:
        return getattr(getattr(win, "_home", None), "api", None)

    def soon() -> None:
        # Stored a moment later, as every page's change is (mw_settings).
        later = getattr(ctx, "soon", None)
        if callable(later):
            later()

    switch = ToggleSwitch(sl.is_on(settings))
    shown = [switch.isChecked()]
    switch.setAccessibleName(tr("srv_lib"))
    switch_row = c.row(tr("srv_lib"), switch, tr("srv_lib_hint"),
                       search="library films series videos folder NAS Plex Jellyfin share "
                              "files movies kids")
    state = c.note("")
    rows = FolderRows(sl.shared_of(settings))
    rows_row = c.widget(rows, tr("srv_lib_folders"))
    said = c.note("")
    add = QPushButton(tr("srv_lib_add"))
    add.setAccessibleName(tr("srv_lib_add"))
    add_row = c.layout_row(hbox(add))

    def base() -> bool:
        return server_on.isChecked()

    def sharing() -> bool:
        return base() and switch.isChecked()

    c.shown_if(switch_row, base)
    c.shown_if(state.parentWidget(), lambda: sharing() and bool(state.text()))
    # The card alone shows the list. During construction FolderRows has
    # no parent yet, so showing it there would create a separate window.
    c.shown_if(rows_row, lambda: sharing() and bool(rows.folders))
    got = ToggleSwitch(sdl.is_on(settings))
    got.setAccessibleName(tr("srv_dl"))
    got.toggled.connect(lambda _on: soon())
    got_kids = QCheckBox(tr("srv_lib_kids"))
    got_kids.setChecked(str(settings.value(sdl.K_KIDS, "false")) == "true")
    got_kids.setAccessibleName(tr("srv_lib_kids_of", folder=tr("nav_downloads")))
    got_kids.toggled.connect(lambda _on: soon())
    # Under the switch, across the row: beside it the two left a long
    # language's own words no room, or fell below them in mid-row.
    under = QWidget()
    under.setLayout(hbox(got_kids))
    under.layout().setContentsMargins(0, 0, 0, 0)
    got_kids.setEnabled(got.isChecked())
    got.toggled.connect(got_kids.setEnabled)
    c.shown_if(c.row(tr("srv_dl"), got, tr("srv_dl_hint"), search="downloads downloaded offline kids",
                     below=under), sharing)
    music = ToggleSwitch(str(settings.value(sl.K_MUSIC, "false")) == "true")
    music.setAccessibleName(tr("srv_music"))
    music.toggled.connect(lambda _on: soon())
    c.shown_if(c.row(tr("srv_music"), music, tr("srv_music_hint"), search="music audio flac"),
               sharing)
    counts = c.note("")
    progress = QProgressBar(objectName="EpgBar")
    progress.setAccessibleName(tr("nav_music"))
    progress.setTextVisible(False)
    progress.setFixedHeight(4)
    counts.parentWidget().layout().addWidget(progress)
    progress.hide()
    c.shown_if(counts.parentWidget(), lambda: sharing() and music.isChecked() and bool(counts.text()))
    c.shown_if(said.parentWidget(), lambda: sharing() and bool(said.text()))
    c.shown_if(add_row, sharing)
    dlna = ToggleSwitch(sd.is_on(settings))
    dlna.setAccessibleName(tr("srv_dlna"))
    dlna_row = c.row(tr("srv_dlna"), dlna, dlna_text(settings),
                     search="DLNA UPnP TV console media server smart TV PlayStation Xbox")
    c.shown_if(dlna_row, sharing)
    file_limits = {}
    for key, label in ((sl.K_TRACK_LIMIT, "srv_song_limit"), (sl.K_VIDEO_LIMIT, "srv_video_limit")):
        step = Stepper(lo=1, hi=sl.MAX_LIMITS[key], value=sl.file_limit(settings, key), width=162)
        step.spin.setSingleStep(1000)
        step.spin.setKeyboardTracking(False)
        step.spin.setAccessibleName(tr(label))
        step.valueChanged.connect(lambda _n: soon())
        visible = (lambda: sharing() and music.isChecked()) if key == sl.K_TRACK_LIMIT else sharing
        c.shown_if(c.row(tr(label), step, search="library limit files"), visible)
        file_limits[key] = step
    limits = {}
    for key, label in ((st.K_CONVERT, "srv_convert"), (st.K_REMUX, "srv_remux")):
        limit = Stepper(lo=1, hi=st.MAX_JOBS, value=st.job_limit(settings, key))
        limit.spin.setAccessibleName(tr(label))
        limit.valueChanged.connect(lambda _n: soon())
        c.shown_if(c.row(tr(label), limit, tr(label + "_hint"), search="cpu hls"), sharing)
        limits[key] = limit
    server_on.toggled.connect(lambda _v: c.refresh())
    music.toggled.connect(lambda _v: c.refresh())

    def say(words: str) -> None:
        if not sip.isdeleted(said):
            said.setText(words)
            c.refresh()

    def state_words() -> None:
        if sip.isdeleted(state):
            return
        hint = getattr(dlna_row, "hint_label", None)
        if hint is not None and not sip.isdeleted(hint) and hint.text() != dlna_text(settings):
            hint.setText(dlna_text(settings))
        text = ""
        scan = None
        if sharing():
            api = api_of()
            shelf = getattr(api, "library", None)
            try:
                st = {**shelf.summary(), "step": shelf.walk_step()} if shelf is not None else None
            except Exception:  # noqa: BLE001 - said as starting
                st = None
            stored = sl.shared_of(settings)
            # Asked of the server only once what is shown is what it reads.
            if [(f.path, f.kids) for f in stored] != [(f.path, f.kids) for f in rows.folders]:
                st = None
            text = state_text(st, len(rows.folders) + sdl.is_on(settings))
            if st and music.isChecked():
                scan = st.get("music")
        words = music_text(scan, st["step"]) if scan and st else ""
        if scan and scan["walking"] and scan["total"]:
            progress.setRange(0, scan["total"])
            progress.setValue(scan["read"])
            progress.show()
        else:
            progress.hide()
        if state.text() != text or counts.text() != words:
            state.setText(text)
            counts.setText(words)
            # Which ones: at most a screenful.
            missed = shelf.left_out()[:20] if scan and scan.get("left_out") else []
            counts.setToolTip(plain_text("\n".join(missed)))
            c.refresh()
    music.toggled.connect(lambda _on: state_words())
    look = QTimer(state)
    look.setInterval(LOOK_MS)
    look.timeout.connect(state_words)
    look.start()

    def toggled(want: bool) -> None:
        if want and not sl.is_on(settings):
            from . import message_box
            if not message_box.confirm(ctx.dialog, tr("srv_lib"), tr("srv_lib_ask"),
                                       default_yes=False):
                switch.blockSignals(True)
                switch.setChecked(False)
                switch.blockSignals(False)
        state_words()
        c.refresh()
        soon()
    switch.toggled.connect(toggled)

    def dlna_toggled(want: bool) -> None:
        if want and not sd.is_on(settings):
            from . import message_box
            if not message_box.confirm(ctx.dialog, tr("srv_dlna"), tr("srv_dlna_ask"),
                                       default_yes=False):
                dlna.blockSignals(True)
                dlna.setChecked(False)
                dlna.blockSignals(False)
                return
        soon()
    dlna.toggled.connect(dlna_toggled)

    def changed() -> None:
        say("")
        state_words()
        c.refresh()
        soon()
    rows.changed.connect(changed)

    def add_folder() -> None:
        from ..core.snap import real_home
        start = (rows.folders[-1].path if rows.folders
                 else settings.value("local_open_dir", "") or real_home())
        picked = file_pick.folder(ctx.dialog, tr("srv_lib_add_title"), str(start))
        if not picked:
            return
        p = sl.clean_path(os.path.abspath(picked))
        if p is None:
            say(tr("srv_lib_root"))
            return
        if any(os.path.normcase(f.path) == os.path.normcase(p) for f in rows.folders):
            say("")
            return
        if len(rows.folders) >= sl.FOLDERS_MAX:
            say(tr("srv_lib_full", n=sl.FOLDERS_MAX))
            return
        rows.set_folders(rows.folders + [sl.Shared(p, False)])
        changed()
    add.clicked.connect(lambda _c=False: add_folder())
    state_words()

    def commit(put: Callable[[str, str], Any]) -> bool:
        wrote = False
        want, stored = switch.isChecked(), sl.is_on(settings)
        if want != shown[0] and want != stored:
            if put(sl.K_ON, "true" if want else "false") is False:
                switch.setChecked(stored)
            else:
                wrote = True
        shown[0] = switch.isChecked()
        text = sl.folders_text(rows.folders)
        if [(f.path, f.kids) for f in rows.folders] != \
                [(f.path, f.kids) for f in sl.shared_of(settings)]:
            if put(sl.K_FOLDERS, text) is not False:
                wrote = True
        music_on = str(settings.value(sl.K_MUSIC, "false")) == "true"
        if music.isChecked() != music_on:
            if put(sl.K_MUSIC, "true" if music.isChecked() else "false") is False:
                music.setChecked(music_on)
            else:
                wrote = True
        for key, box in ((sdl.K_ON, got), (sdl.K_KIDS, got_kids)):
            kept = str(settings.value(key, "false")) == "true"
            if box.isChecked() != kept:
                if put(key, "true" if box.isChecked() else "false") is False:
                    box.setChecked(kept)
                else:
                    wrote = True
        for key, step in file_limits.items():
            number = step.spin.value()
            if number != sl.file_limit(settings, key):
                if put(key, str(number)) is False:
                    step.spin.setValue(sl.file_limit(settings, key))
                else:
                    wrote = True
        folders_changed = wrote
        if dlna.isChecked() != sd.is_on(settings):
            if put(sd.K_DLNA, "true" if dlna.isChecked() else "false") is False:
                dlna.setChecked(sd.is_on(settings))
            else:
                wrote = True
        for key, step in limits.items():
            number = step.spin.value()
            if number != st.job_limit(settings, key):
                if put(key, str(number)) is False:
                    step.spin.setValue(st.job_limit(settings, key))
                else:
                    wrote = True
        if wrote:
            try:
                settings.sync()             # the server's own thread reads it
            except Exception:  # noqa: BLE001
                pass
        if folders_changed:
            shelf = getattr(api_of(), "library", None)
            if shelf is not None:
                shelf.look()
            state_words()
        return wrote

    commit.switch = switch  # type: ignore[attr-defined]
    commit.dlna = dlna  # type: ignore[attr-defined]
    commit.downloads = got, got_kids  # type: ignore[attr-defined]
    commit.limits = limits  # type: ignore[attr-defined]
    commit.file_limits = file_limits  # type: ignore[attr-defined]
    commit.rows = rows  # type: ignore[attr-defined]
    commit.add = add  # type: ignore[attr-defined]
    commit.state = state  # type: ignore[attr-defined]
    commit.said = said  # type: ignore[attr-defined]
    commit.card = c  # type: ignore[attr-defined]
    return commit
