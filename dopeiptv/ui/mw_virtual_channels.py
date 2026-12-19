"""Profile-local linear TV. Only a channel being watched owns a timer."""
from __future__ import annotations

import math
import random
import threading
import time
from typing import TYPE_CHECKING

from PyQt6 import sip
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QProgressDialog, QPushButton, QVBoxLayout,
)

from ..core import privacy
from ..core.optional_tools import enabled
from ..core.workers import run_async
from ..i18n import tr
from . import message_box

if TYPE_CHECKING:
    from ..core import virtual_channels as vc


def clock(when: float) -> str:
    return time.strftime("%H:%M", time.localtime(when))


def line(slot: vc.Slot) -> str:
    if slot.end - slot.start < 60:
        start = time.strftime("%H:%M:%S", time.localtime(slot.start))
        end = time.strftime("%H:%M:%S", time.localtime(slot.end))
    else:
        start, end = clock(slot.start), clock(slot.end)
    return f"{start} – {end}    {slot.video.title}"


def _label(text: str) -> QLabel:
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setText(text)
    return label


class _VirtualChannelsMixin:
    def _virtual_tools_changed(self) -> None:
        self._virtual_cache = None
        action = getattr(self, "_menu_actions", {}).get("virtual_channels")
        if action is not None:
            action.setVisible(enabled(self.settings, "virtual") and not self._profile_kids())
        page = getattr(self, "_tv_page", None)
        home = getattr(page, "screens", {}).get("home")
        if hasattr(home, "_virtual_refresh"):
            home._virtual_refresh(self._virtual_rows())

    def _virtual_allowed(self) -> bool:
        return enabled(self.settings, "virtual") and self._virtual_profile_allowed()

    def _virtual_profile_allowed(self) -> bool:
        return (not self._profile_locked() and not self._profile_kids()
                and getattr(self, "_demo_kept", None) is None and not privacy.keeping_nothing()
                and (not self.parental.has_pin() or self.parental.session_unlocked))

    def _virtual_rows(self) -> list[vc.Channel]:
        if not self._virtual_allowed():
            self._virtual_cache = None
            return []
        from ..core import virtual_channels as vc
        # TV Home refreshes every five seconds. Decode only a changed list.
        raw = self.settings.value(vc.KEY, "")
        if not isinstance(raw, str) or not raw or len(raw) > vc.MAX_BYTES:
            self._virtual_cache = None
            return []
        cache = getattr(self, "_virtual_cache", None)
        key = (getattr(self, "_profile_gen", 0), raw)
        if not cache or cache[0] != key:
            cache = self._virtual_cache = (key, tuple(vc.decode(raw)))
        return list(cache[1])

    def _virtual_sources(self, recordings: bool) -> tuple[list[str], set[str]]:
        roots = [self.rec.directory()] if recordings else self._local_dirs()
        busy = {j.get("path") for j in self.rec.jobs
                if j.get("status") == "recording" or j.get("remux") == "running"}
        return roots, busy | self.rec._remuxing

    def _virtual_say(self, words: str) -> None:
        if getattr(self, "_tv_on", False):
            self._tv_tell(tr("virtual_channels"), words)
        else:
            self._show_toast(words, 6000)

    def _virtual_rejoin(self) -> None:
        last = getattr(self, "_last_playback", None) or {}
        if last.get("kind") == "virtual" and self._playing_group == "virtual":
            self._virtual_tune(last["item"]["_virtual_id"])

    def _virtual_tune(self, uid: str) -> None:
        if not enabled(self.settings, "virtual"):
            return
        channel = next((c for c in self._virtual_rows() if c.uid == uid), None)
        if not channel:
            self._virtual_say(tr("virtual_locked"))
            return
        if self.player is None:
            self._virtual_say(tr("virtual_failed"))
            return
        from ..core import virtual_channels as vc
        now = time.time()
        slot = vc.at(channel, now)
        if not vc.available(slot.video, *self._virtual_sources(slot.video.recording)):
            self._virtual_say(tr("virtual_missing", time=clock(slot.end)))
            return
        item = {"_virtual_id": uid, "_from": slot.start, "_until": slot.end,
                "_profile": getattr(self, "_profile_gen", 0),
                "_play": getattr(self, "_diag_gen", 0)}
        self._start_playback(slot.video.path, f"{channel.name} · {slot.video.title}",
                             None, "virtual:" + uid, "virtual", record=False, item=item,
                             start_at=max(0.0, now - slot.start), to_cast=False, own_buffer=False)

    def _virtual_position(self, url: str, item: dict) -> float | None:
        """A switch prompt may have outlived the programme or even the profile."""
        if (not item or item.get("_profile") != getattr(self, "_profile_gen", 0)
                or item.get("_play") != getattr(self, "_diag_gen", 0)):
            return None
        channel = next((c for c in self._virtual_rows() if c.uid == item.get("_virtual_id")), None)
        if not channel:
            return None
        from ..core import virtual_channels as vc
        now = time.time()
        slot = vc.at(channel, now)
        if (slot.start != item.get("_from") or slot.end != item.get("_until")
                or slot.video.path != url
                or not vc.available(slot.video, *self._virtual_sources(slot.video.recording))):
            return None
        return max(0.0, now - slot.start)

    def _virtual_failed(self) -> None:
        if getattr(self, "_playing_group", None) == "virtual":
            self.player.stop_btn.click()
        self._virtual_say(tr("virtual_failed"))

    def _virtual_started(self) -> None:
        # The previous source's observers must stop even though the new
        # channel is never announced to them.
        self.health.leave()
        self._stats_end()
        self._events_stopped()
        self._together_stopped()
        self._discord_stopped()
        self._lb_end()
        last = self._last_playback
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setTimerType(Qt.TimerType.PreciseTimer)
        timer.timeout.connect(lambda: self._virtual_tick(last))
        self._virtual_timer = timer
        self._virtual_arm(last["item"], time.time())

    def _virtual_arm(self, item: dict, now: float) -> None:
        item["_checked"] = now
        delay = math.ceil((item["_until"] - now) * 1000)
        self._virtual_timer.start(min(5000, max(1, delay)))

    def _virtual_tick(self, last: dict) -> None:
        if (self._last_playback is not last or self._playing_key != last["key"]
                or self._playing_group != "virtual"):
            return
        item = last["item"]
        if item["_profile"] != getattr(self, "_profile_gen", 0) or not self._virtual_profile_allowed():
            self.player.stop_btn.click()
            return
        now = time.time()
        # A deliberate pause holds the picture. At natural EOF mpv also
        # reports paused, but the next slot should still start.
        if getattr(self.player, "_paused", False) and not getattr(self.player, "_eof_seen", False):
            self._virtual_timer.start(1000)
            return
        # A missed interval (suspend, a changed clock) rejoins the current
        # slot even when that is still the same programme.
        if (item["_from"] - 0.001 <= now < item["_until"]
                and 0 <= now - item.get("_checked", now) < 10):
            self._virtual_arm(item, now)
            return
        # Disabling the feature lets the current programme finish.
        if enabled(self.settings, "virtual"):
            self._virtual_tune(item["_virtual_id"])
        if self._last_playback is last and self._playing_key == last["key"]:
            # A missing/changed file leaves the schedule intact. No retries.
            self.player.stop_btn.click()

    def _virtual_menu(self, menu, it, recordings: bool = False) -> None:
        if not self._virtual_allowed() or privacy.private():
            return
        rows = self._selected_recordings(it) if recordings else self._local_selected_rows()
        if it not in rows:
            rows = [it]
        gen = getattr(self, "_profile_gen", 0)
        menu.addAction(tr("virtual_create"), lambda: self._virtual_read(rows, recordings, gen))

    def _virtual_read(self, rows: list[dict], recordings: bool, gen: int) -> None:
        def current() -> bool:
            return (gen == getattr(self, "_profile_gen", 0) and self._virtual_allowed()
                    and not privacy.private())

        if not current():
            return
        from ..core import virtual_channels as vc
        problem = tr("virtual_unavailable", count=vc.MAX_FILES)
        kind = "recording" if recordings else "local"
        if not 1 <= len(rows) <= vc.MAX_FILES or any(r.get("_kind") != kind for r in rows):
            self._virtual_say(problem)
            return
        files = [(str(r.get("_path") or ""), str(r.get("name") or "")) for r in rows]
        roots, busy = self._virtual_sources(recordings)
        stop = threading.Event()
        progress = QProgressDialog(tr("virtual_reading"), tr("common_cancel"), 0, 0, self)
        progress.setWindowTitle(tr("virtual_channels"))
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.canceled.connect(stop.set)
        progress.show()

        def work():
            from ..services.server_transcode import local_video_duration
            videos, failed = [], []
            for path, title in files:
                if stop.is_set():
                    break
                video = vc.inspect(path, title, recordings, roots, busy, local_video_duration)
                if video is not None:
                    videos.append(video)
                else:
                    failed.append(title)
            return videos, failed

        def done(result):
            if sip.isdeleted(progress):
                return
            progress.reset()
            progress.deleteLater()
            if stop.is_set() or not current():
                return
            videos, failed = result
            if failed or not videos:
                from .mw_recording import close_unanswered
                dialog = message_box.MessageDialog(self, tr("virtual_unreadable"),
                                                   "\n".join([problem, *failed]),
                                                   kind=message_box.WARNING)
                close_unanswered(dialog, None, current)
                message_box.run(dialog)
                return
            self._virtual_edit(videos, current)

        run_async(self.pool, work, done, lambda _e: done(([], [])))

    def _virtual_edit(self, videos: list[vc.Video], current) -> None:
        from dataclasses import replace
        from ..core import virtual_channels as vc
        from .mw_recording import close_unanswered
        if not current():
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("virtual_channels"))
        dialog.resize(540, 460)
        layout = QVBoxLayout(dialog)
        layout.addWidget(_label(tr("virtual_intro")))
        name = QLineEdit()
        name.setAccessibleName(tr("virtual_name"))
        name.setPlaceholderText(tr("virtual_name"))
        name.setMaxLength(60)
        layout.addWidget(name)
        order = QComboBox()
        order.addItems([tr("virtual_order"), tr("virtual_shuffle")])
        order.setAccessibleName(tr("virtual_order"))
        layout.addWidget(order)
        listing = QListWidget()
        listing.setAccessibleName(tr("virtual_guide"))
        layout.addWidget(listing)
        up = QPushButton(tr("virtual_move_up"))
        down = QPushButton(tr("virtual_move_down"))
        preview = _label("")
        layout.addWidget(preview)
        buttons = QHBoxLayout()
        cancel = QPushButton(tr("common_cancel"))
        save = QPushButton(tr("common_save"))
        for button in (up, down, cancel, save):
            buttons.addWidget(button)
        save.setDefault(True)
        layout.addLayout(buttons)
        chosen = list(videos)

        def display(index: int) -> None:
            listing.clear()
            for v in chosen:
                minutes, seconds = divmod(round(v.duration), 60)
                listing.addItem(f"{minutes}:{seconds:02}    {v.title}")
            listing.setCurrentRow(index)
            preview.setText(tr("epg_now_prefix", title=chosen[0].title) + "\n" +
                            tr("tv_next", time=clock(time.time() + chosen[0].duration),
                               title=chosen[1 % len(chosen)].title))

        def reorder(index: int) -> None:
            chosen[:] = videos
            if index:
                random.SystemRandom().shuffle(chosen)
            display(0)

        def move(delta: int) -> None:
            index = listing.currentRow()
            target = index + delta
            if 0 <= target < len(chosen):
                chosen.insert(target, chosen.pop(index))
                display(target)

        def buttons_at(index: int) -> None:
            up.setEnabled(index > 0)
            down.setEnabled(0 <= index < len(chosen) - 1)

        def store() -> None:
            if not current():
                dialog.reject()
                return
            try:
                channel = vc.create(name.text(), chosen)
                # The preview order is final, even for a shuffle.
                channel = replace(channel, shuffled=bool(order.currentIndex()))
                if vc.save(self.settings, [*self._virtual_rows(), channel]):
                    self._virtual_tools_changed()
                    dialog.accept()
                    return
            except ValueError:
                pass
            message_box.warning(dialog, tr("virtual_name"),
                                tr("virtual_invalid", count=vc.MAX_CHANNELS))

        listing.currentRowChanged.connect(buttons_at)
        order.currentIndexChanged.connect(reorder)
        up.clicked.connect(lambda: move(-1))
        down.clicked.connect(lambda: move(1))
        cancel.clicked.connect(dialog.reject)
        save.clicked.connect(store)
        display(0)
        close_unanswered(dialog, None, current)
        if dialog.exec() and current():
            self._virtual_manage()
        dialog.deleteLater()

    def _virtual_manage(self) -> None:
        if not self._virtual_allowed():
            self._virtual_say(tr("virtual_locked"))
            return
        from ..core import virtual_channels as vc
        rows = self._virtual_rows()
        if not rows:
            self._virtual_say(tr("virtual_select"))
            return
        gen = getattr(self, "_profile_gen", 0)
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("virtual_channels"))
        dialog.resize(540, 440)
        layout = QVBoxLayout(dialog)
        channels = QComboBox()
        channels.setAccessibleName(tr("virtual_channels"))
        channels.addItems([c.name for c in rows])
        channels.setCurrentIndex(len(rows) - 1)
        layout.addWidget(channels)
        layout.addWidget(_label(tr("virtual_guide")))
        guide = QListWidget()
        guide.setAccessibleName(tr("virtual_guide"))
        layout.addWidget(guide)
        buttons = QHBoxLayout()
        delete = QPushButton(tr("ctx_delete"))
        close = QPushButton(tr("common_close"))
        watch = QPushButton(tr("virtual_join"))
        for button in (delete, close, watch):
            buttons.addWidget(button)
        watch.setDefault(True)
        layout.addLayout(buttons)
        last = None

        def current() -> bool:
            return gen == getattr(self, "_profile_gen", 0) and self._virtual_allowed()

        def refresh() -> None:
            nonlocal last
            if not current():
                dialog.reject()
                return
            index = channels.currentIndex()
            now = time.time()
            channel = rows[index]
            marker = (channel.uid, vc.at(channel, now).start)
            if marker == last:
                return
            last = marker
            guide.clear()
            guide.addItems([line(slot) for slot in vc.guide(channel, now)])
            guide.setCurrentRow(0)

        def remove() -> None:
            index = channels.currentIndex()
            channel = rows[index]
            if self._choice_dialog(tr("virtual_channels"), tr("virtual_delete"), [
                    (tr("common_cancel"), "primary"), (tr("ctx_delete"), "danger")]) != 1:
                return
            if not current() or rows != self._virtual_rows():
                dialog.reject()
                return
            if vc.save(self.settings, rows[:index] + rows[index + 1:]):
                self._virtual_tools_changed()
                if getattr(self, "_playing_key", None) == "virtual:" + channel.uid:
                    self.player.stop_btn.click()
                rows.pop(index)
                if not rows:
                    dialog.accept()
                else:
                    channels.removeItem(index)
                    refresh()

        def join() -> None:
            dialog.accept()
            if current():
                self._virtual_tune(rows[channels.currentIndex()].uid)

        timer = QTimer(dialog)
        timer.timeout.connect(refresh)
        timer.start(1000)
        channels.currentIndexChanged.connect(refresh)
        watch.clicked.connect(join)
        close.clicked.connect(dialog.reject)
        delete.clicked.connect(remove)
        refresh()
        dialog.exec()
        timer.stop()
        dialog.deleteLater()

    def _virtual_tv_guide(self, uid: str) -> None:
        channel = next((c for c in self._virtual_rows() if c.uid == uid), None)
        if channel is None:
            return
        gen = getattr(self, "_profile_gen", 0)

        def current() -> bool:
            return gen == getattr(self, "_profile_gen", 0) and self._virtual_allowed()

        from ..core import virtual_channels as vc
        slots = vc.guide(channel, time.time(), 4)
        chosen = self._tv_ask(channel.name, "\n".join(map(line, slots)), [
            (tr("virtual_join"), "primary"), (tr("common_close"), "normal")],
            stay=current)
        if chosen == 0 and current():
            self._virtual_tune(uid)
