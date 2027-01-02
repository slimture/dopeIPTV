"""A stream in a window of its own: "Open in its own window".

A process of its own - the app started once more with window_handoff.FLAG -
with nothing in it but the app's own player (media/embedded.py), its picture
drawn on a thread of its own as in the app. What it plays comes through its
standard input (core/window_handoff.py). A crash here leaves the app alone,
and closing the app leaves the window playing.

It plays, pauses, seeks, sets the volume, the sound track and subtitles,
fills the screen and says what went wrong - on a line above the picture, with
a way to try again. A live channel that drops is opened again a few times, a film
for a quarter of an hour, one connection at a time.

A live channel rewinds in the app's own buffer on disk (media/dvr_player.py),
in folders of this process's own, gone as the window closes - or, killed, as
the app or its next start finds them (core/dvr_store.WINDOW_MARK). What the
app plays itself it takes over: the app says where, hands its buffer over and
lets go of the provider before this window asks it for anything
(ui/window_takeover.py). Where a film got to goes back in a note the app
reads (core/window_notes.py); the app's settings are never written here.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QMenu, QPushButton, QVBoxLayout, QWidget)

from .. import APP_NAME, ORG
from ..core import dvr_store, nerd, offline, shortcut_keys, stream_address, window_handoff, window_notes
from ..core.log import configure_logging, log
from ..i18n import is_rtl, set_language, tr
from ..media.audio_effects import equaliser_of
from ..media.embedded import EmbeddedPlayer
from ..media.video_thread import WindowChanges
from .theme import P, apply_theme, build_style
from .widgets import popup_menu_over_video

#: How long to wait before a live channel is opened again, in turn.
WAITS_S = (1, 3, 8, 15, 30)
#: Played this long, a channel has started over: the waits begin anew.
STEADY_S = 30
#: A film whose connection went is tried this long from the drop, the last wait
#: kept to; one that got this many seconds further has dropped anew - as in the
#: app (mw_title_drop.py).
GIVE_UP_S = 900.0
PROGRESS_S = 10.0
#: How often where a film got to is noted.
NOTE_S = 5
#: Tries before a stream taken over is the app's to play again.
TAKE_TRIES = 2
#: A film in a playlist of channels: it is listed as one, and has an end.
FILMS = (*stream_address.FILMS, ".mp3", ".m4a")


class _Player(EmbeddedPlayer):
    """The app's player with the buttons that lead to the app's own places
    away: no pop-out, no cast - and no ◀ ▶ where there is nothing to step to."""
    steps = False

    def _relayout_controls(self) -> None:
        super()._relayout_controls()
        for name in ("cast_btn", "pop_btn") + (
                () if self.steps else ("prev_btn", "next_btn", "fs_prev_btn", "fs_next_btn")):
            btn = getattr(self, name, None)
            if btn is not None:
                btn.hide()

    def _show_options_menu(self, anchor: QWidget) -> None:
        menu = QMenu(anchor.window())
        self.populate_options_menu(menu)
        popup_menu_over_video(menu, anchor.mapToGlobal(anchor.rect().bottomLeft()))


class _Answer(QObject):
    """A worker's answer, on the window's thread."""
    came = pyqtSignal(int, str, bool)
    told = pyqtSignal(object)           # a line of the app's


class OwnWindow(WindowChanges, QWidget):
    def __init__(self, what: dict[str, Any], app: window_handoff.Channel | None = None,
                 lines: window_handoff.Lines | None = None) -> None:
        super().__init__()
        self.what = what
        self._app = app                 # while it takes over from the app
        self._reads_app = False         # ... and it is read there now
        self._zap_note: str | None = None
        self._owns: list[str] = []      # the person's player settings they choose from
        self._waits = app is not None   # ... and has not been told where to go on
        self._steps: list[dict[str, Any]] = []      # what ◀ ▶ step through
        self._step_at = 0
        self._round = False             # ... round from its end to its start
        self._been: list[int] = []      # the channels stepped to
        self._feed = ""                 # the app's buffer, while the app reads the channel
        self._fresh()
        self.setObjectName("OwnWindow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setStyleSheet("#OwnWindow { background:#000; }")
        self.setWindowTitle(str(what.get("title") or APP_NAME))
        self.setMinimumSize(360, 260)
        self.resize(960, 582)               # a 16:9 picture and the buttons under it
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self._build_line())
        # The person's own player settings for this stream, chosen by the app.
        from ..media import own_player
        own_player.install(str(what.get("own") or ""))
        self.player = _Player(self, what["settings"])
        self.player.set_popout_mode(True)       # as large as its window, not docked
        lay.addWidget(self.player, 1)
        self._tries = 0
        self._at = window_notes.number(what.get("start"))       # where a film goes on
        self._place: float | None = None        # ... a channel, on the clock
        self._tracks: dict[str, Any] = {}       # chosen: aid, sid
        self._begun = False             # a picture came, once
        self._shown = False             # ... of what plays now
        self._far = 0.0                 # the furthest a film got, in percent
        self._over = False              # a film at its end: Play starts it over
        self._asked = 0                 # which failure an answer is about
        self._was_max = False
        self._closing = False
        self._answer = _Answer(self)
        self._answer.came.connect(self._reason_came)
        self._answer.told.connect(self._told)
        self._notes = QTimer(self)
        self._notes.setInterval(NOTE_S * 1000)
        self._notes.timeout.connect(self.note)
        self._again = QTimer(self)
        self._again.setSingleShot(True)
        self._again.timeout.connect(self.play)
        self._steady = QTimer(self)
        self._steady.setSingleShot(True)
        self._steady.setInterval(STEADY_S * 1000)
        self._steady.timeout.connect(self._is_steady)
        from ..core.wakelock import WakeLock
        self.wake = WakeLock()
        p = self.player
        p.playback_error.connect(self._failed)
        p.stalled.connect(lambda: self._failed(""))
        p.finished.connect(self._ended)
        p.dropped.connect(self._broke_off)
        p.first_frame.connect(lambda _s: self._started())
        p.paused_changed.connect(self._paused)
        p.resume_requested.connect(self._play_on)
        p.stopped.connect(lambda: QTimer.singleShot(0, self.close))
        p.double_clicked.connect(self.toggle_full_screen)
        p.fs_btn.clicked.connect(self.toggle_full_screen)
        p.exit_fullscreen.connect(self.leave_full_screen)
        p.docked_context_menu.connect(self._menu)
        p.reopen_live.connect(self.go_live)
        p.timeshift_seek.connect(lambda _minutes: self.go_live())
        p.zap.connect(self.step)
        p.next_episode.connect(lambda: self.step(1))
        p.track_selected.connect(lambda prop, tid: self._tracks.__setitem__(str(prop), tid))
        self._keys()
        self.set_steps(what.pop("queue", None))
        if lines is not None:
            def told(got: object) -> None:
                try:
                    self._answer.told.emit(got)
                except RuntimeError:            # the window closed meanwhile
                    pass
            window_handoff.listen(lines, told)

    def _fresh(self) -> None:
        path = str(self.what["url"]).partition("?")[0].lower()
        self.live = bool(self.what.get("live")) and not path.endswith(FILMS)
        self._cut: float | None = None  # when a film's connection went

    # -- taken over from the app ----------------------------------------------------------
    def wait(self) -> None:
        """Ready to go on with what the app plays: told so, it says where
        once it has let go of the provider."""
        assert self._app is not None
        self.say(tr("own_window_taking"), error=False)
        self._app.say("ready")

    def _told(self, got: dict[str, Any] | None) -> None:
        """A line of the app's: the list to step through, or where to go on
        - None: there are no more."""
        if got and "queue" in got:
            self.set_steps(got["queue"])
        elif self._waits:
            self._waits = False
            self.take_over(got)

    def take_over(self, go: dict[str, Any] | None) -> None:
        """On from where the app was: *go* - None when the app is gone, and
        what it said at first holds."""
        if self._closing:
            return
        self.what.update(go or {})
        self._fresh()
        self._at = window_notes.number(self.what.get("start"))
        self._place = self.what.get("place")
        self.say("")
        self._bring()
        self.play()

    def _bring(self) -> None:
        """The app's rewind buffer of the channel, in this window's. While
        the app goes on reading the channel itself - it records it - this
        window reads it from the app, and from the provider once it is gone."""
        what, buffer = self.what, self.what.pop("buffer", None) or {}
        self._feed = str(what.pop("feed", "") or "")
        if self._feed:
            self.player.dvr_read_by(self._reader)
        if not buffer or not self.live:
            return
        from ..media.dvr_player import dvr_base, dvr_memory
        base = dvr_memory() if buffer.get("memory") else dvr_base()
        name = Path(str(buffer.get("folder") or "")).name
        if base is None or not name.startswith(f"{os.getpid()}-"):
            return
        try:
            kept = dvr_store.Kept(base / name, float(buffer["origin"]),
                                  [tuple(s) for s in buffer["segments"]])
            if not self.player.dvr_bring(str(what["url"]), str(what.get("buffer_key")), kept,
                                         bool(what.get("private"))):
                log.info("own window: the app's rewind buffer was not taken over")
        except (KeyError, TypeError, ValueError, OSError) as e:
            log.warning("own window: the app's rewind buffer not read (%s)", type(e).__name__)

    def _reader(self, url: str, store: Any) -> Any:
        """The channel's one connection: the app's own buffer while there is
        one to read, then the provider's - the same run goes on where the two
        have a stretch in common, as after any drop."""
        from ..core.dvr_ingest import Ingest
        if not self._feed:
            return Ingest(url, store, reconnects=self._auto())

        def opener(url: str, **kw: Any) -> Any:
            feed, self._feed = self._feed, ""
            self._reads_app = bool(feed)
            if not feed:
                return Ingest._default_open(url, **kw)
            import requests
            s = requests.Session()
            s.trust_env = False         # this computer's own: no proxy, no login
            return s.get(feed, stream=True, timeout=kw.get("timeout"))
        return Ingest(url, store, opener=opener)

    # -- the channel or the episode before and after ----------------------------------------
    def set_steps(self, queue: dict[str, Any] | None) -> None:
        """What ◀ ▶ step through (ui/mw_own_window_list.py)."""
        if not queue or self._steps:
            return
        self._steps, self._step_at = queue["items"], int(queue["at"])
        self._round = bool(queue.get("round"))
        self._zap_note = queue.get("note")
        self._owns = queue.get("owns") or []
        if queue.get("chans"):
            from ..core.channel_prefs import STORE_KEY, parse
            settings = self.what["settings"]
            settings.setValue(STORE_KEY, json.dumps({**queue["chans"], **parse(settings.value(STORE_KEY))}))
        self.player.steps = True
        self.player._relayout_controls()
        self._step_marks()

    def _step_marks(self) -> None:
        if self._steps:
            episode = not self._zaps()
            self.player.set_zap_kind("episode" if episode else "channel", prev=self._step_to(-1) is not None)
            self.player.set_next_available(episode and self._step_to(1) is not None)

    def _zaps(self) -> bool:
        """Whether what it steps through is channels."""
        return str(self._steps[self._step_at].get("buffer_key")).startswith("live:")

    def _step_to(self, by: int) -> int | None:
        to = self._step_at + by
        if self._round:
            return to % len(self._steps)
        return to if 0 <= to < len(self._steps) else None

    def step(self, by: int) -> None:
        """The channel or episode *by* steps on, in place of this one. Not
        while the app hands over, nor reads the channel for something of its
        own: the provider would see a second connection."""
        to = self._step_to(by) if self._steps else None
        if to is None or self._closing or self._app is not None:
            return
        if self.live and (self._feed or self._reads_app):
            self.say(tr("own_window_app_reads"), error=False)
            QTimer.singleShot(6000, self._unsay)
            return
        self.note()
        self._notes.stop()
        self._steady.stop()
        self._again.stop()
        here, new = self._steps[self._step_at], self._steps[to]
        if not self.live and self.player.playback_duration() > 0 and self._shown:
            # Come back to, it goes on where it was - from its start when seen.
            seen = self._over or self._far >= 95.0
            here["start"] = 0.0 if seen else self.player.playback_position()
        self._step_at = to
        window_handoff.set_way(new)
        if self._owns:
            from ..media import own_player
            own_player.install(self._owns[int(new.get("own") or 0)])
        self._asked += 1
        self._tries, self._far, self._place = 0, 0.0, None
        self._at = window_notes.number(new.get("start"))
        self._tracks = {k: v for k in ("aid", "sid") if (v := self._tracks.get(k, new.get(k))) is not None} \
            if not self._zaps() else {}
        for name in ("live_url", "sub_files", "sound", "headers", "start", "place", "note", "chan"):
            self.what.pop(name, None)
        self.what.update({k: v for k, v in new.items() if k not in ("extras", "other_agent", "own")},
                         live=self._zaps(), web=False, outside=False, own_buffer=self._zaps())
        self._begun = True              # the app's pause and tracks were the first one's
        self._fresh()
        self.setWindowTitle(str(new.get("title") or APP_NAME))
        self.player.dvr_read_by(None)
        self.say("")
        self._step_marks()
        if self._zaps():
            self._been.append(to)
            self.player.set_track_prefs(None, None)
        self.play()

    def _unsay(self) -> None:
        if self.words.text() == tr("own_window_app_reads"):
            self.say("")

    def _refuse(self, words: str) -> None:
        if self._app is not None:
            self._give_back()
        else:
            self.say(words)

    def _give_back(self) -> None:
        """It does not play here: the app plays on where it was."""
        app, self._app = self._app, None
        self.close()
        if app is not None:
            app.say("failed")

    # -- where it got to ------------------------------------------------------------------
    def note(self) -> None:
        """Where the film is, for the app - as the app keeps it itself."""
        ident, p = self.what.get("note"), self.player
        if not ident or self.live or self.what.get("private") or not self._shown:
            return
        dur = p.playback_duration()
        if dur <= 0:
            return
        at = dur if self._over else min(p.playback_position(), dur)
        self._far = max(self._far, 100.0 * at / dur)
        window_notes.write(str(ident), pos=round(at, 1), dur=round(dur, 1), far=round(self._far, 1),
                           tracks={k: v for k, v in self._tracks.items() if k in ("aid", "sid")})

    def _note_zaps(self) -> None:
        """The channels stepped to, for the app's History."""
        if self._zap_note and self._been and not self.what.get("private"):
            window_notes.write(self._zap_note, been=self._been)

    # -- the line above the picture --------------------------------------------------------
    def _build_line(self) -> QWidget:
        """Its own row above the picture, never on it: nothing the picture
        does can cover what it says."""
        self.line = QWidget(objectName="OwnWindowLine")
        self.line.setStyleSheet(f"#OwnWindowLine {{ background:{P['pane']}; }}")
        row = QHBoxLayout(self.line)
        row.setContentsMargins(12, 8, 8, 8)
        self.words = QLabel("")
        self.words.setTextFormat(Qt.TextFormat.PlainText)
        self.words.setWordWrap(True)
        row.addWidget(self.words, 1)
        self.again_btn = QPushButton(tr("cast_try_again"))
        self.again_btn.clicked.connect(self.try_again)
        row.addWidget(self.again_btn)
        self.close_btn = QPushButton(tr("common_close"))
        self.close_btn.clicked.connect(self.close)
        row.addWidget(self.close_btn)
        self.line.hide()
        return self.line

    def say(self, text: str, error: bool = True) -> None:
        self.words.setText(text)
        self.words.setStyleSheet(f"color:{P['error' if error else 'text2']};")
        self.again_btn.setVisible(error)
        self.close_btn.setVisible(error)
        self.line.setVisible(bool(text))

    # -- playing --------------------------------------------------------------------------
    def play(self) -> None:
        """The stream opened, now or again: every guard the app asks is asked
        here too, each time."""
        what = self.what
        url = str(what["url"])
        self._over = False
        if offline.stream_refusal(url):
            self._refuse(tr("offline_needs_network"))
            return
        if nerd.blocks_stream(url, (nerd.source() or {}).get("_kind")):
            self._refuse(tr("nerd_vpn_blocked"))
            return
        p, live = self.player, self.live
        self._shown = False
        if what.get("web"):
            p.set_web_file(str(what.get("sound") or ""), what.get("headers") or {})
        p.refusal = ""
        key = what.get("buffer_key")
        p.set_channel(what.get("chan"))
        p.set_sound_kind(str(what.get("sound_kind") or "tv"))
        if not self._begun:
            self._tracks = {k: what[k] for k in ("aid", "sid") if what.get(k) is not None}
        if not live or not self._begun:
            # A film opened again plays with the tracks chosen here; a channel
            # with those of the app's player it goes on from.
            p.set_track_prefs(self._tracks.get("aid"), self._tracks.get("sid"))
            p.set_sub_files([str(f) for f in what.get("sub_files") or ()])
        if live and key:
            p.dvr_go_on(str(key), self._place)
        # The person's equaliser, once it is on: for all sound, as in the app.
        gains, on = equaliser_of(what["settings"])
        if on:
            p.set_equaliser(gains)
        # local_buffer: it is a channel. own_buffer: one of the source's, in
        # the app's own rewind buffer; the radio, or an address opened by
        # hand, in the player's memory - as in the app.
        if not p.play(url, str(what.get("title") or ""), start=0.0 if live else self._at,
                      local_buffer=live and bool(what.get("rewind", True)),
                      buffer_key=str(key) if key else None if live else "movie:window",
                      web=bool(what.get("web")), own_buffer=bool(what.get("own_buffer")),
                      outside=bool(what.get("outside"))):
            self._refuse(p.refusal or tr("play_not_started"))
            return
        p.set_seek_mode("live" if live else "vod")
        archive = bool(what.get("live_url")) and not live
        p.set_live_badge("timeshift" if archive else None)
        for b in (p.prog_live_btn, p.fs_live_btn):
            b.setVisible(archive)
        p.set_overlay_info(str(what.get("title") or ""))
        self.wake.acquire()

    def go_live(self) -> None:
        """LIVE where the buffer's end is not live any more, or on a programme
        from the archive: the channel itself, opened again."""
        if self.what.get("live_url"):
            self.what.update(url=self.what.pop("live_url"), live=True, start=0.0)
            self._fresh()
        elif not self.live:
            return
        self._place, self._at = None, 0.0
        self.try_again()

    def _play_on(self) -> None:
        """Play where nothing is left to play: a film that dropped goes on at
        once. Not while the app has not let go of the stream."""
        if self._closing or self._app is not None:
            return
        if self._over:
            self._at = 0.0
        self.try_again()

    def try_again(self) -> None:
        self._again.stop()
        self._tries = 0
        if self._cut is not None:
            self._cut = time.monotonic()
        self.say("")
        self.play()

    def _started(self) -> None:
        self._asked += 1                # an answer about the failure before is old
        self.say("")
        self._steady.start()
        self._shown = True
        if not self._begun:
            self._begun = True
            self._as_it_was()
        self._note_zaps()
        if not self.live:
            self._notes.start()

    def _as_it_was(self) -> None:
        """The first picture: the speed, the pause and the mute of the app's
        player it goes on from, which hears that it does."""
        p, what = self.player, self.what
        if what.get("speed"):
            p.set_speed(what["speed"])
        if what.get("muted") and not p._muted:
            p.toggle_mute()
        if what.get("paused") and not p._paused:
            p.toggle_pause()
        app, self._app = self._app, None
        if app is not None:
            app.say("playing")

    def _is_steady(self) -> None:
        self._tries = 0

    def _paused(self, paused: bool) -> None:
        if self._over and not paused:
            self._at = 0.0
            self.play()
        elif paused:
            self.wake.release()
            self.note()
        elif self.player.current_url is not None:
            self.wake.acquire()

    def _auto(self) -> bool:
        return str(self.what["settings"].value("auto_reconnect_live", "true")).lower() != "false"

    def _reconnects(self) -> bool:
        return self.live and self._auto()

    def _ended(self) -> None:
        if self.live:
            self._failed("")            # a channel has no end: its connection went
        else:
            self._over, self._cut = True, None
            self.note()
            self.wake.release()
            if self._steps and not self._zaps() and self._step_to(1) is not None and str(
                    self.what["settings"].value("autoplay_next_episode", "true")).lower() == "true":
                self.step(1)

    def _broke_off(self, at: float) -> None:
        """A film's connection went far from its end: on from there."""
        self._steady.stop()
        if self._cut is None or abs(at - self._at) > PROGRESS_S:
            self._cut, self._tries = time.monotonic(), 0
        self._at = at
        self.note()
        if self._goes_on():
            self._wait()
        else:
            self._ask_why("")

    def _goes_on(self) -> bool:
        """Whether a film that dropped is opened again by itself."""
        return (self._cut is not None and self._auto()
                and time.monotonic() - self._cut <= GIVE_UP_S)

    def _wait(self) -> None:
        wait = WAITS_S[min(self._tries, len(WAITS_S) - 1)]
        self._tries += 1
        log.info("own window: opened again in %d s (try %d)", wait, self._tries)
        self.say(tr("status_reconnecting"), error=False)
        self._again.start(wait * 1000)

    def _failed(self, msg: str) -> None:
        if self._closing or self._again.isActive():
            return
        self._steady.stop()
        if self._app is not None and self._tries >= TAKE_TRIES:
            self._give_back()
            return
        if self.live:
            # On from where it was in what is kept, not from live.
            if self._shown:
                self._place = self.player.dvr_place()
        elif self._goes_on() and not getattr(self.player, "_user_paused", False):
            self._wait()                # paused, it waits for the person: opened, it would play
            return
        if (self._reconnects() or self._app is not None) and self._tries < len(WAITS_S):
            self._wait()
            return
        self._ask_why(msg)

    def _ask_why(self, msg: str) -> None:
        """What went wrong, said at once as the player says it, then as the
        stream's server answers - asked on a worker, the player's own
        connection closed first."""
        self.wake.release()
        url = str(self.what["url"])
        self.say(tr("status_stream_error", msg=msg or tr("diag_generic")))
        core = self.player.video.mpv
        self.player._end_dvr()
        try:
            if core is not None:
                core.command("stop")
        except Exception as e:  # noqa: BLE001 - it has failed already
            log.debug("own window: not stopped: %s", type(e).__name__)
        if not url.lower().startswith(("http://", "https://")) or self.what.get("web"):
            return
        self._asked += 1
        asked = self._asked

        def look() -> None:
            from ..providers.diagnostics import reason_for_code, stream_check
            try:
                code, learned = stream_check(url)
            except Exception as e:  # noqa: BLE001 - the words said already stand
                log.debug("own window: not asked why: %s", type(e).__name__)
                return
            words = reason_for_code(code) if code and code != 200 else ""
            try:
                self._answer.came.emit(asked, words, learned)
            except RuntimeError:        # the window closed meanwhile
                pass
        threading.Thread(target=look, name="own-window-why", daemon=True).start()

    def _reason_came(self, asked: int, words: str, learned: bool) -> None:
        if asked != self._asked or self._closing:
            return
        if learned:                     # its server lets another user agent in
            self.try_again()
        elif words:
            self.say(tr("status_stream_error", msg=words))

    # -- the window -----------------------------------------------------------------------
    def toggle_full_screen(self) -> None:
        if self.isFullScreen():
            self.leave_full_screen()
            return
        self._was_max = self.isMaximized()
        self.player.set_fullscreen_ui(True)
        self.showFullScreen()

    def leave_full_screen(self) -> None:
        if not self.isFullScreen():
            return
        self.player.set_fullscreen_ui(False)
        if self._was_max:
            self.showMaximized()
        else:
            self.showNormal()

    def _menu(self, at: Any) -> None:
        p = self.player
        menu = QMenu(self)
        paused = bool(getattr(p, "_paused", False))
        menu.addAction(tr("btn_play") if paused else tr("btn_pause"), p.toggle_pause)
        menu.addAction(tr("btn_stop"), p.stop_btn.click)
        menu.addAction(tr("tooltip_exit_fullscreen") if self.isFullScreen()
                       else tr("tooltip_fullscreen"), self.toggle_full_screen)
        menu.addSeparator()
        p.populate_options_menu(menu)
        popup_menu_over_video(menu, at)

    def _keys(self) -> None:
        """The person's own keys for what this window does, the app's where
        they chose none; the arrows are the player's."""
        p = self.player
        mine = shortcut_keys.effective(shortcut_keys.from_settings(self.what["settings"]))
        does = {"pause": p.toggle_pause, "fullscreen": self.toggle_full_screen,
                "zap_next": lambda: self.step(1), "zap_prev": lambda: self.step(-1),
                "mute": p.toggle_mute, "stats": p._show_stats,
                "speed_slower": lambda: p.speed_step(-1), "speed_faster": lambda: p.speed_step(1)}
        keys: list[tuple[QKeySequence, Callable[[], object]]] = [
            (QKeySequence(mine[name]), act) for name, act in does.items() if mine.get(name)]
        keys.append((QKeySequence(Qt.Key.Key_Escape), self.leave_full_screen))
        for known in (QKeySequence.StandardKey.Close, QKeySequence.StandardKey.Quit):
            keys += [(seq, self.close) for seq in QKeySequence.keyBindings(known)[:1]]
        keys.append((QKeySequence(Qt.Key.Key_Up), lambda: p._nudge_volume(5)))
        keys.append((QKeySequence(Qt.Key.Key_Down), lambda: p._nudge_volume(-5)))
        for seq, act in keys:
            QShortcut(seq, self).activated.connect(act)

    def keyPressEvent(self, event: Any) -> None:  # noqa: N802 - Qt's name
        """The arrows seek wherever the focus is, held down too."""
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            self.player._on_seek_key_press(event)
        else:
            super().keyPressEvent(event)

    def keyReleaseEvent(self, event: Any) -> None:  # noqa: N802 - Qt's name
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            self.player._on_seek_key_release(event)
        else:
            super().keyReleaseEvent(event)

    def closeEvent(self, event: Any) -> None:  # noqa: N802 - Qt's name
        if not self._closing:
            self.note()
            self._closing = True
            self._again.stop()
            self._notes.stop()
            self.wake.release()
            self.hide()                 # what is let go below may take a moment
            self.player.shutdown()
            clear_buffers()
            QTimer.singleShot(0, QApplication.quit)     # hidden, it was not the last window closed
        super().closeEvent(event)


