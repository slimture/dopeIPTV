"""A computer without a window gets its sources from sync: ``dopeiptv --pair``
on its terminal (dopeiptv/terminal.py) and the running server's own rounds
(services/server_sync.py) - the household's sources and settings, never a
profile's own (core/sync.Context.household) - through stand-ins for
dopeiptv.org's /sync/ and /sync/pair/ on 127.0.0.1, no real network."""
from __future__ import annotations

import inspect
import json
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from PyQt6.QtCore import QSettings

from dopeiptv import terminal
from dopeiptv.core import build_check, offline, profiles, sync, sync_pair
from dopeiptv.core.stores import FavoriteStore, PlaylistStore
from dopeiptv.i18n import tr
from dopeiptv.services import server_sync
from tests.test_sync import PROVIDER, Computer, Site
from tests.test_sync_pair import PairSite

ROOT = Path(__file__).resolve().parent.parent
DAY = 86400


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch):
    for var in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(sync, "ENDPOINT", "http://127.0.0.1:9/never/")
    monkeypatch.setattr(sync_pair, "ENDPOINT", "http://127.0.0.1:9/never/")


@pytest.fixture
def sites():
    s, p = Site(), PairSite()
    yield s, p
    s.close()
    p.close()


class Typed(terminal.Console):
    """A terminal whose person types *answers*, one per question."""

    def __init__(self, *answers: str | None) -> None:
        self.answers = list(answers)
        self.asked: list[str] = []
        self.said: list[str] = []

    def ask(self, prompt: str) -> str | None:
        self.asked.append(prompt)
        return self.answers.pop(0) if self.answers else None

    secret = ask

    def say(self, text: str = "") -> None:
        self.said.append(text)

    def all(self) -> str:
        return "\n".join(self.asked + self.said)


def _server(tmp_path: Path, name: str = "server") -> QSettings:
    return QSettings(str(tmp_path / f"{name}.ini"), QSettings.Format.IniFormat)


def _syncing(tmp_path, site, **values) -> tuple[Computer, bytes]:
    """A computer that syncs already, with a playlist and *values*."""
    raw = os.urandom(32)
    a = Computer(tmp_path, "a", sync.derive(raw)[0])
    a.playlists.add(dict(PROVIDER, id="p1"))
    for k, v in values.items():
        a.settings.setValue(k, v)
    a.round(sync.Remote.of(raw, site.url), sync.derive(raw)[1])
    return a, raw


def _pair(server, sites, tmp_path, console, **kw):
    site, pair = sites
    return terminal.pair(server, threading.RLock(), console, endpoint=site.url,
                         pair_endpoint=pair.url, path=tmp_path / "server-sync.json",
                         window=kw.pop("window", False), **kw)


# -- household alone: never a profile's own ------------------------------------------

def test_a_household_computer_collects_the_households_settings_only(tmp_path):
    s = _server(tmp_path)
    for k, v in {"language": "sv", "stream_format": "ts", "theme": "nord",
                 "profiles/me/theme": "dracula", "profiles/kid/accent": "pink",
                 "downloads_dir": "/x", "favorites_p1": "[]"}.items():
        s.setValue(k, v)
    snap = sync.collect(sync.Context(s, household=True), ["settings"])
    assert snap.values["settings"] == {"language": "sv", "stream_format": "ts"}
    assert snap.household
    # A computer with profiles (the window) collects its own as ever.
    assert "theme" in sync.collect(sync.Context(s), ["settings"]).values["settings"]


