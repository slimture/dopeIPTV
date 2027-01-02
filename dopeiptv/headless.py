"""``dopeiptv --server``: server mode without a window (services/home_server.py)
- for a NAS, a Raspberry Pi, a container or a systemd service.

No widget is imported, nor anything that draws (QtGui): only QtCore
for the settings and its event loop, plain threads for the rest. The same
settings, sources and guides as the app - each served source's guide
downloaded again when it is six hours old (services/guide_keeper.py) - the
household's, never a profile's own (the settings are read as they are, not
through core/profiles.py) - and the usual log (stderr, DOPEIPTV_LOG_FILE,
Nerd's log file).

It records what is scheduled while no window runs (services/server_recorder.py):
the household's scheduled recordings and series rules, each job claimed by
one recorder alone (core/rec_claims.py), counted with the tuner's channels
against the account's limit (``HeadlessHost.app_use``).

Ctrl+C, SIGTERM or the terminal it was started from closing (SIGHUP,
unless ``nohup`` has it ignored) stops it: every recording ends with what it holds, every
viewer is let go, every provider connection closed, the buffers wiped.

``--port N`` listens on N this time (the setting stays); ``--no-discovery``
leaves UDP 65001 alone (another tuner emulator on the computer has it) and
UDP 3676 too - the API's answer to a search of the home network
(core/server_find.py; services/server_api.start_api's *discovery*).
``--other-networks LIST`` takes LIST - networks, ranges or addresses at
home, as the other networks at home are typed - as the networks counted as home
besides this computer's own, in place of Nerd's, this run alone and never
stored (core/home_net.set_run_networks: a container has no window to type
them in); ``--api-port N`` puts the API on N this run alone; ``--remote``
lets paired devices reach the API from away this run alone (core/
remote_find.py, docs/design/remote-access.md - never a standby server);
``--test-away`` does too and takes every device at home but this computer
for one away - its hidden name needed, no pairing - to test a device away
without leaving home (stricter only); ``--router`` asks the router, by PCP,
NAT-PMP or UPnP, to let the API in while devices away are let in, this run
alone - taken away as it stops (providers/port_map.py; a container's host
router answers only with the container on the host's network).
``--library DIR`` (once per folder) shares DIR's films, series and videos
with the paired devices this run alone, beside the folders Settings > Home
server shares (services/server_library.py: a container has no window to
choose them in); a folder that is no folder here, or a disk's root, is
said in the log and left out.
Its API for paired devices (services/server_api.py: https on port 3676,
``nerd_server_api_port``) starts beside the tuner unless ``--no-api`` says
not to, or it is a ``--standby`` on this computer alone; dopeiptvctl on this
computer speaks to it (dopeiptv/ctl.py). A
tuner open to every device of this computer's networks without its token
is said in the log at every start (``open_note``).
``--standby`` is the app's window closed into standby (core/standby.py),
ended once a window runs again and it records nothing (``standby_look``):
unless server mode is on, the tuner and its page on this computer alone -
loopback, any free port, no discovery - and only its recorder for the rest
(``standby_bind``). ``--power-off-when-done`` powers the computer off once
nothing records, is due, is saved as MP4 or is watched for a minute in a
row (core/power_off.py: ``Countdown``); a window that runs again drops it.
A settings file that could not be made readable by this user alone stops
it, until ``--settings-not-private`` says once to go on with that file.

With a sync code it keeps the household's sources and settings in step
(services/server_sync.py: at the start and every half hour, on a thread of
its own; not in ``--standby``, nor while the app's window runs), and a code
``dopeiptv --pair`` stored in another process is taken up at its next look.
``--demo`` is a throwaway server of the app's demo channels, no account
(providers/demo.py: the public test streams, the drawn logos, the made
guide), its settings, key, paired devices and recordings in a folder of its
own - a fresh one, removed when it stops, or ``--demo-folder DIR``, kept -
said in its first log line; this computer's own settings are never read
nor changed (core/demo_folder.py; ``demo_start``, ``demo_seed``). No sync.
``--pair``, ``--restore <file>`` and ``--sync-review`` - from a terminal,
where a computer without a window gets its sources and answers what sync
held back - are dopeiptv/terminal.py's, after the same start's steps.
A restore that waits (core/backup.stage) is put in place as it starts,
before anything reads the settings, unless the app's window or another
``dopeiptv --server`` runs.
"""
from __future__ import annotations

import os
import signal
import sys
import threading
from pathlib import Path
from typing import Any

from . import APP_NAME, BUILD_VERSION, ORG
from .core.log import configure_logging, log, register_secrets

#: The terminal's commands (dopeiptv/terminal.py), started after the
#: start's own steps; launcher.py and dopeiptv.py come here for them as for
#: --server (core/commands.WITHOUT_WINDOW).
TERMINAL = ("--pair", "--restore", "--sync-review")


