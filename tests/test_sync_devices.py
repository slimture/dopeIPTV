"""The list of devices that sync, in the app (docs/SYNC_PROTOCOL.md 7.8;
core/sync_devices.py's own rules are in tests/test_sync_vectors.py): what each
round writes, what stopping takes out, and the list in Settings."""
from __future__ import annotations

import os
import threading
import time

import pytest
from PyQt6.QtWidgets import QLabel

from dopeiptv.core import backup, offline, sync, sync_devices
from dopeiptv.i18n import tr
from dopeiptv.services import server_sync
from tests import test_sync as base
from tests.test_sync import PROVIDER, Computer, _settle, _site_doc, _window

NOW = 1_900_000_000


@pytest.fixture
def site():
    s = base.Site()
    yield s
    s.close()


@pytest.fixture
def qapp():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _plain(monkeypatch):
    for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)


def _listed(site, raw):
    slot, key = sync.derive(raw)
    entries = _site_doc(site, slot, key)["c"].get(sync_devices.CATEGORY) or {}
    return entries, {i: e["v"] for i, e in entries.items() if "v" in e}


def _start(w):
    w._sync_start_here()
    assert _settle(w)
    return sync.code_of(w.settings)


def _join(w, raw):
    assert w._sync_join(sync.format_code(raw))
    assert _settle(w)


def test_each_computer_writes_itself_and_an_unchanged_one_sends_nothing(tmp_path, site, qapp):
    a, b = _window(tmp_path, "a", site), _window(tmp_path, "b", site)
    raw = _start(a)
    _join(b, raw)
    _entries, live = _listed(site, raw)
    own = {w._sync_state.device for w in (a, b)}
    assert set(live) == own and len(own) == 2
    for v in live.values():
        assert v["k"] == "computer" and v["p"] == sync.system_of()
        assert os.uname().nodename not in str(v), "never the computer's own name"
    for w in (a, b, a, b):
        assert w.sync_now(manual=True) and _settle(w)
    puts = site.puts()
    for w in (a, b):
        assert w.sync_now(manual=True) and _settle(w)
    assert site.puts() == puts, "the list alone sends nothing"
    shown = a._sync_devices()
    assert [d.own for d in shown] == [True, False] and shown[1].days is None
    # The id is this computer's own file's, kept over a start.
    again = sync.State.load(a._sync_path(), sync.derive(raw)[0])
    assert again.device == a._sync_state.device
    for w in (a, b):
        w._sync_forget()


def test_a_name_goes_with_the_next_round_and_is_cleaned(tmp_path, site, qapp, monkeypatch):
    a = _window(tmp_path, "a", site)
    raw = _start(a)
    soon = []
    monkeypatch.setattr(a, "_sync_soon", lambda secs=3.0: soon.append(secs))
    a._sync_rename("  Living\u202e room \n")
    assert soon and a._sync_devices()[0].name == "Living room", "shown here at once"
    assert a.sync_now(manual=True) and _settle(a)
    assert [v["n"] for v in _listed(site, raw)[1].values()] == ["Living room"]
    a._sync_rename("")
    assert a.settings.value(sync_devices.K_NAME) is None
    assert a._sync_devices()[0].name == sync_devices.SYSTEM_NAMES.get(sync.system_of(), "")
    assert sync_devices.K_NAME in backup._LEFT_OUT and not sync.syncable(sync_devices.K_NAME)
    a._sync_forget()


def test_one_taken_off_goes_everywhere_and_is_back_when_it_syncs(tmp_path, site, qapp):
    a, b, c = (_window(tmp_path, n, site) for n in "abc")
    raw = _start(a)
    _join(b, raw)
    _join(c, raw)
    gone = b._sync_state.device
    assert a.sync_now(manual=True) and _settle(a)
    a._sync_take_off(gone)
    assert gone not in {d.ident for d in a._sync_devices()}
    assert a.sync_now(manual=True) and _settle(a)
    assert c.sync_now(manual=True) and _settle(c)
    assert gone not in {d.ident for d in c._sync_devices()}
    assert b.sync_now(manual=True) and _settle(b)           # it has the code still
    assert gone in _listed(site, raw)[1]
    a._sync_take_off(a._sync_state.device)                  # never itself
    assert a._sync_devices()[0].own
    for w in (a, b, c):
        w._sync_forget()