def test_a_server_never_takes_a_profiles_own_out_of_the_copy_nor_puts_it_here(tmp_path, sites):
    site, _pair_site = sites
    a, raw = _syncing(tmp_path, site, theme="nord", language="sv", downloads_dir="/videos")
    slot, key = sync.derive(raw)
    s = _server(tmp_path)
    state = sync.State(tmp_path / "s.json", slot)
    state.fresh = state.joining = True
    server_sync.run_round(s, threading.RLock(), state, raw, site.url)
    assert s.value("language") == "sv", "the household's settings come"
    assert s.value("theme") is None, "a profile's own never"
    assert s.value("downloads_dir") is None, "nor a downloads_ key"
    assert [p["id"] for p in PlaylistStore(s).playlists()] == ["p1"]
    # The window changes its theme; the server's later rounds leave it be.
    a.settings.setValue("theme", "dracula")
    a.round(sync.Remote.of(raw, site.url), key)
    server_sync.run_round(s, threading.RLock(), state, raw, site.url)
    server_sync.run_round(s, threading.RLock(), state, raw, site.url)
    there = sync.live(sync.unseal(key, sync.Remote.of(raw, site.url).get()[1]), "settings")
    assert there["theme"] == "dracula" and there["language"] == "sv"
    assert s.value("theme") is None


def test_the_window_opened_after_the_servers_join_takes_the_profiles(tmp_path, sites):
    """The state a server's rounds left says nothing of a profile's own
    settings: the window opened there sent its default name and colours over
    everyone's."""
    site, _pair_site = sites
    raw = os.urandom(32)
    remote, key = sync.Remote.of(raw, site.url), sync.derive(raw)[1]

    class Home:
        def __init__(self, name):
            self.path = tmp_path / f"{name}-state.json"
            self.f, self.r = (QSettings(str(tmp_path / f"{name}{x}.ini"),
                                        QSettings.Format.IniFormat) for x in ("", "-r"))
            profiles.migrate(self.f, [self.r], name="Me")
            self.reg = profiles.ProfileStore(self.f)
            self.state = sync.State.load(self.path, sync.derive(raw)[0])

        def round(self, now):
            def own(pid):
                return (profiles.PinnedSettings(self.f, pid), profiles.PinnedSettings(self.r, pid))
            st = self.state
            ctx = sync.Context(*own("me"), PlaylistStore(self.f), registry=self.reg, pin=own)
            ctx.refresh_others()
            snap = sync.collect(ctx, server_sync.CATS)
            st.adopt(snap)
            res = sync.round_trip(remote, key, st.doc, snap, server_sync.CATS, now=now,
                                  fresh=st.fresh, seen=frozenset(st.seen), had=st.had)
            applied, st.doc = sync.apply(ctx, res, snap, sync.collect(ctx, server_sync.CATS),
                                         server_sync.CATS)
            st.took(snap, sync.collect(ctx, server_sync.CATS), applied)
            st.seen |= sync.seen_after(server_sync.CATS, applied)

    now = int(time.time())
    a = Home("a")
    a.reg.update("me", name="Anna", colour="gold")
    a.f.setValue("profiles/me/theme", "nord")
    a.round(now - 100)
    b = Home("b")
    b.f.setValue("profiles/me/theme", "dracula")
    b.state.fresh = b.state.joining = True
    server_sync.run_round(b.f, threading.RLock(), b.state, raw, site.url)
    b.reg.reload()
    b.state = sync.State.load(b.path, b.state.slot)         # the window, opened
    b.round(now + 100)
    a.round(now + 200)
    for pc in (a, b):
        assert (pc.reg.get("me").name, pc.reg.get("me").colour) == ("Anna", "gold")
        assert pc.f.value("profiles/me/theme") == "nord"
    # From then on what is changed there is changed.
    b.f.setValue("profiles/me/theme", "dawn")
    b.round(now + 300)
    a.round(now + 400)
    assert a.f.value("profiles/me/theme") == "dawn"


def test_a_servers_own_copy_keeps_what_it_did_not_put_in_place_as_it_had_it(tmp_path, sites):
    """The state a server writes says what it last took: another computer's
    newer favourites and a profile's newer theme are not in it - a window
    that syncs on this computer later would otherwise send its own older
    ones as changes of its own, made now."""
    site, _ = sites
    a, raw = _syncing(tmp_path, site, theme="nord")
    slot, key = sync.derive(raw)
    s = _server(tmp_path)
    state = sync.State(tmp_path / "s.json", slot)
    state.fresh = state.joining = True
    server_sync.run_round(s, threading.RLock(), state, raw, site.url)
    FavoriteStore(a.settings, "favorites_p1").add("all", {"stream_id": 7, "name": "Seven"})
    a.settings.setValue("theme", "dracula")
    a.round(sync.Remote.of(raw, site.url), key)
    server_sync.run_round(s, threading.RLock(), state, raw, site.url)
    kept = sync.State.load(tmp_path / "s.json", slot).doc["c"]
    assert kept.get("favorites", {}) == {}, "never taken here: as it had them, none"
    assert "theme" not in kept.get("settings", {})
    assert json.dumps(["s", "p1"]) in kept.get("sources", {}), "what it took is kept"
    assert "favorites" in sync.unseal(key, sync.Remote.of(raw, site.url).get()[1])["c"]