class HeadlessHost:
    """What the server asks of the app, without a window: the settings
    file, read and written under a lock (the server's threads share it)."""

    POOL_KEEP_S = 120.0
    POOL_BYTES = 2 << 30
    #: What the server's answers say it is (home_server.MARK).
    kind = "headless"

    def __init__(self, settings: Any) -> None:
        self.settings = settings
        self._lock = threading.RLock()
        self._pool: Any = None
        #: What records the scheduled recordings (services/server_recorder.py);
        #: None until it is made, or when it cannot be.
        self.recorder: Any = None
        #: Its sync rounds (services/server_sync.py); None without them.
        self.syncer: Any = None
        #: A ``--standby`` run, the throwaway demo: neither joins sync when
        #: a paired admin asks (services/server_settings.join_refusal).
        self.standby = False
        self.demo = False
        #: The resume file (services/server_continue.py), opened at first use.
        self._resume: Any = None
        #: Where this run listens when ``--port`` (or ``--standby``) chose it:
        #: a change of anything else keeps it as the server's port, never
        #: the stored one - else a client sending the whole settings back
        #: stored the run's port as the setting (as _follow_settings keeps
        #: it); None: the setting's.
        self.run_port: Any = None

    def sources(self) -> list[dict]:
        from .core.stores import PlaylistStore
        with self._lock:
            store = PlaylistStore(self.settings)
            items = store.playlists()
            active = store.active_id
        return sorted(items, key=lambda p: p.get("id") != active)

    def filters(self, pid: str) -> tuple[set[str], set[str], dict[str, int]]:
        from .core import channel_numbers
        from .core.stores import CategoryOverrides, ChannelOverrides
        with self._lock:
            cats = CategoryOverrides(self.settings, f"category_overrides_{pid}")
            chans = ChannelOverrides(self.settings, f"channel_overrides_{pid}")
            numbers = dict(channel_numbers.active(pid))
        hidden = {str(k) for k, e in (chans.data.get("live") or {}).items()
                  if isinstance(e, dict) and e.get("hidden")}
        return cats.excluded_ids("live", include_locked=True), hidden, numbers

    def category_names(self, pid: str) -> dict[str, str]:
        """The names given in the app to *pid*'s live categories: the kids
        rule judges a category by them too ("Fun" renamed "XXX")."""
        from .core.stores import CategoryOverrides
        with self._lock:
            return CategoryOverrides(self.settings, f"category_overrides_{pid}").names("live")

    def catalogue_filters(self, pid: str, mode: str) -> tuple[set[str], set[str]]:
        """What source *pid*'s films or series lists leave out, as server
        mode hands a title out (services/vod_serve.py)."""
        from .services.share import catalogue_filters
        with self._lock:
            return catalogue_filters(self.settings, pid, mode)

    def strm_keys(self) -> dict[str, str]:
        """The .strm files' keys as kept (their hashes), read again from
        the file: the window may have exported or forgotten them meanwhile."""
        from .core import strm_served
        with self._lock:
            try:
                self.settings.sync()
            except Exception as e:
                log.debug("server: the settings not read again: %s", e)
            return strm_served.read_keys(self.settings)

    def forget_strm(self) -> None:
        from .core import strm_served
        with self._lock:
            strm_served.forget(self.settings)

    def strm_titles_path(self) -> str:
        """Where what the .strm exports wrote is kept (core/strm_served.py)."""
        from .core import strm_served
        with self._lock:
            return strm_served.path_for(self.settings)

    def app_use(self, pid: str) -> tuple[int, list[str]]:
        """The connections this computer's recordings hold to *pid*: the
        restream counts them before it opens one for a device."""
        rec = self.recorder
        return rec.connections(pid) if rec is not None else (0, [])

    def app_session(self, pid: str, sid: str) -> Any:
        """A channel a recording keeps streaming: a device tuning to it
        shares its connection."""
        rec = self.recorder
        return rec.session_for(pid, sid) if rec is not None else None

    def recordings(self) -> dict | None:
        """What the server records, waits for and records next (its page)."""
        rec = self.recorder
        return rec.status() if rec is not None else None

    def rec_call(self, fn: Any) -> Any:
        """(the API's threads) *fn* run on the main thread with the recorder
        (services/server_rec.py); LookupError when there is none - its
        claims could not be kept, so it records nothing."""
        rec = self.recorder
        if rec is None:
            raise LookupError("no recorder")
        return rec.call(fn)

    def resume_call(self, profile: str, source: str, fn: Any) -> Any:
        """(the API's threads) *fn* given profile *profile*'s resume points of
        *source* (services/server_continue.py): the resume file the window
        keeps them in too, read again first - a window that runs meanwhile
        writes it - and written at once, under the lock."""
        from PyQt6.QtCore import QSettings

        from .core.profiles import PinnedSettings
        from .services.resume import ResumeStore
        with self._lock:
            rs = self._resume
            if rs is None:
                rs = self._resume = QSettings(QSettings.Format.IniFormat,
                                              QSettings.Scope.UserScope, ORG, "resume")
            try:
                rs.sync()
            except Exception as e:  # noqa: BLE001 - what it has, then
                log.debug("server: the resume file not read again: %s", e)
            try:
                return fn(ResumeStore(PinnedSettings(rs, profile), source))
            finally:
                try:
                    rs.sync()
                except Exception as e:  # noqa: BLE001 - written at the next
                    log.debug("server: the resume file not written yet: %s", e)

    def local_source(self) -> str:
        """The source whose resume points hold the files'
        (services/server_library.py): the one the app uses now, whose store
        its Local files keeps them in ("" for none)."""
        from .core.stores import PlaylistStore
        with self._lock:
            return str(PlaylistStore(self.settings).active_id or "")

    def sync_waiting(self) -> int:
        """How many connection settings from sync wait for a person (its
        page says so, and how to look at them: ``dopeiptv --sync-review``)."""
        syncer = self.syncer
        return syncer.waiting() if syncer is not None else 0

    def pool(self) -> Any:
        with self._lock:
            if self._pool is None:
                from .core.dvr_pool import DvrPool
                from .core.dvr_store import memory_base, sweep_abandoned
                base = dvr_base()
                sweep_abandoned(base)
                try:
                    # A private session's buffer in memory out of a disk's
                    # reach (services/server_sessions.py), else none at all.
                    memory = memory_base()
                except Exception as e:  # noqa: BLE001 - never in the way of the server
                    log.debug("server: no buffer in memory: %s", e)
                    memory = None
                self._pool = DvrPool(base, self.POOL_KEEP_S, self.POOL_BYTES, memory=memory)
            return self._pool

    def save(self, changes: dict[str, str]) -> Any:
        from .services.home_server import K_PORT, read_config
        with self._lock:
            for key, value in changes.items():
                if value == "":
                    self.settings.remove(key)
                else:
                    self.settings.setValue(key, value)
            self.settings.sync()
            cfg = read_config(self.settings)
        if self.run_port is not None and K_PORT not in changes:
            cfg.port = self.run_port()
        if "nerd_server_open" in changes:
            open_note(cfg)              # a paired admin opened the tuner: said as at a start
        return cfg

    def page(self) -> tuple[bytes, str]:
        from .core import server_page
        from .i18n import current_language, is_rtl, tr
        dark, light = palettes()
        return server_page.render(dark, light, {k: tr(k) for k in server_page.WORDS},
                                  current_language(), is_rtl())

    def palettes(self) -> tuple[dict[str, str], dict[str, str]]:
        """The app's dark and light colours for the web player's page."""
        return palettes()

    #: How long the buffers' files are waited for as the server ends.
    FILES_WAIT_S = 6.0

    def close(self) -> None:
        """The buffers let go, and their files gone before the process ends
        with the threads that delete them: up to POOL_BYTES of what was
        watched lay on the disk until the next start otherwise."""
        import time
        pool, self._pool = self._pool, None
        if pool is not None:
            sessions = pool.sessions
            pool.close_all(wait=3.0)
            until = time.monotonic() + self.FILES_WAIT_S
            for s in sessions:
                s.join(until - time.monotonic())


