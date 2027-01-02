"""A window of its own beside the app: what it goes on from, and what it
sends back.

``media/players.launch_window`` opens it. Here is what the app knows of the
stream and the window needs: the channel or title it is, where it starts,
its tracks and its channel's own settings (``_ow_made``). What the app plays
itself is taken over (ui/window_takeover.py) - one connection, where it was.
Where a film got to in the window comes back as a note (core/window_notes.py)
and is kept as the app keeps its own (``_ow_collect``): while the window
plays, as it ends, and at the next start if the app was closed first.
"""
from __future__ import annotations

import secrets
import time
from typing import Any

from ..core import privacy
from ..core.log import log
from . import playing_source
from .mw_own_window_list import _OwnWindowListMixin

_GROUP = {"live": "live", "movie": "vod", "vod": "vod", "episode": "episode", "recording": "rec",
          "local": "local", "podcast": "podcast", "radio": "radio", "web": "web"}
#: Seconds between two looks at the windows' notes.
LOOK_S = 5.0


class _OwnWindowMixin(_OwnWindowListMixin):
    _ow_looked = 0.0
    _ow_taking: Any = None              # the take-over under way

    def _ow_same(self, kind: str, key: Any) -> bool:
        """Whether that is what the app's player plays now - of the source in
        use, whose rows a window is opened from: its number is another's title
        in the source what plays came from (playing_source)."""
        p = getattr(self, "player", None)
        if kind in ("live", "movie", "episode") and playing_source.of(
                self, (getattr(self, "_last_playback", None) or {}).get("item")) is not None:
            return False
        return bool(p is not None and getattr(p, "current_url", None) and key is not None
                    and kind in _GROUP and str(key) == str(getattr(self, "_playing_key", None))
                    and getattr(self, "_playing_group", None) == _GROUP[kind])

    def _ow_ask(self, kind: str, key: Any, item: Any = None) -> float | None:
        """Where the window starts, in seconds: asked as the app asks before
        it plays a title begun - and whether what plays here is to stop. None:
        the person thought better of it. What plays here already is taken
        over where it is, with no question."""
        if self._ow_same(kind, key):
            return 0.0
        at: float | None = 0.0
        if kind == "podcast":
            at = self._podcasts().position(str(key))
        elif kind in self._RESUMABLE:
            at = self._resume_offset(key, kind, item)
        if at is None or (kind not in ("local", "recording", "podcast", "radio", "web")
                          and not self._confirm_external_while_playing()):
            return None
        return at

    # -- what a window is told ------------------------------------------------------------
    def _ow_made(self, url: str, kind: str, key: Any, item: Any, at: float | None,
                 ctx: Any = None) -> tuple[dict[str, Any], Any, Any]:
        """(what the window is told beside the stream; the take-over when it
        is what plays here, else None; what gives the list it steps through,
        when that has to be asked for first - else None)."""
        same = self._ow_same(kind, key)
        lp = (getattr(self, "_last_playback", None) or {}) if same else {}
        item = lp.get("item") or item
        ctx = lp.get("series_ctx") or ctx or (self.series_ctx if kind == "episode" else None)
        source = self._conn_source()
        private = privacy.playback_private(kind, key)
        more: dict[str, Any] = {
            "private": private, "start": at or 0.0, "buffer_key": f"{kind}:{key}" if key else None,
            "rewind": kind in ("", "live"),
            "sound_kind": "radio" if kind in ("radio", "podcast") else "tv",
            "own_buffer": bool(kind == "live" and key and lp.get("own_buffer", True))}
        prefs: list[str] = []
        if kind == "live":
            try:
                more["chan"] = self._chanprefs_key(key, item)
            except Exception:           # noqa: BLE001 - the app's settings, then
                log.debug("own window: which channel", exc_info=True)
        elif kind in self._RESUMABLE:
            prefs = self._ow_tracks(more, kind, key, ctx, source)
        if (kind == "podcast" or kind in self._RESUMABLE) and key and not private:
            more["note"] = self._ow_wait_for_all([self._ow_about(kind, key, item, ctx, source, prefs)])[0]
        more["queue"], later = self._ow_list(kind, key, item, ctx, source, private, same)
        taking = None
        if same:
            from .window_takeover import TakeOver
            more["wait"] = True
            taking = TakeOver(self, url, kind, key, item)
        return more, taking, later

    def _ow_tracks(self, more: dict[str, Any], kind: str, key: Any, ctx: Any, source: str) -> list[str]:
        """The tracks and subtitles kept for the title; where its choices are kept."""
        from .mw_subtitles import title_preference, title_preference_key
        names = [title_preference_key(self, kind, key, source)]
        if kind == "episode" and (ctx or {}).get("series_id") is not None:
            names.append(title_preference_key(self, "series", ctx["series_id"], source))
        kept = self._track_prefs()
        pref = title_preference(self, kept, kind, key, source)
        if not isinstance(pref, dict):
            pref = next((kept[n] for n in names[1:] if isinstance(kept.get(n), dict)), {})
        more["aid"], more["sid"] = pref.get("aid"), pref.get("sid")
        path = title_preference(self, self._subtitle_memory(), kind, key, source)
        more["sub_files"] = [str(path)] if path else []
        return names

    @staticmethod
    def _ow_about(kind: str, key: Any, item: Any, ctx: Any, source: str, prefs: list[str]) -> dict[str, Any]:
        from ..services.resume import kept_of
        return {"kind": kind, "key": key, "source": source, "prefs": prefs,
                **kept_of(item, ctx if kind == "episode" else None)}

    def _ow_wait_for_all(self, about: list[dict[str, Any]]) -> list[str]:
        """The window's notes awaited, one for each: what they are about is
        kept here, with the resume points."""
        from ..core import profiles
        from ..core.window_notes import Waiting
        new: dict[str, dict[str, Any] | None] = {secrets.token_hex(8): {
            **what, "profile": profiles.active_id(), "at": int(time.time())} for what in about}
        Waiting(self._resume_settings).put_all(new)
        return list(new)

    def _ow_started(self, told: dict[str, Any], pid: int | None) -> None:
        """Which process the window *told* that is; None: none was started."""
        from ..core.window_notes import Waiting
        queue = told.get("queue") or {}
        idents = {told.get("note"), queue.get("note"), *(i.get("note") for i in queue.get("items") or ())}
        waiting = Waiting(self._resume_settings)
        about = waiting.all()
        waiting.put_all({i: {**about[i], "pid": pid} if pid else None for i in idents if i in about})

    # -- what comes back ------------------------------------------------------------------
    def _ow_tick(self) -> None:
        """While windows are open (media/players' clock)."""
        if time.monotonic() - self._ow_looked >= LOOK_S:
            self._ow_collect()

    def _ow_ended(self, pid: int) -> None:
        """That window's process is gone: its last note, and what a crash
        left of its rewind buffer."""
        import threading

        from ..core.dvr_store import clear_of
        from ..media.dvr_player import dvr_base, dvr_memory
        threading.Thread(target=clear_of, args=(pid, dvr_base(), dvr_memory()),
                         name="own-window-buffer", daemon=True).start()
        self._ow_collect()

    def _ow_collect(self) -> None:
        """Every window's note kept as the app keeps where its own player
        is. One whose process is gone is done with - but for what waits on
        its source or profile being the one in use."""
        self._ow_looked = time.monotonic()
        if privacy.private():
            return                      # kept once private viewing ends
        from ..core.dvr_store import process_gone
        from ..core.window_notes import Waiting, read
        waiting = Waiting(self._resume_settings)
        about, notes = waiting.all(), read()
        if not about and not notes:
            return
        done: dict[str, dict[str, Any] | None] = {}
        for ident, what in about.items():
            pid, path, note = notes.pop(ident, (int(what.get("pid") or 0), None, {}))
            over = bool(what.get("pid")) and process_gone(pid)
            new, left = note.get("ts") != what.get("seen"), False
            if note and (new or over):
                try:
                    left = self._ow_keep(what, note, new, over)
                except Exception:       # noqa: BLE001 - one note never stops the others
                    log.warning("own window: where it was could not be kept", exc_info=True)
                if new:
                    done[ident] = {**what, "seen": note.get("ts")}
            if over and not left:
                done[ident] = None
                if path is not None:
                    path.unlink(missing_ok=True)
        waiting.put_all(done)
        for pid, path, _note in notes.values():         # nobody's
            if process_gone(pid):
                path.unlink(missing_ok=True)

    def _ow_keep(self, what: dict[str, Any], note: dict[str, Any], new: bool, over: bool) -> bool:
        """One note kept. True: not all of it yet - a watched mark, or a
        podcast's place, is put where the profile and source in use are."""
        from ..core import profiles
        from ..core.window_notes import number
        kind, key, source = str(what.get("kind")), what.get("key"), str(what.get("source") or "")
        pos, dur, far = (number(note.get(k)) for k in ("pos", "dur", "far"))
        mine = str(what.get("profile") or "") == str(profiles.active_id() or "")
        here = mine and source == self._conn_source()
        if kind == "zap":
            if here:
                self._ow_zapped(what, note)
            return over and not here
        if what.get("listed") and here:
            # Stepped to in the window: into History, as one played here.
            what["listed"] = False
            self._ow_listed(kind, key, what.get("item") or {}, what.get("ctx"))
        if kind == "podcast":
            if not mine:
                return over
            if new:
                self._podcasts().record(str(key), pos, dur)
            return False
        store = self._server_resume_store(str(what.get("profile") or ""), source)
        # Not over where it was watched later, in the app itself.
        if dur > 0 and new and store.saved_at(key, kind) <= number(note.get("ts")) + 1:
            store.record(_GROUP.get(kind, ""), key, pos, dur, item=what.get("item"),
                         series_ctx=what.get("ctx"))
            if mine:
                self._ow_keep_tracks(what.get("prefs"), note.get("tracks"))
        if not over:
            return False
        if here and dur > 0:
            self._ow_tell_server(kind, key, what.get("item") or {}, pos, dur)
        if far < self._AUTO_WATCHED_PCT or kind == "local":
            return False
        if not here:
            return True
        if kind == "recording":
            getattr(self, "_rec_auto_watched", lambda _k: None)(key)
        elif kind == "movie":
            # Nothing told the person's watch accounts while it played there.
            self._mark_movie_watched(what.get("item") or {}, push_to_trakt=True)
        else:
            saved, self.series_ctx = self.series_ctx, what.get("ctx") or self.series_ctx
            try:
                self._mark_episode_watched(what.get("item") or {}, push_to_trakt=True)
            finally:
                self.series_ctx = saved
        return False

    def _ow_tell_server(self, kind: str, key: Any, item: dict[str, Any], pos: float, dur: float) -> None:
        """A media server's own title: where it stopped, as after a play here."""
        client = getattr(self, "_ms_client", lambda: None)()
        target = client.report_target(key, kind, item, str(item.get("_url") or "")) if client is not None else None
        if target is not None:
            client.report("stop", target, pos, dur)

    def _ow_keep_tracks(self, names: Any, tracks: Any) -> None:
        """The tracks chosen in the window, kept for the title and its series
        as ``_on_track_selected`` keeps them."""
        import json
        chosen = {k: v for k, v in (tracks or {}).items()
                  if k in ("aid", "sid") and isinstance(v, (int, str))} if isinstance(tracks, dict) else {}
        prefs = self._track_prefs()
        if not chosen or not names or all(
                {**(prefs.get(n) or {}), **chosen} == prefs.get(n) for n in names):
            return
        for n in names:
            prefs[n] = {**(prefs.pop(n, None) or {}), **chosen}
        while len(prefs) > self._TRACK_PREFS_MAX:
            prefs.pop(next(iter(prefs)))
        self.settings.setValue("track_prefs", json.dumps(prefs))