# -- dopeiptv --pair -----------------------------------------------------------------------

def test_pair_joins_with_the_short_code_and_says_what_came(tmp_path, sites):
    site, pair = sites
    a, raw = _syncing(tmp_path, site, language="sv")
    made = sync_pair.offer(raw, pair.url)
    s = _server(tmp_path)
    t = Typed(made.code)
    assert _pair(s, sites, tmp_path, t) == 0
    assert sync.code_of(s) == raw, "the sync code where the window keeps it"
    assert "sources" in sync.chosen(s)
    assert [p["id"] for p in PlaylistStore(s).playlists()] == ["p1"]
    assert tr("cli_joined_one") in t.said and "  • Home IPTV" in t.said
    state = sync.State.load(tmp_path / "server-sync.json", sync.derive(raw)[0])
    assert not state.fresh and not state.joining and state.bound
    # The code was asked on the terminal, never in an argument; never logged.
    from dopeiptv.core.log import redact_text
    assert made.code not in redact_text(f"x {made.code} y")
    assert sync.format_code(raw) not in redact_text(f"x {sync.format_code(raw)} y")


def test_pair_takes_the_long_sync_code_too(tmp_path, sites):
    site, _ = sites
    _a, raw = _syncing(tmp_path, site)
    s = _server(tmp_path)
    assert _pair(s, sites, tmp_path, Typed(sync.format_code(raw).lower())) == 0
    assert sync.code_of(s) == raw


@pytest.mark.parametrize("typed, said", [
    ("K7PQM-2XDH9", "sync_err_pair"),           # a pair code nobody offers
    ("hello", "sync_code_bad"),
    ("", "cli_nothing_changed"),
    (None, "cli_nothing_changed"),              # Ctrl+D
])
def test_pair_says_why_nothing_came_and_stores_nothing(tmp_path, sites, typed, said):
    s = _server(tmp_path)
    t = Typed(typed)
    assert _pair(s, sites, tmp_path, t) == 1
    assert tr(said) in t.said
    assert sync.code_of(s) is None and not (tmp_path / "server-sync.json").exists()


def test_pair_asks_about_a_copy_a_month_old_and_no_is_the_default(tmp_path, sites):
    site, pair = sites
    raw = os.urandom(32)
    slot, key = sync.derive(raw)
    a = Computer(tmp_path, "a", slot)
    a.playlists.add(dict(PROVIDER, id="p1"))
    a.round(sync.Remote.of(raw, site.url), key, now=int(time.time()) - 40 * DAY)
    s = _server(tmp_path)
    t = Typed(sync_pair.offer(raw, pair.url).code, "")
    assert _pair(s, sites, tmp_path, t) == 1
    assert any(tr("sync_stale_ask", n=40) in q for q in t.asked)
    assert tr("sync_err_stale") in t.said
    assert sync.code_of(s) is None and PlaylistStore(s).playlists() == []
    t = Typed(sync_pair.offer(raw, pair.url).code, tr("cli_yes"))
    assert _pair(s, sites, tmp_path, t) == 0
    assert sync.code_of(s) == raw and len(PlaylistStore(s).playlists()) == 1


def test_pair_never_asks_the_site_from_a_modified_build(tmp_path, sites):
    site, pair = sites
    _a, raw = _syncing(tmp_path, site)
    made = sync_pair.offer(raw, pair.url)
    seen = len(pair.seen)
    build_check.set_verdict(build_check.Verdict(build_check.MODIFIED))
    s = _server(tmp_path)
    t = Typed(made.code)
    assert _pair(s, sites, tmp_path, t) == 1
    assert build_check.notice("sync") in t.said
    assert len(pair.seen) == seen and sync.code_of(s) is None


