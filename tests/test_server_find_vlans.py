"""Find over a network split in VLANs (core/server_find.search's *unicast*):
the other networks at home asked one address at a time, home addresses alone,
bounded, paced, cancelable - and answers still taken from home alone, one
behind many unreachable ones too; the window's Find asking them only while
Nerd is on, and stopping with its page."""
from __future__ import annotations

import threading
import time

from dopeiptv.core import home_net, server_find

SID = "c" * 32


def _answer() -> bytes:
    return server_find.answer(SID, "Basement", 3676)


class FakeSock:
    """A UDP socket that records what is sent, and when anything is read
    gives the answers queued for it."""

    def __init__(self, answers=(), on_send=None):
        self.sent: list[tuple[bytes, tuple[str, int]]] = []
        self.reads: list[int] = []          # how many questions had gone out at each read
        self.answers = list(answers)
        self.on_send = on_send

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False

    def setsockopt(self, *_a):
        pass

    def settimeout(self, _t):
        pass

    def sendto(self, data, where):
        self.sent.append((data, where))
        if self.on_send is not None:
            self.on_send(self)

    def recvfrom(self, _n):
        self.reads.append(len(self.sent))
        if self.answers:
            return self.answers.pop(0)
        raise TimeoutError


def _search(monkeypatch, sock, **kw):
    monkeypatch.setattr(server_find.socket, "socket", lambda *_a, **_k: sock)
    return server_find.search(wait=kw.pop("wait", 0.05), port=3676, **kw)


def test_the_cap_is_home_net_s_own():
    assert server_find.UNICAST_MAX == home_net.MAX_TOTAL


def test_only_home_ipv4_addresses_are_asked_each_once_and_at_most_the_cap():
    got = server_find.unicast_targets(
        ["192.168.20.5", "192.168.20.5", " 10.1.2.3 ", "8.8.8.8", "fd00::1", "224.0.0.251",
         "0.0.0.0", "not an address", "", "172.16.0.9", "100.64.0.1", "203.0.113.4"])
    # Home as core/home_net counts it (its HOME_V4: carrier NAT's range too).
    assert got == ["192.168.20.5", "10.1.2.3", "172.16.0.9", "100.64.0.1"]
    many = [f"10.9.{i // 250}.{i % 250 + 1}" for i in range(server_find.UNICAST_MAX + 500)]
    assert len(server_find.unicast_targets(many)) == server_find.UNICAST_MAX


def test_each_other_network_address_is_asked_by_unicast_after_the_broadcast(monkeypatch):
    sock = FakeSock()
    others = [f"192.168.30.{i}" for i in range(1, 151)]
    _search(monkeypatch, sock, unicast=others)
    where = [w for _d, w in sock.sent]
    assert where[0] == ("255.255.255.255", 3676), "the broadcast first, as before"
    assert where[1:] == [(a, 3676) for a in others], "each address once, in order"
    assert all(d == server_find.QUESTION for d, _w in sock.sent), "the same padded question"


def test_the_questions_go_in_paced_batches_with_answers_read_between(monkeypatch):
    sock = FakeSock()
    n = server_find.BATCH * 3 + 5
    _search(monkeypatch, sock, unicast=[f"10.0.{i // 200}.{i % 200 + 1}" for i in range(n)])
    # A read after each batch: never more than BATCH questions out before one.
    seen = sorted(set(sock.reads))
    marks = [1 + server_find.BATCH * k for k in range(1, 4)] + [1 + n]
    for m in marks:
        assert m in seen, f"answers read once {m} questions had gone"
    last = 0
    for count in seen:
        assert count - last <= server_find.BATCH + 1
        last = count


def test_a_cancel_is_heard_between_batches(monkeypatch):
    stop = threading.Event()

    def cancel_after_first_batch(s):
        if len(s.sent) >= 1 + server_find.BATCH:
            stop.set()

    sock = FakeSock(on_send=cancel_after_first_batch)
    _search(monkeypatch, sock, cancel=stop,
            unicast=[f"10.0.{i // 200}.{i % 200 + 1}" for i in range(server_find.BATCH * 5)])
    assert len(sock.sent) == 1 + server_find.BATCH, "nothing more sent once cancelled"


