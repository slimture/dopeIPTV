"""A tip reaches the admins once, and every tip is counted.

A fifth tip came with no notice, and the admin page said four: Stripe's
search lags behind its writes (up to an hour, Stripe says), and the watcher
told only payments begun after the newest it had seen - a tip begun earlier
and paid later was never told. The payments are read from Stripe's list as
it is now, and the watcher remembers what it told by id.
"""
from __future__ import annotations

import importlib
import io
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import admin  # noqa: E402

NOW = 1_800_000_000.0


def _donate():
    return importlib.import_module("donate")


def _row(i, t):
    return {"id": f"pi_{i}", "t": int(t), "amount": 500, "currency": "SEK", "how": "Tip", "who": ""}


def test_a_tip_begun_before_another_but_paid_after_it_is_told():
    d = _donate()
    first, told = d.donations_to_tell([_row(1, NOW - 100)], None, NOW)
    assert first == [] and told == {"pi_1"}                    # a first start tells nothing old
    # pi_3 begun later is paid and listed first; pi_2, begun earlier, after it.
    new, told = d.donations_to_tell([_row(3, NOW + 50), _row(1, NOW - 100)], told, NOW + 60)
    assert [r["id"] for r in new] == ["pi_3"]
    new, told = d.donations_to_tell([_row(3, NOW + 50), _row(2, NOW + 10), _row(1, NOW - 100)], told, NOW + 200)
    assert [r["id"] for r in new] == ["pi_2"]
    new, _ = d.donations_to_tell([_row(3, NOW + 50), _row(2, NOW + 10), _row(1, NOW - 100)], told, NOW + 300)
    assert new == []                                           # told once


def test_an_empty_memory_is_not_a_start_and_an_old_file_keeps_its_time():
    d = _donate()
    new, _ = d.donations_to_tell([_row(1, NOW - 50)], set(), NOW)
    assert [r["id"] for r in new] == ["pi_1"]                  # nothing remembered: it is new
    rows = [_row(2, NOW - 10), _row(1, NOW - 50)]
    new, told = d.donations_to_tell(rows, set(), NOW, before=NOW - 30)
    assert [r["id"] for r in new] == ["pi_2"] and told == {"pi_1", "pi_2"}
    old = [_row(9, NOW - d.TOLD_KEEP_S - 5)]
    assert d.donations_to_tell(old, set(), NOW) == ([], set())  # older than kept: never told


def test_the_watchers_file_is_read_as_from_outside():
    d = _donate()
    folder = tempfile.mkdtemp()
    path = os.path.join(folder, "notified.json")
    assert d._told_load(path) == (None, 0.0)
    for text, want in (('{"t": 5}', (set(), 5.0)), ('{"t": 5, "ids": ["pi_1", 3]}', ({"pi_1"}, 0.0)),
                       ("[1]", (set(), 0.0)), ("not json", (set(), 0.0)), ('{"t": "x"}', (set(), 0.0))):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        assert d._told_load(path) == want, text