def dvr_base() -> Path:
    """Where the buffers keep their segments: the app's own folder for them
    (a demo's in its own folder: core/app_folders.cache)."""
    from .core import app_folders
    loc = app_folders.cache()
    return Path(loc or Path.home() / ".cache" / "dopeiptv") / "dvr"


def palettes() -> tuple[dict[str, str], dict[str, str]]:
    """The app's default dark and light colours for the browser page (no
    profile's look: the server is the household's)."""
    from .ui.theme import THEMES, on_accent, resolve_accent
    out = []
    themes: Any = THEMES
    for key in ("graphite", "light"):
        pal = {k: v for k, v in themes[key].items() if isinstance(v, str)}
        pal["accent"] = resolve_accent(key, "blue", None)[0]
        pal["on_accent"] = on_accent(pal["accent"])
        out.append(pal)
    return out[0], out[1]


def _follow_settings(server: Any, host: HeadlessHost, port_given: bool) -> None:
    """What the app's window changed in the server's settings meanwhile (the
    same file), taken in: the sources, the tuners - and the port, unless
    ``--port`` chose it for this run."""
    from .services.home_server import read_config
    try:
        with host._lock:
            host.settings.sync()
            cfg = read_config(host.settings)
        if port_given:
            cfg.port = server.config.port
        if cfg != server.config:
            server.refresh(cfg)
            if not port_given and cfg.port != server.port:
                server.move(cfg.port)
    except Exception as e:
        log.debug("server: settings not read again: %s", e)


def taken_note(taken: Any) -> str:
    """The log's words for a port found in use (home_server.Taken): whose it
    is, and the port free next - nothing is changed."""
    from .services import home_server as hs
    who = {hs.HOLDER_WINDOW: "dopeIPTV's own server has it - the app's window, with server "
                             "mode on (Settings > Home server)",
           hs.HOLDER_APP: "another of dopeIPTV's own servers has it - the phone remote, the "
                          "remote API or the server's API",
           hs.HOLDER_HEADLESS: "dopeIPTV's own server has it - another `dopeiptv --server`",
           hs.HOLDER_OURS: "dopeIPTV's own server has it - the app's window or another "
                           "`dopeiptv --server`"}.get(taken.holder, "another program uses it")
    nxt = (f"port {taken.free} is free: start with --port {taken.free}" if taken.free
           else "none of the next ports is free")
    return f"port {taken.port} is taken: {who}; {nxt}"


