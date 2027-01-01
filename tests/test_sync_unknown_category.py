"""A category this version does not know, in the synced copy
(docs/SYNC_PROTOCOL.md, 7): kept and sent back through every path, so a
later version - or another platform's app - can add one while this one is
still in use."""
from __future__ import annotations

import os
import threading

import pytest

from dopeiptv.core import sync
from dopeiptv.services import server_sync
from tests import test_sync as base
from tests.test_sync import PROVIDER, Computer, _site_doc

NOW = 1_900_000_000
HERE = {"t": NOW - 50, "v": {"n": "Tablet", "k": "tablet"}}
GONE = {"t": NOW - 40, "d": 1}
DEVICES = {"00112233aabbccdd": HERE, "ffeeddccbbaa0099": GONE}


@pytest.fixture
def site():
    s = base.Site()
    yield s
    s.close()


@pytest.fixture
def home(tmp_path, site):
    """Two computers in step, and the devices a third app put in the copy."""
    raw = os.urandom(32)
    slot, key = sync.derive(raw)
    remote = sync.Remote.of(raw, site.url, timeout=5)
    a, b = Computer(tmp_path, "a", slot), Computer(tmp_path, "b", slot)
    a.playlists.add(dict(PROVIDER, id="p"))
    a.state.seen = set(sync.CATEGORIES)
    a.round(remote, key, now=NOW - 100)
    b.state.fresh = b.state.joining = True
    b.round(remote, key, now=NOW - 90)
    put(remote, key, DEVICES)
    return raw, slot, key, remote, a, b


def put(remote, key, entries):
    """As the third app's round puts them there."""
    version, blob = remote.get()
    doc = sync.unseal(key, blob)
    doc["c"].setdefault("devices", {}).update(entries)
    doc = sync._counted(doc, sync.counter(doc) + 1, saved=NOW)
    assert remote.put(version, sync.seal(key, doc))[0]


def devices(site, slot, key):
    return _site_doc(site, slot, key)["c"].get("devices")


def test_a_round_that_changes_something_else_sends_it_back(site, home):
    _raw, slot, key, remote, a, b = home
    for c, name in ((a, "a"), (b, "b")):
        c.settings.setValue("theme", name)
        result, _ = c.round(remote, key, now=NOW + 10)
        assert result.uploaded
        assert devices(site, slot, key) == DEVICES


def test_a_newer_entry_wins_over_the_one_kept_here(site, home):
    _raw, slot, key, remote, a, _b = home
    a.round(remote, key, now=NOW)
    newer = {"00112233aabbccdd": {"t": NOW + 5, "v": {"n": "Tablet", "k": "tablet"}}}
    put(remote, key, newer)
    a.settings.setValue("theme", "x")
    a.round(remote, key, now=NOW + 10)
    assert devices(site, slot, key) == DEVICES | newer


def test_switching_categories_off_leaves_it(site, home, tmp_path):
    _raw, slot, key, remote, a, _b = home
    a.round(remote, key, now=NOW)
    a.state.limit_to(("settings",))
    sync.write_private(a.state.path, a.state.dump())
    a.state = sync.State.load(a.state.path, slot)
    assert a.state.doc["c"]["devices"] == DEVICES
    a.settings.setValue("theme", "x")
    a.round(remote, key, cats=("settings",), now=NOW + 10)
    assert devices(site, slot, key) == DEVICES


def test_a_restore_leaves_it(site, home):
    _raw, slot, key, remote, a, _b = home
    a.round(remote, key, now=NOW)
    sync.write_private(a.state.path, a.state.dump())
    assert sync.rejoin(a.state.path)
    a.state = sync.State.load(a.state.path, slot)
    assert a.state.fresh and "devices" not in a.state.doc["c"]
    a.settings.setValue("only_here", "x")
    a.round(remote, key, now=NOW + 10)
    assert devices(site, slot, key) == DEVICES


def test_the_server_without_a_window_leaves_it(site, home, tmp_path):
    raw, slot, key, _remote, _a, _b = home
    c = Computer(tmp_path, "server", slot)
    c.state.fresh = c.state.joining = True
    for _ in range(2):
        server_sync.run_round(c.settings, threading.Lock(), c.state, raw, site.url, stale_ok=True)
        # Ordinary time is earlier than NOW here: nothing is old enough to go.
        assert devices(site, slot, key) == DEVICES


def test_a_new_code_starts_without_it(site, home, tmp_path):
    """What a new code puts up is this computer's own: whoever joins again
    writes its entry again, and one that was shut out is gone."""
    _raw, _slot, _key, _remote, a, _b = home
    raw = os.urandom(32)
    slot, key = sync.derive(raw)
    a.state = sync.State(a.state.path, slot)
    a.state.seen = set(sync.CATEGORIES)
    a.round(sync.Remote.of(raw, site.url, timeout=5), key, now=NOW + 10)
    assert devices(site, slot, key) is None