def test_a_stop_in_the_middle_leaves_what_was_told(monkeypatch):
    # The file was emptied and then written: a stop in between read as
    # nothing told, and every tip of the days kept was announced again.
    d = _donate()
    folder = tempfile.mkdtemp()
    path = os.path.join(folder, "notified.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"t": NOW, "ids": ["pi_1"]}, fh)

    class Stop(BaseException):
        pass

    def stop(*_a, **_k):
        raise Stop
    monkeypatch.setattr(d, "_stats_dir", lambda: folder)
    monkeypatch.setattr(d.json, "dump", stop)
    monkeypatch.setattr(d.time, "sleep", stop)          # never a second turn
    monkeypatch.setitem(sys.modules, "admin", admin)    # the one the watcher imports
    for subs in ([], [{"endpoint": "x"}]):
        monkeypatch.setattr(d, "push_subs", lambda subs=subs: subs)
        monkeypatch.setattr(admin, "donations", lambda *_a, **_k: {"list": []})
        try:
            d._watch_donations()
        except Stop:
            pass
        assert d._told_load(path) == ({"pi_1"}, 0.0)


def test_a_connection_cut_short_is_an_error_said_not_an_empty_page(monkeypatch):
    # Only some of a connection's failures were caught: with the others the
    # admin page got no answer at all.
    import http.client
    for fault in (ConnectionResetError("reset"), http.client.RemoteDisconnected("gone"),
                  http.client.IncompleteRead(b"")):
        def urlopen(req, timeout=0, _fault=fault):
            raise _fault
        monkeypatch.setattr(admin.urllib.request, "urlopen", urlopen)
        admin._CACHE.update(at=0, data=None)
        got = admin.donations("sk_test", max_age=0)
        assert got["list"] == [] and got["error"].startswith("Stripe: ")
        admin._BUILDS.update(at=0, list=None, error="")
        assert admin.builds(tempfile.mkdtemp())["error"].startswith("GitHub: ")
    admin._CACHE.update(at=0, data=None)
    admin._BUILDS.update(at=0, list=None, error="")


class _Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_the_payments_are_read_from_stripes_list_every_page(monkeypatch):
    pages = {
        "": {"data": [{"id": "pi_5", "status": "succeeded", "created": 5, "amount_received": 900, "currency": "sek"},
                      {"id": "pi_4", "status": "requires_payment_method", "created": 4, "amount": 500,
                       "currency": "sek"}], "has_more": True},
        "pi_4": {"data": [{"id": "pi_3", "status": "succeeded", "created": 3, "amount": 500, "currency": "eur",
                           "invoice": "in_1"}], "has_more": False},
    }
    asked = []

    def urlopen(req, timeout=0):
        url = req.full_url
        assert url.startswith("https://api.stripe.com/v1/payment_intents?") and "search" not in url
        after = url.partition("starting_after=")[2].partition("&")[0]
        asked.append(after)
        return _Answer(json.dumps(pages[after]).encode())

    monkeypatch.setattr(admin.urllib.request, "urlopen", urlopen)
    admin._CACHE.update(at=0, data=None)
    got = admin.donations("sk_test", "2024-01-01", max_age=0)
    assert asked == ["", "pi_4"]
    assert [(r["id"], r["amount"], r["currency"], r["how"]) for r in got["list"]] == [
        ("pi_5", 900, "SEK", "Tip"), ("pi_3", 500, "EUR", "Monthly support")]
    admin._CACHE.update(at=0, data=None)


def test_new_tips_are_counted_beside_tips_until_it_is_opened(monkeypatch):
    # The red count beside Tips: what an admin has not had on screen. The
    # first look takes what is there as seen; opening Tips sees the rest.
    d = _donate()
    folder = tempfile.mkdtemp()
    rows = [_row(1, NOW - 100)]
    monkeypatch.setattr(d, "_stats_dir", lambda: folder)
    monkeypatch.setattr(d.time, "time", lambda: NOW)
    kept = importlib.import_module("admin")                    # the one donate.py imports now
    monkeypatch.setattr(kept, "donations", lambda *a, **k: {"list": list(rows)})
    assert d.tips_waiting() == []
    rows[:0] = [_row(3, NOW - 5), _row(2, NOW - 50)]
    assert d.tips_waiting() == ["pi_3", "pi_2"]
    assert d.tips_seen_now() is True
    assert d.tips_waiting() == []
    with open(os.path.join(folder, "tips-seen.json"), "w", encoding="utf-8") as fh:
        fh.write("[1, {")                                      # read as from outside
    assert d.tips_waiting() == ["pi_3", "pi_2", "pi_1"]
    old = [_row(9, NOW - d.SEEN_KEEP_S - 1)]
    assert d.tips_unseen(old, set(), NOW) == []                # a month old is not new
    monkeypatch.setattr(kept, "donations", lambda *a, **k: {"error": "Stripe: down", "list": []})
    assert d.tips_waiting() is None and d.tips_seen_now() is False