def test_pair_leaves_joining_to_the_window_where_one_runs(tmp_path, sites):
    t = Typed("anything")
    assert _pair(_server(tmp_path), sites, tmp_path, t, window=True) == 1
    assert t.said == [tr("cli_window_runs")] and not t.asked


def test_pair_asks_before_it_replaces_a_sync_that_is_on(tmp_path, sites):
    site, pair = sites
    _a, raw = _syncing(tmp_path, site)
    s = _server(tmp_path)
    old = sync.new_code()
    s.setValue(sync.K_CODE, old)
    t = Typed("no")
    assert _pair(s, sites, tmp_path, t) == 1
    assert tr("cli_nothing_changed") in t.said and s.value(sync.K_CODE) == old
    assert _pair(s, sites, tmp_path, Typed(tr("cli_yes"), sync_pair.offer(raw, pair.url).code)) == 0
    assert sync.code_of(s) == raw


def test_pair_shows_held_connection_settings_and_takes_them_only_on_yes(tmp_path, sites):
    site, pair = sites
    raw = os.urandom(32)
    slot, key = sync.derive(raw)
    a = Computer(tmp_path, "a", slot)
    a.playlists.add(dict(PROVIDER, id="p1", name="Pirat\x1b[2J",
                         options={"proxy": "http://proxy.example:3128"}))
    a.round(sync.Remote.of(raw, site.url), key)
    s = _server(tmp_path)
    t = Typed(sync_pair.offer(raw, pair.url).code, "")
    assert _pair(s, sites, tmp_path, t) == 0
    shown = t.all()
    assert "\x1b" not in shown and "\\x1b[2J" in shown, "a terminal's escape shown, not run"
    assert "http://proxy.example:3128" in shown
    assert "proxy" not in (PlaylistStore(s).get("p1").get("options") or {}), "it waits"
    state = sync.State.load(tmp_path / "server-sync.json", slot)
    assert state.held.get("p1", {}).get("proxy") == "http://proxy.example:3128"
    # Joined again, and yes: taken, nothing left waiting.
    s2 = _server(tmp_path, "server2")
    t = Typed(sync_pair.offer(raw, pair.url).code, tr("cli_yes"))
    assert terminal.pair(s2, threading.RLock(), t, endpoint=site.url, pair_endpoint=pair.url,
                         path=tmp_path / "s2.json", window=False) == 0
    assert PlaylistStore(s2).get("p1")["options"]["proxy"] == "http://proxy.example:3128"
    assert sync.State.load(tmp_path / "s2.json", slot).held == {}


def test_the_terminal_shows_words_from_outside_without_their_control_characters():
    assert terminal.printable("Ok\x1b]0;evil\x07 ‮dcba\nnext") == \
        "Ok\\x1b]0;evil\\x07 \\u202edcba\\x0anext"
    assert terminal.printable("فارسی‌ها") == "فارسی‌ها", "a ZWNJ is a letter's"


def test_yes_is_the_word_typed_and_nothing_else():
    for typed in ("yes", " Y ", "YES"):
        assert terminal.yes(Typed(typed), "?")
    for typed in ("", None, "no", "yess", "1"):
        assert not terminal.yes(Typed(typed), "?")
    from dopeiptv.i18n import set_language
    set_language("es")
    try:
        assert terminal.yes(Typed("si"), "?") and terminal.yes(Typed("Sí"), "?")
    finally:
        set_language("en")


# -- the running server keeps in step ------------------------------------------------------

def _other_process_stores(path: Path, code: str) -> None:
    """What `dopeiptv --pair` in another process leaves: the code in the file."""
    script = ("import sys\nfrom PyQt6.QtCore import QSettings\n"
              "s = QSettings(sys.argv[1], QSettings.Format.IniFormat)\n"
              "s.setValue('sync_code', sys.argv[2])\ns.sync()\n")
    subprocess.run([sys.executable, "-c", script, str(path), code], check=True, timeout=60)


