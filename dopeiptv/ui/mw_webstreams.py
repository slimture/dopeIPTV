"""YouTube Live, Twitch and sites like them in the window, through yt-dlp
(core/ytdlp.py).

Such an address opens from Open address… (the app menu), --play, a
dopeiptv://play link or the remote API - never while offline mode is on
(``_play_web`` asks first, as the player's door says it). It plays in the
embedded player: the window asks yt-dlp for the stream and plays that - a picture and a sound
yt-dlp picked apart, as YouTube mostly offers them now, the sound as a track
of that file alone, with the headers yt-dlp says their server wants (both
kept for the picture's address while it is what plays: ``_web_pick``, armed
right before the player opens it, ``_web_arm``; the sound's address judged by
offline mode's door with the picture's, ``_web_audio_for``). With no yt-dlp found
the app offers to download the official release binary for this computer
(checksum checked) into the user's data folder - never bundled - and keeps
that copy up to date, at most once a day while it is used. Settings >
Playback turns the managed copy off, and then only the system's is used.

Saved addresses are favourites of their own kind (``web_favorites``, by
address, no source's), with a LIVE badge when the stream is live; they show
under Favourites, and sync and back up with the rest.
"""

from __future__ import annotations

import time
from functools import partial

from PyQt6 import sip
from PyQt6.QtCore import QObject, QTimer
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from ..core import offline, ytdlp
from ..core.commands import stream_url_ok
from ..core.log import log, note_web
from ..core.privacy import for_log, url_for_log
from ..core.stores import FAV_DEFAULT_GROUP
from ..core.workers import run_async
from ..i18n import tr
from ..media.show_thread import hdr_here
from . import message_box
from .notices import hub_of
from .theme import P

#: Error reasons (core/ytdlp.YtdlpError) -> what the person is told.
_ERR_TEXT = {"platform": "ytdlp_err_platform", "pin": "ytdlp_err_pin", "release": "ytdlp_err_download",
             "download": "ytdlp_err_download", "checksum": "ytdlp_err_checksum",
             "runs": "ytdlp_err_runs", "busy": "ytdlp_err_busy",
             "missing": "ytdlp_err_runs", "failed": "web_play_failed",
             "offline": "offline_needs_network"}


def _resolve_page(path: str, url: str, height: int = ytdlp.HEIGHT, hdr: bool = False):
    """(worker) yt-dlp asked for the page (core/ytdlp.resolve): its answer,
    or the YtdlpError it raised handed back whole - a worker's failure is
    only its words, and whether yt-dlp said it lacks a JavaScript runtime
    would be lost with the rest."""
    try:
        if height != ytdlp.HEIGHT or hdr:
            info = ytdlp.resolve(path, url, height=height, hdr=hdr)
            from ..core import live_dash
            live_dash.sharper(path, url, info, height, hdr)
            return info
        return ytdlp.resolve(path, url)
    except ytdlp.YtdlpError as e:
        return e