def open_note(cfg: Any) -> str:
    """What the tuner is open to without its token, logged at every start
    while it is every device of this computer's networks (what a server set
    up before 1.6.9 keeps, and what 1.6.9 to 1.7.3 set unasked when server
    mode was first turned on) - nothing is changed here. Returns the line
    ("") when there is nothing to say."""
    from .services import home_server as hs
    if cfg.open != hs.OPEN_HOME:
        return ""
    nets = ", ".join(str(n) for n in hs.home_networks()) or "this computer's own networks"
    line = (f"server: every device on {nets} can use the tuner and watch without its token. "
            "dopeIPTV may have set this itself - for a server set up before 1.6.9, and by mistake "
            "when server mode was first turned on in 1.6.9 to 1.7.3: keep it only if you chose "
            "it. To let in only the devices that need it, in the app: Settings > Nerd > Remote "
            "and automation > Server mode > Devices without the token")
    log.warning("%s", line)
    return line


#: How often --power-off-when-done looks, so its minute's notice is kept to
#: within a few seconds.
POWER_LOOK_S = 10.0


def standby_bind(argv: list[str], settings: Any) -> bool:
    """Whether this run is a standby on this computer alone: ``--standby``
    while server mode is off - on, the person chose its network."""
    from .core import standby
    if standby.FLAG not in argv:
        return False
    from .services.home_server import switched_on
    try:
        return not switched_on(settings)
    except Exception:
        return True


def power_off_look(recorder: Any, countdown: Any, clock: Any = None) -> str:
    """(--power-off-when-done, every POWER_LOOK_S) The countdown moved on
    by what keeps the computer on now; "now" once it is to power off."""
    import time

    from .core import power_off
    from .services.server_recorder import WINDOW_RUNS
    if recorder is None:
        return ""
    now = (clock or time.time)()
    try:
        if countdown.until is None:     # every recording listed as it started
            countdown.until = power_off.last_end(list(recorder.rec.jobs), now)
        why = recorder.power_off_blocker(now, countdown.until)
    except Exception as e:
        log.warning("server: power off when done - not looked at: %s", e)
        why = "unknown"
    step = countdown.tick("" if why == WINDOW_RUNS else why, now, window=why == WINDOW_RUNS)
    hold = getattr(getattr(recorder, "rec", None), "hold_analysis", None)
    if callable(hold) and step in ("notice", "kept", "dropped"):
        # comskip starts nothing new while the computer is about to power off.
        hold(step == "notice")
    if step == "notice":
        log.info("server: the recordings are done - the computer powers off in %d s",
                 int(power_off.NOTICE_S))
    elif step == "kept":
        log.info("server: power off put off - %s", why)
    elif step == "dropped":
        log.info("server: the app's window runs again - no power off this time")
    return step


def power_off_asked(recorder: Any) -> Any:
    """(every second, while no power off is chosen) A window of this
    computer that closes asked this server to power the computer off when
    the recordings are done (core/rec_claims.ask_power_off): its Countdown,
    as if started with --power-off-when-done - None when none asked, or
    where this computer cannot be powered off from here (the ask is left
    there: the window sees it not taken and stays open)."""
    from .core import power_off
    claims = getattr(recorder, "claims", None)
    if claims is None or not (power_off.available() and power_off.command()):
        return None
    try:
        if not claims.power_off_asked():
            return None
    except Exception as e:
        log.debug("server: a power off asked not looked at: %s", e)
        return None
    log.info("server: the app's window asked - the computer powers off once the recordings "
             "are done")
    return power_off.Countdown()


def standby_look(recorder: Any, lifetime: Any, clock: Any = None) -> bool:
    """(--standby, every POWER_LOOK_S) Whether the standby server ends now:
    a window runs again and it records nothing itself (core/standby.Lifetime)
    - or it has no recorder at all (its claims could not be kept)."""
    import time
    if recorder is None:
        # It cannot record, and recording in the window's place is all a
        # standby server is for.
        log.warning("server: it records nothing - standby ends")
        return True
    try:
        window, recording = recorder.window_runs(), recorder.records_here()
    except Exception as e:
        log.debug("server: standby - not looked at: %s", e)
        return False
    if lifetime.ends(window, recording, (clock or time.monotonic)()):
        log.info("server: the app's window runs again - standby ends")
        return True
    return False