def test_a_running_server_takes_up_a_code_stored_meanwhile_and_keeps_in_step(tmp_path, sites):
    site, _ = sites
    a, raw = _syncing(tmp_path, site, language="sv")
    slot, key = sync.derive(raw)
    s = _server(tmp_path)
    clock = [1000.0]
    syncer = server_sync.ServerSync(s, threading.RLock(), endpoint=site.url,
                                    path=tmp_path / "srv.json", clock=lambda: clock[0])
    assert not syncer.look(), "no code yet"
    _other_process_stores(tmp_path / "server.ini", sync.format_code(raw))
    assert syncer.look() and syncer.wait()
    assert [p["id"] for p in PlaylistStore(s).playlists()] == ["p1"]
    assert s.value("language") == "sv"
    # Not again before its time; every half hour after.
    a.playlists.add(dict(PROVIDER, id="p2", server="http://two.example"))
    a.round(sync.Remote.of(raw, site.url), key)
    clock[0] += 60
    assert not syncer.look()
    clock[0] += server_sync.PERIOD
    assert syncer.look() and syncer.wait()
    assert {p["id"] for p in PlaylistStore(s).playlists()} == {"p1", "p2"}


@pytest.mark.parametrize("taken_before", [False, True])
def test_a_server_syncs_only_what_was_chosen_in_the_window(tmp_path, sites, taken_before):
    """Playlists turned off in the window: a server on the same settings
    neither sends the sources nor takes them, and removes none from the copy."""
    site, _ = sites
    a, raw = _syncing(tmp_path, site, language="sv")
    slot, key = sync.derive(raw)
    s = _server(tmp_path)
    path = tmp_path / "srv.json"
    remote = sync.Remote.of(raw, site.url)
    if taken_before:                # synced here until the person turned them off
        state = sync.State(path, slot)
        server_sync.run_round(s, threading.RLock(), state, raw, site.url)
        assert "sources" in state.seen
    mine = PlaylistStore(s)
    mine.add(dict(PROVIDER, id="own", server="http://mine.example", password="only-here"))
    if taken_before:
        mine.remove("p1")
    sync.set_chosen(s, ["favorites", "settings"])
    s.setValue("stream_format", "ts")
    favourite = {"x": {"t": 5, "v": "the window's"}}
    state = sync.State.load(path, slot)
    state.doc["c"]["favorites"] = dict(favourite)
    state.seen.add("favorites")
    sync.write_private(path, state.dump())
    s.setValue(sync.K_CODE, sync.format_code(raw))
    syncer = server_sync.ServerSync(s, threading.RLock(), endpoint=site.url, path=path)
    assert syncer.look() and syncer.wait()
    there = sync.unseal(key, remote.get()[1])
    assert sync.live(there, "settings")["stream_format"] == "ts", "what was chosen goes on"
    got = sync.live(there, "sources")
    assert json.dumps(["s", "p1"]) in got and "only-here" not in json.dumps(there)
    assert [p["id"] for p in PlaylistStore(s).playlists()] == ["own"]
    kept = sync.State.load(path, slot)
    assert "sources" not in kept.seen and "sources" not in kept.doc["c"]
    assert "sources" not in kept.had and "sources" not in kept.known
    assert kept.doc["c"]["favorites"] == favourite and "favorites" in kept.seen
    # Chosen again: both sides' are put together, none is taken for removed.
    sync.set_chosen(s, ["settings", "sources"])
    server_sync.run_round(s, threading.RLock(), kept, raw, site.url)
    assert {p["id"] for p in PlaylistStore(s).playlists()} == {"own", "p1"}
    # Nothing a server syncs chosen: it asks nothing.
    sync.set_chosen(s, ["favorites"])
    calls = len(site.calls)
    idle = server_sync.ServerSync(s, threading.RLock(), endpoint=site.url, path=path)
    assert not idle.look() and len(site.calls) == calls


