"""Profile-owned TV channels and the paired server's schedule."""
from __future__ import annotations

import math
import random
import threading
import time
from time import monotonic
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
from .mw_virtual_server import VirtualServer

if TYPE_CHECKING:
    from ..core import server_link as sl
    from ..core import virtual_channels as vc


def clock(when: float) -> str:
    return time.strftime("%H:%M", time.localtime(when))


def line(slot: vc.Slot | sl.VirtualSlot) -> str:
    if slot.end - slot.start < 60:
        start = time.strftime("%H:%M:%S", time.localtime(slot.start))
        end = time.strftime("%H:%M:%S", time.localtime(slot.end))
    else:
        start, end = clock(slot.start), clock(slot.end)
    title = slot.video.title if hasattr(slot, "video") else slot.title
    return f"{start} – {end}    {title}"


def channel_name(channel) -> str:
    if channel.uid.startswith("server:"):
        return f"{tr('hs_title')} · {channel.name}"
    return channel.name


def programme_guide(channel, now: float, count: int = 12):
    if channel.uid.startswith("server:"):
        return channel.guide(now)[:count]
    from ..core import virtual_channels as vc
    return vc.guide(channel, now, count)


def _label(text: str) -> QLabel:
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setText(text)
    return label


#: The longest a disk that does not answer (a share that is away) keeps a
#: channel waiting before it is said to be missing.
DISK_MOST_MS = 20_000


