"""Server mode in the window (services/home_server.py serves it): started and
stopped as Nerd > Remote and automation says - off by default, only while
Nerd is on - and the window as its host.

One connection per channel for everyone in this process: the restream reads
from the player's own buffer pool (DvrPlayerMixin.dvr_pool_for_server), so a
channel the person watches and a device watches has one connection, whoever
opened it first - the player plays the server's session (``live_hook``), the
server joins the player's (``app_session``). The app's own use wins: before
the player, a multiview cell, a cast, a test or a recording opens a
connection of its own, the server lets go of the channels of its own that
leave no room for it (``_server_make_room``), and what the server counts as
taken is the window's own count (mw_connections). With the server off
nothing here runs: no hook on the player, nothing counted.

Its API (services/server_api.py, https on its own port, for paired devices)
runs beside it while it runs - the same code as ``dopeiptv --server``'s
(``_server_api_start``) - and stops with it.

Nothing a device watches is the person's: no history, statistics, Trakt or
Simkl, Discord or events - the restream never goes through the playback
path those hook into.

A tuner open to every device of this computer's networks that the person
may not have chosen (home_server.open_untold: kept from before 1.6.9, or set
unasked by 1.6.9 to 1.7.3 when server mode was first turned on) keeps
working, and is said once while the server runs - once more for one told
before 1.7.4, whose card called it a setting from before 1.6.9: a decision
card whose "Close it" lets in only the devices that used it so this run
(home_server.closed_mode - nobody when none did, and a message says what a
device needs then); dismissed, it stays as it is and is not said again
(K_OPEN_TOLD, K_OPEN_RETOLD). A paired admin device that opens it so over
the API (services/server_settings.py) is named on that card (K_OPEN_BY), a
backup put back that opened it is said as the backup's (K_OPEN_RESTORED),
one that lets more devices in by their address in a message; the card
closes when the tuner is narrowed again (``_server_open_changed``).

Its port in use: whose it is - dopeIPTV's own server (a ``--server`` from a
terminal or at login, another window) or another program - asked off the
window's thread (home_server.look_at_port) and said in a note that offers
the next port free; a click stores it and starts the server there, nothing
changes without one. The Nerd page's line says the same, with a button.
"""

from __future__ import annotations

import threading
from typing import Any

from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication, QEvent, QTimer

from ..core import connections
from ..core.log import log
from ..core.privacy import for_log
from ..core.restream import channel_key
from ..i18n import tr
from .mw_remote import _Bridge, _Job
from .mw_serving import _ServingMixin

#: Seconds of history a server-only buffer keeps in the player's pool.
SERVER_KEEP_S = 120.0
#: A start that finds the server turned off before it still closing looks
#: again this often, for this long at most; then it starts all the same.
START_LOOK_MS = 150
START_WAIT_S = 20.0
#: How near a title's end a paired device's seek may land the window's player.
HOST_SEEK_END_S = 5.0


class _ServerCall(QEvent):
    kind = QEvent.Type(QEvent.registerEventType())

    def __init__(self, job: _Job) -> None:
        super().__init__(self.kind)
        self.job = job


class _ServerBridge(_Bridge):
    """Deliver each server request directly to the GUI event queue. A
    missed bridge signal used to leave live TV streaming while every
    status read and channel command waited for the window. No polling,
    duplicate sends or reads of widgets from the API threads."""

    def _post(self, job: _Job) -> None:
        QCoreApplication.postEvent(self, _ServerCall(job))

    def customEvent(self, event: QEvent | None) -> None:
        if isinstance(event, _ServerCall):
            self._run(event.job)
        else:
            super().customEvent(event)


