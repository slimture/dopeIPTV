"""Suite-wide: cyclic garbage collection on the main thread only, between
tests - what the app does with dopeiptv/core/gcguard.py. Left automatic, a
collection triggered on a pool or cast thread tore Qt objects down off the
main thread, and the suite segfaulted under load in a QTimer's lambda."""
import collections
import faulthandler
import gc
import hashlib
import json
import os
import tempfile
import time

import pytest

from dopeiptv.core.gcguard import collect_due
from dopeiptv.core.host_libs import own_library
from tests import no_internet, shard

_state = {"last_full": time.monotonic()}

# The app's caches (channel lists, guides) for this run only: a test process
# has no application name, so they went straight into ~/.cache (lists_a.d,
# lists_main.d), and a list cached by an earlier run could stand in for a
# server that did not answer. Child processes inherit it.
os.environ["XDG_CACHE_HOME"] = tempfile.mkdtemp(prefix="dopeiptv-test-cache-")
# Log files and the crash file (core/report.py) too: never the real ones.
os.environ["XDG_STATE_HOME"] = tempfile.mkdtemp(prefix="dopeiptv-test-state-")
# A real-window test runs its window in a child process that prints what it
# saw and ends with os._exit(0), which skips flushing stdout. Into a pipe that
# output is buffered, so it was lost - "exit 0, stdout=''" on the CI runner,
# while a shell that sets PYTHONUNBUFFERED passed. Children inherit this.
os.environ["PYTHONUNBUFFERED"] = "1"
# And a child that dies in Qt or mpv says where, instead of exiting with
# nothing but a Qt warning on stderr (as on a Windows run).
os.environ["PYTHONFAULTHANDLER"] = "1"
# The app's own player, built in player/, here and in every child: a child
# imports the app's modules without its start, which names the player.
if own_library():
    os.environ["PYTHONPATH"] = os.pathsep.join(
        p for p in (os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "player", "python"),
                    os.environ.get("PYTHONPATH", "")) if p)
# Offline mode by itself follows the system's word on the network
# (core/offline.py): never this machine's in a test - a laptop on a train
# would see every window offline. A test that wants it says a word of its
# own (DOPEIPTV_NETWORK=disconnected) in its child's environment.
os.environ["DOPEIPTV_NETWORK"] = "0"
# No test reaches the internet (tests/no_internet.py): here, and in every
# program a test starts - this folder's sitecustomize first on their path.
# A proxy of the machine's would carry the requests past the guard: none.
no_internet.install()
os.environ["PYTHONPATH"] = os.pathsep.join(
    p for p in (os.path.join(os.path.dirname(os.path.abspath(__file__)), "netguard"),
                os.environ.get("PYTHONPATH", "")) if p)
for _proxy in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy",
               "all_proxy"):
    os.environ.pop(_proxy, None)


def pytest_collection_modifyitems(config, items):
    """CI runs the suite in parts at once (tests/shard.py): with
    DOPEIPTV_SHARD=k/N only part k's test files run here."""
    try:
        spec = shard.parse(os.environ.get("DOPEIPTV_SHARD", ""))
    except ValueError as e:
        raise pytest.UsageError(str(e)) from None
    if spec is None:
        return
    k, n = spec
    counts = collections.Counter(shard.file_of(item.nodeid) for item in items)
    owner = shard.assign(dict(counts), shard.load_times(), n)
    keep, drop = [], []
    for item in items:
        (keep if owner[shard.file_of(item.nodeid)] == k - 1 else drop).append(item)
    note = os.environ.get("DOPEIPTV_SHARD_NOTE")
    if note:
        # What this part saw, for tools/test_parts.py: parts that collected
        # different suites split them differently, and a test could run in
        # none of them while every part is green.
        ids = "\n".join(sorted(item.nodeid for item in items))
        with open(note, "w", encoding="utf-8") as f:
            json.dump({"collected": len(items), "kept": len(keep),
                       "digest": hashlib.sha256(ids.encode("utf-8")).hexdigest()}, f)
    if drop:
        config.hook.pytest_deselected(items=drop)
    items[:] = keep


_crash_note = None
if os.environ.get("DOPEIPTV_SHARD_CRASH"):
    _crash_note = open(os.environ["DOPEIPTV_SHARD_CRASH"], "w", encoding="utf-8")


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    """A part that dies says in which test and where (tools/test_parts.py
    prints it). Set anew before each test: one that starts the app in this
    process points faulthandler at a file of its own (app.py), and the next
    crash was written there and lost."""
    if _crash_note is None:
        return
    _crash_note.seek(0)
    _crash_note.truncate()
    _crash_note.write(f"in or after {item.nodeid}\n")
    _crash_note.flush()
    faulthandler.enable(file=_crash_note, all_threads=True)


@pytest.fixture(autouse=True, scope="session")
def _no_automatic_gc():
    was_enabled = gc.isenabled()
    gc.disable()
    yield
    if was_enabled:
        gc.enable()


@pytest.fixture(autouse=True)
def _collect_between_tests():
    yield
    _gen, _state["last_full"] = collect_due(
        _state["last_full"], time.monotonic(), full_every=10.0)