class _VirtualChannelsMixin(VirtualServer):
    _virtual_disk = None
    #: The playback whose programme ended while the next is being started.
    _virtual_ended = None

    def _virtual_tools_changed(self) -> None:
        self._virtual_cache = None
        if not enabled(self.settings, "virtual"):
            self._virtual_server_reset()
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

    def _virtual_there(self, slot: vc.Slot, uid: str) -> bool | None:
        """Whether *slot*'s file is the one approved, asked of the disk off
        the window's thread and waited for a moment at most
        (core/disk_look.py). None for one that has yet to answer - a disk
        that sleeps, a share that is away: *uid* is tuned to again once it
        has, at the clock's place then, unless Stop or a newer choice came;
        given up and said after a while."""
        from ..core import virtual_channels as vc
        from ..core.disk_look import DiskLook
        if self._virtual_disk is None:
            self._virtual_disk = DiskLook(lambda key: vc.available(*key), False, "a TV channel's file")
        roots, busy = self._virtual_sources(slot.video.recording)
        ticket = object()
        ended, profile, play = (self._virtual_ended, getattr(self, "_profile_gen", 0),
                                getattr(self, "_diag_gen", 0))

        def ours() -> bool:
            if self._virtual_joining is not ticket:
                return False
            self._virtual_joining = None
            if profile != getattr(self, "_profile_gen", 0):
                return False
            if play != getattr(self, "_diag_gen", 0):
                # A provider lookup can invalidate jobs without replacing
                # this playback. Its programme timer is still ours.
                timer = getattr(self, "_virtual_timer", None)
                if ended is not None and timer is not None and self._last_playback is ended:
                    timer.start(1000)
                return False
            return True

        def answered() -> None:
            if ours():
                self._virtual_said = (key, monotonic())
                self._virtual_go_on(uid, ended)

        def gave_up() -> None:
            if ours():
                self._virtual_say(tr("virtual_missing", time=clock(slot.end)))
                self._virtual_stop_ended(ended)

        key = (slot.video, tuple(roots), frozenset(busy))
        said, self._virtual_said = getattr(self, "_virtual_said", None), None
        if said is not None and said[0] == key and monotonic() - said[1] < 5:
            # What a slow disk answered a moment ago, which this was waiting for.
            self._virtual_said = said
            return bool(self._virtual_disk.known())
        there = self._virtual_disk.look(answered, key)
        if not self._virtual_disk.waiting:
            return bool(there)
        self._virtual_joining = ticket
        QTimer.singleShot(DISK_MOST_MS, gave_up)
        return None

    def _virtual_go_on(self, uid: str, ended: dict | None) -> None:
        """*uid* tuned to; the playback whose programme *ended* is stopped
        unless the next one took its place, or is still waited for."""
        self._virtual_ended = ended
        try:
            self._virtual_tune(uid)
        finally:
            self._virtual_ended = None
        if self._virtual_joining is None:
            self._virtual_stop_ended(ended)

    def _virtual_stop_ended(self, ended: dict | None) -> None:
        if (ended is not None and self._last_playback is ended
                and self._playing_key == ended["key"]):
            # A missing/changed file leaves the schedule intact. No retries.
            self.player.stop_btn.click()

    def _virtual_tune(self, uid: str) -> None:
        self._virtual_joining = None
        if not enabled(self.settings, "virtual"):
            return
        if uid.startswith("server:"):
            self._virtual_server_tune(uid)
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
        there = self._virtual_there(slot, uid)
        if there is None:
            return
        if not there:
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
        if "_slot" in item:
            return self._virtual_server_position(url, item)
        channel = next((c for c in self._virtual_rows() if c.uid == item.get("_virtual_id")), None)
        if not channel:
            return None
        from ..core import virtual_channels as vc
        now = time.time()
        slot = vc.at(channel, now)
        if (slot.start != item.get("_from") or slot.end != item.get("_until")
                or slot.video.path != url
                or not self._virtual_there(slot, channel.uid)):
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
        if (item["_profile"] != getattr(self, "_profile_gen", 0)
                or not self._virtual_profile_allowed()
                or ("_slot" in item and not self._virtual_server_position_allowed(item))):
            self.player.stop_btn.click()
            return
        now = time.time()
        # A deliberate pause holds the picture. At natural EOF the player also
        # reports paused, but the next slot should still start.
        if getattr(self.player, "_paused", False) and not getattr(self.player, "_eof_seen", False):
            # Looked at all the while, so the time the pause takes is no
            # missed interval: resumed, it goes on where it stood. A suspend
            # or a changed clock meanwhile still is one.
            if 0 <= now - item.get("_checked", now) < 10:
                item["_checked"] = now
            self._virtual_timer.start(1000)
            return
        # A missed interval (suspend, a changed clock) rejoins the current
        # slot even when that is still the same programme.
        if (item["_from"] - 0.001 <= now < item["_until"]
                and 0 <= now - item.get("_checked", now) < 10):
            self._virtual_arm(item, now)
            return
        # A channel chosen while this slot ended takes precedence over
        # advancing the old channel. Resume its timer if the choice fails.
        if self._virtual_joining is not None:
            self._virtual_timer.start(1000)
            return
        # Disabling the feature lets a local programme finish.
        if enabled(self.settings, "virtual"):
            if "_slot" in item:
                self._virtual_server_tune(item["_virtual_id"], previous=last)
                return
            self._virtual_go_on(item["_virtual_id"], last)
            return
        self._virtual_stop_ended(last)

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

    def _virtual_share(self, channel: vc.Channel, current) -> None:
        from dataclasses import replace
        from ..core import virtual_channels as vc
        from ..services.server_virtual import can_share

        def eligible() -> bool:
            return current() and not privacy.private() and can_share(self.settings)

        if not current():
            return
        if not channel.shared:
            if not eligible():
                self._virtual_say(tr("virtual_share_locked"))
                return
            choice = self._choice_dialog(tr("virtual_channels"),
                                         tr("virtual_share_question", name=channel.name), [
                (tr("common_cancel"), "primary"), (tr("virtual_share_yes"), "normal")],
                stay=eligible)
            if choice != 1 or not eligible():
                return
        # A channel can always be unshared, even after a PIN was added.
        rows = self._virtual_rows()
        if channel not in rows:
            return
        rows[rows.index(channel)] = replace(channel, shared=not channel.shared)
        if vc.save(self.settings, rows):
            self.settings.sync()
            self._virtual_tools_changed()
        else:
            self._virtual_say(tr("virtual_invalid", count=vc.MAX_CHANNELS))

    def _virtual_manage(self) -> None:
        if not self._virtual_allowed():
            self._virtual_say(tr("virtual_locked"))
            return
        from ..core import virtual_channels as vc
        local = self._virtual_rows()
        if not local and self._virtual_paired() is None:
            self._virtual_say(tr("virtual_select"))
            return
        gen = getattr(self, "_profile_gen", 0)
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("virtual_channels"))
        dialog.resize(540, 440)
        layout = QVBoxLayout(dialog)
        channels = QComboBox()
        channels.setAccessibleName(tr("virtual_channels"))
        layout.addWidget(channels)
        notice = _label("")
        layout.addWidget(notice)
        layout.addWidget(_label(tr("virtual_guide")))
        guide = QListWidget()
        guide.setAccessibleName(tr("virtual_guide"))
        layout.addWidget(guide)
        share = QPushButton()
        layout.addWidget(share)
        buttons = QHBoxLayout()
        delete = QPushButton(tr("ctx_delete"))
        close = QPushButton(tr("common_close"))
        watch = QPushButton(tr("virtual_join"))
        for button in (delete, close, watch):
            buttons.addWidget(button)
        watch.setDefault(True)
        layout.addLayout(buttons)
        rows = []
        last = None

        def current() -> bool:
            return gen == getattr(self, "_profile_gen", 0) and self._virtual_allowed()

        def selected():
            return rows[channels.currentIndex()] if channels.currentIndex() >= 0 else None

        def refresh(*, force=False) -> None:
            nonlocal last, rows
            if not current():
                dialog.reject()
                return
            own = self._virtual_rows()
            updated = [*own, *self._virtual_server_rows(force=force)]
            if updated != rows:
                chosen = channels.currentData()
                rows = updated
                channels.blockSignals(True)
                channels.clear()
                for row in rows:
                    channels.addItem(channel_name(row), row.uid)
                index = channels.findData(chosen) if chosen else -1
                channels.setCurrentIndex(index if index >= 0 else max(0, len(own) - 1))
                channels.blockSignals(False)
            note = self._virtual_notice
            if not rows:
                note = "\n".join(filter(None, (note, tr("virtual_select"))))
            notice.setText(note)
            notice.setVisible(bool(note))
            channel = selected()
            local_channel = channel is not None and channel in own
            delete.setVisible(local_channel)
            share.setVisible(local_channel)
            if local_channel:
                share.setText(tr("virtual_unshare") if channel.shared else tr("virtual_share"))
            slots = programme_guide(channel, time.time()) if channel else []
            watch.setEnabled(bool(slots))
            marker = (channel, slots[0].start if slots else None)
            if marker == last:
                return
            last = marker
            guide.clear()
            guide.addItems([line(slot) for slot in slots])
            guide.setCurrentRow(0)

        def remove() -> None:
            channel = selected()
            own = self._virtual_rows()
            if channel not in own:
                return
            if self._choice_dialog(tr("virtual_channels"), tr("virtual_delete"), [
                    (tr("common_cancel"), "primary"), (tr("ctx_delete"), "danger")],
                    stay=current) != 1:
                return
            if not current() or own != self._virtual_rows():
                dialog.reject()
                return
            own.remove(channel)
            if vc.save(self.settings, own):
                if channel.shared:
                    self.settings.sync()
                self._virtual_tools_changed()
                if getattr(self, "_playing_key", None) == "virtual:" + channel.uid:
                    self.player.stop_btn.click()
                if not own and self._virtual_paired() is None:
                    dialog.accept()
                else:
                    refresh()

        def change_sharing() -> None:
            channel = selected()
            if channel in self._virtual_rows():
                self._virtual_share(channel, current)
                refresh()

        def join() -> None:
            channel = selected()
            if channel and current():
                dialog.accept()
                self._virtual_tune(channel.uid)

        timer = QTimer(dialog)
        timer.timeout.connect(refresh)
        timer.start(1000)
        channels.currentIndexChanged.connect(lambda _: refresh())
        watch.clicked.connect(join)
        close.clicked.connect(dialog.reject)
        delete.clicked.connect(remove)
        share.clicked.connect(change_sharing)
        refresh(force=True)
        dialog.exec()
        timer.stop()
        dialog.deleteLater()

    def _virtual_tv_guide(self, uid: str) -> None:
        remote = uid.startswith("server:")
        rows = self._virtual_server_rows() if remote else self._virtual_rows()
        channel = next((c for c in rows if c.uid == uid), None)
        if channel is None:
            return
        gen = getattr(self, "_profile_gen", 0)
        paired = self._virtual_paired() if remote else None

        def current() -> bool:
            return (gen == getattr(self, "_profile_gen", 0) and self._virtual_allowed()
                    and (not remote or paired == self._virtual_paired()))

        slots = programme_guide(channel, time.time(), 4)
        chosen = self._tv_ask(channel_name(channel), "\n".join(map(line, slots)), [
            (tr("virtual_join"), "primary"), (tr("common_close"), "normal")],
            stay=current)
        if chosen == 0 and current():
            self._virtual_tune(uid)