def restore_at_start(settings: Any) -> bool | None:
    """A restore that waits (core/backup.stage: the window's, or one put
    there while a server ran) put in place now, before anything reads the
    settings - unless the app's window runs, or another ``dopeiptv
    --server`` (this one, started beside it, is about to find its port
    taken): either holds its stores in memory and would write them over it,
    and it goes in place as that one starts again. None when none was put
    in place, else whether it went in."""
    from .core import backup, rec_claims
    if not os.path.exists(backup.pending_path()):
        return None
    claims = rec_claims.for_settings(settings, rec_claims.SERVER)
    try:
        others = (claims is None or claims.present(rec_claims.WINDOW)
                  or claims.present(rec_claims.SERVER))
    except OSError:
        others = True
    if others:
        log.info("restore: a backup waits - the app's window or another server runs (or "
                 "may: not known), so it is put in place as that starts again")
        return None
    ok = backup.put_back_waiting()
    settings.sync()
    return ok


def keep_running() -> None:
    """An exception nothing caught is logged, and the server goes on. PyQt6
    ends the process (qFatal) for one raised in a slot of the event loop -
    the recorder's tick, a timer here - while Python's own hook is in
    place: one bad look would end every recording and every stream. The
    window's start has the same (app.py's crash hooks)."""
    import traceback

    def hook(exc_type: Any, exc: Any, tb: Any) -> None:
        try:
            text = "".join(traceback.format_exception(exc_type, exc, tb)).rstrip()
            log.error("server: an exception nothing caught - it goes on\n%s", text)
        except Exception:
            pass

    sys.excepthook = hook
    threading.excepthook = lambda args: hook(args.exc_type, args.exc_value, args.exc_traceback)
    sys.unraisablehook = lambda args: hook(args.exc_type, args.exc_value, args.exc_traceback)


def stop_signals(handler: Any) -> None:
    """The signals that stop the server, handed to *handler*: Ctrl+C,
    SIGTERM and - where there is one - SIGHUP, which the system sends as
    the terminal or the ssh session it was started from closes and which
    otherwise ends the process at once, nothing ended as it should. One
    set to be ignored (``nohup``) stays ignored."""
    signal.signal(signal.SIGINT, handler)
    signal.signal(signal.SIGTERM, handler)
    hup = getattr(signal, "SIGHUP", None)
    if hup is not None and signal.getsignal(hup) is not signal.SIG_IGN:
        signal.signal(hup, handler)


def _arg(argv: list[str], name: str) -> str | None:
    if name in argv:
        i = argv.index(name)
        return argv[i + 1] if i + 1 < len(argv) else None
    return None


def _args(argv: list[str], name: str) -> list[str]:
    """Every value *name* is given (``--library A --library B``)."""
    return [argv[i + 1] for i, a in enumerate(argv[:-1]) if a == name]


