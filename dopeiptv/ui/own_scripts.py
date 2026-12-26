"""The person's scripts and player settings (Settings > Nerd > Scripts and
Player settings), in the window: what happens here is told to the scripts'
engine (core/own_script_run.py), and what they ask for is done with the same
controls as the media keys, the phone remote and TV mode - with the same
questions and guards. Only while Nerd is on.

Everything runs on the window's thread, a slice at a time (the engine keeps
it to about a millisecond); one timer, set to when the engine next has
something to do, and none while it has nothing. How the stream is is looked
at once a second, and only while a script asks.

What a script does is in its own log, in memory alone; the app's log never
says a script's words, names or channels.
"""
from __future__ import annotations

import time
from collections import deque
from datetime import datetime
from typing import Any

from PyQt6 import sip
from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QKeySequence, QShortcut

from ..core import events, own_settings, privacy
from ..core.channel_prefs import same_language
from ..core.log import log
from ..core.own_script import Program, ScriptError, Term, read
from ..core.own_script_run import LOG_LINES, Engine, Trouble, number, shown
from ..core.own_script_store import Script, ScriptStore
from ..core.own_words import say
from .mw_scripts import _player_settings
from .notices import hub_of

#: dopeplayer's word for whose the trouble is (dope-fault).
FAULTS = {1: "line", 2: "server", 3: "stream", 4: "slow", 5: "account"}
_KINDS = {"live": "live", "movie": "movie", "episode": "episode", "file": "local", "radio": "radio"}
LOOK_MS = 1000
#: The id the script being written runs under while it is tried.
TRY = "try"


