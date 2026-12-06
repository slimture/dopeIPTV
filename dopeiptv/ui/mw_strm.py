"""A source's films and series exported as .strm files for Jellyfin, Emby
and Kodi, in the window (``_StrmMixin``; core/strm_export.py writes them,
services/vod_serve.py serves what they point at).

Nerd > Boxes and lists' "Export as .strm files…" asks which source and
what of it (never a Stalker / Ministra portal: its lists are read a page
at a time, said in one line - ``_strm_portals_out``) - Movies, and the series of the categories ticked (none by
default; the categories read on a worker, ``_strm_load_cats``, those of an
unfinished round of that source ticked) -, says so first when server mode
is off or does not serve that source - the files play only through it -
with the way to its setting, then a folder (ui/file_pick.py). The export
runs on a worker of its own, its progress and Cancel in the notices
(ui/notices.py), one at a time; what it did said when it ends. Films go at
once, series one every two seconds (core/strm_export.py's round, noted in
the folder's manifest): a later export carries on where it stopped, and so
does the next start when the app was closed during one - its films too,
where it was closed while writing them (``PENDING``, the
folder and the source; core/strm_export.unfinished; ``_strm_resume_arm``, ``_strm_close``) - never after
Cancel or a failure. Only what the source's lists show, as server mode
hands a title out (services/share.kept_out with its "channels for
adults"): the window's thread reads which categories and rows are hidden or
locked, the worker the lists.

The files carry a key of their own (core/strm_served.py: never server
mode's playlist token), the folder's own from an export before while its
hash is kept, else a new one (``_strm_key``); said once, before the first
export, that whoever can read the files can play those titles through
server mode from home (``TOLD``).
"""
from __future__ import annotations

import json
import os
from typing import Any, Callable

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QListWidget,
    QListWidgetItem, QWidget,
)

from ..core.log import log
from ..core.workers import run_async
from ..i18n import tr
from . import file_pick, message_box
from .notices import activity
from .theme import P


#: The household's: said once that the files open their titles to whoever
#: can read them.
TOLD = "nerd_strm_told"
#: This computer's: the export the app was closed during ({"folder", "pid"}),
#: carried on at the next start; never in a backup.
PENDING = "nerd_strm_pending"
#: How long after the start an export left by the app's close carries on.
RESUME_MS = 60_000


