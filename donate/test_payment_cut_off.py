"""A payment whose answer never came, one that failed on another page, and
the sum of them all: what Stripe took is never called failed nor taken twice,
what failed is not thanked for, and what was given back is not counted."""

import http.client
import io
import json
import os
import re
import shutil
import subprocess
import urllib.error

import pytest

import admin
import test_tips_watch as tips

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _Answer:
    def __init__(self, body, status=200):
        self.status, self._body = status, json.dumps(body).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _stripe(monkeypatch, d, answers):
    asked = []

    def urlopen(req, timeout=0):
        asked.append(req)
        got = answers[min(len(asked), len(answers)) - 1]
        if isinstance(got, Exception):
            raise got
        return got
    monkeypatch.setattr(d.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(d, "STRIPE_AGAIN_S", 0)
    return asked


def _http(code, body):
    return urllib.error.HTTPError("https://api.stripe.com", code, "x", {}, io.BytesIO(json.dumps(body).encode()))


@pytest.mark.parametrize("cut", [
    ConnectionResetError("reset"), http.client.RemoteDisconnected("gone"), http.client.IncompleteRead(b"{"),
    urllib.error.URLError("no route"), TimeoutError("slow")])
def test_a_cut_connection_asks_again_under_the_same_key(monkeypatch, cut):
    d = tips._donate()
    asked = _stripe(monkeypatch, d, [cut, _Answer({"status": "succeeded"})])
    assert d._post(d.STRIPE_PI, {"amount": "500"}, "sk") == (200, {"status": "succeeded"})
    keys = [r.get_header("Idempotency-key") for r in asked]
    assert len(keys) == 2 and keys[0] and keys[0] == keys[1]


def test_every_payment_has_a_key_of_its_own_and_a_look_has_none(monkeypatch):
    d = tips._donate()
    asked = _stripe(monkeypatch, d, [_Answer({})])
    d._post(d.STRIPE_PI, {"amount": "500"}, "sk")
    d._post(d.STRIPE_PI, {"amount": "500"}, "sk")
    d._post(d.STRIPE_PM + "pm_1", None, "sk")
    keys = [r.get_header("Idempotency-key") for r in asked]
    assert keys[0] and keys[1] and keys[0] != keys[1] and keys[2] is None


def test_a_first_try_still_worked_on_is_waited_for(monkeypatch):
    d = tips._donate()
    _stripe(monkeypatch, d, [TimeoutError(), _http(409, {"error": {"code": "idempotency_key_in_use"}}),
                             _Answer({"status": "succeeded"})])
    assert d._post(d.STRIPE_PI, {"a": "1"}, "sk")[0] == 200


def test_no_answer_at_all_ends_and_a_decline_is_not_asked_again(monkeypatch):
    d = tips._donate()
    asked = _stripe(monkeypatch, d, [ConnectionResetError()])
    status, body = d._post(d.STRIPE_PI, {"a": "1"}, "sk")
    assert status == 0 and body["error"] and len(asked) == d.STRIPE_TRIES
    asked = _stripe(monkeypatch, d, [_http(402, {"error": {"code": "card_declined"}})])
    assert d._post(d.STRIPE_PI, {"a": "1"}, "sk") == (402, {"error": {"code": "card_declined"}})
    assert len(asked) == 1


# -- the sum of them all -----------------------------------------------------------------------

class _List:
    """Stripe's list of payments, newest first, a hundred a page."""

    def __init__(self, monkeypatch, count):
        self.all = [{"id": f"pi_{n}", "status": "succeeded", "created": n, "amount_received": 100,
                     "currency": "sek"} for n in range(count, 0, -1)]
        self.asked, self.charges = 0, True
        admin._CACHE.clear()
        admin._CACHE.update(at=0.0, data=None)
        monkeypatch.setattr(admin.urllib.request, "urlopen", self.urlopen)

    def urlopen(self, req, timeout=0):
        self.asked += 1
        if "expand" in req.full_url and not self.charges:
            raise _http(403, {})
        after = re.search(r"starting_after=(\w+)", req.full_url)
        at = 0 if after is None else [p["id"] for p in self.all].index(after[1]) + 1
        return _Answer({"data": self.all[at:at + 100], "has_more": at + 100 < len(self.all)})


@pytest.fixture
def clock(monkeypatch):
    now = [1_800_000_000.0]
    monkeypatch.setattr(admin.time, "time", lambda: now[0])
    yield now
    admin._CACHE.clear()
    admin._CACHE.update(at=0.0, data=None)


def _sum(got):
    return sum(r["amount"] for r in got["list"])


def test_all_time_is_every_payment_and_only_the_newest_are_read_again(monkeypatch, clock):
    stripe = _List(monkeypatch, 730)
    assert _sum(admin.donations("sk", max_age=60)) == 73000
    assert stripe.asked == 8
    stripe.all.insert(0, dict(stripe.all[0], id="pi_731", created=731))
    clock[0] += 61
    got = admin.donations("sk", max_age=60)
    assert _sum(got) == 73100 and got["list"][0]["id"] == "pi_731" and stripe.asked == 9
    clock[0] += admin.WHOLE_EVERY_S
    assert _sum(admin.donations("sk", max_age=60)) == 73100 and stripe.asked == 17


def test_what_was_given_back_is_not_counted(monkeypatch, clock):
    stripe = _List(monkeypatch, 3)
    stripe.all[0]["latest_charge"] = {"amount_refunded": 100}
    stripe.all[1]["latest_charge"] = {"amount_refunded": 30}
    stripe.all[2]["latest_charge"] = "ch_not_read"
    got = admin.donations("sk", max_age=60)
    assert [(r["id"], r["amount"]) for r in got["list"]] == [("pi_2", 70), ("pi_1", 100)]


def test_a_key_that_may_not_read_charges_still_sees_the_payments(monkeypatch, clock):
    stripe = _List(monkeypatch, 150)
    stripe.charges = False
    assert _sum(admin.donations("sk", max_age=60)) == 15000


# -- back from another page ---------------------------------------------------------------------

@pytest.mark.skipif(shutil.which("node") is None, reason="no node")
def test_a_payment_that_failed_elsewhere_is_not_thanked_for():
    with open(os.path.join(ROOT, "public", "nav.js"), encoding="utf-8") as fh:
        nav = fh.read()
    start = nav.index("  // Back from a payment method that left the page")
    part = nav[start:nav.index('  } else if (window.location.hash === "#donate")', start)] + "  }"
    out = subprocess.run(["node", "-e", """
      const part = process.argv[1], said = [];
      for (const s of ["?tipped=1&redirect_status=succeeded", "?tipped=1&redirect_status=pending", "?tipped=1",
                       "?tipped=1&payment_intent=pi_1&redirect_status=failed", "?redirect_status=failed"]) {
        let did = "";
        const window = {location: {search: s, pathname: "/support/", hash: ""}};
        const history = {replaceState: (a, b, to) => { did += to + " "; }};
        const el = {done: 1}, dlg = {showModal() {}};
        new Function("window", "history", "el", "dlg", "build", "show", "open", part)(
          window, history, el, dlg, () => {}, () => { did += "thanks"; }, (a, b, f) => { did += f ? "failed" : "open"; });
        said.push(did);
      }
      console.log(JSON.stringify(said));
    """, part], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == ["/support/ thanks", "/support/ thanks", "/support/ thanks",
                                      "/support/ failed", ""]
