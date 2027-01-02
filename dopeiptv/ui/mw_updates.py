"""Update-check mixin for MainWindow.

The once-a-day background "is there a newer release?" check and the badge/status
wiring it drives. Split out of main_window.py; every method operates on
MainWindow state (self.settings, self._sidebar_logo, self.update_status_btn,
...) through the mixin, so behaviour is identical.
"""
from __future__ import annotations

import os
import sys
import threading
import time

from PyQt6.QtCore import Qt, QThread, QTimer
from PyQt6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QPushButton,
)

from .. import VERSION
from ..core import build_check, offline, selfupdate, snap, usage_count
from ..core.log import log
from ..core.selfupdate import UpdateError
from ..core.updates import GITHUB_REPO, fetch_update, is_nightly, leave_nightly, offered
from ..core.xdg import link_ok, open_url
from ..core.workers import run_async
from ..i18n import LocalizedError, tr
from .dialogs import UpdateDialog
from .notices import hub_of
from .theme import P
from .widgets import plain_text

#: How soon a step that needs the build's verdict looks again while the
#: check that works it out (core/build_check.py) is still running.
BUILD_POLL_MS = 500


def build_known(again) -> bool:
    """Whether this copy's verdict - official, modified, from source - is
    in, asked without ever waiting for it on the window's thread: the check
    hashes the bundle, and on a slow disk or a cold AppImage that can take
    longer than the first seconds, which froze the window and the video.
    When it is not in yet, *again* (a bound method) is called once more in
    a moment, the check started if nothing started it."""
    if build_check.settled() is not None:
        return True
    build_check.start()
    QTimer.singleShot(BUILD_POLL_MS, again)
    return False


# Where "Download" sends people - the website, not the raw GitHub release.
# ?ref= tells the site's statistics the visit came from the app: a link
# opened from a desktop app carries no referrer, so it counted as "direct".
_WEBSITE = "https://dopeiptv.org/?ref=app-update"


def _own_file(rel: dict) -> str:
    """Where to fetch this computer's file of a test build when the app
    cannot update itself: the .dmg for this Mac's CPU, or on Windows the
    installer (the zip for a portable copy) - through dopeiptv.org, which
    counts it, as the site's own release links do. "" elsewhere, and when
    the build has no such file: its release page is opened then."""
    from ..core import macupdate, winupdate
    tag, assets = rel.get("tag", "") or "", rel.get("assets") or []
    a = None
    if sys.platform == "darwin" and macupdate.arch():
        a = macupdate.pick_asset(assets, tag, macupdate.arch() or "")
    elif sys.platform == "win32" and winupdate.arch():
        cpu = winupdate.arch() or ""
        if winupdate.installed_dir() is not None:
            a = winupdate.pick_asset(assets, tag, cpu)
        else:
            want = f"dopeIPTV-{tag.lstrip('vV')}-windows-{cpu}.zip"
            a = next((x for x in assets if x.get("name") == want and x.get("url")), None)
    return str(a.get("url") or "") if a else ""


def start_refused(e: Exception) -> str:
    """The update window's words when the downloaded installer would not
    start: Windows refusing it (winupdate.blocked_by_policy) said plainly,
    anything else as it is - and that nothing changed."""
    from ..core import winupdate
    if winupdate.blocked_by_policy(e):
        return tr("update_blocked_windows")
    why = (e.localized() if isinstance(e, LocalizedError) else str(e)).strip()
    if why and why[-1].isalnum():
        why += "."
    return f"{why} {tr('update_nothing_changed')}".strip()


def _updater():
    """What can update this copy in place: an AppImage in a writable folder
    (selfupdate), a copy the Windows installer put there (winupdate), our
    notarised app in a folder the user may write to (macupdate) - or
    nothing, and the download page is offered."""
    from ..core import macupdate, winupdate
    for m in (selfupdate, winupdate, macupdate):
        if m.can_self_update():
            return m
    return None


#: The update channel as the window last saw it, and the test build that
#: ran when the person left Test builds for Releases (core/updates.
#: leave_nightly) - this computer's.
K_CHANNEL_SEEN = "update_channel_seen"
K_LEFT_NIGHTLY = "update_left_nightly"