class _WebStreamsMixin:
    """MainWindow mixin: web pages played through yt-dlp, their favourites,
    the managed yt-dlp."""

    _ytdlp_job: dict | None = None
    _web_gen = 0
    #: What yt-dlp said of the page the app asked it for, kept for the
    #: picture's address it plays at: {"url", "audio", "headers"}.
    _web_pick: dict | None = None

    # -- which yt-dlp -------------------------------------------------------------------

    def _ytdlp_managed_on(self) -> bool:
        return self.settings.value(ytdlp.SETTING_MANAGED, "true") == "true"

    def _ytdlp_found(self) -> ytdlp.Found | None:
        return ytdlp.find(self._ytdlp_managed_on())

    # -- Open address… -------------------------------------------------------------------

    def open_address(self) -> None:
        """A stream's address or a YouTube/Twitch page, typed or pasted."""
        d = QDialog(self)
        d.setWindowTitle(tr("open_address_title"))
        d.setMinimumWidth(520)
        lay = QVBoxLayout(d)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(12)
        hint = QLabel(tr("open_address_hint"))
        hint.setWordWrap(True)
        hint.setStyleSheet(f"font-size:12px; color:{P['muted']};")
        lay.addWidget(hint)
        edit = QLineEdit()
        edit.setPlaceholderText("https://www.twitch.tv/…")
        edit.setAccessibleName(tr("open_address_title"))
        edit.setAccessibleDescription(tr("open_address_hint"))
        clip = (QGuiApplication.clipboard().text() or "").strip()
        if stream_url_ok(clip) and len(clip) < 2000 and " " not in clip:
            edit.setText(clip)
            edit.selectAll()
        lay.addWidget(edit)
        save = QCheckBox(tr("open_address_save"))
        lay.addWidget(save)
        err = QLabel()
        err.setStyleSheet(f"font-size:12px; color:{P['error']};")
        err.hide()
        lay.addWidget(err)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        go = bb.addButton(tr("open_address_play"), QDialogButtonBox.ButtonRole.AcceptRole)
        go.setObjectName("Primary")
        go.setDefault(True)
        bb.rejected.connect(d.reject)

        def accept() -> None:
            url = edit.text().strip()
            if not stream_url_ok(url):
                err.setText(tr("open_address_bad"))
                err.show()
                return
            d.accept()
        bb.accepted.connect(accept)
        lay.addWidget(bb)
        if d.exec() != QDialog.DialogCode.Accepted:
            return
        url = edit.text().strip()
        if save.isChecked():
            self._web_fav_add(url)
        self._play_address(url)

    # -- playing -------------------------------------------------------------------------

    def _web_fav_rows(self, group: str | None = None,
                      exclude_groups: tuple[str, ...] = ()) -> list[dict]:
        """The saved web addresses - *group*'s, else every folder's but
        *exclude_groups*' - as the lists' rows."""
        return [{**x, "_kind": "web", "_key": x["url"],
                 "_sub": ytdlp.display_name(x["url"])}
                for x in self.web_favs.items(group, exclude_groups=exclude_groups)
                if x.get("url")]

    def _web_activate(self, it: dict, *, external: bool = False) -> None:
        """A saved address chosen (Favourites): a page through yt-dlp, any
        other address as Open address plays it."""
        url = str(it.get("url") or it.get("_url") or "")
        if not url:
            return
        if ytdlp.is_web_stream(url):
            self._play_web(url, it.get("name"),
                           {**it, "_kind": "web", "_key": url, "_named": True},
                           external=external)
        elif external:
            # Past the playback path's own door: a kids profile asked here.
            if not self._kids_may_play("web", it):
                return
            from ..media.players import launch_window
            launch_window(url, it.get("name") or url, self,
                          live=bool(it.get("_live", True)), outside=self._from_outside(url))
        else:
            self._play_address(url, it.get("name"))

    def _web_item(self, url: str, title: str | None = None) -> dict:
        fav = next((x for x in self.web_favs.items() if x.get("url") == url), None)
        if fav:
            return {**fav, "_kind": "web", "_key": url, "_named": True}
        return {"url": url, "name": title or ytdlp.display_name(url),
                "_live": ytdlp.looks_live(url), "_kind": "web", "_key": url,
                "_named": bool(title)}

    def _play_web(self, url: str, title: str | None = None, item: dict | None = None,
                  *, external: bool = False) -> None:
        """A web page (YouTube, Twitch, ...) played through yt-dlp. Offline
        mode: refused before anything - yt-dlp goes to the page itself. A kids profile plays no web page, asked here first
        (mw_profiles._kids_may_play): a window of its own and yt-dlp's offer
        come before the playback path's own door."""
        if offline.refusal(url):
            self._offline_refused("a web page")
            return
        item = item or self._web_item(url, title)
        if not self._kids_may_play("web", item):
            return
        name = item.get("name") or title or ytdlp.display_name(url)
        found = self._ytdlp_found()
        if found is None:
            # After this returns: a command from outside (the remote API, a
            # second start) is answered at once, not when the window closes.
            QTimer.singleShot(0, partial(self._ytdlp_offer, partial(
                self._play_web, url, title, item, external=external)))
            return
        note_web(url)          # a log line names a web page by its host alone
        log.info("web stream: %s with %s", url_for_log(url), ytdlp.describe(found))
        invalidate = getattr(self, "_invalidate_play_jobs", None)
        if invalidate is not None:
            invalidate()
        else:
            self._web_gen += 1
        self._show_busy(tr("web_opening"))
        height = ytdlp.height_of(self.settings.value(ytdlp.SETTING_HEIGHT, ytdlp.HEIGHT))
        run_async(self.pool, partial(_resolve_page, found.path, url, height, hdr_here()),
                  partial(self._web_resolved, self._web_gen, url, name, item, found,
                          external=external),
                  partial(self._web_resolve_failed, self._web_gen))

    def _web_try_address(self, url: str) -> bool:
        """The person's own address did not load as a stream: tried once as
        a web page (the player's ``ytdl_ask``). False with no yt-dlp here or none allowed - then what
        went wrong with the stream is said, and no download offered."""
        item = self._web_item(url)
        if self._ytdlp_found() is None or not self._kids_may_play("web", item):
            return False
        log.info("play: an address opened by hand did not load - tried once more through yt-dlp")
        QTimer.singleShot(0, partial(self._play_web, url, None, item))
        return True

    def _web_resolved(self, gen: int, url: str, name: str, item: dict,
                      found: ytdlp.Found, info, *, external: bool = False) -> None:
        if gen != self._web_gen:
            return
        if isinstance(info, ytdlp.YtdlpError):
            self._web_resolve_failed(gen, info)
            return
        self._hide_busy()
        # A saved address keeps the name it was given; else the page's own.
        title = name if item.get("_named") else (info.get("title") or name)
        item = {**item, "name": title,
                "_live": bool(item.get("_live") or info.get("live"))}
        if external:
            # The profile may be another since the page was asked for.
            if not self._kids_may_play("web", item):
                return
            from ..media.players import launch_window
            note_web(info["url"], str(info.get("audio") or ""))
            launch_window(info["url"], title, self, live=item["_live"], web=True,
                          sound=str(info.get("audio") or ""),
                          headers=dict(info.get("headers") or {}), kind="web",
                          key=str(item.get("_key") or ""), item=item)
            return
        # Its sound apart and its headers, for the player once it opens the
        # picture's address (_web_arm) - and offline mode's door, which
        # judges the sound's address with the picture's (_web_audio_for).
        self._web_pick = {"url": info["url"], "audio": str(info.get("audio") or ""),
                          "headers": dict(info.get("headers") or {}),
                          "live": bool(info.get("live"))}
        self._start_playback(info["url"], title, item.get("stream_icon"), url, "web",
                             record=False, item=item)
        self._web_started(found, url, offer=not item.get("_trailer"))

    def _web_resolve_failed(self, gen: int, msg) -> None:
        if gen != self._web_gen:
            return
        self._hide_busy()
        reason = getattr(msg, "reason", None) or str(msg or "").partition(":")[0].strip()
        if reason == "offline":
            self._offline_refused("a web page")      # offline mode came on meanwhile
            return
        # Its words as yt-dlp said them - a video's id at most, so not while
        # a playback that is private goes on (core/privacy.for_log).
        log.info("web stream: yt-dlp could not open it: %s", for_log(str(msg or "")))
        detail = (getattr(msg, "detail", "") if isinstance(msg, ytdlp.YtdlpError)
                  else str(msg or "").partition(": ")[2])
        text = tr("web_play_failed")
        if getattr(msg, "no_runtime", False):
            # yt-dlp said it has no JavaScript runtime to use: the likely
            # why, in a sentence of its own (never the warnings themselves).
            text = f"{text} {tr('web_play_no_runtime')}"
        self._show_stream_error(f"{text} ({detail})" if detail else text)

    def _web_on_air(self, item) -> bool:
        """Whether yt-dlp said the page that is opened is on the air now -
        its own word, not the saved address's mark: a broadcast that ended
        is a film with a length."""
        pick = self._web_pick
        return bool(isinstance(item, dict) and pick and pick.get("live"))

    def _web_audio_for(self, url: str) -> str:
        """The sound's own address yt-dlp picked for the picture at *url*,
        "" for none."""
        pick = self._web_pick
        return str(pick.get("audio") or "") if pick and pick.get("url") == url else ""

    def _web_arm(self, url: str, kind: str) -> None:
        """Right before the player opens *url* (main_window._play_open, a
        Stop and Play of it too): a web page the app asked yt-dlp for itself
        armed with its sound apart and its headers - for that file alone
        (EmbeddedPlayer.set_web_file). Anything else lets go of what was
        kept of the last page and arms the player with nothing - so an arm a
        refused play() left never reaches another stream either."""
        pick = self._web_pick
        mine = bool(kind == "web" and pick and pick.get("url") == url)
        if not mine:
            self._web_pick = pick = None
        arm = getattr(self.player, "set_web_file", None)
        if callable(arm):
            arm((pick or {}).get("audio") or "", (pick or {}).get("headers") or {})

    def _web_started(self, found: ytdlp.Found, url: str, offer: bool = True) -> None:
        """After a page started: the managed copy's daily look for a newer
        release, and (*offer*: not for a title's trailer) the offer to keep
        the address."""
        if found.managed and ytdlp.update_due(
                self.settings.value(ytdlp.SETTING_CHECKED, 0)):
            self.settings.setValue(ytdlp.SETTING_CHECKED, int(time.time()))
            run_async(self.pool, ytdlp.update, self._ytdlp_updated,
                      self._ytdlp_update_failed)
        if offer and not self.web_favs.is_favorite(url):
            self._show_action_toast(tr("web_save_offer"), 6000,
                                    partial(self._web_fav_add, url))

    def _ytdlp_updated(self, tag) -> None:
        if tag:
            log.info("yt-dlp updated to %s", tag)
            self._show_toast(tr("ytdlp_updated", version=tag), 4000)

    def _ytdlp_update_failed(self, msg) -> None:
        log.info("yt-dlp update check failed: %s", msg)

    # -- the managed copy ----------------------------------------------------------------

    def _ytdlp_offer(self, then=None) -> None:
        """No yt-dlp: download the app's own copy (asked), or say where to
        get one."""
        from . import missing_here
        if (not self._ytdlp_managed_on() or ytdlp.asset_name() is None
                or ytdlp.pinned() is None) and missing_here.offer_ytdlp(self):
            return
        if not self._ytdlp_managed_on():
            self._choice_dialog(tr("ytdlp_title"), tr("ytdlp_missing_system"),
                                [(tr("common_ok"), "primary")])
            return
        if ytdlp.asset_name() is None:
            self._choice_dialog(tr("ytdlp_title"), tr("ytdlp_err_platform"),
                                [(tr("common_ok"), "primary")])
            return
        if ytdlp.pinned() is None:      # built from source: it may download none
            self._choice_dialog(tr("ytdlp_title"), tr("ytdlp_err_pin"),
                                [(tr("common_ok"), "primary")])
            return
        idx = self._choice_dialog(tr("ytdlp_title"), tr("ytdlp_offer"),
                                  [(tr("ytdlp_download"), "primary"),
                                   (tr("common_cancel"), "normal")])
        if idx == 0:
            self._ytdlp_download(then)

    def _ytdlp_download(self, then=None, done=None, update: bool = False) -> None:
        """Download the managed copy - or, with *update*, bring it to the
        newest release (nothing downloaded when it is that already) - off
        the window's thread; *then* runs once it is in place, *done(ok,
        text)* is told either way."""
        if self._ytdlp_job is not None:
            return
        job: dict = {"got": 0, "total": 0, "then": then, "done": done}
        self._ytdlp_job = job

        def progress(got: int, total: int) -> None:   # the worker's thread
            job["got"], job["total"] = got, total

        timer = QTimer(self)
        timer.setInterval(400)
        timer.timeout.connect(self._ytdlp_progress)
        job["timer"] = timer
        timer.start()
        # A download is work the window does: a job of its own, its words
        # following the bytes, ended by the answer (or let go if none comes).
        job["notice"] = hub_of(self).start(tr("ytdlp_downloading"), key="ytdlp",
                                           kind="download", mine=True, timeout_ms=120_000)
        self._ytdlp_progress()
        run_async(self.pool, partial(ytdlp.update if update else ytdlp.install,
                                     progress=progress),
                  self._ytdlp_installed, self._ytdlp_install_failed)

    def _ytdlp_progress(self) -> None:
        job = self._ytdlp_job
        if job is None:
            return
        mb = job["got"] / 1e6
        total = job["total"] / 1e6
        if job["got"] != job.get("said"):
            job["said"] = job["got"]
            hub_of(self).update(job.get("notice", 0), tr(
                "ytdlp_downloading_n", got=f"{mb:.0f}",
                total=f"{total:.0f}" if total else "?"),
                done=float(job["got"]) if job["total"] else None,
                total=float(job["total"]) if job["total"] else None)

    def _ytdlp_finish(self) -> dict:
        job, self._ytdlp_job = self._ytdlp_job or {}, None
        timer = job.get("timer")
        if timer is not None:
            timer.stop()
            timer.deleteLater()
        hub_of(self).finish(job.get("notice", 0))
        return job

    def _ytdlp_installed(self, tag) -> None:
        job = self._ytdlp_finish()
        self.settings.setValue(ytdlp.SETTING_CHECKED, int(time.time()))
        # No tag from an update: the copy there is the newest already.
        text = tr("ytdlp_installed", version=tag or ytdlp.installed_tag() or "?")
        self._show_toast(text, 4000)
        if job.get("done") is not None:
            job["done"](True, text)
        if job.get("then") is not None:
            job["then"]()

    def _ytdlp_install_failed(self, msg) -> None:
        job = self._ytdlp_finish()
        reason = str(msg or "").partition(":")[0].strip()
        text = tr(_ERR_TEXT.get(reason, "ytdlp_err_download"))
        log.warning("yt-dlp download failed: %s", msg)
        if job.get("done") is not None:
            self._set_status(text, error=True)
            job["done"](False, text)
        else:
            self._choice_dialog(tr("ytdlp_title"), text, [(tr("common_ok"), "primary")])

    # -- favourites ------------------------------------------------------------------------

    def _web_fav_add(self, url: str, name: str | None = None) -> None:
        if not url or self.web_favs.is_favorite(url):
            return
        lp = getattr(self, "_last_playback", None) or {}
        live = ytdlp.looks_live(url)
        if not name and lp.get("key") == url:
            # The page's own title, as yt-dlp said it when the app asked.
            shown = str(lp.get("title") or "")
            name = (self._web_playing_title(lp)
                    or ("" if shown == ytdlp.display_name(url) else shown))
            live = live or bool((lp.get("item") or {}).get("_live")) \
                or self._web_playing_live()
        self.web_favs.add(FAV_DEFAULT_GROUP, {
            "url": url, "name": name or ytdlp.display_name(url), "_live": live})
        self._show_toast(tr("web_saved"), 3000)
        if self.mode == "fav":
            self._load_categories()
        else:
            self.list_model.refresh_all()

    def _web_playing_title(self, lp: dict) -> str:
        """The page's own title, as yt-dlp said it."""
        try:
            title = str(self.player.video.mpv.media_title or "")
        except Exception:      # no player, no core, nothing playing
            return ""
        title = " ".join(title.split())
        return "" if not title or "://" in title or title == lp.get("title") else title[:200]

    def _web_playing_live(self) -> bool:
        """Whether what plays has no end (a live stream's duration is
        unknown)."""
        if not getattr(self.player, "current_url", None):
            return False
        try:
            duration = self.player.video.mpv.duration
        except Exception:      # no core
            return False
        return not duration

    def _web_toggle_fav(self, it: dict) -> None:
        url = it.get("url")
        if not url:
            return
        if self.web_favs.is_favorite(url):
            self.web_favs.remove(url)
            if self.mode == "fav":
                self._load_categories()
            else:
                self.list_model.refresh_all()
        else:
            self._web_fav_add(url, it.get("name"))

    def _web_rename(self, it: dict) -> None:
        url = it.get("url")
        if not url or not self.web_favs.is_favorite(url):
            return
        name, ok = message_box.get_text(self, tr("web_rename"), tr("web_rename_prompt"),
                                        text=str(it.get("name") or ""))
        name = " ".join((name or "").split())
        if not ok or not name:
            return
        self.web_favs._current()
        for items in self.web_favs.groups.values():
            for row in items:
                if row.get("url") == url:
                    row["name"] = name[:200]
        self.web_favs._save()
        if self.mode == "fav":
            self._load_categories()

    def _web_copy(self, it: dict) -> None:
        url = it.get("url")
        if url:
            QGuiApplication.clipboard().setText(url)
            self._show_toast(tr("web_copied"), 2500)

    # -- Settings > Playback -------------------------------------------------------------

    def _build_ytdlp_card(self, page, dlg) -> None:
        c = page.card(tr("ytdlp_card"), section=2)
        height = QComboBox()
        for lines in ytdlp.HEIGHTS:
            height.addItem("4K (2160p)" if lines == 2160 else f"{lines}p", lines)
        height.setCurrentIndex(height.findData(ytdlp.height_of(
            self.settings.value(ytdlp.SETTING_HEIGHT, ytdlp.HEIGHT))))
        height.currentIndexChanged.connect(
            lambda _i: self.settings.setValue(ytdlp.SETTING_HEIGHT, height.currentData()))
        c.row(tr("ytdlp_height"), height, tr("ytdlp_height_hint"),
              search="youtube twitch 4k 1440p 1080p 720p")
        box = c.toggle(tr("ytdlp_managed"), self._ytdlp_managed_on(),
                       tr("ytdlp_managed_hint"))
        state = QLabel(tr("ytdlp_looking"))
        state.setWordWrap(True)
        state.setObjectName("SettingsHint")
        action = QPushButton(tr("ytdlp_update_now"))
        c.row(tr("ytdlp_title"), action, search="yt-dlp youtube twitch")
        c.widget(state, tr("ytdlp_title"))
        card = _YtdlpCard(self, dlg, box, state, action)
        box.toggled.connect(card.switched)
        action.clicked.connect(card.act)
        card.refresh()