def test_what_is_turned_off_while_a_servers_round_runs_is_not_put_in_place(
        tmp_path, sites, monkeypatch):
    site, _ = sites
    _a, raw = _syncing(tmp_path, site, language="sv")
    s = _server(tmp_path)
    state = sync.State(tmp_path / "srv.json", sync.derive(raw)[0])
    real = sync.round_trip

    def meanwhile(*a, **kw):
        sync.set_chosen(s, ["settings"])
        return real(*a, **kw)
    monkeypatch.setattr(sync, "round_trip", meanwhile)
    server_sync.run_round(s, threading.RLock(), state, raw, site.url)
    assert s.value("language") == "sv" and not PlaylistStore(s).playlists()
    assert "sources" not in state.doc["c"] and "sources" not in state.seen


def test_a_running_server_syncs_neither_offline_nor_while_the_window_runs(tmp_path, sites):
    site, _ = sites
    _a, raw = _syncing(tmp_path, site)
    s = _server(tmp_path)
    s.setValue(sync.K_CODE, sync.format_code(raw))
    window = [True]
    syncer = server_sync.ServerSync(s, threading.RLock(), window_runs=lambda: window[0],
                                    endpoint=site.url, path=tmp_path / "srv.json")
    calls = len(site.calls)
    assert not syncer.look(), "the window syncs"
    window[0] = False
    offline.set_mode(offline.HAND)
    assert not syncer.look(), "offline"
    assert len(site.calls) == calls
    offline.set_mode(offline.OFF)
    assert syncer.look() and syncer.wait()
    assert len(site.calls) > calls


def test_a_running_server_logs_held_settings_by_name_never_by_value(tmp_path, sites, caplog):
    site, _ = sites
    raw = os.urandom(32)
    slot, key = sync.derive(raw)
    a = Computer(tmp_path, "a", slot)
    a.playlists.add(dict(PROVIDER, id="p1", options={"proxy": "http://secret-proxy.example:1"}))
    a.round(sync.Remote.of(raw, site.url), key)
    s = _server(tmp_path)
    s.setValue(sync.K_CODE, sync.format_code(raw))
    syncer = server_sync.ServerSync(s, threading.RLock(), endpoint=site.url,
                                    path=tmp_path / "srv.json")
    from dopeiptv.core.log import log
    log.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.INFO, logger=log.name):
            assert syncer.look() and syncer.wait()
    finally:
        log.removeHandler(caplog.handler)
    said = caplog.text
    assert "proxy" in said and "a server takes none of them unasked" in said
    assert "secret-proxy" not in said
    assert "proxy" not in (PlaylistStore(s).get("p1").get("options") or {})


def test_a_stale_copy_waits_on_a_server_that_cannot_ask(tmp_path, sites):
    site, _ = sites
    raw = os.urandom(32)
    slot, key = sync.derive(raw)
    a = Computer(tmp_path, "a", slot)
    a.playlists.add(dict(PROVIDER, id="p1"))
    a.round(sync.Remote.of(raw, site.url), key, now=int(time.time()) - 40 * DAY)
    s = _server(tmp_path)
    s.setValue(sync.K_CODE, sync.format_code(raw))
    assert sync.rejoin(tmp_path / "srv.json") is False      # a restore brought the code
    syncer = server_sync.ServerSync(s, threading.RLock(), endpoint=site.url,
                                    path=tmp_path / "srv.json")
    puts = site.puts()
    assert syncer.look() and syncer.wait()
    assert PlaylistStore(s).playlists() == [] and site.puts() == puts


# -- headless.py starts them ---------------------------------------------------------------

def test_the_headless_start_asks_for_the_builds_verdict_and_runs_sync():
    from dopeiptv import headless
    src = inspect.getsource(headless.main)
    assert "build_check.start()" in src
    assert src.index("build_check.start()") < src.index("term.main(argv, settings)")
    assert "start_sync(host)" in src and "syncer.look()" in src
    # Not in standby: the window's stand-in for recordings alone; nor in a
    # throwaway demo (core/demo_folder.py), which has no sources to keep.
    assert ("None if standby_mod.FLAG in argv or demo is not None \\\n"
            "        else start_sync(host)") in src