def test_one_taken_off_while_a_round_runs_stays_off(tmp_path, site, qapp):
    a, b = _window(tmp_path, "a", site), _window(tmp_path, "b", site)
    raw = _start(a)
    _join(b, raw)
    gone = b._sync_state.device
    assert a.sync_now(manual=True) and _settle(a)
    assert a.sync_now(manual=True)
    a._sync_take_off(gone)
    assert _settle(a)
    assert gone not in {d.ident for d in a._sync_devices()}
    assert a.sync_now(manual=True) and _settle(a)
    assert gone not in _listed(site, raw)[1]
    for w in (a, b):
        w._sync_forget()


def test_stopping_takes_this_computer_out_and_nothing_else(tmp_path, site, qapp):
    a, b = _window(tmp_path, "a", site), _window(tmp_path, "b", site)
    raw = _start(a)
    _join(b, raw)
    slot, key = sync.derive(raw)
    gone, before = b._sync_state.device, _site_doc(site, slot, key)
    b.settings.setValue("theme", "never sent")
    b._sync_stop(delete_there=False)
    assert not b._sync_on(), "off at once"
    b._sync_pool.waitForDone(5000)
    after = _site_doc(site, slot, key)
    assert after["c"][sync_devices.CATEGORY][gone].get("d") == 1
    for cat in sync.CATEGORIES:
        assert after["c"].get(cat) == before["c"].get(cat)
    assert sync.counter(after) == sync.counter(before) + 1
    a._sync_forget()


@pytest.mark.parametrize("how", ["offline", "refused"])
def test_stopping_works_where_the_site_does_not(tmp_path, site, qapp, monkeypatch, how):
    a = _window(tmp_path, "a", site)
    _start(a)
    calls = len(site.calls)
    if how == "offline":
        monkeypatch.setattr(offline, "on", lambda: True)
    else:
        site.refuse = 503
    a._sync_stop(delete_there=False)
    a._sync_pool.waitForDone(5000)
    assert not a._sync_on() and not a._sync_path().exists()
    assert how != "offline" or len(site.calls) == calls


def test_signing_off_never_passes_an_older_copy_off_as_the_latest(tmp_path, site):
    raw = os.urandom(32)
    slot, key = sync.derive(raw)
    remote = sync.Remote.of(raw, site.url, timeout=5)
    ident = sync_devices.new_id()
    old = sync._counted({"v": sync.FORMAT, "c": {"devices": {
        ident: {"t": NOW, "v": {"n": "x"}}}}}, 3)
    assert remote.put(0, sync.seal(key, old))[0]
    assert not sync.sign_off(remote, key, sync._counted(sync.empty_doc(), 4), ident, NOW)
    assert sync.counter(_site_doc(site, slot, key)) == 3
    assert sync.sign_off(remote, key, old, ident, NOW)


def test_another_code_joined_leaves_the_old_ones_list(tmp_path, site, qapp):
    a, b = _window(tmp_path, "a", site), _window(tmp_path, "b", site)
    old, new = _start(a), _start(b)
    was = a._sync_state.device
    _join(a, new)
    a._sync_pool.waitForDone(5000)
    assert was not in _listed(site, old)[1]
    assert a._sync_state.device != was and a._sync_state.device in _listed(site, new)[1]
    # The same code once more: the same device still.
    again = a._sync_state.device
    _join(a, new)
    assert a._sync_state.device == again and again in _listed(site, new)[1]
    for w in (a, b):
        w._sync_forget()