class _YtdlpCard(QObject):
    """The yt-dlp card's state: which one is used, and its button (download,
    update now). Lives as long as the dialog; applied as it is changed."""

    def __init__(self, win, dlg, box, state: QLabel, action: QPushButton) -> None:
        super().__init__(dlg)
        self.win, self.box = win, box
        self.state, self.action = state, action

    def switched(self, on: bool) -> None:
        self.win.settings.setValue(ytdlp.SETTING_MANAGED, "true" if on else "false")
        self.refresh()

    def refresh(self) -> None:
        found = ytdlp.find(self.box.isChecked())
        managed_on = self.box.isChecked()
        self.action.setText(tr("ytdlp_update_now") if found and found.managed
                            else tr("ytdlp_download"))
        self.action.setEnabled(managed_on and ytdlp.asset_name() is not None
                               and ytdlp.pinned() is not None
                               and self.win._ytdlp_job is None)
        if found is None:
            self.state.setText(tr("ytdlp_none_system") if not managed_on else
                               tr("ytdlp_none") if ytdlp.pinned() is not None else
                               tr("ytdlp_err_pin"))
            return
        self.state.setText(tr("ytdlp_looking"))
        run_async(self.win.pool, partial(ytdlp.version_of, found.path),
                  partial(self.show, found), partial(self.unknown, found))

    def show(self, found: ytdlp.Found, version) -> None:
        if sip.isdeleted(self.state):
            return
        key = "ytdlp_is_managed" if found.managed else "ytdlp_is_system"
        self.state.setText(tr(key, version=str(version or "?"), path=found.path))

    def unknown(self, found: ytdlp.Found, _msg=None) -> None:
        self.show(found, "")

    def act(self) -> None:
        if not self.box.isChecked():
            return
        found = ytdlp.find(True)
        self.action.setEnabled(False)
        self.state.setText(tr("ytdlp_downloading"))
        self.win._ytdlp_download(done=self.done,
                                 update=bool(found and found.managed))

    def done(self, _ok: bool, text: str) -> None:
        if sip.isdeleted(self.state):
            return
        self.refresh()
        if not _ok:
            self.state.setText(text)
