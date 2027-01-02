"""What a window of its own steps through: ◀ ▶, the next-episode card and
an episode's end lead somewhere there too, as in the app's player.

The window gets the list with what it plays - the channels around it, or its
series' episodes, each with its address, tracks and where it got to - and so
steps with no app left to ask. Where the list has to be asked of the source
first it follows on a line of its own (``later``). A portal, or a server
that makes an address for each play, has none to give beforehand: no steps.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from functools import partial
from typing import Any

from PyQt6.QtCore import QTimer

from ..core.log import log
from ..core.workers import run_async

#: Channels on either side, and episodes before and after: a window lives an
#: evening, and every address is one more to hand over.
CHANNELS = 150
EPISODES = (5, 25)
HISTORY_AGAIN_MS = 3000         # before the source's list is asked for once more
Give = Callable[[dict[str, Any] | None], None]


class _OwnWindowListMixin:
    def _ow_list(self, kind: str, key: Any, item: Any, ctx: Any, source: str, private: bool,
                 same: bool) -> tuple[dict[str, Any] | None, Callable[[Give], None] | None]:
        """(the list, or what gives it later) - neither: nothing to step to."""
        try:
            if kind == "live":
                return self._ow_channels(key, item, source, private)
            if kind == "episode":
                return self._ow_episodes(key, ctx, source, private, same)
            if kind == "local":
                return self._ow_files(key, item, source, private, same), None
        except Exception:               # noqa: BLE001 - it plays what was asked for all the same
            log.warning("own window: no list to step through", exc_info=True)
        return None, None

    # -- channels -------------------------------------------------------------------------
    def _ow_channels(self, key: Any, item: Any, source: str, private: bool) -> Any:
        """As channel up and down go (mw_commands._play_channel_step): the
        list on screen when it holds the channel, else the whole source."""
        cur = (item or {}).get("stream_id") if isinstance(item, dict) else None
        if cur is None or self._link_waits(lambda: self._ow_channel_url(item)) is not None:
            return None, None
        if self.mode in ("live", "fav") and not self.series_ctx:
            shown = [it for it in map(self.list_model.item_at, range(self.list_model.rowCount()))
                     if it and not it.get("_header") and it.get("stream_id") is not None]
            if any(str(it["stream_id"]) == str(cur) for it in shown):
                return self._ow_channel_list(shown, cur, source, private), None
        from .mw_commands import _rows_job
        client = self.client

        def later(give: Give) -> None:
            def came(rows: Any) -> None:
                give(self._ow_channel_list(self._chno_rows(list(rows or [])), cur, source, private)
                     if client is self.client else None)
            run_async(self.pool, _rows_job(self, client), came, lambda _e=None: give(None))
        return None, later

    def _ow_channel_url(self, it: Any) -> str:
        return self._live_stream_address(it.get("stream_id"), self.settings.value("stream_format", "ts"))

    def _ow_channel_list(self, rows: list[Any], cur: Any, source: str, private: bool) -> dict[str, Any] | None:
        from ..core import stream_extras
        at = next((i for i, r in enumerate(rows) if str(r.get("stream_id")) == str(cur)), None)
        if at is None or len(rows) < 2:
            return None
        whole = len(rows) <= 2 * CHANNELS + 1
        near = rows if whole else rows[max(0, at - CHANNELS):at + CHANNELS + 1]
        items, keys, here = [], [], 0
        owns: list[str] = []
        for r in near:
            mine = str(r.get("stream_id")) == str(cur)
            url = self._ow_channel_url(r)
            told = stream_extras.of(url) if url else None
            if not mine and (not url or not self._kids_ok("live", r) or (
                    told is not None and (told.protected or stream_extras.needs_license(url)))):
                continue                # not one that opens with nothing asked first
            if mine:
                here = len(items)
            key = self._item_key(r)
            keys.append(key)
            items.append({"url": url, "title": r.get("name") or "dopeIPTV", "buffer_key": f"live:{key}",
                          "chan": self._chanprefs_key(key, r), "own": self._ow_own(owns, "live", r, url)})
        if len(items) < 2:
            return None
        return {"kind": "channel", "at": here, "round": whole, "items": items, "owns": owns,
                "note": None if private else self._ow_wait_for_all(
                    [{"kind": "zap", "keys": keys, "source": source}])[0]}

    # -- episodes -------------------------------------------------------------------------
    def _ow_episodes(self, key: Any, ctx: Any, source: str, private: bool, same: bool) -> Any:
        last = {"kind": "episode", "key": key, "series_ctx": ctx, "ep_queue": [], "ep_index": -1}
        if same:
            last.update({k: v for k, v in (self._last_playback or {}).items() if k in last})
        if last["ep_index"] >= 0:
            return self._ow_episode_list(last, source, private), None
        from .mw_series_page import CACHE_SECS
        sid, client = (ctx or {}).get("series_id"), self.client
        if sid is None or not callable(getattr(client, "series_info", None)):
            return None, None
        hit = (getattr(self, "_sp_cache", None) or {}).get((id(client), str(sid)))
        if hit is not None and time.monotonic() - hit[0] < CACHE_SECS:
            return (self._ow_episode_list(last, source, private)
                    if self._ep_queue_take(last, hit[1]) else None), None

        def later(give: Give) -> None:
            def came(info: Any) -> None:
                give(self._ow_episode_list(last, source, private)
                     if client is self.client and self._ep_queue_take(last, info) else None)
            run_async(self.pool, partial(client.series_info, sid), came, lambda _e=None: give(None))
        return None, later

    def _ow_episode_list(self, last: dict[str, Any], source: str, private: bool) -> dict[str, Any] | None:
        queue, at, ctx = last["ep_queue"], last["ep_index"], last["series_ctx"]
        first = max(0, at - EPISODES[0])
        saved, self.series_ctx = self.series_ctx, ctx or self.series_ctx
        try:
            def url_of(ep: Any) -> str:
                return self.client.episode_url(ep.get("id"), ep.get("container_extension")) or ""
            # Every one of them, not the one that plays alone: its link is in.
            if any(self._link_waits(lambda ep=ep: url_of(ep)) is not None
                   for ep in queue[first:at + EPISODES[1] + 1]):
                return None
            items, about, owns, here = [], [], [], 0
            for n, ep in enumerate(queue[first:at + EPISODES[1] + 1], first):
                url, key = url_of(ep), self._item_key(ep)
                if n == at:
                    here = len(items)
                elif not url or not self._kids_ok("episode", ep):
                    continue
                one: dict[str, Any] = {
                    "url": url, "title": ep.get("name") or ep.get("title") or "dopeIPTV",
                    "buffer_key": f"episode:{key}", "start": self.resume.saved_position(key, "episode")}
                one["own"] = self._ow_own(owns, "episode", ep, url)
                prefs = self._ow_tracks(one, "episode", key, ctx, source)
                items.append(one)
                about.append(self._ow_about("episode", key, ep, ctx, source, prefs))
        finally:
            self.series_ctx = saved
        return self._ow_titles(items, about, here, private, owns)

    def _ow_files(self, key: Any, item: Any, source: str, private: bool, same: bool) -> dict[str, Any] | None:
        """A series of files on this computer, one after the other."""
        if same:
            queue = list(getattr(self, "_track_queue", None) or [])
        elif getattr(self, "_sp_local", None) is not None:
            queue = list(self._sp_queue(item))
        else:
            return None
        at = next((i for i, f in enumerate(queue) if f.get("_path") == key), -1)
        if at < 0:
            return None
        first, items, about, owns = max(0, at - EPISODES[0]), [], [], []
        for f in queue[first:at + EPISODES[1] + 1]:
            path = str(f.get("_path") or "")
            one: dict[str, Any] = {"url": path, "title": f.get("name") or path, "buffer_key": f"local:{path}",
                                   "start": self.resume.saved_position(path, "local")}
            one["own"] = self._ow_own(owns, "local", f, path)
            prefs = self._ow_tracks(one, "local", path, None, source)
            items.append(one)
            about.append(self._ow_about("local", path, f, None, source, prefs))
        return self._ow_titles(items, about, at - first, private, owns)

    def _ow_titles(self, items: list[dict[str, Any]], about: list[dict[str, Any]], here: int,
                   private: bool, owns: list[str]) -> dict[str, Any] | None:
        if len(items) < 2:
            return None
        if not private:
            # What was asked for has its note already.
            others = [n for n in range(len(items)) if n != here]
            for n, ident in zip(others, self._ow_wait_for_all([{**about[n], "listed": True} for n in others]), strict=True):
                items[n]["note"] = ident
        return {"kind": "episode", "at": here, "items": items, "owns": owns}

    def _ow_own(self, owns: list[str], kind: str, item: Any, url: str) -> int:
        """Which of *owns* are the person's own player settings for *item*:
        most have the same, handed over once."""
        ours = getattr(self, "_own_settings_for", None)
        text = ours(url, item.get("name") or item.get("title") or "", kind, item, False) if callable(ours) else ""
        if text not in owns:
            owns.append(text)
        return owns.index(text)

    # -- what comes back ------------------------------------------------------------------
    def _ow_listed(self, kind: str, key: Any, item: dict[str, Any], ctx: Any) -> None:
        title = item.get("name") or item.get("title") or "dopeIPTV"
        url = str(key) if kind == "local" else self._dl_address_now("episode", item)
        self.history.add(url or "", title, item.get("stream_icon") or item.get("cover"), key, kind,
                         extra=self._history_extra(kind, item, title, ctx))

    def _ow_zapped(self, what: dict[str, Any], note: dict[str, Any]) -> None:
        """The channels stepped to in a window, into History as those played
        here - by the rows of the source, asked for beside the window."""
        keys, seen = list(what.get("keys") or []), int(what.get("heard") or 0)
        been = [n for n in note.get("been") or [] if isinstance(n, int) and 0 <= n < len(keys)]
        want = [str(keys[n]) for n in been[seen:]]
        what["heard"] = len(been)
        if want:
            self._ow_history(want, self._conn_source())

    def _ow_history(self, want: list[str], source: str, left: int = 5) -> None:
        """*want*, channels of *source*, into History. Asked for again when the
        list does not come - the app may just have started, or be logging in."""
        if source != self._conn_source():
            return                              # another source now, with keys of its own
        from .mw_commands import _rows_job
        client = self.client

        def came(rows: Any) -> None:
            if client is not self.client or not rows:
                if left:
                    QTimer.singleShot(HISTORY_AGAIN_MS, lambda: self._ow_history(want, source, left - 1))
                else:
                    log.info("own window: the channels stepped to are not in History - the list did not come")
                return
            by_key = {str(self._item_key(r)): r for r in rows}
            for r in filter(None, map(by_key.get, want)):
                self.history.add(self._ow_channel_url(r), r.get("name") or "dopeIPTV", r.get("stream_icon"),
                                 self._item_key(r), "live", extra=self._history_extra("live", r, r.get("name") or ""))
        run_async(self.pool, _rows_job(self, client), came, lambda _e=None: came(None))