def _own_core() -> Any:
    """The app's own player, loaded the first time something is recorded with it."""
    from .media.dope_core import MPV
    return MPV


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # importlib whole on this thread before any other starts: a first import
    # of it on a worker thread, beside another's, could leave the import
    # machinery half made on Python 3.12.3 (NameError: name 'sys').
    import importlib.util  # noqa: F401
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")
    # As the window's start has it (app.py): a file or a channel on its way out
    # takes the interpreter lock for every 16 KB, and waited out 5 ms for it
    # each time while the guide was read: 22 MB/s instead of some 300.
    sys.setswitchinterval(0.001 if sys.platform == "win32" else 0.0002)
    configure_logging()
    from .core import player_exec
    player_exec.own_core = _own_core
    keep_running()
    terminal = any(a in TERMINAL for a in argv)
    # A throwaway demo server: everything in a folder of its own, said in
    # the first line, before anything reads a setting.
    demo = demo_start(argv)
    if demo is False:
        return 2
    if terminal:
        from . import terminal as term
        term.quiet_log()
    # Nothing to dopeiptv.org until the sources are known to check it against.
    from .core import site_out
    site_out.require_settings()
    log.info("%s starting %s, without a window", BUILD_VERSION,
             "from the terminal" if terminal else "as a server")
    # Official, modified or from source (core/build_check.py): worked out on
    # a thread of its own, as the window's start does - a modified build
    # asks nothing of dopeiptv.org (sync, the pair code).
    try:
        from .core import build_check
        build_check.start()
    except Exception as e:
        log.warning("build: check not started (%s)", e)
    from PyQt6.QtCore import QCoreApplication, QTimer
    # The names the app's folders are made from (its cache: the guides, the
    # buffers), as the window has them.
    QCoreApplication.setOrganizationName(ORG)
    QCoreApplication.setApplicationName(APP_NAME)
    # QtCore's event loop, for the recorder's timers (core/recording.py) -
    # no window, nothing drawn.
    app = QCoreApplication.instance() or QCoreApplication([APP_NAME])
    # This computer's interfaces as the window reads them: on macOS Qt's
    # network library, loaded here on the main thread - there is no list of
    # Linux's own there (core/home_net.network_module); never on Linux.
    from .core import home_net
    home_net.network_module(load=True)
    from .core import settings_files
    from .core import app_folders
    app_folders.point_home()
    settings_files.protect()            # the logins and tokens: this user's alone
    from .core.source_files import private_cache
    private_cache()                     # the providers' lists in the cache too
    settings = app_folders.main_settings()      # a demo's in its own folder
    if settings_files.not_private() and "--settings-not-private" in argv:
        value = settings.value(settings_files.ACCEPTED_KEY, "")
        for path in settings_files.not_private():
            value = settings_files.with_accepted(value, path)
        settings.setValue(settings_files.ACCEPTED_KEY, value)
    exposed = settings_files.waiting(settings.value(settings_files.ACCEPTED_KEY, ""))
    if exposed:
        # Every login and token is in them: no server on them until the
        # person says so - once, for those files; every one named.
        for path in exposed:
            log.error("server: %s could not be made readable by this user alone - it holds "
                      "logins, and other accounts on this computer may read it. Move the "
                      "settings to a drive that keeps permissions, or start once with "
                      "--settings-not-private to go on with it as it is", path)
        return 2
    if not terminal:
        restore_at_start(settings)
    from .core import nerd
    from .i18n import set_language
    set_language(str(settings.value("language", "en") or "en"))
    nerd.install(settings)
    try:
        # As the window's start does: a source an older release named by
        # its address with the login in it named by its host, and M3U
        # sources onto stable channel ids.
        from .core import m3u_ids
        from .core.stores import PlaylistStore
        from .providers.epg import _epg_cache_dir
        store = PlaylistStore(settings)
        try:
            store.rename_login_names()
        except Exception as e:
            log.warning("sources: not renamed: %s", e)
        m3u_ids.start(settings, store.playlists(), str(_epg_cache_dir()))
    except Exception as e:
        log.warning("m3u ids: not moved: %s", e)
    if terminal:
        from . import terminal as term
        return term.main(argv, settings)
    if demo is not None:
        demo_seed(settings)
    from .services.home_server import (
        HomeServer, app_ports, avoided_ports, ctl_command, look_at_port, port_taken, read_config,
    )
    host = HeadlessHost(settings)
    host.demo = demo is not None
    from .services.home_server import K_DEVICE, open_mode
    # A server run before 1.6.9 without a window keeps its tuner as it was.
    open_mode(settings, ran_before=bool(str(settings.value(K_DEVICE, "") or "").strip()))
    cfg = read_config(settings)
    register_secrets(cfg.token)
    standby = standby_bind(argv, settings)
    host.standby = "--standby" in argv
    if not standby:
        open_note(cfg)
    port = _arg(argv, "--port")
    if port is not None:
        try:
            cfg.port = int(port)
        except ValueError:
            cfg.port = -1
        if not 0 <= cfg.port < 65536:
            # Past 65535 the bind raised OverflowError, not the OSError a
            # port in use is: a traceback instead of a line. (0: any free one.)
            log.error("server: --port takes a number from 0 to 65535")
            return 2
    if standby and port is None:
        cfg.port = 0                    # any free one: the window's own server's may be in use
    if "--other-networks" in argv and not standby:
        from .core import home_net
        bad = home_net.set_run_networks(_arg(argv, "--other-networks") or "")
        if home_net.run_networks() is None:
            why = "; ".join(f"{b.text[:60]} - {b.reason}" for b in bad[:4]) or "none named"
            log.error("server: --other-networks takes networks, ranges or addresses at home "
                      "(a /22 at most each): %s", why)
            return 2
        log.info("server: counted as home this run besides this computer's own networks: %s",
                 home_net.run_networks())
    api_at: int | None = None
    if "--api-port" in argv and not standby:
        try:
            api_at = int(_arg(argv, "--api-port") or "")
        except ValueError:
            api_at = -1
        if not 1024 <= api_at < 65536 or api_at == cfg.port:
            log.error("server: --api-port takes a number from 1024 to 65535, "
                      "not the tuner's own port")
            return 2
    no_udp = "--no-discovery" in argv or standby
    server = HomeServer(host, cfg, bind="127.0.0.1" if standby else "0.0.0.0",
                        discovery_port=0 if no_udp else 65001,
                        make_client=demo_client() if demo is not None else None)
    if port is not None or standby:
        # The run's port - any free one's once bound for 0 - kept through a
        # change of anything else, from a device or the page (HeadlessHost.save).
        host.run_port = lambda: server.config.port or server.port
    stop = threading.Event()

    def ask_stop(signum: int, _frame: Any) -> None:
        log.info("server: stopping (signal %d)", signum)
        stop.set()
    # Before it listens: a stop asked while it starts is a stop.
    stop_signals(ask_stop)
    try:
        server.start()
    except OSError as e:
        server.stop()                   # its restream's thread, started with it
        if port_taken(e):
            taken = look_at_port(cfg.port, avoided_ports(settings), server.bind,
                                 apps=app_ports(settings))
            log.error("server: cannot listen on port %d (%s) - %s", cfg.port, e, taken_note(taken))
        else:
            log.error("server: cannot listen on port %d (%s)", cfg.port, e)
        host.close()
        return 2
    # Its page: its address alone, no secret in it - the browser asks to be
    # allowed and dopeiptvctl page allows it (services/home_server.PageKeys).
    base = server.base()
    log.info("server: settings in a browser at %s/ - a browser there is allowed with: %s",
             base, ctl_command("page"))
    if "--no-api" not in argv and not standby:
        # Its API for paired devices, beside the tuner (services/server_api.py).
        from .services.server_api import start_api
        server.api = start_api(server, settings, host._lock, discovery=not no_udp, port=api_at,
                               remote=True if "--remote" in argv else None,
                               test_away="--test-away" in argv,
                               router=True if "--router" in argv else None,
                               library=_args(argv, "--library"))
        if server.api is not None and server.api.remote:
            log.info("server: paired devices may reach its API from away - on the internet it "
                     "answers only under a paired device's hidden name")
        if server.api is not None and server.api.test_away:
            log.warning("server: --test-away - every device at home but this computer is taken "
                        "for one away: its hidden name is needed and no device can pair (a test)")
    if sys.stdout.isatty():
        sys.stdout.write(f"dopeIPTV server: {base}/ - a browser there is allowed with: "
                         f"{ctl_command('page')}\n")
        if server.api is not None:
            sys.stdout.write(f"dopeIPTV server API: port {server.api.port}, key "
                             f"{server.api.identity.pin_text} - pair a device with: "
                             f"{ctl_command('pair new')}\n")
        sys.stdout.flush()
    host.recorder = start_recorder(server, host, standby="--standby" in argv)
    if standby:
        log.info("server: in standby - recording what is scheduled; the tuner on this "
                 "computer alone")
    from .core import power_off
    # In a list: a window that closes may ask for it later (power_off_asked).
    counting = [power_off.Countdown() if "--power-off-when-done" in argv else None]
    if counting[0] is not None:
        log.info("server: the computer powers off once the recordings are done")
    from .core import standby as standby_mod
    lifetime = standby_mod.Lifetime() if standby_mod.FLAG in argv else None
    if lifetime is not None and host.recorder is None and standby_look(None, lifetime):
        stop.set()                      # at once: the window sees it gone and stays open
    look_every = int(POWER_LOOK_S / 0.25)
    from .core import stay_awake
    awake, awake_every = stay_awake.StayAwake(), int(stay_awake.LOOK_S / 0.25)
    ticks = [0]
    syncer = host.syncer = None if standby_mod.FLAG in argv or demo is not None \
        else start_sync(host)

    def look() -> None:
        # Python's signal handlers run between these: Ctrl+C and SIGTERM
        # end the loop within a quarter of a second.
        if stop.is_set():
            app.quit()
            return
        ticks[0] += 1
        if ticks[0] % 120 == 0:
            _follow_settings(server, host, port is not None or standby)
            if syncer is not None:
                syncer.look()
        if lifetime is not None and ticks[0] % look_every == 0 \
                and standby_look(host.recorder, lifetime):
            stop.set()
            return
        if ticks[0] % awake_every == 0:
            jobs = getattr(getattr(host.recorder, "rec", None), "jobs", ())
            awake.look(server.media_traffic.sent(), stay_awake.records(jobs))
        if counting[0] is None and ticks[0] % 4 == 0:
            counting[0] = power_off_asked(host.recorder)
        countdown = counting[0]
        if countdown is not None and ticks[0] % look_every == 0:
            if power_off_look(host.recorder, countdown) == "now":
                why = power_off.run()
                if why:
                    log.warning("server: the computer could not be powered off - %s", why)
                else:
                    log.info("server: powering the computer off")
                    stop.set()
    timer = QTimer()
    timer.setInterval(250)
    timer.timeout.connect(look)
    timer.start()
    try:
        if not stop.is_set():
            app.exec()
    finally:
        timer.stop()
        awake.close()
        if syncer is not None:
            syncer.close()              # a round that runs ends whole first
        recorder, host.recorder = host.recorder, None
        if recorder is not None:
            recorder.close()            # every recording ends, what it holds kept
        # A guide parser is this program too: one still running would hold
        # its files after the server is gone (providers/epg.stop_parsers).
        from .providers.epg import stop_parsers
        stop_parsers()
        server.stop()
        host.close()
        if recorder is not None:
            recorder.after_close()      # the command after each, the buffers let go
        log.info("server: done")
    return 0