def clear_buffers() -> None:
    """This window's rewind buffers off the disk, before its process ends."""
    from ..media.dvr_player import dvr_base, dvr_memory
    dvr_store.clear_of(os.getpid(), dvr_base(), dvr_memory())


def main() -> int:
    """The window's own process, from its standard input to its close."""
    for name in ("stdout", "stderr"):           # a Windows build without a console
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115
    configure_logging()
    lines = window_handoff.Lines()
    dvr_store.in_own_window = True
    try:
        what = window_handoff.take(lines.next())
    except (OSError, ValueError) as e:
        log.error("own window: %s", e)
        return 2
    link = window_handoff.Channel() if what.get("wait") else None
    from ..media import players
    if sys.platform == "darwin":
        from ..core.platform_macos import fix_app_name, no_nap, setup_opengl
        no_nap()
        fix_app_name(APP_NAME)
        setup_opengl()
    elif sys.platform == "win32":
        from ..core.platform_windows import setup_opengl
        setup_opengl()
    # Nothing on the command line but the flag, and nothing of it is Qt's.
    app = QApplication(sys.argv[:1])
    from ..core.gcguard import GcGuard
    GcGuard(app)
    sys.setswitchinterval(0.001 if sys.platform == "win32" else 0.0002)     # as app.main
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(ORG)
    app.setApplicationDisplayName(APP_NAME)
    app.setDesktopFileName("dopeiptv")
    settings = what["settings"]
    from . import app_icon
    app_icon.show(app_icon.DEFAULT, theme_icons=False)
    set_language(settings.value("language", "en"))
    from .qt_i18n import apply_qt_language
    apply_qt_language(app)
    app.setLayoutDirection(Qt.LayoutDirection.RightToLeft if is_rtl()
                           else Qt.LayoutDirection.LeftToRight)
    app.setStyle("Fusion")
    apply_theme(settings)
    app.setStyleSheet(build_style())
    players.probe_opengl(app.platformName())
    why = players.embedded_playback_reason()
    if why:
        # Nothing can be shown: the app that opened it says so.
        log.error("own window: no picture here: %s", why)
        return window_handoff.CANNOT_SHOW
    window = OwnWindow(what, link, lines)
    window.show()
    QTimer.singleShot(0, window.wait if link is not None else window.play)
    if sys.platform != "win32":
        import signal
        signal.signal(signal.SIGTERM, lambda *_: QTimer.singleShot(0, window.close))
    code = app.exec()
    clear_buffers()
    # As the app ends (app.main): no teardown of Qt's objects in an order
    # nobody promises - the player is shut down already.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)