class _WindowHost:
    """What the server asks of the window. What needs the window's thread
    goes over the bridge; what the restream asks under its lock (the pool)
    never waits for it."""

    #: What the server's answers say it is (home_server.MARK).
    kind = "window"

    def __init__(self, win: Any, bridge: _Bridge) -> None:
        self.win, self.bridge = win, bridge
        self.snapshot: list[dict] = []
        self.active = ""
        self.kept_pool: Any = None

    def sources(self) -> list[dict]:
        return list(self.snapshot)

    def filters(self, pid: str) -> tuple[set[str], set[str], dict[str, int]]:
        return self.bridge.call("filters", {"pid": pid})

    def category_names(self, pid: str) -> dict[str, str]:
        """The names given in the app to *pid*'s live categories."""
        return self.bridge.call("names", {"pid": pid})

    def app_use(self, pid: str) -> tuple[int, list[str]]:
        return self.bridge.call("app_use", {"pid": pid})

    def before_open(self, pid: str) -> None:
        """(the restream's thread, outside its lock) The server is about to
        open a connection to *pid*'s account for a device: a download there
        gives way first (mw_downloads' ``_dl_server_room``)."""
        self.bridge.call("before_open", {"pid": pid})

    def app_playing(self, pid: str) -> list[dict]:
        """The live channel of *pid* this window's player plays, for a
        device the account's connections are full for (server_sessions'
        ``holders``): its stream id and whether it is private - [] else."""
        return self.bridge.call("app_playing", {"pid": pid})

    # -- the window from a paired app (services/server_host.py) ----------------------------
    def host_now(self) -> dict:
        """What the window's player plays (server_host.clean reads it)."""
        return self.bridge.call("host_now", {})

    def host_title(self, title: Any, answers: Any, expected: dict | None = None) -> dict:
        """Only server-resolved rows and their autoplay queue reach the window."""
        return self.bridge.call("host_title", {"title": title, "answers": answers,
                                              "expected": expected})

    def host_play(self, source: str, stream: str, answers: Any, expected: dict | None = None) -> dict:
        """(the API's thread) Channel *stream* of *source* played in the
        window as the phone remote plays one: only a channel of the source
        its lists show; the lists read here, off the window's thread."""
        if self.bridge.call("host_source", {}) != source:
            return {"other_source": True}
        client = self.bridge.call("host_client", {})
        kids = self.bridge.call("host_kids", {})
        if kids is not None:
            kids.ready()                # a kids profile's categories, read here
        rows = [r for r in ((client.live_streams(None) or []) if client is not None else [])
                if str(r.get("stream_id")) == stream]
        if not rows:
            return {"ok": False, "note": "the window's lists have no such channel"}
        return self.bridge.call("host_play", {"row": rows[0], "answers": answers,
                                             "source": source, "expected": expected})

    def host_stop(self, expected: str = "") -> bool:
        return self.bridge.call("host_stop", {"expected": expected} if expected else {}) is True

    def host_seek(self, ident: str, seconds: float) -> bool:
        return self.bridge.call("host_seek", {"id": ident, "position": seconds}) is True

    def catalogue_filters(self, pid: str, mode: str) -> tuple[set[str], set[str]]:
        return self.bridge.call("catalogue_filters", {"pid": pid, "mode": mode})

    def strm_keys(self) -> dict[str, str]:
        return self.bridge.call("strm_keys", {})

    def forget_strm(self) -> None:
        self.bridge.call("forget_strm", {})

    def strm_titles_path(self) -> str:
        return self.bridge.call("strm_titles_path", {})

    def app_session(self, pid: str, sid: str) -> Any:
        dvr = self.own_session(pid, sid)
        if dvr is None:
            w = self.win
            try:
                item = getattr(w, "_playing_item", None) or {}
                if str(item.get("stream_id")) == sid and w._conn_player_source() == pid:
                    p = getattr(w, "player", None)
                    self._unshared(pid, sid, getattr(p, "_dvr", None) if p is not None else None)
            except Exception:
                return None
        return dvr

    def own_session(self, pid: str, sid: str) -> Any:
        """The player's rewind buffer session of channel *sid* of *pid* when
        it streams that very channel - what a device joins - else None."""
        w = self.win
        p = getattr(w, "player", None)
        dvr = getattr(p, "_dvr", None) if p is not None else None
        item = getattr(w, "_playing_item", None) or {}
        try:
            # The session must be this channel's own, not only the item's: a
            # zap sets the item some way before the player leaves the session
            # of the channel before it - a device asking then was given that
            # one, and the player then played it under the new channel's name.
            own = (f"live:{w._item_key(item)}", "srv:" + channel_key(pid, sid))
            if (dvr is not None and dvr.streaming and str(item.get("stream_id")) == sid
                    and getattr(dvr, "key", None) in own
                    and getattr(dvr, "source", "") in ("", pid)
                    and w._conn_player_source() == pid):
                return dvr
        except Exception:
            return None
        return None

    def app_coming(self, pid: str, sid: str) -> bool:
        """(the restream's thread) Whether this window's player is tuning to
        channel *sid* of *pid* on a rewind buffer a device may join that is
        not there yet: a moment after a zap - or while the player opens the
        channel again - the item is that channel's before the player has
        its buffer (``own_session``). A device asking then waits for it
        (core/restream's APP_WAIT) instead of being refused."""
        w = self.win
        p = getattr(w, "player", None)
        item = getattr(w, "_playing_item", None) or {}
        last = getattr(w, "_last_playback", None) or {}
        try:
            if (p is None or str(item.get("stream_id")) != sid
                    or str((last.get("item") or {}).get("stream_id")) != sid
                    or last.get("kind") != "live" or last.get("own_buffer") is False
                    or w._conn_player_source() != pid):
                return False
            dead = getattr(w, "_conn_dead", None)
            if dead is not None and dead[0] == getattr(p, "current_url", None):
                return False            # the player gave up on it: nothing coming
            url = str(last.get("url") or "")
            return bool(url) and bool(p.buffer_expected(url))
        except Exception:
            return False

    def _unshared(self, pid: str, sid: str, dvr: Any) -> None:
        """(the restream's thread) A device asks for the very channel this
        window plays, which it cannot share: said once per channel - why -,
        so a 409 for it has its reason in the log."""
        key = (pid, sid)
        told = self.__dict__.setdefault("_told_unshared", set())
        if key in told or len(told) >= 64:
            return
        told.add(key)
        why = ("the player plays it without its rewind buffer (rewind off, an HLS or DASH "
               "channel, an encrypted one, or Nerd's player memory)" if dvr is None
               else "its rewind buffer is not streaming it now")
        log.info("server: a device asked for the channel this window plays, and %s - so it is "
                 "not shared, and the device needs a connection of its own", why)

    def guides_kept(self) -> set[str]:
        """Only skip a provider guide the window already refreshes. A
        desktop file has its own private cache, so the server keeps its
        ordinary provider guide on the same schedule as any other."""
        if getattr(getattr(self.win, "xmltv", None), "local_file", ""):
            return set()
        return {self.active} if self.active else set()

    def pool(self) -> Any:
        p = getattr(self.win, "player", None)
        pool = getattr(p, "_dvr_pool", None) if p is not None else None
        return pool if pool is not None else self.kept_pool

    def save(self, changes: dict[str, str]) -> Any:
        return self.bridge.call("save", {"changes": changes})

    def page(self) -> tuple[bytes, str]:
        return self.bridge.call("page", {})

    def palettes(self) -> tuple[dict[str, str], dict[str, str]]:
        """The window's colours for the web player's page
        (services/web_player.py)."""
        return self.bridge.call("palettes", {})

    def rec_call(self, fn: Any) -> Any:
        """(the API's threads) *fn* run on the window's thread with its
        recorder (services/server_rec.py) - the window records what the API
        schedules while it hosts the server."""
        return self.bridge.call("rec_call", {"fn": fn})

    def resume_call(self, profile: str, source: str, fn: Any) -> Any:
        """(the API's threads) *fn* run on the window's thread with profile
        *profile*'s resume points of *source* (services/server_continue.py):
        the window's own store when it is the one it shows - never two
        copies of one profile's points writing over each other."""
        return self.bridge.call("resume", {"pid": source, "profile": profile, "fn": fn})

    def local_source(self) -> str:
        """(the API's threads) The source whose resume points hold the
        files' (services/server_library.py): the store the window's Local
        files keeps them in."""
        return self.bridge.call("local_source", {})


def server_wanted(settings: Any) -> bool:
    """Whether server mode is to run: Settings > Home server's switch
    (home_server.switched_on - Nerd's no longer, settled once as it moved)."""
    from ..services.home_server import switched_on
    return switched_on(settings)