#: The throwaway demo server (core/demo_folder.py), and where it keeps it all
#: instead of a folder of its own.
DEMO, DEMO_FOLDER = "--demo", "--demo-folder"


def demo_start(argv: list[str]) -> Any:
    """``--demo``: a throwaway server of the app's demo channels
    (providers/demo.py) - its folder made (core/demo_folder.make: a fresh
    one, removed when it stops, or ``--demo-folder DIR``, kept) and every
    setting, key, guide copy and recording sent there (``point``), said in
    the first log line, and in the lines after it what a Mac may ask and
    what is missing (``demo_notes``). None without
    ``--demo``; False - said - when it cannot be (a folder that is not the
    demo's, a terminal command or ``--standby`` beside it, Windows:
    core/demo_folder.available)."""
    if DEMO not in argv:
        if DEMO_FOLDER in argv:
            log.error("server: --demo-folder goes with --demo")
            return False
        return None
    from .core import demo_folder
    from .core import standby as standby_mod
    if not demo_folder.available():
        log.error("server: no demo - %s", demo_folder.NOT_HERE)
        return False
    if any(a in TERMINAL for a in argv) or standby_mod.FLAG in argv:
        log.error("server: --demo is a server of its own - no --pair, --restore, --sync-review "
                  "or --standby beside it")
        return False
    given = _arg(argv, DEMO_FOLDER)
    if DEMO_FOLDER in argv and not given:
        log.error("server: --demo-folder takes a folder")
        return False
    try:
        folder = demo_folder.make(given)
        demo_folder.point(folder)
    except (demo_folder.DemoError, OSError) as e:
        log.error("server: no demo - %s", e)
        return False
    if folder.own:
        import atexit
        atexit.register(demo_folder.remove, folder)
    log.info("demo: a throwaway demo server of the app's demo channels - its settings, key, "
             "paired devices and recordings in %s, %s; this computer's own settings are neither "
             "read nor changed", folder.path,
             "removed when it stops" if folder.own else "kept when it stops")
    for level, line in demo_notes(argv):
        log.log(level, "%s", line)
    return folder


