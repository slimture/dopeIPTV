"""Commands from outside, carried out: the command line and dopeiptv://
links (core/commands.py), a second start handing over (core/instance.py),
and the remote API, which asks the same way - also for a channel by its
number, as a typed number zaps.

Whoever hands a command over, it is checked first (commands.checked): an
address is a stream's or a file's own path, nothing else. A link's address
- any web page can open a link - is asked about in the window before it
plays, with the address in plain sight (``_ask_link_play``); only one the
person saved among the favourites plays at once (``_link_known``). A link's
channel is asked about the same way once it is found, its name in plain
text (``_ask_link_channel``).

What plays is seen: the first-run guide, up or waiting behind "Who's
watching?", goes first as its Esc closes it (``_cmd_make_way``,
mw_onboarding) - after a link's question, never before it."""

from __future__ import annotations

import os
from typing import Any

from ..core import palette_match
from ..core.log import log
from ..core.workers import run_async


def _norm(s: str) -> str:
    """The letters and digits of *s* in any script, folded as the command
    palette folds them."""
    return palette_match.fold(s).replace(" ", "")


def find_channel(rows: list[dict], name: str) -> dict | None:
    """The channel *name* means: its exact name, then the same letters and
    digits ("svt1hd" for "SVT1 HD"), then one it starts, then one holding
    it. A name with no letter or digit in it ("+") is found by its exact
    name alone."""
    want, flat = (name or "").casefold().strip(), _norm(name)
    if not want:
        return None
    for test in (lambda r: str(r.get("name") or "").casefold() == want,
                 lambda r: _norm(str(r.get("name") or "")) == flat,
                 lambda r: _norm(str(r.get("name") or "")).startswith(flat),
                 lambda r: flat in _norm(str(r.get("name") or "")))[:4 if flat else 1]:
        for r in rows:
            if r.get("stream_id") is not None and test(r):
                return r
    return None


def _rows_job(win: Any, client: Any):
    """For the pool: *client*'s channels (with a kids profile's categories
    read beside them, mw_profiles)."""
    job = getattr(win, "_live_rows_job", None)
    return job(client) if callable(job) else (lambda: client.live_streams(None))


