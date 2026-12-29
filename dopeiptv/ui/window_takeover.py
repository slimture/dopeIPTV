"""What the app plays goes on in a window of its own, where it is.

The window is started and gets itself ready while the app plays on. Then the
app lets go: the channel's rewind buffer is handed over (the same files under
a second name), the player stops, and only when the provider's connection is
really closed is the window told where to go on - the provider never sees
two. The app's own copy of the buffer is kept until the window shows a
picture; should it not, the app plays on where it was.

Where something else in the app goes on reading the channel - a recording,
a cast, the home server - its connection stays, and the window reads the
channel from the app's buffer for as long as the app runs.
"""
from __future__ import annotations

import json
import threading
import time
from functools import partial
from typing import Any

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from ..core.log import log
from ..i18n import tr
from . import mw_title_drop

#: The most a window may take to be ready, and then to show a picture; and
#: the most the provider's connection may take to close.
READY_S = 30.0
PLAY_S = 45.0
CLOSE_S = 6.0


class TakeOver(QObject):
    heard = pyqtSignal(str)             # the window's word, from the thread that reads it

    def __init__(self, window: Any, url: str, kind: str, key: Any, item: Any) -> None:
        super().__init__(window)
        self._w = window
        self._url, self._kind, self._key, self._item = url, kind, key, item
        self._proc: Any = None
        self._out: Any = None
        self._session: Any = None
        self._who = ""
        self._was: dict[str, Any] = {}      # what played, and how
        self._stopped = False               # the app's own playback ended for it
        self._over = False
        self._gone = threading.Event()      # the player let go of its own stream
        self._limit = QTimer(self)
        self._limit.setSingleShot(True)
        self._limit.timeout.connect(partial(self._hear, "late"))
        self.heard.connect(self._hear)

    def begin(self, proc: Any, out: Any) -> None:
        before = getattr(self._w, "_ow_taking", None)
        if before is not None:
            before._fail("another window was asked for")
        self._w._ow_taking = self
        self._proc, self._out = proc, out
        self._limit.start(int(READY_S * 1000))

        def listen() -> None:
            word = ""
            try:
                for line in proc.stdout:
                    word = str(json.loads(line).get("say") or "")
                    self.heard.emit(word)
            except (OSError, ValueError, AttributeError, RuntimeError):
                pass
            if word not in ("playing", "failed"):
                try:
                    self.heard.emit("gone")
                except RuntimeError:            # the app's window closed
                    pass
        threading.Thread(target=listen, name="own-window-answer", daemon=True).start()

    def _hear(self, word: str) -> None:
        if self._over:
            return
        if word == "ready" and not self._stopped:
            if not self._w._ow_same(self._kind, self._key):
                self._fail("something else plays in the app by now")
                return
            self._limit.start(int((CLOSE_S + PLAY_S) * 1000))
            self._let_go()
        elif word == "playing":
            self._done()
        elif word in ("failed", "gone", "late"):
            self._fail({"failed": "it could not play there", "gone": "its process ended",
                        "late": "it did not answer in time"}[word])

    # -- the app lets go ------------------------------------------------------------------
    def _let_go(self) -> None:
        w, p = self._w, self._w.player
        m = p.video.mpv
        go: dict[str, Any] = {"paused": bool(getattr(p, "_paused", False)), "speed": p.speed(),
                              "muted": bool(getattr(p, "_muted", False))}
        go.update(self._tracks(m))
        archive = bool(getattr(w, "_playing_catchup", False))
        last = dict(getattr(w, "_last_playback", None) or {})
        self._was = {**go, "last": last, "archive": archive, "place": p.dvr_place(),
                     "at": p.position_or_start(), "segment": getattr(w, "_ts_segment_start", None)}
        if archive:
            go.update(url=p.current_url, live=False, own_buffer=False, live_url=self._url,
                      start=self._was["at"])
        elif self._kind == "live":
            go["place"] = self._was["place"]
            self._buffer(go)
        else:
            go["start"] = self._was["at"]
        relay = getattr(p.video, "_end_files", None)
        if self._session is None and relay is not None and p.current_url and m is not None:
            relay.let_go = [*relay.let_go, self._gone.set]
        else:
            self._gone.set()
        self._stopped = True
        log.info("own window: takes over what plays here")
        if self._who:
            # The buffer goes on for the window over its one connection: what
            # is recorded from it goes on too, "until stopped" as well.
            w._rec_goes_on(w.rec.keep_inplayer())
        w._rec_let_go()
        p.stop_btn.click()
        self._send(go, time.monotonic() + CLOSE_S)

    def _tracks(self, m: Any) -> dict[str, Any]:
        """The sound and subtitles shown now, by their numbers - a subtitle
        that is a file of its own goes with the title's (``_ow_tracks``)."""
        out: dict[str, Any] = {}
        try:
            for t in m.track_list or []:
                if t.get("selected") and t.get("type") == "audio" and not t.get("external"):
                    out["aid"] = t.get("id")
                if t.get("selected") and t.get("type") == "sub" and not t.get("external") \
                        and m["sub-visibility"] in (True, "yes"):
                    out["sid"] = t.get("id")
            if "sid" not in out and self._kind != "live" \
                    and not any(t.get("selected") and t.get("external") for t in m.track_list or []):
                out["sid"] = "no"
        except Exception as e:  # noqa: BLE001 - the kept choices, then
            log.debug("own window: the tracks not read: %s", e)
        return out

    def _buffer(self, go: dict[str, Any]) -> None:
        """The channel's rewind buffer into the window's folder."""
        p, session = self._w.player, self._w.player._dvr
        if session is None:
            return
        shared = session.recording or session.held
        if shared:
            # Something else reads it: its connection stays, and is the one.
            self._who = f"window {self._proc.pid}"
            session.hold(self._who)
            go["feed"] = session.live_url()
        got = p.dvr_hand_out(self._proc.pid)
        self._session = session
        if got is not None:
            kept = got[1]
            go["buffer"] = {"folder": kept.root.name, "origin": kept.origin,
                            "memory": session.memory_cap is not None, "segments": kept.segments}

    def _send(self, go: dict[str, Any], until: float) -> None:
        """Told where to go on, once the connection here is closed."""
        if self._over:
            return
        s = self._session
        closed = self._gone.is_set() and (s is None or s.closed or bool(self._who) or s.let_go_of)
        if not closed and time.monotonic() < until:
            QTimer.singleShot(20, partial(self._send, go, until))
            return
        if not closed:
            log.warning("own window: the connection here did not close in time")
        from ..core import window_handoff
        self._out.put(window_handoff.line(go))

    # -- how it went ----------------------------------------------------------------------
    def _end(self) -> bool:
        if self._over:
            return False
        self._over = True
        self._limit.stop()
        if getattr(self._w, "_ow_taking", None) is self:
            self._w._ow_taking = None
        return True

    def _done(self) -> None:
        if not self._end():
            return
        log.info("own window: it plays there now")
        pool, s = self._w.player._dvr_pool, self._session
        if s is not None and pool is not None:
            if self._who:
                self._hold_while(pool, s)
                return
            pool.drop(s)
        self.deleteLater()

    def _hold_while(self, pool: Any, s: Any) -> None:
        """The channel read here goes on for the window as long as it lives."""
        clock = QTimer(self)

        def look() -> None:
            if self._proc.poll() is not None or s.closed:
                clock.stop()
                pool.let_go(s, self._who)
                self.deleteLater()
        clock.timeout.connect(look)
        clock.start(1000)

    def _fail(self, why: str) -> None:
        """The window goes, and the app plays on where it was."""
        if not self._end():
            return
        log.warning("own window: not taken over - %s", why)
        from ..media import players
        players.forget_window(self._proc)
        if self._proc.poll() is None:
            self._proc.terminate()
        self._back(time.monotonic() + 5.0)

    def _back(self, until: float) -> None:
        w = self._w
        if self._proc.poll() is None:
            if time.monotonic() < until:
                QTimer.singleShot(50, partial(self._back, until))
                return
            self._proc.kill()
        w._ow_ended(self._proc.pid)
        w._show_toast(tr("own_window_failed"), 8000)
        s, pool = self._session, w.player._dvr_pool
        if self._stopped and getattr(w, "_playing_key", None) is None:
            self._resume()
        elif s is not None and pool is not None and not self._who:
            pool.drop(s)
        if s is not None and pool is not None and self._who:
            pool.let_go(s, self._who)
        self.deleteLater()

    def _resume(self) -> None:
        w, was, p = self._w, self._was, self._w.player
        last = was["last"]
        if was["archive"] and was["segment"] and isinstance(last.get("item"), dict):
            w._play_timeshift(last["item"], back_min=(time.time() - was["segment"] - was["at"]) / 60)
            return
        if self._kind == "live":
            p.dvr_go_on(f"live:{self._key}", was["place"])
        else:
            w._sp_start_once = (last["key"], was["at"])
            if last.get("kind") in mw_title_drop.KINDS:
                # What stopped the window may stop the app's first try too:
                # it goes on trying, from the same place.
                w._title_drop = mw_title_drop.Drop(last["key"], last["kind"], was["at"],
                                                   time.monotonic())
        paused, speed = was["paused"], was["speed"]

        def as_it_was(_s: Any = None) -> None:
            p.first_frame.disconnect(as_it_was)
            if str(getattr(w, "_playing_key", None)) != str(self._key):
                return
            p.set_speed(speed)
            if paused and not p._paused:
                p.toggle_pause()
        if paused or speed != 1.0:
            p.first_frame.connect(as_it_was)
        w._resume_last()