def demo_notes(argv: list[str], platform: str | None = None,
               player: Any = None, has_module: Any = None) -> list[tuple[int, str]]:
    """What the demo's first lines say after the one naming its folder, in
    plain words: on macOS what the Mac may ask of the person, and on every
    system what is missing - the app's player (the demo's HLS channels do not
    play without it) or the cryptography package (the API for paired devices is
    off without it: an Intel Mac has no wheel of it). (log level, line)."""
    import importlib.util
    import logging
    mac = (sys.platform if platform is None else platform) == "darwin"
    out: list[tuple[int, str]] = []
    if mac:
        out.append((logging.INFO,
                    "demo: macOS may ask two things - allow Terminal (or dopeIPTV, started from "
                    "its app) to find devices on your local network (System Settings > Privacy "
                    "& Security > Local Network), and allow Python (or dopeIPTV) to accept "
                    "incoming network connections when the firewall asks. The iPhone or Apple "
                    "TV must be on the same Wi-Fi as this Mac"))
    if player is None:
        from .core.own_convert import available as player
    if not player():
        out.append((logging.WARNING,
                    "demo: the app's player was not found - the demo's HLS channels will not "
                    "play; the API, pairing, the channel list and the guide still work"))
    if "--no-api" not in argv:
        def found(name: str) -> bool:
            try:
                return importlib.util.find_spec(name) is not None
            except (ImportError, ValueError):
                return False
        if not (has_module or found)("cryptography"):
            out.append((logging.WARNING,
                        "demo: no cryptography package - the API for paired devices is off: no "
                        "pairing and no mDNS announcement; the tuner and its page still work"
                        + (" (an Intel Mac has no wheel of it)" if mac else "")))
    return out


def demo_seed(settings: Any) -> None:
    """The demo's settings: its channels the one source (providers/demo.py)
    and as many tuners as it has channels - its streams are free test
    streams, no account counts them."""
    from .core.stores import PlaylistStore
    from .providers import demo
    from .services.home_server import K_TUNERS
    store = PlaylistStore(settings)
    if store.get(demo.SOURCE_ID) is None:
        store.add(demo.server_source())
    if not str(settings.value(K_TUNERS, "") or "").strip():
        settings.setValue(K_TUNERS, str(len(demo.CHANNELS)))
    settings.sync()


def demo_client() -> Any:
    """What makes the demo server's clients: the demo's own a DemoClient."""
    from .providers import demo
    return demo.make_client


def start_sync(host: HeadlessHost) -> Any:
    """The server's sync rounds (services/server_sync.py) on the host's
    settings and lock, the first look now. None when it cannot be made."""
    try:
        from .services.server_sync import ServerSync

        def window_runs() -> bool:
            rec = host.recorder
            return bool(rec.window_runs()) if rec is not None else False

        syncer = ServerSync(host.settings, host._lock, window_runs=window_runs)
        syncer.look()
        return syncer
    except Exception as e:              # never in the way of the tuner
        log.warning("server: sync not started - %s", e)
        return None


def start_recorder(server: Any, host: HeadlessHost, standby: bool = False) -> Any:
    """The server's recorder of what is scheduled (services/server_recorder.py),
    on a settings object of its own (it runs on this thread, the server's
    requests on theirs). None when it cannot keep its claims. *standby*: a
    ``--standby`` run, said in its presence."""
    from .core import app_folders
    from .services import server_recorder
    try:
        recorder = server_recorder.start(app_folders.main_settings(), server, host.pool,
                                         standby=standby)
    except Exception as e:              # never in the way of the tuner
        log.warning("server: records nothing - %s", e)
        return None
    if recorder is not None:
        server.also_guides = recorder.guide_sources
    return recorder