class Scripts(QObject):
    """The engine's Host, its timers, its keys and its menu items."""

    #: A line in the log, or a script turned off: the page follows.
    changed = pyqtSignal()

    def __init__(self, window: Any) -> None:
        super().__init__(window)
        self._w = window
        self.store = ScriptStore(window.settings)
        self.engine = Engine(self)
        self.log: deque[tuple[datetime, str, str, str]] = deque(maxlen=LOG_LINES)     # when, script, level, words
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._pump)
        self._look = QTimer(self)
        self._look.setInterval(LOOK_MS)
        self._look.timeout.connect(self._look_at_stream)
        self._volume = QTimer(self)
        self._volume.setSingleShot(True)
        self._volume.setInterval(300)
        self._volume.timeout.connect(lambda: self.happened("volume"))
        self._keys: list[QShortcut] = []
        self._items: list[tuple] = []
        self._playing: tuple | None = None          # (kind, key) of what plays
        self._paused = self._weak = False
        self._waits = 0
        self._recordings: events.RecordingWatch | None = None
        self._loaded: dict[str, Script] = {}        # those that run, as they were read
        self._trying = ""
        #: The longest the window's thread was held by a slice, in seconds.
        self.longest = 0.0

    # -- which run -----------------------------------------------------------------

    def load(self) -> None:
        """The scripts that are on, as they are now kept."""
        want: dict[str, tuple[Script, Program]] = {}
        if self._nerd():
            for script in self.store.all():
                if self.store.is_on(script):
                    try:
                        want[script.id] = (script, read(script.code))
                    except ScriptError as e:
                        self._write(script.name, "error", str(e))
        now = self._loaded
        for id in now.keys() - want.keys():
            self.engine.drop(id)
        for id, (script, program) in want.items():
            if now.get(id) != script or id not in self.engine:
                self.engine.put(id, script.name, program)
        self._loaded = {id: script for id, (script, _p) in want.items()}
        self._wire()

    def _nerd(self) -> bool:
        return str(self._w.settings.value("nerd_enabled", "false")).lower() == "true"

    def _wire(self) -> None:
        """The keys, the menu items and the timers the scripts now ask for."""
        for key in self._keys:
            key.setEnabled(False)
            key.deleteLater()
        self._keys = []
        taken = {k for k in self._w.shortcut_keys().values() if k}
        asked = self.engine.handlers("key")
        for name in dict.fromkeys(which for _script, which in asked):
            if name in taken:
                for script, which in asked:
                    if which == name:
                        self.said(script, "error", say(f"{name} används redan av appen, så den tangenten gör inget här.",
                                                       f"{name} is already used by the app, so that key does nothing here."))
                continue
            key = QShortcut(QKeySequence(name), self._w)
            key.setContext(Qt.ShortcutContext.ApplicationShortcut)
            key.activated.connect(lambda which=name: self._pressed(which))
            self._keys.append(key)
        player = getattr(self._w, "player", None)
        if player is not None and isinstance(getattr(player, "extra_options", None), list):
            mine = {id(each) for each in self._items}
            self._items = [(lambda text=text: text, lambda s=script, t=text: self.happened("menu", t, s), "technical")
                           for script, text in self.engine.handlers("menu")]
            player.extra_options[:] = [each for each in player.extra_options if id(each) not in mine] + self._items
        if self.engine.asks_stream:
            self._look.start()
        else:
            self._look.stop()
        self._arm(self.engine.wanted())

    def _pressed(self, which: str) -> None:
        if not self._w._typing():
            self.happened("key", which)

    def close(self) -> None:
        self._timer.stop()
        self._look.stop()
        self._volume.stop()
        for id in [*self._loaded, TRY]:
            self.engine.drop(id)

    def try_(self, name: str, program: Program, at: int) -> None:
        """One part of a script being written, now, whether it is on or not."""
        self.engine.test(TRY, name, program, at)
        self._trying = name
        self._arm(0)
        if program.asks_stream:
            self._look.start()

    # -- the engine's turns ------------------------------------------------------------

    def happened(self, event: str, which: str | None = None, only: str | None = None) -> None:
        if self.engine.event(event, which, only):
            self._arm(0)

    def _arm(self, wait: float | None) -> None:
        if wait is None:
            self._timer.stop()
        else:
            self._timer.start(min(int(wait * 1000) + 1, 3_600_000))

    def _pump(self) -> None:
        if sip.isdeleted(self._w):
            return
        begun = time.perf_counter()
        try:
            wait = self.engine.pump()
        except Exception:
            # Ours, not the script's: said, and the scripts rest.
            log.warning("scripts: a turn went wrong", exc_info=True)
            wait = 1.0
        self.longest = max(self.longest, time.perf_counter() - begun)
        if not self._timer.isActive() or wait is None:
            self._arm(wait)

    # -- what plays ----------------------------------------------------------------------

    def started(self, key: Any, title: str, kind: str) -> None:
        ident = (kind, str(key) if key is not None else title)
        if ident == self._playing:
            return                      # a reconnect: the same playback
        self._playing, self._paused, self._weak, self._waits = ident, False, False, 0
        self.happened("playing")
        if kind == "live":
            self.happened("channel")

    def paused(self, on: bool) -> None:
        if self._playing is not None and on != self._paused:
            self._paused = on
            self.happened("paused" if on else "resumed")

    def over(self, event: str) -> None:
        if self._playing is not None:
            self._playing, self._weak, self._waits = None, False, 0
            self.happened(event)

    def volume_moved(self) -> None:
        self._volume.start()

    def recordings(self, jobs: list[dict]) -> bool:
        """The jobs changed. Whether to look again in a moment."""
        if self._recordings is None:
            self._recordings = events.RecordingWatch(jobs)
        for event, _fields in self._recordings.update(jobs):
            self.happened({"recording_started": "rec_started", "recording_finished": "rec_finished",
                           "recording_failed": "rec_failed"}[event])
        return self._recordings.pending

    def _core(self) -> Any:
        player = getattr(self._w, "player", None)
        return player.video.mpv if player is not None else None

    def _waiting(self) -> bool:
        core = self._core()
        try:
            return bool(core is not None and self._playing and not self._paused and core["paused-for-cache"])
        except Exception:
            return False

    def _look_at_stream(self) -> None:
        """Weak: the picture waited at two looks in a row; back: not at two."""
        waits = self._waiting()
        if waits == self._weak or self._playing is None:
            self._waits = 0
            return
        self._waits += 1
        if self._waits >= 2:
            self._weak, self._waits = waits, 0
            self.happened("weak" if waits else "back")

    # -- the engine's Host: values ---------------------------------------------------------

    def value(self, name: str) -> Any:
        w = self._w
        last = (getattr(w, "_last_playback", None) or {}) if self._playing else {}
        player = getattr(w, "player", None)
        if name in ("channel", "programme", "title", "source"):
            if not self._playing or privacy.playing_private() or privacy.private():
                return ""
            what = w._events_what(str(last.get("title") or ""), last.get("item"), str(last.get("kind") or ""), False)
            return str(what.get(name) or "")
        if name == "kind":
            kind = own_settings.kind_of(str(last.get("kind") or ""))
            return Term(_KINDS[kind]) if kind in _KINDS else ""
        if name == "volume":
            return float(player.vol.value()) if player is not None else 0.0
        if name in ("position", "length"):
            core = self._core() if self._playing else None
            if core is None or (name == "length" and last.get("kind") == "live"):
                return 0.0
            return float(int(core["time-pos" if name == "position" else "duration"] or 0))
        if name == "fault":
            fault = FAULTS.get(int(self._core()["dope-fault"] or 0)) if self._waiting() else None
            return Term(fault) if fault else ""
        if name == "playing":
            return self._playing is not None and not self._paused
        if name == "paused":
            return self._playing is not None and self._paused
        if name == "private":
            return privacy.private()
        if name == "fullscreen":
            return bool(getattr(w, "_player_fs", False) or getattr(w, "_tv_on", False))
        if name == "tv":
            return bool(getattr(w, "_tv_on", False))
        if name == "recording":
            return any(j.get("status") == "recording" for j in w.rec.jobs)
        return ""

    # -- the engine's Host: commands --------------------------------------------------------

    def do(self, command: str, given: tuple[Any, ...]) -> str | None:
        if getattr(self._w, "_profile_locked", lambda: False)():
            return say("Vem som tittar är inte valt än.", "Who is watching is not chosen yet.")
        try:
            return getattr(self, f"_do_{command}")(*given)
        except (_No, Trouble) as e:
            return str(e)
        except Exception:
            log.warning("scripts: %s went wrong", command, exc_info=True)
            return say("Det gick inte.", "It did not work.")

    def _player(self) -> Any:
        player = getattr(self._w, "player", None)
        if player is None or not getattr(player, "current_url", None):
            raise _No(say("Inget spelas.", "Nothing plays."))
        return player

    def _do_show(self, what: Any) -> None:
        text, w = " ".join(shown(what).split())[:200], self._w
        player = getattr(w, "player", None)
        if not text:
            return
        ms = 2500 + 50 * len(text)
        if getattr(w, "_tv_on", False):
            w._tv_say(text, ms)
        elif player is not None and player.isVisible() and getattr(player, "current_url", None):
            player.show_number_entry(text, ms)
        else:
            w._show_toast(text, ms)

    def _do_channel(self, what: Any) -> None:
        self._w._start_channel_skip("a script")
        name = shown(what).strip()
        if not name:
            raise _No(say("Kanalen har inget namn.", "The channel has no name."))
        if isinstance(what, float) and what % 1 == 0 and 0 < what < 100_000:
            self._w._play_channel_number(int(what))
        else:
            self._w._play_channel_named(name)

    def _do_step(self, way: int) -> None:
        if not self._w._play_channel_step(way):
            raise _No(say("Ingen kanal spelas.", "No channel plays."))

    def _do_last(self) -> None:
        if not getattr(self._w, "_prev_live_item", None):
            raise _No(say("Det finns ingen kanal att gå tillbaka till.", "There is no channel to go back to."))
        self._w._last_channel()

    def _do_volume(self, to: Any) -> None:
        player = getattr(self._w, "player", None)
        if player is not None:
            player.vol.setValue(int(max(0, min(player.vol.maximum(), number(to)))))

    def _do_louder(self, way: int, by: Any) -> None:
        self._do_volume(self.value("volume") + way * number(by))

    def _do_mute(self, on: bool) -> None:
        player = getattr(self._w, "player", None)
        if player is not None and bool(getattr(player, "_muted", False)) != on:
            player.toggle_mute()

    def _do_audio(self, what: Any) -> None:
        self._player()._pick_track("aid", self._track("audio", what))

    def _do_text(self, what: Any) -> None:
        self._player()._pick_track("sid", self._track("sub", what) if what != "" else "no")

    def _track(self, kind: str, what: Any) -> Any:
        """The track that *what* means: its number in the list, a language,
        or a part of its name."""
        tracks = self._w._tv_tracks(kind)
        if isinstance(what, float):
            found = tracks[int(what) - 1] if 1 <= what <= len(tracks) else None
        else:
            name = shown(what).strip().casefold()
            found = next((t for t in tracks if same_language(t.get("lang"), [name])), None) \
                or next((t for t in tracks if name and name in self._w._tv_track_name(t).casefold()), None)
        if found is None:
            raise _No(say(f'Det finns inget spår som heter "{shown(what)[:40]}" här.', f'There is no track called "{shown(what)[:40]}" here.'))
        return found.get("id")

    def _do_pause(self) -> None:
        self._player()
        self._w._remote_media("pause")

    def _do_play(self) -> None:
        self._w._remote_media("play")

    def _do_stop(self) -> None:
        self._w._remote_media("stop")

    def _do_seek(self, mult: int, by: Any) -> None:
        self._player()
        self._w._remote_media("seek", mult * number(by))

    def _do_fullscreen(self, on: bool) -> None:
        self._player()
        if on != self.value("fullscreen") and not getattr(self._w, "_tv_on", False):
            self._w._toggle_player_fullscreen()

    def _do_tv(self, on: bool) -> None:
        self._w.tv_command("tv", "on" if on else "off")

    def _do_record(self, minutes: Any) -> None:
        minutes = number(minutes)
        if not 1 <= minutes <= 720:
            raise _No(say("En inspelning är 1 till 720 minuter.", "A recording is 1 to 720 minutes."))
        item = self._w._phone_rec_item()
        if item is None:
            raise _No(say("Ingen kanal spelas som går att spela in.", "No channel plays that can be recorded."))
        if self._w._tv_rec_job() is not None:
            raise _No(say("Det spelas redan in.", "It is being recorded already."))
        # The player's own stream: the usual checks, and no second connection.
        self._w._record_now(item, int(minutes))

    def _do_record_stop(self) -> None:
        job = self._w._tv_rec_job()
        if job is None:
            raise _No(say("Inget spelas in.", "Nothing is being recorded."))
        if job.get("server"):
            self._w._rnow_stop(str(job.get("id")))
        else:
            self._w.rec.cancel(job["id"])

    def _do_sleep(self, minutes: Any) -> None:
        minutes = number(minutes)
        if not 0 <= minutes <= 1440:
            raise _No(say("Det går att somna inom ett dygn.", "Sleep comes within a day."))
        self._player()._start_sleep_timer(int(minutes))

    def _do_setting(self, name: str, what: Any) -> None:
        if isinstance(what, bool):
            what = "yes" if what else "no"
        try:
            self._ours().script(*own_settings.checked(name, shown(what)))
        except ValueError as e:
            raise _No(str(e)) from None

    def _do_setting_reset(self, name: str) -> None:
        self._ours().script(name, None)

    @staticmethod
    def _ours() -> Any:
        ours = _player_settings()
        if ours is None:
            raise _No(say("Spelaren finns inte.", "The player is not here."))
        return ours

    # -- the engine's Host: its words ----------------------------------------------------------

    def _write(self, name: str, level: str, text: str) -> None:
        self.log.append((datetime.now(), name, level, text))
        self.changed.emit()

    def _name(self, id: str) -> str:
        if id == TRY:
            return self._trying
        script = self.store.get(id)
        return script.name if script is not None else ""

    def said(self, script: str, level: str, text: str) -> None:
        self._write(self._name(script), level, text)

    def stopped(self, script: str, why: str) -> None:
        name = self._name(script)
        log.info("scripts: one was turned off by its limits")
        if script != TRY:
            self.store.turn(script, False)
            self._loaded.pop(script, None)
            hub_of(self._w).post(why, title=say(f'Skriptet "{name}" stängdes av', f'The script "{name}" was turned off'), level="error")
        # Not here and now: the engine is in the middle of its turn.
        QTimer.singleShot(0, self._wire)
        self.changed.emit()


class _No(Exception):
    """Why a command was not done, in words."""