class _StrmMixin:
    """MainWindow mixin: Export as .strm files."""

    _strm_job: Any = None
    _strm_asking = False

    def _strm_sources(self) -> list[dict]:
        """The sources that may have films or series: every one but the
        local files' - and but a Stalker / Ministra portal, whose lists are
        read a page at a time and never paged through (``paged_lists``):
        an export would ask for hundreds of pages, and so would server mode
        for each title played (services/vod_serve.paged)."""
        from ..services.vod_serve import paged
        store = getattr(self, "playlist_store", None)
        return [p for p in (store.playlists() if store else [])
                if p.get("id") and p.get("kind") != "local" and not paged(p)]

    def _strm_portals_out(self) -> bool:
        """Whether a portal among the sources was left out of the export."""
        from ..services.vod_serve import paged
        store = getattr(self, "playlist_store", None)
        return any(p.get("id") and paged(p) for p in (store.playlists() if store else []))

    def _strm_served(self, pid: str) -> tuple[bool, bool]:
        """(server mode on, it serves source *pid*)."""
        from ..services.home_server import K_ON, read_config, read_flag
        on = read_flag(self.settings.value(K_ON, False))
        srv = getattr(self, "_home", None)
        if srv is not None:
            return on, srv.source(pid) is not None
        chosen = read_config(self.settings).sources
        store = getattr(self, "playlist_store", None)
        active = store.active_id if store else None
        return on, (pid in chosen) if chosen else pid == active

    def _strm_export(self, parent: QWidget | None = None,
                     open_server: Callable[[], None] | None = None) -> None:
        """Ask what to export and where, then export it on a worker."""
        parent = parent or self
        if self._strm_job is not None:
            message_box.information(parent, tr("strm_title"), tr("strm_busy"))
            return
        self._strm_asking = True
        try:
            self._strm_ask(parent, open_server)
        finally:
            self._strm_asking = False

    def _strm_ask(self, parent: QWidget, open_server: Callable[[], None] | None) -> None:
        sources = self._strm_sources()
        left_out = self._strm_portals_out()
        if not sources:
            message_box.information(parent, tr("strm_title"), tr("strm_no_source")
                                    + ("\n\n" + tr("strm_portals_out") if left_out else ""))
            return
        d = QDialog(parent)
        d.setWindowTitle(tr("strm_title"))
        d.setMinimumWidth(420)
        f = QFormLayout(d)
        f.setSpacing(10)
        pick = QComboBox()
        pick.setAccessibleName(tr("strm_source"))
        store = getattr(self, "playlist_store", None)
        active = store.active_id if store else None
        for pl in sources:
            pick.addItem(str(pl.get("name") or pl.get("server") or pl["id"]), str(pl["id"]))
        pick.setCurrentIndex(max(0, pick.findData(str(active or ""))))
        f.addRow(tr("strm_source"), pick)
        films = QCheckBox(tr("nav_movies"))
        films.setChecked(True)
        f.addRow("", films)
        cats = QListWidget()
        cats.setObjectName("strmCategories")
        cats.setAccessibleName(tr("nav_series"))
        cats.setMinimumHeight(150)
        f.addRow(tr("nav_series"), cats)
        if left_out:
            out_note = QLabel(tr("strm_portals_out"))
            out_note.setObjectName("strmPortalsOut")
            out_note.setWordWrap(True)
            out_note.setTextFormat(Qt.TextFormat.PlainText)
            out_note.setStyleSheet(f"color:{P['muted2']}; font-size:11px;")
            f.insertRow(1, "", out_note)
        note = QLabel(tr("strm_note") + "\n\n" + tr("strm_series_note"))
        note.setWordWrap(True)
        note.setTextFormat(Qt.TextFormat.PlainText)
        note.setStyleSheet(f"color:{P['muted2']}; font-size:11px;")
        f.addRow(note)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                              | QDialogButtonBox.StandardButton.Cancel)
        ok = bb.button(QDialogButtonBox.StandardButton.Ok)
        ok.setText(tr("strm_export_btn"))

        def ticked() -> list[str]:
            out = []
            for i in range(cats.count()):
                item = cats.item(i)
                if item is not None and item.checkState() == Qt.CheckState.Checked:
                    out.append(str(item.data(Qt.ItemDataRole.UserRole) or ""))
            return [c for c in out if c]

        def sync(*_a: Any) -> None:
            ok.setEnabled(films.isChecked() or bool(ticked()))
        films.toggled.connect(sync)
        cats.itemChanged.connect(sync)
        bb.accepted.connect(d.accept)
        bb.rejected.connect(d.reject)
        f.addRow(bb)
        asked = {"n": 0}

        def load(_i: int = 0) -> None:
            asked["n"] += 1
            pl_now = next((p for p in sources if str(p["id"]) == str(pick.currentData() or "")), None)
            self._strm_load_cats(cats, pl_now, asked["n"], lambda: asked["n"], sync)
        pick.currentIndexChanged.connect(load)
        load()
        sync()
        got_exec = d.exec()
        asked["n"] += 1                         # a late answer: nothing
        if not got_exec:
            return
        chosen = ticked()
        pid = str(pick.currentData() or "")
        pl = next((p for p in sources if str(p["id"]) == pid), None)
        if pl is None:
            return
        on, served = self._strm_served(pid)
        if not (on and served):
            # The files play only through server mode: said first, with the
            # way to its setting.
            got = message_box.choose(
                parent, tr("strm_title"), tr("strm_server_off" if not on else "strm_not_served"),
                [(tr("common_cancel"), message_box.NORMAL),
                 (tr("strm_export_anyway"), message_box.NORMAL),
                 (tr("strm_open_server"), message_box.PRIMARY)],
                default=2, escape=0, kind=message_box.WARNING)
            if got == 2:
                if open_server is not None:
                    open_server()
                else:
                    self.open_settings_at("nerd_serve")
                return
            if got != 1:
                return
        folder = file_pick.folder(parent, tr("strm_pick_folder"))
        if not folder:
            return
        if str(self.settings.value(TOLD, "") or "") != "true":
            message_box.information(parent, tr("strm_title"), tr("strm_key_note"))
            self.settings.setValue(TOLD, "true")
        if self._strm_job is not None:          # one carried on meanwhile
            message_box.information(parent, tr("strm_title"), tr("strm_busy"))
            return
        self._strm_start(pl, folder, films.isChecked(), chosen)

    def _strm_load_cats(self, view: QListWidget, pl: dict | None, n: int,
                        now: Callable[[], int], sync: Callable[[], None]) -> None:
        """Source *pl*'s series categories into *view*, read on a worker:
        those its lists show, as server mode hands a title out (hidden and
        locked ones never, for adults only where it lets them out), none
        ticked - but those of an unfinished round of that source's in the
        folder left by the app's close."""
        from ..core.profiles import adult_category
        from ..services.home_server import K_ADULT, read_flag
        from ..services.share import catalogue_filters
        view.clear()
        if pl is None:
            return
        placeholder = QListWidgetItem(tr("strm_cats_loading"))
        placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
        view.addItem(placeholder)
        pid = str(pl["id"])
        excluded, _hidden = catalogue_filters(self.settings, pid, "series")
        adult = read_flag(self.settings.value(K_ADULT, False))
        pending = self._strm_pending()
        folder = pending[0] if pending and pending[1] == pid else ""

        def work() -> tuple[list[tuple[str, str]], list[str]]:
            from ..core import strm_export
            from ..providers.client import make_client
            listed = make_client(pl).series_categories() or []
            out = [(str(c.get("category_id")), " ".join(str(c.get("category_name") or "").split()))
                   for c in listed if isinstance(c, dict) and c.get("category_id") is not None]
            rnd = strm_export.round_of(folder, pid) if folder else None
            return out, (list(rnd.cats) if rnd is not None and not rnd.complete else [])

        def done(got: tuple[list[tuple[str, str]], list[str]]) -> None:
            if now() != n:
                return
            listed, carry = got
            try:
                view.clear()
                shown = [(cid, name) for cid, name in listed if cid not in excluded
                         and (adult or not adult_category(name))]
                for cid, name in shown:
                    item = QListWidgetItem(name or cid)
                    item.setData(Qt.ItemDataRole.UserRole, cid)
                    item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                    item.setCheckState(Qt.CheckState.Checked if cid in carry
                                       else Qt.CheckState.Unchecked)
                    view.addItem(item)
                if not shown:
                    none = QListWidgetItem(tr("strm_cats_none"))
                    none.setFlags(Qt.ItemFlag.NoItemFlags)
                    view.addItem(none)
                sync()
            except RuntimeError:                # the window closed meanwhile
                pass

        def failed(err: Any) -> None:
            if now() != n:
                return
            log.info("strm: the series categories not read (%s)", type(err).__name__
                     if isinstance(err, BaseException) else "error")
            try:
                view.clear()
                item = QListWidgetItem(tr("strm_cats_failed"))
                item.setFlags(Qt.ItemFlag.NoItemFlags)
                view.addItem(item)
            except RuntimeError:
                pass
        run_async(self.pool, work, done, failed)

    def _strm_base(self) -> str:
        """The way to server mode from the home network, as a .strm file's
        address takes it."""
        from ..core.remote_api import lan_addresses
        from ..services.home_server import read_config
        srv = getattr(self, "_home", None)
        if srv is not None:
            return srv.base()
        ip = (lan_addresses() or ["127.0.0.1"])[0]
        return f"http://{ip}:{read_config(self.settings).port}"

    def _strm_key(self, held: tuple[str, str] | None) -> tuple[str, str]:
        """(export id, key) for a folder whose files carry *held*: those
        while their key's hash is kept - the files go on working -, else
        new, its hash kept (core/strm_served.py)."""
        from ..core import strm_served
        if held is not None and strm_served.key_for(self.settings, *held):
            return held
        export_id, key = strm_served.new_export_id(), strm_served.new_key()
        strm_served.keep_key(self.settings, export_id, key)
        return export_id, key

    def _strm_pending(self) -> tuple[str, str] | None:
        """(folder, source id) of the export the app was closed during."""
        try:
            data = json.loads(str(self.settings.value(PENDING, "") or "{}"))
        except (TypeError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        folder, pid = data.get("folder"), data.get("pid")
        if isinstance(folder, str) and isinstance(pid, str) and folder and pid \
                and len(folder) < 4096 and len(pid) <= 128:
            return folder, pid
        return None

    def _strm_set_pending(self, folder: str | None, pid: str = "") -> None:
        if folder:
            self.settings.setValue(PENDING, json.dumps({"folder": folder, "pid": pid}))
        else:
            self.settings.remove(PENDING)

    def _strm_resume_arm(self) -> None:
        """From the end of the window's ``__init__``: an export the app was
        closed during carried on a minute later."""
        if self._strm_pending() is not None:
            QTimer.singleShot(RESUME_MS, self._strm_resume)

    def _strm_resume(self) -> None:
        pending = self._strm_pending()
        if pending is None or self._strm_job is not None:
            return
        if getattr(self, "_strm_asking", False):
            QTimer.singleShot(RESUME_MS, self._strm_resume)     # after the questions
            return
        from ..core import offline
        if offline.on():
            return                              # kept for the next start
        folder, pid = pending
        pl = next((p for p in self._strm_sources() if str(p["id"]) == pid), None)
        if pl is None or not os.path.isdir(folder):
            self._strm_set_pending(None)
            return
        log.info("strm: carrying on with the export the app was closed during")
        self._strm_start(pl, folder, False, [], resume=True)

    def _strm_close(self) -> None:
        """The window closes: a running export stopped where it is - its
        round noted - and carried on at the next start."""
        job = self._strm_job
        export = getattr(self, "_strm_export_now", None)
        if job is not None and export is not None:
            self._strm_closing = True
            export.cancel()

    def _strm_keep(self, pid: str) -> Callable[[Any], Callable[[str, dict], bool]]:
        """Which rows of source *pid* are exported - as server mode hands a
        title out: read here (the window's thread), the lists' category
        names asked by the worker of the client it is handed."""
        from ..services.home_server import K_ADULT, read_flag
        from ..services.share import catalogue_filters, kept_out
        filters = {m: catalogue_filters(self.settings, pid, m) for m in ("vod", "series")}
        adult = read_flag(self.settings.value(K_ADULT, False))

        def make(client: Any) -> Callable[[str, dict], bool]:
            names: dict[str, dict[str, str]] = {}

            def keep(mode: str, row: dict) -> bool:
                if mode not in names:
                    cats = (client.vod_categories() if mode == "vod"
                            else client.series_categories()) or []
                    names[mode] = {str(c.get("category_id")): str(c.get("category_name") or "")
                                   for c in cats if isinstance(c, dict)}
                excluded, hidden = filters[mode]
                ident = row.get("stream_id" if mode == "vod" else "series_id")
                return not kept_out(dict(row, stream_id=ident), names[mode], excluded, hidden,
                                    adult=adult)
            return keep
        return make

    def _strm_start(self, pl: dict, folder: str, films: bool, cats: list[str],
                    resume: bool = False) -> None:
        """Export *pl*'s films (*films*) and the series of *cats* into
        *folder*: the folder's key and round read on a worker, then the
        export on one - one request to the provider at a time."""
        from ..core import strm_export, strm_served
        from ..services import vod_serve
        base = self._strm_base()
        pid = str(pl["id"])
        keep_of = self._strm_keep(pid)
        holder: dict[str, Any] = {}
        self._strm_stopped = False
        self._strm_closing = False

        def stop() -> None:
            self._strm_stopped = True
            if "export" in holder:
                holder["export"].cancel()
            else:
                holder["stop"] = True
        job = activity(self, tr("strm_working"), kind="folder", mine=True, cancel=stop)
        self._strm_job = job
        self._strm_export_now = None
        self._strm_set_pending(folder, pid)

        def progress(done: int, total: int, what: str) -> None:
            job.say(tr("strm_series_progress", n=min(done + 1, total), total=total)
                    if total and what else tr("strm_working"), done=done, total=max(1, total))

        def look() -> tuple[tuple[str, str] | None, bool]:
            return strm_export.read_export(folder), strm_export.unfinished(folder, pid)

        def looked(got: tuple[tuple[str, str] | None, bool]) -> None:
            if self._strm_job is not job:
                return
            held, unfinished = got
            if holder.get("stop"):
                self._strm_done(None)
                return
            if resume and (not unfinished or held is None
                           or not self._strm_key_kept(held)):
                # Nothing to carry on - or its key forgotten since.
                self._strm_set_pending(None)
                self._strm_job = None
                job.finish()
                return
            export_id, token = self._strm_key(held)
            # What it writes is what server mode opens under its key
            # (core/strm_served.py): the titles file beside the settings,
            # written from the worker each time the folder's manifest is.
            titles = strm_served.path_for(self.settings)
            held_id = held[0] if held is not None else None

            def addr(kind: str, ident: str, ext: str, sid: str) -> str:
                return vod_serve.address(base, token, pid, kind, ident, ext, sid)

            def work() -> Any:
                from ..providers.client import make_client
                where = os.path.realpath(folder)
                # The app's own record decides what is kept and served -
                # never the folder's manifest (core/strm_served.py).
                known = strm_served.known(titles, where, held_id).get(pid, set()) if titles else None

                def saved(mine: set[tuple[str, ...]]) -> None:
                    strm_served.record(titles, export_id, where, pid, mine, held_id)
                client = make_client(pl)
                export = strm_export.Export(folder, pid, client, addr, keep_of(client),
                                            films=films, cats=cats, progress=progress,
                                            export=(export_id, token), saved=saved, known=known)
                holder["export"] = export
                self._strm_export_now = export
                if holder.get("stop"):
                    export.cancel()
                try:
                    return export.run()
                except strm_export.Cancelled:
                    return None
            log.info("strm: exporting a source's %s into a folder picked",
                     "films and series" if films and cats else "films" if films
                     else "series" if cats else "series still to do")
            run_async(self.pool, work, self._strm_done, self._strm_failed)
        run_async(self.pool, look, looked, self._strm_failed)

    def _strm_key_kept(self, held: tuple[str, str]) -> bool:
        from ..core import strm_served
        return strm_served.key_for(self.settings, *held)

    def _strm_done(self, result: Any) -> None:
        job, self._strm_job = self._strm_job, None
        self._strm_export_now = None
        if job is None:
            return
        if result is None:
            job.cancel()
            if not getattr(self, "_strm_closing", False):
                # Cancel: not carried on by itself - the next export does.
                self._strm_set_pending(None)
                self._flash_status(tr("strm_stopped"))
            return
        self._strm_set_pending(None)
        job.finish()
        text = tr("strm_done", films=result.films, episodes=result.episodes, removed=result.removed)
        if result.skipped:
            text += " " + tr("strm_skipped", n=result.skipped)
        if result.failed_series:
            text += " " + tr("strm_failed_series", n=result.failed_series)
        self._show_toast(text, 8000)

    def _strm_failed(self, err: Any) -> None:
        job, self._strm_job = self._strm_job, None
        self._strm_export_now = None
        self._strm_set_pending(None)
        log.info("strm: the export failed: %s", type(err).__name__ if isinstance(err, BaseException)
                 else str(err)[:200])
        if job is not None:
            job.fail(tr("strm_failed"))