def channel_seen(settings, channel: str, version: str = VERSION) -> None:
    """The channel *channel* noted: a switch from Test builds to Releases
    while *version*, a test build, runs is kept as that build's - the one
    time the release it carries the number of is offered over it
    (updates.offered) - and told to core/updates; anything else forgets it.
    Nothing noted yet is Releases, the default: a computer that never left
    it writes nothing."""
    seen = str(settings.value(K_CHANNEL_SEEN, "") or "") or "stable"
    if seen != channel:
        if seen == "nightly" and channel == "stable" and is_nightly(version):
            settings.setValue(K_LEFT_NIGHTLY, version)
        elif channel == "nightly":
            settings.remove(K_LEFT_NIGHTLY)
        settings.setValue(K_CHANNEL_SEEN, channel)
    left = str(settings.value(K_LEFT_NIGHTLY, "") or "")
    leave_nightly(left if channel == "stable" and left == version else "")


class _UpdatesMixin:
    """MainWindow mixin: the startup update check and its status-row link."""
    def _update_channel(self) -> str:
        """Settings -> General: "stable", or "nightly" for the test builds -
        and a switch from one to the other noted (channel_seen)."""
        ch = self.settings.value("update_channel", "stable")
        channel = "nightly" if ch == "nightly" else "stable"
        app = QApplication.instance()
        if app is None or QThread.currentThread() is app.thread():
            # Noted on the window's thread only (the update's worker asks too).
            try:
                channel_seen(self.settings, channel)
            except Exception:
                log.debug("update: the channel's switch not noted", exc_info=True)
        return channel

    def _maybe_check_updates(self) -> None:
        """Once-a-day background check for a newer release; on a hit, light the
        badge on the Settings button. Cached in QSettings so it doesn't hit
        GitHub every launch and works offline (fails silently). Opt-out via the
        'check for updates' setting."""
        if self.settings.value("check_updates", "true") != "true":
            return
        if snap.in_snap():
            # The Snap Store updates the snap by itself (core/snap.py):
            # nothing to ask, and no banner an earlier copy left.
            self._apply_update_state("")
            return
        if offline.on():
            return                      # offline mode: nothing asked (core/offline.py)
        if not build_known(self._maybe_check_updates):
            return
        # A modified build asks nobody: updates come with the official app
        # (and a badge an earlier copy left goes).
        if not build_check.allowed():
            self._apply_update_state("")
            return
        # Test hook: force the badge on without a network call, so the update
        # indicator can be seen even when you're already on the latest release.
        # Placed after the opt-out check so opting out still suppresses it.
        if os.environ.get("DOPEIPTV_FAKE_UPDATE") == "1":
            self._apply_update_state("v99.0.0")
            return
        channel = self._update_channel()
        if not self._update_check_due(channel):
            self._apply_update_state(
                self.settings.value("update_latest_tag", "") or "")
            return

        job = hub_of(self).start(tr("about_checking"), key="update_check", kind="update",
                                 timeout_ms=120_000)
        # Which periods this check is the first of (core/usage_count.py):
        # words every copy alike sends, never an id.
        count = usage_count.due(self.settings.value(usage_count.KEY, ""), time.time(),
                                self.settings.value(usage_count.FIRST_RUN_KEY, 0))

        def counted() -> None:
            # Only once the site has seen it: a check that never reached
            # dopeiptv.org counts the next time.
            if count.answered:
                self.settings.setValue(usage_count.KEY, count.after)

        def done(rel):
            hub_of(self).finish(job)
            counted()
            rel = rel or {}
            tag = rel.get("tag", "") or ""
            self.settings.setValue("update_check_ts", str(int(time.time())))
            self.settings.setValue("update_check_channel", channel)
            self._remember_update(rel)
            self._apply_update_state(tag)

        def failed(_e) -> None:
            hub_of(self).finish(job)
            counted()

        run_async(self.pool, lambda: fetch_update(GITHUB_REPO, channel, count),
                  done, failed)

    def _update_check_due(self, channel: str) -> bool:
        """Once a day for releases, every six hours for test builds - and
        on a new day in UTC, so a copy used every day is counted on each
        (core/usage_count.check_due) - or as the channel changed."""
        try:
            last = float(self.settings.value("update_check_ts", 0) or 0)
        except (TypeError, ValueError):
            last = 0.0
        every = 6 * 3600 if channel == "nightly" else 86400
        if self.settings.value("update_check_channel", "stable") != channel:
            return True
        return usage_count.check_due(last, time.time(), every)

    def _update_tick(self) -> None:
        """The window's hourly look: the update check, only when it is due
        - a window left open for days still checks once a day. Nothing else
        (the badge stays as it is)."""
        staged = getattr(self, "_update_staged", None)
        if staged is not None:
            selfupdate.keep_staged(staged)
        if self.settings.value("check_updates", "true") != "true" or offline.on():
            return
        try:
            due = self._update_check_due(self._update_channel())
        except Exception:
            return
        if due:
            self._maybe_check_updates()

    def _apply_cached_update(self) -> None:
        """Light the badge from the last cached result at startup so it appears
        right away, without waiting for (or making) a network call."""
        if self.settings.value("check_updates", "true") != "true":
            return
        # Never waits for the build check: the window is just up.
        known = build_check.settled()
        if known is not None and known.kind == build_check.MODIFIED:
            return
        if os.environ.get("DOPEIPTV_FAKE_UPDATE") == "1":
            self._apply_update_state("v99.0.0")
            return
        tag = self.settings.value("update_latest_tag", "") or ""
        if tag:
            self._apply_update_state(tag)

    def _apply_update_state(self, latest_tag: str) -> None:
        newer = offered(latest_tag, VERSION, self._update_channel())
        logo = self._sidebar_logo
        if not newer:
            logo.set_update(False)
            logo.setToolTip(tr("tooltip_jump_playing"))
            self.update_status_btn.hide()
            return
        logo.setToolTip(plain_text(tr("about_update_available", version=latest_tag)))
        # The attention-grabbing part (status link, red badge, bounce,
        # red->accent settle) runs once per version, so the cached apply at
        # startup and the later network check for the same tag don't double up.
        if getattr(self, "_update_shown_tag", None) == latest_tag:
            return
        self._update_shown_tag = latest_tag
        # A clear, dismissible banner over the whole window (visible over any
        # page, unlike the sidebar badge) - the main "a new version is out"
        # notice. The status-row link and logo badge stay as quiet reminders.
        self._show_update_banner(latest_tag)
        # Subtle, non-overlay link in the status row - shown for 30 s (as long
        # as the logo badge stays red) then hidden; the badge remains after.
        self.update_status_btn.setText(tr("update_status", version=latest_tag))
        self.update_status_btn.show()
        QTimer.singleShot(30_000, self.update_status_btn.hide)
        logo.set_update(True, "#E5484D")   # red first, to catch the eye
        logo.bounce()
        # After 30 s, settle from the attention-grabbing red to the theme
        # accent - in follow mode, so it keeps matching if the theme changes.
        QTimer.singleShot(30_000, lambda: logo.set_update(
            True, follow_accent=True))

    # -- "new version" banner (visible over any view) ---------

    def _show_update_banner(self, tag: str) -> None:
        """A dismissible accent banner across the top of the window announcing a
        new release, with a Download button (to the website). Overlays the
        central widget so it shows over any page of the window. Once
        dismissed for a given version it stays gone for that version."""
        if self.settings.value("update_banner_dismissed", "") == tag:
            return
        parent = self.centralWidget()
        if parent is None:
            return
        banner = getattr(self, "_update_banner", None)
        if banner is None:
            banner = self._update_banner = QFrame(parent)
            banner.setObjectName("UpdateBanner")
            row = QHBoxLayout(banner)
            row.setContentsMargins(14, 8, 8, 8)
            row.setSpacing(12)
            self._update_banner_lbl = QLabel("")
            self._update_banner_lbl.setTextFormat(Qt.TextFormat.PlainText)    # the release's tag
            self._update_banner_lbl.setStyleSheet(
                "color:#FFFFFF; font-size:12px; font-weight:600;"
                " background:transparent;")
            dl = self._update_banner_btn = QPushButton(tr("about_download"))
            dl.setCursor(Qt.CursorShape.PointingHandCursor)
            dl.setStyleSheet(
                "QPushButton { background:rgba(255,255,255,0.18);"
                " color:#FFFFFF; border:none; border-radius:6px;"
                " padding:4px 12px; font-size:12px; font-weight:600; }"
                "QPushButton:hover { background:rgba(255,255,255,0.30); }")
            dl.clicked.connect(self._update_action)
            close = QPushButton("✕")   # ✕
            close.setCursor(Qt.CursorShape.PointingHandCursor)
            close.setFixedSize(24, 24)
            close.setStyleSheet(
                "QPushButton { background:transparent; color:#FFFFFF;"
                " border:none; font-size:13px; }"
                "QPushButton:hover { color:#111111; }")
            close.clicked.connect(self._dismiss_update_banner)
            row.addWidget(self._update_banner_lbl, 1)
            row.addWidget(dl)
            row.addWidget(close)
        banner.setStyleSheet(
            f"#UpdateBanner {{ background:{P['accent']}; border-radius:10px; }}")
        self._update_banner_lbl.setText(
            "\U0001F389 " + tr("about_update_available", version=tag))
        self._update_banner_btn.setText(self._update_action_label())
        self._update_banner_tag = tag
        self._reposition_update_banner(force=True)
        banner.show()
        banner.raise_()
        # Fade it away on its own after a while so it doesn't linger forever;
        # the sidebar badge stays as the quiet reminder, and it returns next
        # launch unless the user dismissed it with the ✕.
        QTimer.singleShot(30_000, self._autohide_update_banner)

    def _autohide_update_banner(self) -> None:
        b = getattr(self, "_update_banner", None)
        if b is not None:
            b.hide()

    def _dismiss_update_banner(self) -> None:
        tag = getattr(self, "_update_banner_tag", "")
        if tag:
            self.settings.setValue("update_banner_dismissed", tag)
        b = getattr(self, "_update_banner", None)
        if b is not None:
            b.hide()

    def _reposition_update_banner(self, force: bool = False) -> None:
        """Keep the banner centred along the BOTTOM of the central widget on
        resize - the top would collide with Home's own menu row (back button +
        TV/Movies/Series pills)."""
        b = getattr(self, "_update_banner", None)
        parent = self.centralWidget()
        if b is None or parent is None or (not force and b.isHidden()):
            return
        w = max(300, min(560, parent.width() - 40))
        b.setFixedWidth(w)
        b.adjustSize()
        b.move((parent.width() - w) // 2,
               max(10, parent.height() - b.height() - 16))
        b.raise_()

    # -- updating in place (AppImage, the Windows installer) ------------------

    def _update_action_label(self) -> str:
        return (tr("update_now") if _updater() is not None
                else tr("about_download"))

    def _remember_update(self, rel: dict) -> None:
        """What the last check found, for the banner's and About's button:
        the version, and for a test build where to fetch it by hand. Kept
        by every check - About's too, or its button opened the build the
        check before had found."""
        self.settings.setValue("update_latest_tag", rel.get("tag", "") or "")
        self.settings.setValue("update_latest_url",
                               (_own_file(rel) or rel.get("url", ""))
                               if rel.get("nightly") else "")

    def _update_action(self) -> None:
        """The banner's / About's button: update in place where the app can,
        else open the download page."""
        if _updater() is not None:
            self._self_update()
        else:
            # A test build: its file for this computer, else its release page.
            # The release's answer said where; only an https one is opened.
            url = self.settings.value("update_latest_url", "")
            open_url(url if link_ok(url) else _WEBSITE)

    def _self_update(self) -> None:
        """Download, verify and test the newest AppImage, then offer to
        restart into it. A worker does the work; a timer carries its
        progress to the dialog, which can cancel it."""
        if getattr(self, "_self_updating", False):
            return
        if not build_check.allowed():
            self._show_toast(build_check.notice("updates"), 8000)
            return
        # None: an AppImage's own update, which says why it cannot run.
        updater = _updater() or selfupdate
        self._self_updating = True
        b = getattr(self, "_update_banner", None)
        if b is not None:
            b.hide()
        cancel = threading.Event()
        state = {"got": 0, "total": 0, "tag": ""}
        dlg = UpdateDialog(self)
        dlg.working(tr("update_checking"))
        dlg.cancelled.connect(cancel.set)
        dlg.show()

        def shown(tag: str) -> str:
            return tag.lstrip("vV")

        def progress(got: int, total: int) -> None:
            state["got"], state["total"] = got, total

        def tick() -> None:
            if cancel.is_set() or not state["tag"]:
                return
            got, total = state["got"], state["total"]
            title = tr("update_working", version=shown(state["tag"]))
            if total and got < total:
                mb = 1024 * 1024
                dlg.working(title, tr("update_progress_mb", got=f"{got / mb:.0f}",
                                      total=f"{total / mb:.0f}"), got / total)
            elif got and updater.VERIFY_KEY:
                dlg.working(title, tr(updater.VERIFY_KEY))
            else:
                dlg.working(title)

        timer = QTimer(self)
        timer.timeout.connect(tick)
        timer.start(150)

        def work():
            channel = self._update_channel()
            rel = fetch_update(GITHUB_REPO, channel)
            if not offered(rel.get("tag", ""), VERSION, channel):
                return None
            state["tag"] = rel["tag"]
            old = selfupdate.appimage_path()
            new = updater.install(rel, VERSION, progress, cancel)
            return rel["tag"], old, new

        def finish() -> None:
            timer.stop()
            timer.deleteLater()
            self._self_updating = False

        def done(result) -> None:
            finish()
            if cancel.is_set():
                return
            if result is None:
                dlg.up_to_date()
                return
            tag, old, new = result
            if old is not None and old != new:
                self.settings.setValue("selfupdate_old_path", str(old))
            # What waits to be put in place: kept young (_update_tick) for as
            # long as this window runs, so another copy's start leaves it.
            if hasattr(updater, "cleanup"):
                self._update_staged = new

            def chosen(code: int) -> None:
                if code == UpdateDialog.DialogCode.Accepted:
                    try:
                        updater.restart_into(new)
                    except (OSError, UpdateError) as e:
                        # Smart App Control, an antivirus or a policy can
                        # refuse to start the installer (WinError 4551), and
                        # it can be gone or changed since its check: said
                        # in the same window, the app left as it was - an
                        # error report called it a crash.
                        log.warning("update: the installer did not start: %s", e)
                        dlg.finished.disconnect(chosen)
                        dlg.failed(start_refused(e))
                        dlg.show()
                        self._show_update_banner(tag)
                        return
                    self.settings.setValue("update_banner_dismissed", tag)
                    # The new copy is on its way: closed without a question
                    # (a server that runs carries the recordings on), and the
                    # menu entry left as it is - the new window opens in a
                    # moment (core/desktop_entry.settle).
                    self._close_forced = True
                    self._restarting_for_update = True
                    self.close()
                    return
                self.settings.setValue("update_banner_dismissed", tag)
                if hasattr(updater, "on_exit"):
                    # "Is installed" holds anyway: the Mac's new app goes in
                    # place when this one quits.
                    updater.on_exit(new)
            dlg.finished.connect(chosen)
            dlg.ready(shown(tag), install=updater.DONE_KEY == "update_ready_install")

        def fail(err) -> None:
            finish()
            if cancel.is_set():
                return
            log.warning("update: %s", err)
            # Under its own title: why, and that nothing changed.
            why = str(err).strip()
            if why and why[-1].isalnum():
                why += "."
            dlg.failed(f"{why} {tr('update_nothing_changed')}".strip())

        run_async(self.pool, work, done, fail)

    def _come_forward(self) -> None:
        """The window asks for the front: opened again by the installer
        after an update (Windows puts a window a process in the background
        opens behind the one in front), and for what is asked from outside
        to be seen here - a command, the phone remote, TV mode turned on, a
        cast's question. Where the system keeps it back, its taskbar button
        flashes until it is clicked. Never for a device zapping through the
        home server (mw_server's ``host_play``)."""
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()
        QApplication.alert(self, 0)
        log.info("window: asked to the front")

    def _finish_self_update(self) -> None:
        """At start: the version that replaced an old AppImage removes it,
        and the menu entry's launcher left naming a file that is gone (an
        AppImage replaced by hand) is pointed at this one; on Windows, the
        installer an update downloaded goes."""
        if sys.platform == "win32":
            from ..core import winupdate
            if winupdate.installed_dir() is not None:
                winupdate.cleanup()
        elif sys.platform == "darwin":
            from ..core import macupdate
            if macupdate.app_bundle() is not None:
                macupdate.cleanup()
        running = selfupdate.appimage_path()
        old = self.settings.value("selfupdate_old_path", "") or ""
        if old and running is not None:
            self.settings.remove("selfupdate_old_path")
            selfupdate.take_pending_cleanup(old, running)
        if running is not None:
            try:
                # The launcher alone: the entry waits for the close, when no
                # window of the app's is open (core/desktop_entry.settle).
                from ..core import desktop_entry
                desktop_entry.at_start(running)
            except Exception as e:      # a nicety; never break startup
                log.warning("update: menu entry check failed: %s", e)