def _env(tmp_path: Path) -> dict[str, str]:
    env = dict(os.environ, HOME=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path / "config"),
               XDG_CACHE_HOME=str(tmp_path / "cache"), XDG_DATA_HOME=str(tmp_path / "data"),
               QT_QPA_PLATFORM="offscreen", PYTHONPATH=str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""))
    env.pop("DOPEIPTV_LOG", None)
    env.pop("DOPEIPTV_LOG_FILE", None)
    return env


_PAIR_THEN_LOOK = r"""
import atexit, sys
def told():
    bad = [m for m in ("PyQt6.QtWidgets", "PyQt6.QtGui", "mpv") if m in sys.modules]
    sys.stderr.write("LOADED %r\n" % bad)
atexit.register(told)
from dopeiptv.launcher import main
sys.argv = ["dopeiptv", "--pair"]
sys.exit(main())
"""


@pytest.mark.skipif(sys.platform == "win32", reason="the frozen start's own test on Windows")
def test_dopeiptv_pair_runs_without_a_widget_and_reads_its_code_from_the_terminal(tmp_path):
    r = subprocess.run([sys.executable, "-c", _PAIR_THEN_LOOK], cwd=str(tmp_path),
                       env=_env(tmp_path), input="", capture_output=True, text=True, timeout=60)
    assert r.returncode == 1, r.stdout + r.stderr
    assert tr("sync_join_prompt") in r.stdout and tr("cli_nothing_changed") in r.stdout
    assert "LOADED []" in r.stderr, r.stderr
    assert "[dopeIPTV]" not in r.stderr.replace("LOADED", ""), "the log kept off the conversation"


# -- dopeiptv --sync-review -----------------------------------------------------------------

PROXY = "http://proxy.example:3128"


def _held_server(tmp_path, site, own: dict | None = None):
    """A server joined to a copy whose playlist has a proxy; *own*: the
    options its own playlist of the same account had before."""
    raw = os.urandom(32)
    slot, key = sync.derive(raw)
    a = Computer(tmp_path, "a", slot)
    a.playlists.add(dict(PROVIDER, id="p1", name="Pirat\x1b[2J", options={"proxy": PROXY}))
    a.round(sync.Remote.of(raw, site.url), key)
    s = _server(tmp_path)
    if own is not None:
        PlaylistStore(s).add(dict(PROVIDER, id="p1", name="Pirat", options=own))
    state = sync.State(tmp_path / "srv.json", slot)
    state.fresh = state.joining = True
    server_sync.run_round(s, threading.RLock(), state, raw, site.url, join=True)
    assert state.held.get("p1", {}).get("proxy") == PROXY
    return s, raw, state


def _review(s, tmp_path, *answers, window=False):
    t = Typed(*answers)
    out = terminal.sync_review(s, threading.RLock(), t, path=tmp_path / "srv.json", window=window)
    return out, t


def _copy_proxy(site, raw):
    doc = sync.unseal(sync.derive(raw)[1], sync.Remote.of(raw, site.url).get()[1])
    rows = [v for k, v in sync.live(doc, "sources").items() if k == json.dumps(["s", "p1"])]
    return (rows[0].get("options") or {}).get("proxy")


def test_review_shows_here_and_from_sync_and_applies_on_yes(tmp_path, sites):
    site, _ = sites
    s, raw, _state = _held_server(tmp_path, site)
    out, t = _review(s, tmp_path, tr("cli_yes"))
    assert out == 0
    shown = t.all()
    assert tr("sync_review_title") in shown and tr("sync_review_warn") in shown
    assert f"    {tr('sync_review_here')}: {tr('sync_review_none')}" in t.said
    assert f"    {tr('sync_review_new')}: {PROXY}" in t.said
    assert "\x1b" not in shown and "Pirat\\x1b[2J" in shown
    assert tr("sync_held_keep") in shown, "Keep mine named as the window names it"
    assert PlaylistStore(s).get("p1")["options"]["proxy"] == PROXY
    assert sync.State.load(tmp_path / "srv.json", sync.derive(raw)[0]).held == {}
    assert _review(s, tmp_path)[1].said == [tr("cli_review_none")]