class _ServerMixin(_ServingMixin):
    _server_movie: Any = None
    _home: Any = None
    _home_host: _WindowHost | None = None
    _home_bridge: _Bridge | None = None
    _home_error: str = ""
    #: The port it could not listen on because it is in use (0: none).
    _home_taken: int = 0
    #: Whose that port is, as the note said it: (port, the words' key).
    _home_taken_by: tuple[int, str] = (0, "")
    #: The port the note offers in its place (0: none).
    _home_offer: int = 0
    _home_timer: Any = None
    _home_stopping: threading.Thread | None = None
    #: Since when (time.monotonic) a start waits for that one's port (0: none).
    _home_start_since: float = 0.0
    #: Until when (time.monotonic) a browser that asks for the page is asked
    #: about at once: the person pressed Open in the browser (0: not now).
    _page_armed: float = 0.0
    _page_asking: bool = False
    #: A browser asking to watch is being asked about (ui/web_asks_ui.py).
    _web_asking: bool = False

    # -- the computer awake for others ------------------------------------------------
    def _init_stay_awake(self) -> None:
        """The computer does not go to sleep by itself while a device plays
        through the server or a recording goes on (core/stay_awake.py)."""
        self._awake: Any = None         # made at the first look, not at start
        t = self._awake_timer = QTimer(self)
        t.setInterval(30000)
        t.timeout.connect(self._stay_awake_look)
        t.start()

    def _stay_awake_look(self) -> None:
        from ..core import stay_awake
        if self._awake is None:
            self._awake = stay_awake.StayAwake()
        srv = self._home
        self._awake.look(srv.media_traffic.sent() if srv is not None else 0,
                         stay_awake.records(getattr(getattr(self, "rec", None), "jobs", ())))

    def _stay_awake_close(self) -> None:
        self._awake_timer.stop()
        if self._awake is not None:
            self._awake.close()

    # -- on and off (the window's thread) -----------------------------------------------
    def _server_apply(self, wanted: bool | None = None) -> dict[str, Any]:
        """Start or stop the server to match *wanted* (the settings when
        None); a running one takes changed settings (port, tuners,
        sources). Returns how it stands, for the Nerd page's line."""
        from ..services import home_server as hs
        on = server_wanted(self.settings) if wanted is None else wanted
        srv = self._home
        # A door chosen meanwhile (Settings) takes the open tuner's card
        # with it: its "Close it" never acts on a door no longer open. A
        # door the server stores as it starts (home_server.open_mode: a
        # settings file from before 1.6.9 that never had one) shown by an
        # open Settings window as stored.
        door_was = self.settings.value(hs.K_OPEN)
        self._server_open_card_settle()
        if not on:
            self._server_stop()
        elif srv is None:
            self._server_start()
        else:
            self._server_sources_now()
            from ..services.home_server import read_config
            cfg = read_config(self.settings)
            srv.refresh(cfg)
            if cfg.port == srv.port or srv.move(cfg.port):
                self._home_error, self._home_taken = "", 0
            else:
                # It goes on where it is.
                self._home_error = srv.error
                self._home_taken = cfg.port if srv.taken else 0
                if srv.taken:
                    self._server_ask_holder(cfg.port)
        if door_was is None and self.settings.value(hs.K_OPEN) is not None:
            self._server_settings_followed({hs.K_OPEN})
        return self._server_state()

    def _server_start_later(self) -> None:
        """The server started once the one turned off before it has let its
        port go (``_server_start_look``, every START_LOOK_MS)."""
        if self._home_start_since:
            return                      # a look is on its way
        import time
        self._home_start_since = time.monotonic()
        self._home_error, self._home_taken = "", 0      # said as starting meanwhile
        QTimer.singleShot(START_LOOK_MS, self._server_start_look)

    def _server_start_look(self) -> None:
        import time
        since, self._home_start_since = self._home_start_since, 0.0
        if (not since or sip.isdeleted(self) or self._home is not None
                or not server_wanted(self.settings)):
            return                      # stopped or started meanwhile, or turned off again
        stopping = self._home_stopping
        if stopping is not None and stopping.is_alive():
            if time.monotonic() - since < START_WAIT_S:
                self._home_start_since = since
                QTimer.singleShot(START_LOOK_MS, self._server_start_look)
                return
            # Still closing after all that: started all the same - a port
            # still held is said, with the next one free.
            log.warning("server: the one turned off is still closing - started beside it")
            self._home_stopping = None
        self._server_apply()

    def _server_start(self) -> None:
        from ..services.home_server import HomeServer, read_config
        stopping = self._home_stopping
        if stopping is not None and stopping.is_alive():
            # Turned off a moment ago and still closing - its devices'
            # streams, its API, its listener: its port is not free yet, and
            # a start now would find it taken and offer another. Looked at
            # again in a moment, never waited for on the window's thread.
            self._server_start_later()
            return
        self._home_stopping = None
        p = getattr(self, "player", None)
        if self._home_bridge is None:
            self._home_bridge = _ServerBridge(self._server_do)
        host = self._home_host = _WindowHost(self, self._home_bridge)
        shared = getattr(p, "dvr_pool_for_server", None)
        if callable(shared):
            host.kept_pool = shared(SERVER_KEEP_S)
        else:                       # no embedded player: a pool of the server's own
            from ..core.dvr_pool import DvrPool
            from ..media.dvr_player import dvr_base, dvr_memory
            host.kept_pool = DvrPool(dvr_base(), SERVER_KEEP_S, 2 << 30, memory=dvr_memory())
        # The player keeps it while the server runs, its own buffer off or not.
        host.kept_pool.shared = True
        self._server_sources_now()
        cfg = read_config(self.settings)
        srv = HomeServer(host, cfg)
        try:
            srv.start()
        except OSError as e:
            from ..services.home_server import port_taken
            srv.stop()                  # its restream's thread, started with it
            self._home_error = f"{type(e).__name__}: {e}"
            log.warning("server: cannot listen on port %s: %s", cfg.port, e)
            host.kept_pool.shared = False
            holds = getattr(self, "_standby_holds_port", None)
            if port_taken(e) and callable(holds) and holds():
                self._home_taken = 0                    # a standby server's, ending
            elif port_taken(e):
                self._home_taken = cfg.port
                self._server_ask_holder(cfg.port)       # the note once it is known whose
            else:
                self._home_taken = 0
                self._show_toast(tr("nerd_ck_server_down", port=cfg.port), 6000)
            return
        self._home, self._home_error, self._home_taken = srv, "", 0
        srv.page_keys.on_ask = self._server_page_heard
        srv.on_web_ask = self._server_web_heard
        srv.on_tuner_ask = self._server_tuner_heard
        self._server_host_listen()
        self._serving_listen(srv)
        self._server_api_start(srv)
        if p is not None and callable(shared):
            self._server_hook_sync(p, True)
        rec = getattr(self, "rec", None)
        if rec is not None:
            rec.before_spawn = self._server_rec_room
        if self._home_timer is None:
            self._home_timer = QTimer(self)
            self._home_timer.setInterval(30000)
            self._home_timer.timeout.connect(self._server_sources_now)
        self._home_timer.start()
        # A tuner open to every device the person may not have chosen: said
        # once, a moment after it starts (the window up by then).
        QTimer.singleShot(1500, self._server_tell_open)

    def _server_api_start(self, srv: Any) -> None:
        """Its API beside it (services/server_api.py; the maintainer's
        decision 5): the same code as ``dopeiptv --server``'s, on while server
        mode is, stopped with it. On a settings object of its own for the
        same file - the API's threads read and write its devices under its
        own lock, never the window's object. Its failure is said in the log
        and nothing else changes."""
        from PyQt6.QtCore import QSettings

        from ..services.server_api import start_api
        try:
            if self.__dict__.get("_home_api_settings") is None:
                base = self.settings
                self._home_api_settings = QSettings(base.fileName(), base.format())
                self._home_api_lock = threading.RLock()
            srv.api = start_api(srv, self._home_api_settings, self._home_api_lock)
        except Exception as e:          # never in the way of the tuner
            log.warning("server: its API not started: %s", e)

    def _server_remote_apply(self) -> None:
        """Settings > Home server's devices away put on the running API
        (core/remote_find.py): let in or not, its outside port; the find
        master read on the API's own settings under its lock."""
        api = getattr(getattr(self, "_home", None), "api", None)
        settings = self.__dict__.get("_home_api_settings")
        if api is None or settings is None:
            return
        from ..core import home_gate, remote_find
        try:
            with self._home_api_lock:
                master = remote_find.master(settings)
            on = remote_find.remote_on(self.settings) and not home_gate.this_computer(api.bind)
            api.set_remote(on, master, remote_find.outside_port(self.settings, api.port),
                           router=on and remote_find.router_on(self.settings))
        except Exception as e:          # never in the way of the tuner
            log.info("server: devices away not put on its API: %s", e)

    # -- the tuner open to every device, perhaps unasked ------------------------------------
    #: The decision card's key (ui/notices.py).
    _OPEN_CARD = "server_open_home"

    def _server_tell_open(self) -> None:
        """While server mode runs with the tuner open to every device of
        this computer's networks, perhaps unasked (home_server.open_untold):
        a decision card says so, plainly - who opened it: a paired admin
        device (K_OPEN_BY), a backup put back (K_OPEN_RESTORED), else that
        dopeIPTV may have opened it itself, before 1.6.9 and by mistake in
        1.6.9 to 1.7.3 -; "Close it" lets in only the devices that used it
        so (``_server_close_open``); dismissed, it is kept as it is and not
        said again (K_OPEN_TOLD, K_OPEN_RETOLD). A card up already that
        names another opener - a device that narrowed it and opened it
        again before the card was told, another device, a backup - is put
        up again in the words of now, unanswered, never marked told."""
        from ..services import home_server as hs
        if self._home is None or not hs.open_untold(self.settings):
            return
        from .notices import NoticeHub, hub_of
        hub = hub_of(self)
        if not isinstance(hub, NoticeHub):
            return
        by = str(self.settings.value(hs.K_OPEN_BY, "") or "").strip()
        if by:
            why = "a paired admin device opened it"
            words = tr("srv_open_by", device=by)
        elif hs.read_flag(self.settings.value(hs.K_OPEN_RESTORED, False)):
            why = "a backup put back opened it"
            words = tr("srv_open_restored")
        else:
            why = "perhaps unasked"
            words = tr("srv_open_unasked")
        if self.__dict__.get("_open_card_up"):
            if self.__dict__.get("_open_card_words") == words:
                return
            self._server_open_card_drop()       # its opener changed: said again as now
        log.info("server: the tuner is open to every device of this computer's networks "
                 "without its token - %s; said once", why)
        self._open_card_up = True
        self._open_card_words = words
        hub.post(words, title=tr("srv_open_carried_title"), level="warning",
                 action=self._server_close_open, action_label=tr("srv_open_close"),
                 decide=True, key=self._OPEN_CARD)
        hub.changed.connect(self._server_open_card_changed)

    def _server_open_changed(self, way: int = 1) -> None:
        """(the window's thread, once a paired admin changed who may use the
        tuner without its token over the API - services/server_settings.py;
        *way*: server_settings.wider's, 1 wider, -1 narrower) Opened to every
        device: the card says so, naming the device; more devices let in: a
        message names them and the device; narrowed: a card that shows
        closes, unanswered - nothing to decide any more."""
        from ..services import home_server as hs
        from .notices import NoticeHub, hub_of
        if self._home is None:
            return
        mode = hs.open_mode_of(self.settings)
        self._server_open_card_settle()
        if way <= 0:
            return
        by = str(self.settings.value(hs.K_OPEN_BY, "") or "").strip()
        if mode == hs.OPEN_HOME:
            self._server_tell_open()
        elif mode == hs.OPEN_DEVICES and by:
            hub = hub_of(self)
            if isinstance(hub, NoticeHub):
                hosts = ", ".join(hs.parse_open_hosts(
                    self.settings.value(hs.K_OPEN_HOSTS, "") or "")[0])
                hub.post(tr("srv_open_by_devices", device=by, hosts=hosts), level="warning",
                         action=lambda: self.open_settings(at_page="nerd_serve"),
                         action_label=tr("settings_title"), key="server_open_by")

    def _server_open_card_settle(self) -> None:
        """The card about the open tuner closed, unanswered, once the door
        is no longer open to every device - narrowed over the API, or
        chosen in Settings (``_server_apply`` after its commit): nothing to
        decide any more, and its "Close it" never acts on a door chosen
        since. Not marked told: opened again, it is said again."""
        from ..services import home_server as hs
        if not self.__dict__.get("_open_card_up") \
                or hs.open_mode_of(self.settings) == hs.OPEN_HOME:
            return
        self._server_open_card_drop()

    def _server_open_card_drop(self) -> None:
        """The open tuner's card taken down unanswered: not marked told,
        no mark let go (``_server_open_card_changed`` is not asked)."""
        from .notices import hub_of
        hub = hub_of(self)
        try:
            hub.changed.disconnect(self._server_open_card_changed)
        except (TypeError, RuntimeError):
            pass
        self._open_card_up = False
        self._open_card_words = ""
        hub.dismiss_key(self._OPEN_CARD)

    def _server_open_card_changed(self) -> None:
        """The hub changed: once the card is gone - answered or dismissed -
        it is not said again. Dismissed is "keep it"."""
        from .notices import hub_of
        hub = hub_of(self)
        if any(m.key == self._OPEN_CARD for m in hub.messages()):
            return
        try:
            hub.changed.disconnect(self._server_open_card_changed)
        except (TypeError, RuntimeError):
            pass
        self._open_card_up = False
        from ..services import home_server as hs
        # Only while it is still open to every device: a card that went
        # because a door was chosen meanwhile was never answered.
        if hs.open_mode_of(self.settings) != hs.OPEN_HOME:
            return
        if self.settings.value(hs.K_OPEN_BY):
            self.settings.remove(hs.K_OPEN_BY)  # answered: no device's choice to name
        if self.settings.value(hs.K_OPEN_RESTORED) is not None:
            self.settings.remove(hs.K_OPEN_RESTORED)  # nor a backup's
        if not (hs.open_told(self.settings) and hs.open_retold(self.settings)):
            self.settings.setValue(hs.K_OPEN_TOLD, "true")
            self.settings.setValue(hs.K_OPEN_RETOLD, "true")
            log.info("server: the open tuner is kept as it is (the card dismissed)")

    def _server_close_open(self) -> None:
        """The card's "Close it": the devices that used the tuner without
        its token this run - and those listed before - let in by their
        address alone; with none known, nobody, and a message says what a
        device needs then (Settings, where a device is let in). Only while
        the door is still open to every device: chosen narrower since (in
        Settings, over the API), it does nothing and the card goes - a door
        chosen since is the person's, never widened by a card answered
        late."""
        from ..services import home_server as hs
        from .notices import hub_of
        if hs.open_mode_of(self.settings) != hs.OPEN_HOME:
            log.info("server: the open tuner's card answered after its door changed - nothing done")
            self._server_open_card_settle()
            return
        srv = self._home
        seen = srv.open_seen() if srv is not None else []
        mode, hosts = hs.closed_mode(seen, self.settings.value(hs.K_OPEN_HOSTS, "") or "")
        self.settings.setValue(hs.K_OPEN, mode)
        if hosts:
            self.settings.setValue(hs.K_OPEN_HOSTS, hosts)
        self.settings.setValue(hs.K_OPEN_TOLD, "true")
        self.settings.setValue(hs.K_OPEN_RETOLD, "true")
        if self.settings.value(hs.K_OPEN_BY):
            self.settings.remove(hs.K_OPEN_BY)
        if self.settings.value(hs.K_OPEN_RESTORED) is not None:
            self.settings.remove(hs.K_OPEN_RESTORED)
        self._server_settings_followed({hs.K_OPEN, hs.K_OPEN_HOSTS, hs.K_OPEN_TOLD,
                                        hs.K_OPEN_RETOLD, hs.K_OPEN_BY, hs.K_OPEN_RESTORED})
        log.info("server: the open tuner closed - %s",
                 f"{len(hosts.split(','))} device(s) let in by their address"
                 if mode == hs.OPEN_DEVICES else "every device takes its token now")
        if srv is not None:
            self._server_apply()
        hub = hub_of(self)
        if mode == hs.OPEN_DEVICES:
            hub.post(tr("srv_open_closed_devices", hosts=hosts), level="info",
                     action=lambda: self.open_settings(at_page="nerd_serve"),
                     action_label=tr("settings_title"))
        else:
            hub.post(tr("srv_open_closed_off"), level="warning",
                     action=lambda: self.open_settings(at_page="nerd_serve"),
                     action_label=tr("settings_title"))

    def _server_hook_sync(self, p: Any, on: bool) -> None:
        """The player's live hook as server mode goes on or off: the window's
        one hook for server mode and watching through the home server
        (mw_home_watch's ``_live_hook_sync``) where it has it, else server
        mode's own."""
        sync = getattr(self, "_live_hook_sync", None)
        if callable(sync):
            sync()
        elif p is not None:
            p.live_hook = self._server_live_hook if on else None

    def _server_stop(self, wait: bool = False) -> None:
        """Every device's stream ends, every connection of the server's
        closes (*wait*: before this returns - the app is closing). A start
        still waiting for the port is called off."""
        self._home_start_since = 0.0
        srv, self._home = self._home, None
        self._home_taken = self._home_offer = 0
        self._serving_end(srv)
        if self.__dict__.get("_open_card_up"):
            # Server mode off: the card goes too, unanswered - said again
            # when it next runs so.
            self._server_open_card_drop()
        self._server_hook_sync(getattr(self, "player", None), False)
        rec = getattr(self, "rec", None)
        if rec is not None and getattr(rec, "before_spawn", None) == self._server_rec_room:
            rec.before_spawn = None
        if self._home_timer is not None:
            self._home_timer.stop()
        host = self._home_host
        if host is not None and host.kept_pool is not None:
            host.kept_pool.shared = False
        if srv is None:
            return
        if wait:
            srv.stop()
        else:
            t = self._home_stopping = threading.Thread(target=srv.stop, name="home-server-stop",
                                                       daemon=True)
            t.start()

    # -- its page in a browser: allowed here --------------------------------------------
    def _server_open_page(self) -> bool:
        """Settings' Open in the browser: the page on this computer's
        loopback, with no secret in its address - the browser asks to be
        allowed, and is asked about here at once for its code's two minutes. False
        while the server does not run."""
        import time

        from ..core.xdg import open_url
        from ..services.home_server import ASK_S
        srv = self._home
        if srv is None or not srv.running:
            return False
        # From this moment: the first browser of this computer to ask is
        # the one opened here (PageKeys.expect) - it alone is asked about
        # at once.
        srv.page_keys.expect(ASK_S)
        self._page_armed = time.monotonic() + ASK_S
        open_url(f"http://127.0.0.1:{srv.port}/")
        return True

    def _server_host_now(self) -> dict:
        """What the docked player plays, for a paired app (services/
        server_host.py reads it as from outside): a live channel's source
        and stream, whether it is private, paused, and whether a device
        joins the player's own connection. A film or episode supplies
        catalogue IDs only. The API checks them for the viewing device."""
        from ..core import privacy
        p = getattr(self, "player", None)
        if p is None or getattr(p, "current_url", None) is None or self._server_player_ended():
            return {"window": True, "playing": None}
        last = getattr(self, "_last_playback", None) or {}
        item = last.get("item") or {}
        private = bool(privacy.playing_private() or last.get("private"))
        paused = bool(getattr(p, "_paused", False))
        kind = last.get("kind")
        if (kind in ("movie", "episode", "local") and not private
                and not privacy.playback_private(kind, last.get("key"))
                and last.get("url") == p.current_url):
            media = self._server_media(last)
            if media:
                media.update(private=False, paused=paused)
                return {"window": True, "playing": media}
        if last.get("kind") != "live" or item.get("stream_id") is None:
            if kind in ("movie", "episode"):
                # Admission needs the occupied account even when a private
                # title has no public metadata. Never expose the title.
                return {"window": True, "playing": {"kind": "other", "private": True,
                        "source": self._conn_player_source(), "paused": paused}}
            return {"window": True, "playing": {"kind": "other", "private": private,
                                                "paused": paused}}
        pid, sid = self._conn_player_source(), str(item.get("stream_id"))
        srv = getattr(self, "_home", None)
        host = getattr(srv, "host", None)
        own = getattr(host, "own_session", None)
        coming = getattr(host, "app_coming", None)
        # Shared, or about to be: a device joining now waits for the buffer
        # the player is opening (core/restream's APP_WAIT).
        shared = bool(callable(own) and own(pid, sid) is not None) or \
            bool(callable(coming) and coming(pid, sid))
        return {"window": True, "playing": {
            "kind": "live", "source": pid, "stream": sid, "private": private,
            "paused": paused, "shared": shared}}

    def _server_player_ended(self) -> bool:
        """The player holds, on its last frame, a film, an episode or a file
        that played to its end (the player's keep-open) - never a live channel,
        whose end is the app's reconnect. Nothing plays then and nothing is
        read of its account: to a paired device the window is idle, and its
        connection is free - else an ended film kept the account from every
        device until someone pressed Stop at the server."""
        p = getattr(self, "player", None)
        last = getattr(self, "_last_playback", None) or {}
        return bool(p is not None and getattr(p, "_eof_seen", False)
                    and last.get("kind") not in ("live", None))

    def _server_media(self, last: dict) -> dict:
        from ..services import server_library as lib
        if last["kind"] == "local":
            shelf = lib.shelf_of(getattr(self._home, "api", None))
            entry = shelf.snapshot().by_path.get(lib.path_key(last["url"])) if shelf else None
            if entry is None or entry.kind not in (lib.FILM, lib.EPISODE):
                return {}
            out: dict = {"kind": entry.kind, "library": entry.iid}
        else:
            row = last.get("item") or {}
            episode = last["kind"] == "episode"
            out = {"kind": "episode" if episode else "film",
                   "source": self._conn_player_source(),
                   "stream": str(row.get("id" if episode else "stream_id") or ""),
                   "series": str((last.get("series_ctx") or {}).get("series_id") or "")}
            movie = self._server_movie
            if movie and movie.url == last["url"] \
                    and movie.settled(getattr(self.player, "_frame_told", True) is not False):
                out["buffer"] = movie.ident
                out["seek"] = getattr(self.player, "movie_seek", 0)
        # Where it is - or, still opening at a resume point, where it is
        # going: a device that joins now starts there, not at 0.
        where = getattr(self.player, "position_or_start", None)
        out["position"] = where() if callable(where) else self.player.playback_position()
        return out

    def _server_close_movie(self) -> None:
        movie, self._server_movie = self._server_movie, None
        if movie is not None:
            movie.close()

    def _server_host_poke(self, *_a: Any) -> None:
        """The player started, stopped, paused or played on: a paired app
        following the window hears it now (server_host.HostWatch)."""
        api = getattr(getattr(self, "_home", None), "api", None)
        watch = getattr(api, "host_watch", None)
        changed = getattr(getattr(api, "sessions", None), "host_changed", None)
        if changed is not None:
            changed.set()
        if watch is not None:
            watch.poke()

    def _server_host_listen(self) -> None:
        """The player's own signals tell the server's watcher - once."""
        p = getattr(self, "player", None)
        if p is None or self.__dict__.get("_server_host_heard"):
            return
        self._server_host_heard = True
        for name in ("stopped", "finished"):
            sig = getattr(p, name, None)
            if sig is not None:
                sig.connect(self._server_close_movie)
        for name in ("first_frame", "stopped", "paused_changed", "finished"):
            sig = getattr(p, name, None)
            if sig is not None:
                sig.connect(self._server_host_poke)

    def _server_tuner_heard(self, address: str, player: str) -> None:
        """(the server's thread) A home device - Plex, say - asked for the
        tuner without its token and was turned down: said in the log, and a
        card on the window's thread that lets it in by address."""
        from ..core.workers import on_gui_thread
        log.info("server: %s at %s asked for the tuner without its token - it can be let in "
                 "from the window's card or the server's page", player or "a device", address)
        on_gui_thread(lambda: self._server_tuner_asked(address, player))

    def _server_tuner_may_ask(self, address: str) -> bool:
        srv = self._home
        kids = getattr(self, "_profile_kids", None)
        return (srv is not None and not (callable(kids) and kids())
                and any(a["address"] == address for a in srv.asking()))

    def _server_tuner_asked(self, address: str, player: str) -> None:
        """The card: "Plex at 192.168.1.20 asked for the tuner" with Let
        in…, which asks first. Never in a kids profile: it opens the tuner."""
        from .notices import hub_of
        if not self._server_tuner_may_ask(address):
            hub_of(self).dismiss_key(f"server-tuner-{address}")
            return
        self._show_action_toast(
            tr("srv_tuner_asks", player=player or tr("srv_a_device"), address=address), 0,
            lambda: self._server_let_in_review(address, player), label=tr("srv_let_in_review"),
            decide=True, key=f"server-tuner-{address}")

    def _server_let_in_review(self, address: str, player: str) -> None:
        """Let the device at *address* in without the tuner's token? No the
        default, and Escape's; no turns it away for this run."""
        from . import message_box
        from .notices import hub_of
        hub_of(self).dismiss_key(f"server-tuner-{address}")
        if not self._server_tuner_may_ask(address):
            return
        srv = self._home
        yes = message_box.confirm(
            self, tr("srv_let_in_title"),
            tr("srv_let_in_ask", player=player or tr("srv_a_device"), address=address),
            default_yes=False, yes=tr("srv_let_in"), no=tr("option_no"))
        if srv is None or srv is not self._home:
            return
        if not yes:
            srv.turn_away(address)
        elif srv.let_in(address):
            self._flash_status(tr("srv_let_in_done", address=address))

    def _server_page_heard(self, who: str) -> None:
        """(the server's thread) A browser asks for the page: said in the
        log - never its code - and handed to the window's thread."""
        from ..core.workers import on_gui_thread
        from ..services.home_server import ctl_command
        log.info("server: a browser at %s asks to open the page - allowed here, or with: %s",
                 who, ctl_command("page"))
        on_gui_thread(self._server_page_asked)

    def _server_web_heard(self, who: str, browser: str) -> None:
        """(the server's thread) A browser asks to watch in the web player:
        said in the log - never its code - and asked about on the window's
        thread (ui/web_asks_ui.py)."""
        from ..core.workers import on_gui_thread
        log.info("web player: a browser at %s asks to watch - allowed here", who)
        on_gui_thread(self._server_web_asked)

    def _server_web_asked(self) -> None:
        from . import web_asks_ui
        web_asks_ui.asked(self)

    def _server_page_asked(self) -> None:
        """A browser waits to be allowed on the page: asked about now when
        the person just opened it from here, else a card that asks on a
        click. Never in a kids profile: the page runs the server."""
        import time

        from .notices import hub_of
        srv = self._home
        if srv is None or self._page_asking:
            return
        kids = getattr(self, "_profile_kids", None)
        waiting = [] if callable(kids) and kids() else srv.page_keys.pending()
        if not waiting:
            hub_of(self).dismiss_key("server-page-ask")
            return
        if time.monotonic() < self._page_armed and any(a.opened for a in waiting):
            # Only the browser opened from here - the first of this
            # computer's to ask since Open in the browser was pressed: a
            # device on the network that waits, and a second browser of this
            # computer (another program's, another account's) that asks in
            # these two minutes, never ride the question the person expects.
            self._server_page_review(here=True)
            srv = self._home
            waiting = srv.page_keys.pending() if srv is not None else []
            if not waiting:
                return
        self._show_action_toast(tr("srv_allow_card", where=_where(waiting[-1].who)), 0,
                                self._server_page_review, label=tr("srv_allow_review"),
                                decide=True, key="server-page-ask")

    def _server_page_review(self, here: bool = False) -> None:
        """Each browser waiting, one after another: "Allow the browser that
        shows 7K3F?" - Deny the default, and Escape's. *here*: the one
        opened from here alone (``Asking.opened``; the others keep waiting,
        on their card) - and its question says so when another browser of
        this computer asked meanwhile."""
        from ..core import home_gate
        from ..services.home_server import ASKS_MAX
        from . import message_box
        from .notices import hub_of
        if self._page_asking:
            return
        self._page_asking = True
        hub_of(self).dismiss_key("server-page-ask")
        try:
            seen: set[str] = set()
            for _ in range(ASKS_MAX * 2):
                srv = self._home
                if srv is None:
                    break
                kids = getattr(self, "_profile_kids", None)
                if callable(kids) and kids():
                    break
                waiting = srv.page_keys.pending()
                ask = next((a for a in waiting if a.code not in seen
                            and (not here or a.opened)), None)
                if ask is None:
                    break
                seen.add(ask.code)
                text = tr("srv_allow_text", where=_where(ask.who))
                if home_gate.this_computer(ask.who) and any(
                        a.code != ask.code and home_gate.this_computer(a.who) for a in waiting):
                    text += "\n\n" + tr("srv_allow_second")
                # The local browser is in front. Making our question transient
                # for Settings raises the player behind it and gives Settings
                # focus when the question closes. Keep manual reviews attached.
                allow = message_box.confirm(
                    None if here else self, tr("srv_allow_title", code=ask.code), text, default_yes=False,
                    yes=tr("srv_allow"), no=tr("srv_deny"))
                if srv.page_keys.decide(ask.code, allow):
                    log.info("server: a browser at %s %s on its page", ask.who,
                             "allowed" if allow else "denied")
        finally:
            self._page_asking = False
            self._page_armed = 0.0

    def _server_state(self) -> dict[str, Any]:
        """How it stands, for the Nerd page's line: *taken* the port found in
        use (0: none), *avoid* the app's other servers' ports."""
        srv = self._home
        from ..services.home_server import DEFAULT_PORT, avoided_ports
        avoid = sorted(avoided_ports(self.settings))
        if srv is None:
            try:
                port = int(self.settings.value("nerd_server_port", DEFAULT_PORT))
            except (TypeError, ValueError):
                port = DEFAULT_PORT
            # Read without writing (a Settings page only looking at it):
            # _server_apply settled the switch as the window started.
            from ..services.home_server import switch_on
            on = switch_on(self.settings)
            return {"on": on, "running": False, "port": port,
                    "error": self._home_error, "status": None, "addresses": None,
                    "taken": port if on and self._home_taken == port else 0, "avoid": avoid,
                    "taken_by": self._home_taken_by[1] if self._home_taken_by[0] == port else ""}
        base = srv.base()
        taken = self._home_taken if self._home_taken != srv.port else 0
        return {"on": True, "running": srv.running, "port": srv.port, "error": self._home_error,
                "status": srv.restream.status(wait=False),
                "addresses": srv.addresses(base), "taken": taken, "avoid": avoid}

    # -- its port in use -----------------------------------------------------------------------
    def _server_ask_holder(self, port: int) -> None:
        """Whose *port* is, asked off the window's thread (on loopback, a
        moment); the note says it then, with the next port free."""
        from ..services.home_server import app_ports, avoided_ports
        avoid, apps = avoided_ports(self.settings), app_ports(self.settings)
        threading.Thread(target=self._server_holder_job, args=(port, avoid, apps),
                         name="home-server-port", daemon=True).start()

    def _server_holder_job(self, port: int, avoid: set[int], apps: set[int] = frozenset()) -> None:
        from ..core.workers import on_gui_thread
        from ..services.home_server import look_at_port
        try:
            taken = look_at_port(port, avoid, apps=apps)
        except Exception as e:          # never in the way: the note stays unsaid
            log.debug("server: whose port %d is not found out: %s", port, e)
            return
        log.info("server: port %d is in use (%s); the next free one: %s", port, taken.holder,
                 taken.free or "none near it")
        on_gui_thread(self._server_holder_said, taken)

    def _server_holder_said(self, taken: Any) -> None:
        """(the window's thread) Whose the port is: said in a note that offers
        the next port free - unless it changed meanwhile."""
        if not taken.port or self._home_taken != taken.port:
            return
        self._home_taken_by = (taken.port, taken.key)
        text = tr(taken.key, port=taken.port)
        if not taken.free:
            self._show_toast(text, 8000)
            return
        self._home_offer = taken.free
        # A decision - the card over the activity line, with its button: the
        # port is taken only when the person asks.
        self._show_action_toast(text, 15_000, self._server_take_offer,
                                label=tr("nerd_server_use_port", port=taken.free),
                                decide=True)

    def _server_take_offer(self) -> None:
        """The note clicked: its port taken."""
        port, self._home_offer = self._home_offer, 0
        if port:
            self._server_use_port(port)

    def _server_use_port(self, port: int) -> None:
        """The person chose *port* in place of the one in use: stored, and
        the server started there (or moved, while it runs on another).
        Only ever from their click."""
        from ..services.home_server import K_PORT
        if not server_wanted(self.settings):
            return                      # turned off meanwhile: nothing to start
        self.settings.setValue(K_PORT, str(port))
        self._server_settings_followed({K_PORT})
        self._server_apply()

    def _server_settings_followed(self, keys: set[str]) -> None:
        """The server's settings changed outside Settings (a paired admin
        over the API, the port note, the open tuner's card): an open
        Settings window follows them (mw_settings._settings_follow)."""
        follow = getattr(self, "_settings_follow", None)
        if callable(follow):
            follow(keys)

    def _server_sources_now(self) -> None:
        host = self._home_host
        store = getattr(self, "playlist_store", None)
        if host is None or store is None:
            return
        items = [dict(p) for p in store.playlists()]
        active = store.active_id
        host.snapshot = sorted(items, key=lambda p: p.get("id") != active)
        host.active = str(active or "")
        srv = self._home
        if srv is not None:
            srv.refresh()

    # -- the server's questions (the window's thread) --------------------------------------
    def _server_do(self, action: str, params: dict) -> Any:
        pid = str(params.get("pid") or "")
        if action == "filters":
            return self._server_filters(pid)
        if action == "names":
            from ..core.stores import CategoryOverrides
            return CategoryOverrides(self.settings, f"category_overrides_{pid}").names("live")
        if action == "strm_keys":
            from ..core import strm_served
            return strm_served.read_keys(self.settings)
        if action == "forget_strm":
            from ..core import strm_served
            strm_served.forget(self.settings)
            return None
        if action == "strm_titles_path":
            from ..core import strm_served
            return strm_served.path_for(self.settings)
        if action == "catalogue_filters":
            from ..services.share import catalogue_filters
            return catalogue_filters(self.settings, pid, str(params.get("mode") or ""))
        if action == "host_now":
            return self._server_host_now()
        if action == "host_source":
            return self._conn_source()
        if action == "host_client":
            return getattr(self, "client", None)
        if action == "host_kids":
            return getattr(self, "_kids_keep", lambda _m: None)("live")
        if action in ("host_play", "host_title") and params.get("expected") is not None:
            from ..services.server_host import clean, playback_stamp
            if params["expected"] != playback_stamp(clean(self._server_host_now())):
                return {"changed": True}
        if action == "host_title":
            title = params["title"]
            if title.source != self._conn_source():
                return {"other_source": True}
            try:
                self._profile_refuse_locked()
                with self._phone_asking(params.get("answers")) as question:
                    if title.kind == "film":
                        result = self._pb_play_provider("movie", title.item)
                    else:
                        seasons = title.seasons
                        ep = next((e for s in seasons for e in s.episodes
                                   if str(e.get("id")) == title.ident), None)
                        if ep is None:
                            return {"ok": False}
                        result = self._pb_play_provider("episode", (title.ctx, seasons, ep))
                return self._phone_answered(question, result)
            except ValueError:
                return {"ok": False}
        if action == "host_play":
            if "source" in params and params["source"] != self._conn_source():
                return {"other_source": True}
            # The phone remote's own way: the lists' filters, the kids
            # profile's door, the connections - its questions the app's.
            # In place: a device zapping through the server leaves this
            # window where it is, behind another or not.
            try:
                return self._phone_do("_play", {"row": params.get("row") or {},
                                                "answers": params.get("answers"),
                                                "in_place": True})
            except ValueError as e:
                return {"ok": False, "note": str(e)}
        if action == "host_stop":
            expected = params.get("expected")
            if expected:
                from ..services.server_host import stop_target
                item = self._server_host_now().get("playing") or {}
                if expected != stop_target(item):
                    return False
                # The button, as the window's own Stop: it also ends a
                # recording riding the player, the scrobble and the wake lock.
                self.player.stop_btn.click()
                return True
            self._remote_media("stop")
            return True
        if action == "host_seek":
            # Only the title whose buffer the device was shown, moved as
            # the window's own seek bar moves it (the media keys' path): the
            # player then says its seek, and every follower follows it.
            p = getattr(self, "player", None)
            ident = params.get("id")
            playing = self._server_host_now().get("playing") or {}
            if p is None or not ident or playing.get("buffer") != ident:
                return False
            target, length = float(params["position"]), p.playback_duration()
            if length > 0:
                # Never onto the end itself: that ends the title for everyone.
                target = min(target, max(0.0, length - HOST_SEEK_END_S))
            self._remote_media("set_position", max(0.0, target))
            return True
        if action == "app_playing":
            from ..core import privacy
            p = getattr(self, "player", None)
            last = getattr(self, "_last_playback", None) or {}
            item = last.get("item") or {}
            if (p is None or getattr(p, "current_url", None) is None
                    or last.get("kind") != "live" or item.get("stream_id") is None
                    or self._conn_player_source() != pid):
                return []
            return [{"stream": str(item.get("stream_id")),
                     "private": bool(privacy.playing_private() or last.get("private"))}]
        if action == "before_open":
            room = getattr(self, "_dl_server_room", None)
            if callable(room):
                room(pid)
            return None
        if action == "app_use":
            # By account: another source on the same account counts too.
            # A title that played to its end reads nothing more of it.
            uses, key = self._conn_by_account(
                self._conn_uses(free_player=self._server_player_ended()), pid)
            own = connections.own_count(uses, key)
            # A test reading a stream of the account (Test connection): a
            # connection of the app's own until it has ended.
            testing = getattr(self, "_conn_testing", None)
            if callable(testing):
                own += testing(key)
            return own, [u.url for u in uses if u.url and (not u.source or u.source == key)]
        if action == "save":
            from ..services import home_server as hs
            from ..services.server_settings import wider
            changes = dict(params.get("changes") or {})
            door = (hs.open_mode_of(self.settings),
                    tuple(hs.parse_open_hosts(self.settings.value(hs.K_OPEN_HOSTS, "") or "")[0]))
            for key, value in changes.items():
                if value == "":
                    self.settings.remove(key)
                else:
                    self.settings.setValue(key, value)
            # An open Settings window shows it, and never writes back what
            # it showed before (a narrowed door opened again).
            self._server_settings_followed(set(changes))
            self._server_sources_now()
            cfg = hs.read_config(self.settings)
            way = wider(*door, cfg.open, tuple(cfg.open_hosts))
            if way:
                # Only a real change of the door: the same devices in
                # another order names nobody.
                QTimer.singleShot(0, lambda: self._server_open_changed(way))
            return cfg
        if action == "rec_call":
            return params["fn"](self._server_rec_ctx())
        if action == "resume":
            return params["fn"](self._server_resume_store(str(params.get("profile") or ""), pid))
        if action == "local_source":
            return self._server_local_source()
        if action == "palettes":
            from .mw_phone import page_palettes
            from .theme import effective_theme, is_light
            return page_palettes(is_light(effective_theme(self.settings)))
        if action == "page":
            from ..core import server_page
            from ..i18n import current_language, is_rtl
            from .mw_phone import page_palettes
            from .theme import effective_theme, is_light
            dark, light = page_palettes(is_light(effective_theme(self.settings)))
            return server_page.render(dark, light, {k: tr(k) for k in server_page.WORDS},
                                      current_language(), is_rtl())
        raise ValueError(action)

    def _server_resume_store(self, profile: str, source: str) -> Any:
        """Profile *profile*'s resume points of *source* for a paired device
        (services/server_continue.py): the window's own store when it is that
        profile's and source's - what it writes is what the window shows -,
        else one pinned to that profile in the same file."""
        from ..core import profiles
        from ..services.resume import ResumeStore
        own = getattr(self, "resume", None)
        key = f"resume_positions_{source}" if source else "resume_positions"
        if (own is not None and profiles.active_id() == profile
                and getattr(own, "_key", "") == key):
            return own
        return ResumeStore(profiles.pinned(self._resume_settings, profile), source)

    def _server_local_source(self) -> str:
        """The source whose resume points the window's Local files keeps -
        its own store's ("" for the one of no source)."""
        key = str(getattr(getattr(self, "resume", None), "_key", "") or "")
        head = "resume_positions_"
        if key.startswith(head):
            return key[len(head):]
        return "" if key == "resume_positions" else self._conn_source()

    def _server_rec_ctx(self) -> Any:
        """What the API's recordings, jobs and rules work on here: the
        window's recorder and settings, a source's series rules - the
        window's own store for its active source, so neither writes over
        the other - and the window's look through the guide."""
        from ..core import rec_claims
        from ..core.series_rules import SeriesRuleStore
        from ..services.server_rec import RecCtx

        def rules(pid: str) -> Any:
            own = getattr(self, "series_rules", None)
            if own is not None and getattr(own, "_key", "") == f"series_rules_{pid}":
                return own
            return SeriesRuleStore(self.settings, pid)

        def plan_soon() -> None:
            check = getattr(self, "_check_series_rules", None)
            if callable(check):
                check()
        return RecCtx(self.rec, self.settings, rules, plan_soon, rec_claims.WINDOW)

    def _server_filters(self, pid: str) -> tuple[set[str], set[str], dict[str, int]]:
        """Hidden and locked categories (never served - a locked one not
        even while it is unlocked here), channels hidden by hand, and the
        channel numbers of the app's own, of source *pid*."""
        from ..core import channel_numbers
        from ..core.stores import CategoryOverrides, ChannelOverrides
        cats = CategoryOverrides(self.settings, f"category_overrides_{pid}")
        chans = ChannelOverrides(self.settings, f"channel_overrides_{pid}")
        hidden = {str(k) for k, e in (chans.data.get("live") or {}).items()
                  if isinstance(e, dict) and e.get("hidden")}
        return (cats.excluded_ids("live", include_locked=True), hidden,
                dict(channel_numbers.active(pid)))

    # -- the app's own use wins ---------------------------------------------------------------
    def _server_live_hook(self, url: str, key: str | None) -> Any:
        """(the player, before a stream opens; *key* the live channel's, else
        None) The server's session when it streams this channel - else room
        made for the player's connection."""
        self._server_close_movie()
        srv = self._home
        if srv is None or not connections.is_network(url):
            return None
        from ..core import multicast
        if multicast.group_of(url) is not None:
            # The player joins the group itself, as it always has: no
            # account connection to share or make room for, and the
            # network sees one membership per computer however many join.
            return None
        src = self._conn_player_source()
        sid = key.split(":", 1)[1] if key and key.startswith("live:") else None
        if sid is not None:
            shared = srv.restream.session_of(src, sid)
            if shared is not None:
                return shared
        self._server_make_room(self._conn_uses(free_player=True), src)
        last = getattr(self, "_last_playback", None) or {}
        if (key is None and last.get("kind") in ("movie", "episode") and last.get("url") == url
                and last.get("item") and last.get("own_buffer") and getattr(srv, "api", None)):
            from urllib.parse import urlsplit

            from ..core import privacy
            from ..services import server_movie, server_vod
            parsed = urlsplit(url)
            fmt = parsed.path.rsplit(".", 1)[-1].lower()
            pl = srv.source(src)
            mode = server_vod.FILM if last["kind"] == "movie" else server_vod.SERIES
            if (pl and (pl.get("kind") or "xtream") == "xtream" and server_vod.offers(pl, mode)
                    and parsed.scheme in ("http", "https") and fmt in ("mp4", "mkv")
                    and not last.get("private") and not privacy.playback_private(last["kind"], last.get("key"))):
                options = dict(pl.get("options") or {}, _kind="xtream", _server=str(pl.get("server") or ""))
                self._server_movie = server_movie.Movie(options, url, fmt)
                return self._server_movie.address
        return None

    def _server_make_room(self, uses: list | None = None, source: str | None = None,
                          idle_only: bool = False) -> None:
        """One connection of the app's own is about to open to *source*
        (the active source when None), next to *uses* (as they are now when
        None): the server lets go of what leaves no room for it. *idle_only*:
        only channels nobody watches (a scheduled recording's)."""
        srv = self._home
        if srv is None:
            return
        try:
            src = self._conn_source() if source is None else source
            listed, key = self._conn_by_account(self._conn_uses() if uses is None else uses, src)
            own = connections.own_count(listed, key) + 1
            gone = srv.restream.make_room(src, own, idle_only=idle_only)
            if gone:
                log.info("server: %d channel(s) let go for the app's own %s", gone,
                         "recording" if idle_only else "viewing")
        except Exception as e:      # never in the way of the person's own viewing
            log.debug("server: no room made: %s", e)

    def _server_rec_room(self, job: dict) -> None:
        """A scheduled recording about to open its own connection (the
        recorder's before_spawn): the server lets go of the channels nobody
        watches that leave no room for it - never one a device watches. Such
        a recording waited for room instead (_rec_held_why counts what
        devices watch, _server_watched_uses), as dopeiptv --server's own
        recorder does."""
        self._server_make_room(None, str(job.get("source") or "") or None, idle_only=True)

    def _server_watched_uses(self, uses: list, source: str) -> list:
        """What the server holds to *source*'s account as connections a
        scheduled recording must count as taken - after the channels nobody
        watches that leave no room are let go: one Use per channel left
        (every one a device watches, or one within the limit)."""
        if self._home is None:
            return []
        self._server_make_room(list(uses), source, idle_only=True)
        n = self._conn_served(source)
        return [connections.Use("server", source)] * max(0, int(n))

    def _rec_ride_server(self, j: dict) -> bool:
        """Scheduled recording *j*, due now, recorded from the buffer the
        server streams its channel from to a device - no connection of its
        own (as dopeiptv --server's recorder rides it). True when it does."""
        srv = self._home
        if srv is None:
            return False
        from ..core.recording import RecordingManager
        pid = str(j.get("source") or "")
        sid = j.get("stream_key") or (j.get(RecordingManager.LATER) or {}).get("stream_id")
        if not pid or sid in (None, ""):
            return False
        s = srv.restream.session_of(pid, str(sid))
        if s is None or not getattr(s, "streaming", False):
            return False
        path = ""
        try:
            path = self.rec.reserve_path(str(j.get("title") or ""), str(j.get("folder") or ""),
                                         str(j.get("channel") or ""))
            span = s.span()
            lead = float(getattr(s, "KEY_LEAD", 0.0))
            carried = RecordingManager.carried_from(j)
            begin = carried if carried is not None else float(j.get("start") or 0.0)
            since = max(begin, float(span[0]) + lead) if span else None
            recorder = s.record(path, since)
        except Exception as e:
            if path:
                self.rec._drop_empty(path)
            log.info("record: %s not from the server's buffer (%s)", for_log(j.get("title")), e)
            return False
        self.rec.ride_player(j, path, recorder, player=False)
        return True

    def _server_in_use_lines(self) -> list[tuple[str, str]]:
        """Nerd > Diagnostics' In use now: what the server holds."""
        srv = self._home
        if srv is None:
            return []
        st = srv.restream.status(wait=False)
        named = self._hsw_titles_ok()
        lines = [("head", tr("inuse_server", n=st["in_use"], total=srv.total()))]
        for ch in st["channels"]:
            who = ", ".join(v["client"] for v in ch["viewers"]) or "-"
            # As In use now on the home server's page: with the parental lock
            # shut, and for a kids profile, who it is for and never what it is.
            name = tr("private_menu") if ch.get("private") else ch["name"] if named else ""
            lines.append(("item", f"• {name} → {who}" if name else f"• {who}"))
        return lines


def _where(who: str) -> str:
    """A browser's address as the question says it."""
    from ..core import home_gate
    return "localhost (127.0.0.1)" if home_gate.this_computer(who) else who