def test_an_answer_from_the_other_network_is_found_and_one_from_outside_is_not(monkeypatch):
    sock = FakeSock(answers=[(_answer(), ("8.8.8.8", 3676)),
                             (_answer(), ("192.168.30.7", 3676))])
    found = _search(monkeypatch, sock, unicast=["192.168.30.7"])
    assert [(f.sid, f.host) for f in found] == [(SID, "192.168.30.7")]


def test_unreachable_answers_in_a_row_rest_the_read_instead_of_spinning(monkeypatch):
    class Refusing(FakeSock):
        def recvfrom(self, _n):
            self.reads.append(len(self.sent))
            raise ConnectionResetError("unreachable")

    sock = Refusing()
    wait = 1.0
    assert _search(monkeypatch, sock, wait=wait, unicast=["10.0.0.9"]) == []
    # ERRORS_MOST in a row, then a rest of BACKOFF_S: a bounded number of
    # reads a second, never a loop as fast as the system answers.
    most = (wait / server_find.BACKOFF_S + 2) * server_find.ERRORS_MOST
    assert len(sock.reads) <= most


def test_an_answer_behind_many_unreachable_ones_is_still_heard(monkeypatch):
    """Windows says an address that does not answer on the next read: a
    server's answer queued behind more of them than one read takes in a
    row - the pacing reads' and the last wait's together - is still found
    before the wait is over."""
    many = 4 * server_find.ERRORS_MOST + 50     # more than every read ended by them took

    class Unreachable(FakeSock):
        def recvfrom(self, _n):
            self.reads.append(len(self.sent))
            if len(self.reads) <= many:
                raise ConnectionResetError("unreachable")
            return super().recvfrom(_n)

    sock = Unreachable(answers=[(_answer(), ("192.168.30.7", 3676))])
    found = _search(monkeypatch, sock, wait=2.5, unicast=["192.168.30.7"])
    assert [(f.sid, f.host) for f in found] == [(SID, "192.168.30.7")]
    assert len(sock.reads) > many


def test_a_server_on_another_network_answers_a_unicast_question():
    """The real socket: no broadcast at all, the address asked alone."""
    r = server_find.Responder(lambda: (SID, "dopeIPTV", 3676), port=0, host="127.0.0.1")
    assert r.start()
    try:
        found = server_find.search(wait=1.0, port=r.port, targets=(), unicast=["127.0.0.1"])
        assert [f.sid for f in found] == [SID]
    finally:
        r.stop()


def _home_server_page(tmp_path, monkeypatch, nerd_on):
    """The window's Settings > Home server page, nothing paired, the work it
    hands to the pool done at once and the search itself recorded."""
    from types import SimpleNamespace

    from PyQt6.QtCore import QSettings
    from PyQt6.QtGui import QPixmap
    from PyQt6.QtWidgets import QApplication, QDialog, QPushButton, QWidget

    from dopeiptv import i18n
    from dopeiptv.core import nerd
    from dopeiptv.ui import mw_home_server
    from dopeiptv.ui.settings_ui import SettingsPage, SettingsShell, page_icon
    _home_server_page.app = QApplication.instance() or QApplication([])
    i18n.set_language("en")
    settings = QSettings(str(tmp_path / f"s{int(nerd_on)}.ini"), QSettings.Format.IniFormat)
    settings.setValue("nerd_enabled", "true" if nerd_on else "false")
    settings.setValue(home_net.KEY, "192.168.30.0/30\n10.20.0.5")
    nerd.install(settings)
    asked = []

    def search(**kw):
        asked.append(kw)
        return []
    monkeypatch.setattr(server_find, "search", search)
    monkeypatch.setattr(mw_home_server, "run_async",
                        lambda _pool, fn, done, _failed=None: done(fn()))

    class W(QWidget, mw_home_server._HomeServerMixin):
        pool = None

    w = W()
    w.settings = settings
    shell = SettingsShell("Search", "none")
    page = shell.add_page(SettingsPage("home_server", "Home server", ""),
                          page_icon("nerd", lambda k, sz, c: QPixmap(sz, sz)))
    from dopeiptv.ui import home_connect
    from dopeiptv.ui.set_home_run import Hooks
    monkeypatch.setattr(home_connect._Window, "exec", lambda _self: 0)
    hooks = Hooks(page)
    d = QDialog()
    w._build_home_server_page(SimpleNamespace(pages={"home_server": page}, dialog=d,
                                              page_commits={}, shared={"home_server": hooks}))
    assert not asked, "nothing searched before the person asks to connect"
    hooks.connect()             # "Use a server you already have": the form opens and finds
    find = next(b for b in d.findChildren(QPushButton) if b.text() == i18n.tr("hs_find"))
    return w, shell, page, find, asked


