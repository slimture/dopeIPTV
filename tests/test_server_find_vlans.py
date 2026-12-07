"""Find over a network split in VLANs (core/server_find.search's *unicast*):
Nerd's other networks asked one address at a time, home addresses alone,
bounded, paced, cancelable - and answers still taken from home alone."""
from __future__ import annotations

import inspect
import threading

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


def test_unreachable_answers_in_a_row_end_the_read_instead_of_spinning(monkeypatch):
    class Refusing(FakeSock):
        def recvfrom(self, _n):
            self.reads.append(len(self.sent))
            raise ConnectionResetError("unreachable")

    sock = Refusing()
    assert _search(monkeypatch, sock, wait=5.0, unicast=["10.0.0.9"]) == []
    assert len(sock.reads) <= 2 * server_find.ERRORS_MOST


def test_a_server_on_another_network_answers_a_unicast_question():
    """The real socket: no broadcast at all, the address asked alone."""
    r = server_find.Responder(lambda: (SID, "dopeIPTV", 3676), port=0, host="127.0.0.1")
    assert r.start()
    try:
        found = server_find.search(wait=1.0, port=r.port, targets=(), unicast=["127.0.0.1"])
        assert [f.sid for f in found] == [SID]
    finally:
        r.stop()


def test_find_asks_the_other_networks_only_as_home_net_gives_them():
    """The window's Find passes home_net.configured() - nothing while Nerd
    is off (tests/test_home_net.py) - read on the worker, with a cancel."""
    from dopeiptv.ui import mw_home_server
    src = inspect.getsource(mw_home_server)
    assert "server_find.search(cancel=stop, unicast=home_net.configured())" in src
    assert "page.destroyed.connect(lambda *_a: stop.set())" in src