class _CommandsMixin:
    def _start_command_server(self) -> None:
        from ..core.instance import CommandServer
        self._cmd_server = CommandServer(self.handle_command, self)

    def handle_command(self, cmd: dict) -> dict[str, Any]:
        """Do what *cmd* asks: {"play": address}, {"channel": name},
        {"number": channel number}, {"open": True}, {"tv": True} (TV mode,
        before whatever else it asks). Returns at once; a channel is looked
        up off the window's thread, and a link's address ({"link": True}
        beside it) is asked about first."""
        from ..core import commands
        cmd = commands.checked(cmd)
        if cmd is None:
            log.info("command: not one the app takes - left")
            return {"ok": False}
        log.info("command: %s", ", ".join(sorted(cmd)))
        if (cmd.get("open") or cmd.get("play") or cmd.get("channel")
                or cmd.get("number") or cmd.get("tv")):
            self._come_forward()
        if cmd.get("tv") is True and hasattr(self, "enter_tv_mode"):
            self.enter_tv_mode()
        if cmd.get("play") or cmd.get("channel") or cmd.get("number") is not None:
            # What it asks for wins over "Start on the last channel".
            skip = getattr(self, "_start_channel_skip", None)
            if callable(skip):
                skip("a command came")
        if (cmd.get("play") or cmd.get("channel") or cmd.get("number") is not None) \
                and getattr(self, "_profile_locked", lambda: False)():
            # "Who's watching?" waits for the PIN at start (it is in front
            # now): nothing is played for the profile before it is given.
            log.info("command: nothing played - who is watching is not chosen yet")
            return {"ok": False, "locked": True}
        url = str(cmd.get("play") or "").strip()
        if url:
            if cmd.get("link") and not self._link_known(url):
                # Any web page can open a link: asked first, after this call
                # returns (a dialog is not opened inside an event's delivery).
                from PyQt6.QtCore import QTimer
                QTimer.singleShot(0, lambda: self._ask_link_play(url))
                return {"ok": True, "asked": True}
            self._play_address(url)
            return {"ok": True}
        name = str(cmd.get("channel") or "").strip()
        if name:
            # A link's channel is asked about too, once it is found; the
            # person's own --channel, the remote API's and Home Assistant's
            # play as asked.
            self._play_channel_named(name, ask=bool(cmd.get("link")))
            return {"ok": True, "asked": True} if cmd.get("link") else {"ok": True}
        from ..core.channel_numbers import valid
        number = valid(cmd.get("number"))
        if number is not None:
            self._play_channel_number(number)
            return {"ok": True}
        return {"ok": bool(cmd.get("open") or cmd.get("tv"))}

    def _link_known(self, url: str) -> bool:
        """Whether a link's address is one the person keeps among the
        favourites (Open address… > Save to favorites): their own, played
        without a question."""
        favs = getattr(self, "web_favs", None)
        try:
            return bool(favs is not None and favs.is_favorite(url))
        except Exception:
            return False

    def _ask_link_play(self, url: str) -> None:
        """A link asks to play *url*: the question, in the window (TV mode's
        own while it is on), with the server and the whole address in plain
        text - never the phone's, whoever is at it. One at a time: a page
        that opens link after link gets one question, not a pile."""
        from ..core import commands
        from ..i18n import tr
        if getattr(self, "_link_asking", False):
            log.info("command: a link's address left - another is being asked about")
            return
        if getattr(self, "_profile_locked", lambda: False)():
            return
        self._link_asking = True
        # While the phone remote does something its questions are the
        # phone's (mw_phone_rec): this one stays on the computer the link
        # was opened on.
        phone = self.__dict__.pop("_phone_ask_hook", None)
        try:
            idx = self._choice_dialog(
                tr("link_play_title"),
                tr("link_play_body", host=commands.host_of(url), address=commands.shown(url)),
                [(tr("open_address_play"), "normal"), (tr("common_cancel"), "primary")])
        finally:
            if phone is not None:
                self._phone_ask_hook = phone
            self._link_asking = False
        log.info("command: a link's address %s", "played" if idx == 0 else "not played")
        if idx == 0:
            self._play_address(url)

    def _cmd_make_way(self) -> None:
        """What was asked is about to play: the first-run guide goes first
        (mw_onboarding), so it is seen - after a link's question, before
        the play path's own (resume, a recording, a kids profile's limits)."""
        make_way = getattr(self, "_welcome_make_way", None)
        if callable(make_way):
            make_way()

    def _play_address(self, url: str, title: str | None = None) -> None:
        """A file plays as one opened from Local files (resume, its name);
        a page of YouTube, Twitch and the like through yt-dlp
        (mw_webstreams); any other address as a stream - opened by the player
        itself, never through dopeIPTV's own rewind buffer: it is no
        provider's channel and need not be a stream at all (a web page),
        which the player then says at once. Kept out of Recently viewed - it is
        no channel or title of a source."""
        self._cmd_make_way()
        if url.startswith("file://"):
            # file:///C:/Films/a.mkv is C:\Films\a.mkv on Windows.
            from ..core.commands import file_url_path
            url = file_url_path(url)
        if url.startswith("/") or os.path.isfile(url):
            self._play_local_path(url)
            return
        from ..core.ytdlp import is_web_stream
        if is_web_stream(url):
            self._play_web(url, title)
            return
        title = title or os.path.basename(url.split("?")[0].rstrip("/")) or url
        # The person's own word (Open address, --play, a link they let play,
        # a saved address): one that does not load is tried once more
        # through yt-dlp (main_window._ytdl_arm). Not a program's on the
        # network asking through the remote API.
        self._own_word = "" if getattr(self, "_remote_asks", False) else url
        self._start_playback(url, title, None, url, "live", record=False,
                             own_buffer=False)

    def _from_outside(self, url: str) -> bool:
        """Whether an address opened by hand (_play_address and its
        reconnect) is from outside the source in use: not on its server
        (core/nerd.same_server), so none of its Nerd settings go with it."""
        from ..core import nerd
        active = getattr(self, "_active_source", None)
        pl = active() if callable(active) else None
        return not nerd.same_server(url, str((pl or {}).get("server") or ""))

    def _play_channel_named(self, name: str, ask: bool = False) -> None:
        """The channel *name* means, played - *ask*: a link's, asked about
        first (``_ask_link_channel``)."""
        client = self.client

        def done(rows: Any) -> None:
            if client is not self.client:
                return                  # the source changed meanwhile
            # Only what the lists show, as by number and from the phone:
            # none from a hidden category, or a locked one while locked.
            it = find_channel(self._chno_rows(list(rows or [])), name)
            if it is None:
                from ..i18n import tr
                self._show_toast(tr("cmd_no_channel", name=name), 5000)
                return
            if ask:
                # Asked after this answer is handed on, as a link's address
                # is (no dialog inside an event's delivery).
                from PyQt6.QtCore import QTimer
                QTimer.singleShot(0, lambda: self._ask_link_channel(it, client))
                return
            self._cmd_make_way()
            self.play_live_channel(it)
        run_async(self.pool, _rows_job(self, client), done,
                  lambda _e=None: done([]))

    def _ask_link_channel(self, it: dict, client: Any = None) -> None:
        """A link asks to tune the channel *it*: asked first, its name in
        plain text, Cancel the default - any web page can open a link, and
        a channel changed is what plays here. As ``_ask_link_play``: the
        window's question (TV mode's own while it is on), never the
        phone's, one at a time. Not played when the source changed while it
        was asked."""
        from ..i18n import tr
        if getattr(self, "_link_asking", False):
            log.info("command: a link's channel left - another link is being asked about")
            return
        if getattr(self, "_profile_locked", lambda: False)():
            return
        self._link_asking = True
        phone = self.__dict__.pop("_phone_ask_hook", None)
        try:
            idx = self._choice_dialog(
                tr("link_channel_title"),
                tr("link_channel_body", name=str(it.get("name") or "?")),
                [(tr("btn_play"), "normal"), (tr("common_cancel"), "primary")])
        finally:
            if phone is not None:
                self._phone_ask_hook = phone
            self._link_asking = False
        if idx == 0 and client is not None and client is not getattr(self, "client", None):
            log.info("command: a link's channel not played - the source changed meanwhile")
            return
        log.info("command: a link's channel %s", "played" if idx == 0 else "not played")
        if idx == 0:
            self._cmd_make_way()
            self.play_live_channel(it)

    def _play_channel_step(self, direction: int) -> bool:
        """The next (1) or previous (-1) channel from the one playing, as
        a remote's channel up and down: in the list on screen when it
        holds it (the list follows), else in the whole source. False when
        no channel plays - here or on a cast (mw_cast), which then gets
        the next - unless the window waits for the home server's channel
        that gave no picture (mw_home_activity._hs_zap_anchor): from that
        one, so a dead channel never ends the zapping."""
        last = getattr(self, "_last_playback", None) or {}
        cur = (last.get("item") or {}).get("stream_id")
        casting = getattr(self, "_cast_live_item", None)
        on_cast = casting() if callable(casting) else None
        anchor = self._hs_zap_anchor() if on_cast is None else None
        if on_cast is not None:
            cur = on_cast.get("stream_id")
        elif anchor is not None:
            cur = anchor
        elif last.get("kind") != "live" or cur is None or self.player is None \
                or not self._media_active():
            return False
        if self.mode in ("live", "fav") and not self.series_ctx:
            for i in range(self.list_model.rowCount()):
                it = self.list_model.item_at(i)
                if it and not it.get("_header") and str(it.get("stream_id")) == str(cur):
                    self.listw.setCurrentIndex(self.list_model.index(i))
                    self._zap(direction)
                    return True
        client = self.client

        def done(rows: Any) -> None:
            if client is not self.client:
                return
            shown = self._chno_rows(list(rows or []))
            at = next((i for i, r in enumerate(shown) if str(r.get("stream_id")) == str(cur)), None)
            if at is not None and len(shown) > 1:
                row = shown[(at + direction) % len(shown)]
                if anchor is not None:
                    self._hs_down_moved(row)
                self.play_live_channel(row)
        run_async(self.pool, _rows_job(self, client), done, lambda _e=None: None)
        return True

    def _play_channel_number(self, number: int) -> None:
        """The channel with *number* in the whole source - the user's own
        number (Nerd) first, else the source's - typed or asked for. Only
        channels the lists show: none from a hidden or locked category."""
        from ..core import channel_numbers
        client, pid = self.client, self._chno_pid()

        def done(rows: Any) -> None:
            if client is not self.client:
                return          # the source changed meanwhile
            it = channel_numbers.find(self._chno_rows(list(rows or [])), number,
                                      channel_numbers.active(pid))
            if it is None:
                self._chan_not_found(number)
                return
            self._cmd_make_way()
            self.play_live_channel(it)
        run_async(self.pool, _rows_job(self, client), done,
                  lambda _e=None: done([]))