def test_a_restore_keeps_the_id_and_another_code_does_not(tmp_path):
    st = sync.State(tmp_path / "s.json", "slot")
    assert st.name_device() and not st.name_device()
    sync.write_private(st.path, st.dump())
    sync.rejoin(st.path)
    assert sync.State.load(st.path, "slot").device == st.device
    assert sync.State.load(st.path, "other").device == ""
    sync.write_private(st.path, '{"slot": "slot", "device": "../x"}')
    assert sync.State.load(st.path, "slot").device == ""


def test_a_clock_that_was_ahead_gives_this_computer_a_new_id(tmp_path, site, qapp, monkeypatch):
    a = _window(tmp_path, "a", site)
    real = time.time
    monkeypatch.setattr(sync.time, "time", lambda: real() + 10 * 86_400)
    raw = _start(a)
    was = a._sync_state.device
    monkeypatch.setattr(sync.time, "time", real)
    assert a.sync_now(manual=True) and _settle(a)
    assert a._sync_state.device != was
    assert set(_listed(site, raw)[1]) == {a._sync_state.device}
    a._sync_forget()


def test_a_server_without_a_window_is_one_and_shares_the_windows_id(tmp_path, site, qapp):
    raw = os.urandom(32)
    slot, _key = sync.derive(raw)
    a = Computer(tmp_path, "a", slot)
    a.playlists.add(dict(PROVIDER, id="p"))
    for _ in range(2):
        server_sync.run_round(a.settings, threading.Lock(), a.state, raw, site.url)
    (ident, v), = _listed(site, raw)[1].items()
    assert v["k"] == "server" and ident == a.state.device
    # The app's window on that computer: the same device, a computer from then on.
    entries = {ident: {"t": 1, "v": dict(v, k="computer")}}
    assert sync_devices.server_kind(entries, ident) == "computer"
    assert sync_devices.server_kind({ident: {"t": 1, "d": 1}}, ident) == "server"


def test_the_list_in_settings_says_what_each_is_and_asks_first(tmp_path, site, qapp, monkeypatch):
    from dopeiptv.ui import sync_devices_card as card
    w = _window(tmp_path, "w", site)
    _start(w)
    now = int(time.time())
    w._sync_state.doc["c"][sync_devices.CATEGORY].update({
        "0" * 15 + "1": {"t": now - 60, "v": {"n": "<b>Sofa</b>", "k": "tv", "p": "tvos"}},
        "0" * 15 + "2": {"t": now - 5 * 86_400, "v": {"n": "", "k": "phone"}},
        "0" * 15 + "3": {"t": now - 9 * 86_400, "v": {"k": "fridge"}}})
    rows = card.DeviceList(w._sync_devices, w._sync_rename, w._sync_take_off)
    rows.refresh()
    texts = [x.text().replace("\u00a0", " ") for x in rows.findChildren(QLabel)]
    assert texts[1].endswith(tr("set_card_this_computer"))
    assert texts[2] == "<b>Sofa</b>" and texts[3] == f"{tr('nav_tv')} · {tr('sync_dev_recent')}"
    assert texts[4] == tr("srv_phone") and texts[6] == tr("sync_dev_unknown")
    assert all(x.textFormat() == x.textFormat().PlainText for x in rows.findChildren(QLabel))
    assert all(b.accessibleName() for b in rows.buttons.values())
    first = rows.buttons["0" * 15 + "1"]
    rows.refresh()
    assert rows.buttons["0" * 15 + "1"] is first, "drawn again only when it changed"
    asked = []
    monkeypatch.setattr(card.message_box, "confirm",
                        lambda *a, **k: asked.append(a[2]) or len(asked) > 1)
    first.click()
    assert "0" * 15 + "1" in rows.buttons and "sync code" in asked[0]
    rows.buttons["0" * 15 + "1"].click()
    assert "0" * 15 + "1" not in rows.buttons
    monkeypatch.setattr(card.message_box, "get_text", lambda *a, **k: ("Study", True))
    rows.buttons[w._sync_state.device].click()
    assert rows.findChildren(QLabel)[0].text() == "Study" or w._sync_devices()[0].name == "Study"
    w._sync_forget()
    rows.refresh()
    assert not rows.buttons