def test_the_window_s_find_asks_the_other_networks_with_nerd_off_too(tmp_path, monkeypatch):
    """The other networks are Settings > Home server's, Nerd on or off."""
    from dopeiptv.core import nerd
    want = ["192.168.30.1", "192.168.30.2", "10.20.0.5"]
    try:
        _w, _shell, _page, find, asked = _home_server_page(tmp_path, monkeypatch, False)
        assert len(asked) == 1 and asked[0]["unicast"] == want
        find.click()
        assert len(asked) == 2 and asked[1]["unicast"] == want, "Find again: the same"
    finally:
        nerd.install(None)


def test_the_window_s_find_asks_nerd_s_other_networks_and_stops_with_the_page(tmp_path,
                                                                              monkeypatch):
    from dopeiptv.core import nerd
    try:
        _w, _shell, page, find, asked = _home_server_page(tmp_path, monkeypatch, True)
        (kw,) = asked
        assert kw["unicast"] == ["192.168.30.1", "192.168.30.2", "10.20.0.5"], kw["unicast"]
        stop = kw["cancel"]
        assert not stop.is_set()
        page.destroyed.emit()
        assert stop.is_set(), "a page that goes away ends its search"
    finally:
        nerd.install(None)


def test_a_batch_s_read_ends_at_the_unreachable_ones_and_never_rests(monkeypatch):
    """The reads between batches (pacing) give up after ERRORS_MOST
    unreachable answers in a row and the next batch goes out at once; only
    the last wait rests - every rest comes once every question is out."""
    class Refusing(FakeSock):
        def recvfrom(self, _n):
            self.reads.append(len(self.sent))
            raise ConnectionResetError("unreachable")

    class Watched(threading.Event):
        def __init__(self, sock):
            super().__init__()
            self.sock, self.rests = sock, []

        def wait(self, timeout=None):
            self.rests.append(len(self.sock.sent))
            return super().wait(timeout)

    # Each batch's read long enough to see every unreachable answer in it.
    monkeypatch.setattr(server_find, "PACE_S", 1.0)
    sock = Refusing()
    n = server_find.BATCH * 3
    cancel = Watched(sock)
    started = time.monotonic()
    _search(monkeypatch, sock, wait=0.6, cancel=cancel,
            unicast=[f"10.0.{i // 200}.{i % 200 + 1}" for i in range(n)])
    batch_reads = [r for r in sock.reads if r < 1 + n]
    assert len(batch_reads) == 2 * server_find.ERRORS_MOST, "each batch's read ends at them"
    assert cancel.rests and all(r == 1 + n for r in cancel.rests), "no rest between batches"
    assert time.monotonic() - started < 2.0, "the batches never waited out their pace"


def test_a_search_for_one_server_keeps_every_address_that_answers_as_it(monkeypatch):
    """A server paired with, looked for at a new address: a stranger's
    answer with its id must not hide its own."""
    other = server_find.answer("d" * 32, "Other", 3676)
    sock = FakeSock([(_answer(), ("192.168.1.66", 3676)), (other, ("192.168.1.7", 3676)),
                     (_answer(), ("192.168.1.20", 3676)), (_answer(), ("192.168.1.66", 3676))])
    got = _search(monkeypatch, sock, only=SID)
    assert sorted(f.host for f in got) == ["192.168.1.20", "192.168.1.66"]