def test_keep_mine_without_one_of_its_own_leaves_it_waiting_and_takes_nothing_away(tmp_path, sites):
    """drop_held on a server that came without the proxy would send its lack
    as the newer change and take the proxy from every computer: what it has
    none of its own of waits on."""
    site, _ = sites
    s, raw, state = _held_server(tmp_path, site)
    out, t = _review(s, tmp_path, "")
    assert out == 0 and tr("cli_review_still", what=tr("nerd_proxy")) in t.said
    held = sync.State.load(tmp_path / "srv.json", sync.derive(raw)[0]).held
    assert held["p1"]["proxy"] == PROXY
    state = sync.State.load(tmp_path / "srv.json", sync.derive(raw)[0])
    server_sync.run_round(s, threading.RLock(), state, raw, site.url)
    assert _copy_proxy(site, raw) == PROXY, "nothing taken from the other computers"
    assert "proxy" not in (PlaylistStore(s).get("p1").get("options") or {})


def test_keep_mine_with_one_of_its_own_keeps_it_and_sends_it_as_the_window_does(tmp_path, sites):
    site, _ = sites
    s, raw, _state = _held_server(tmp_path, site, own={"proxy": "http://mine.example:1"})
    out, t = _review(s, tmp_path, "no")
    assert out == 0 and f"    {tr('sync_review_here')}: http://mine.example:1" in t.said
    still = tr("cli_review_still", what="@@").split("@@")[0]
    assert not any(line.startswith(still) for line in t.said), "nothing left waiting"
    state = sync.State.load(tmp_path / "srv.json", sync.derive(raw)[0])
    assert state.held == {}
    server_sync.run_round(s, threading.RLock(), state, raw, site.url)
    assert _copy_proxy(site, raw) == "http://mine.example:1"


def test_keep_own_forgets_only_what_this_computer_has_a_value_of_its_own_for():
    held = {"p1": {"proxy": "http://x", "headers": "A: b", sync._BARE: 1}}
    change = sync.HeldChange("p1", "P", [("proxy", "", "http://x"), ("headers", "B: c", "A: b")],
                             dict(held["p1"]))
    gone, still = sync.keep_own(held, [change])
    assert still == {"proxy"} and not gone
    assert held["p1"] == {"proxy": "http://x", sync._BARE: 1}
    change = sync.HeldChange("p1", "P", [("headers", "B: c", "A: b")], {"headers": "A: b"})
    held = {"p1": {"headers": "A: b"}}
    assert sync.keep_own(held, [change]) == ({"p1"}, set()) and held == {}
    # Values that came while it was looked at are not the ones answered.
    held = {"p1": {"headers": "C: d"}}
    assert sync.keep_own(held, [change]) == (set(), set()) and held == {"p1": {"headers": "C: d"}}


@pytest.mark.parametrize("case, said", [("window", "cli_review_window"), ("off", "cli_review_off")])
def test_review_is_refused_where_the_window_runs_or_sync_is_off(tmp_path, case, said):
    out, t = _review(_server(tmp_path), tmp_path, window=case == "window")
    assert out == 1 and t.said == [tr(said)] and not t.asked


def test_the_running_server_reads_the_answer_and_counts_what_waits(tmp_path, sites):
    site, _ = sites
    s, raw, _state = _held_server(tmp_path, site)
    clock = [1000.0]
    syncer = server_sync.ServerSync(s, threading.RLock(), endpoint=site.url,
                                    path=tmp_path / "srv.json", clock=lambda: clock[0])
    assert syncer.look() and syncer.wait()
    assert syncer.waiting() == 1
    _review(s, tmp_path, tr("cli_yes"))
    clock[0] += 60                      # not due: only the file read again
    assert not syncer.look() and syncer.waiting() == 0


def test_sync_review_starts_without_a_window():
    from dopeiptv.core import commands
    from dopeiptv import headless
    assert commands.without_window(["--sync-review"]) and "--sync-review" in headless.TERMINAL
    assert "sync_review(settings, lock, console)" in inspect.getsource(terminal.main)