@pytest.fixture(autouse=True)
def _no_hidden_categories_kept():
    """Which categories a source hides is the process's word to its clients
    (core/source_load.hidden): one a test's settings named never hides rows
    from the next test's client of a source with the same id."""
    yield
    from dopeiptv.core import source_load
    source_load.forget()


@pytest.fixture(autouse=True)
def _no_user_agent_learnt():
    """What a server let in as VLC is the process's for the run
    (core/agent_fallback.py): a 403 one test answered never makes the next
    test's player or probe say it is VLC."""
    yield
    from dopeiptv.core import agent_fallback
    agent_fallback.forget()


@pytest.fixture(autouse=True)
def _online_again():
    """Offline mode is a process's state (core/offline.py): one a test
    turned on never stays on for the next."""
    yield
    from dopeiptv.core import offline
    offline.reset()


@pytest.fixture(autouse=True)
def _no_meeting_point(monkeypatch):
    """The meeting point (core/meet.py) on a port of this computer that
    refuses at once: a server a test lets devices away into keeps its slots
    there (services/meet_keeper.py), and never asks dopeiptv.org."""
    from dopeiptv.core import meet
    monkeypatch.setattr(meet, "ENDPOINT", "http://127.0.0.1:9/meet/")


@pytest.fixture(autouse=True)
def _no_search_for_a_moved_server(monkeypatch):
    """A paired server no way reaches is searched for on the home network
    (core/server_link._seek_moved): never on this machine's own; the test of
    it stands in for the answers. Nothing of it, nor a token a server no
    longer takes, is kept for the next test."""
    from dopeiptv.core import server_link
    monkeypatch.setattr(server_link, "_answering", lambda sid, everywhere: [])
    yield
    server_link._DEAD.clear()
    server_link._MOVED.clear()
    server_link._MOVED_ASKED.clear()


@pytest.fixture(autouse=True)
def _site_guard_as_a_tool():
    """The app's start makes the dopeiptv.org check fail closed with no
    settings to read (core/site_out.require_settings): a test that started
    app.main or headless.main in this process must not leave it so for the
    next test's site on loopback."""
    yield
    from dopeiptv.core import site_out
    site_out._required = False


@pytest.fixture(autouse=True)
def _build_from_source():
    """Each test runs as a copy from source (core/build_check.py): the
    verdict is kept for the session, and a test that pretends to be a
    frozen bundle left "modified" behind for every test after it."""
    from dopeiptv.core import build_check
    build_check.set_verdict(build_check.Verdict(build_check.SOURCE))
    yield
    build_check.set_verdict(None)


@pytest.fixture(autouse=True)
def _no_web_host_left():
    """Which hosts a web play's addresses were on is the process's word to
    the log (core/log.note_web): a test that played a page must not cut the
    next test's address on that host to its scheme and host."""
    yield
    from dopeiptv.core import log as app_log
    app_log.forget_web()


@pytest.fixture(autouse=True)
def _no_short_login_left():
    """A login of three characters or fewer is masked as a word of its own
    (core/log.py): a test's client made with "u" and "p" must not mask
    every "/p/" in the next test's addresses. A longer one neither: a
    test's "root" masked the next test's /tmp/pytest-of-root/ path in what
    the notices said (they take every word through the log's mask)."""
    from dopeiptv.core import log as app_log
    kept, kept_long = set(app_log._short), set(app_log._secrets)
    yield
    app_log._short.clear()
    app_log._short.update(kept)
    app_log._secrets.clear()
    app_log._secrets.update(kept_long)


@pytest.fixture(autouse=True)
def _requests_stand_in_as_it_was():
    """A test that stood in for one of the app's requests calls on its
    stand-in (core/_lazy_requests.requests: monkeypatch.setattr(rq, "get",
    ..., raising=False)) left that call behind as the stand-in's own when
    monkeypatch put "back" what __getattr__ had answered - and every later
    test in the process got it, never requests' own again: a stand-in a
    later test put on requests itself was never asked. The stand-in holds
    nothing of its own: what an earlier test left there goes before the
    next begins (before, not after: monkeypatch, set up by a fixture of an
    earlier name, is undone after this one's end)."""
    import sys
    lazy = sys.modules.get("dopeiptv.core._lazy_requests")
    if lazy is not None:
        vars(lazy.requests).clear()
    yield


@pytest.fixture(autouse=True)
def _no_cast_source_left():
    """A cast's source (core/nerd.set_cast_source) is set as a cast starts:
    one a test started must not stand for the next test's Kodi or AirPlay."""
    yield
    from dopeiptv.core import nerd
    nerd.set_cast_source(None)


@pytest.fixture(autouse=True)
def _no_real_file_dialog(monkeypatch):
    """A file dialog that really opens in a test waits for a person who is
    not there, and the whole run hung on one (ui/file_pick.py's picker,
    stubbed the old way). It fails at once instead: a test stubs
    file_pick.folder / open_file / open_files / save_file."""
    try:
        from PyQt6.QtWidgets import QFileDialog
    except ImportError:
        yield
        return

    def opened(self, *a, **k):
        raise AssertionError("a real file dialog opened in a test: stub ui/file_pick.py")
    monkeypatch.setattr(QFileDialog, "exec", opened)
    yield
