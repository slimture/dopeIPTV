#!/usr/bin/env python3
"""Three smaller things a review found:

- the public download counter counted a browser's every click, 120 a minute
  from one address: now a file counts once a day per asker (DownloadsOnce,
  /dl-once - nginx asks it before /dl.php and writes its counter's log only
  for a first), a keyed hash of the two in memory for that day alone;
- the owner's hint cookie (iptv_admin_hint), which the site's scripts read,
  could be read by Stripe.js on the tip dialog's page: nav.js takes it away
  before Stripe.js loads;
- the admin page's push subscriptions took any https address: only the
  browsers' push services now, and a push goes nowhere else.

Plain Python: ``python3 donate/test_counter_hint_push.py`` runs them all
(pytest finds them too). The service on 127.0.0.1 in a temporary directory.
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

FILE = "dopeIPTV-1.7.3-x86_64.AppImage"


def _donate():
    root = tempfile.mkdtemp()
    conf = os.path.join(root, "donate.conf")
    with open(conf, "w") as fh:
        fh.write(f"STATS_DIR={root}\nLISTEN=127.0.0.1:0\n")
    os.environ["DONATE_CONFIG"] = conf
    os.environ["STATS_DIR"] = root
    sys.modules.pop("donate", None)
    import donate
    return donate


def test_a_push_key_cut_short_is_made_again():
    # A full disk the moment it was made left the key's file empty: the admin
    # page's Statistics answered an error from then on, and no push went out.
    donate = _donate()
    if not donate.push_ready():
        return
    path = os.path.join(donate._stats_dir(), "push-vapid.pem")
    open(path, "w").close()
    key = donate.push_key()
    assert key and os.stat(path).st_mode & 0o777 == 0o600
    donate._VAPID.clear()
    assert donate.push_key() == key                      # kept, and the same after a restart
    assert not [n for n in os.listdir(donate._stats_dir()) if n.endswith(".tmp")]


# -- the download counter -------------------------------------------------------------

def test_a_file_counts_once_a_day_per_asker():
    donate = _donate()
    now = [1_796_500_000.0]
    once = donate.DownloadsOnce(clock=lambda: now[0])
    assert once.first("192.0.2.1", FILE, "browser")
    assert not once.first("192.0.2.1", FILE, "browser")                     # the same, again
    assert once.first("192.0.2.1", "dopeIPTV-1.7.3-macOS-arm64.dmg", "browser")
    assert once.first("192.0.2.2", FILE, "browser")
    for kind in ("app", "robot", "none", ""):
        assert not once.first("192.0.2.3", FILE, kind)
    assert not once.first("192.0.2.4", "../etc/passwd", "browser") and not once.first("", FILE, "browser")
    # Nothing of the address kept as it is: marks under a key of the day's.
    assert all(isinstance(m, bytes) and len(m) == 16 for m in once._seen)
    key = once._key
    now[0] += 86400                                                          # the next day: afresh
    once.sweep()                                                             # the service's minute
    assert once._key != key and not once._seen
    assert once.first("192.0.2.1", FILE, "browser") and len(once._seen) == 1
    assert not once.first("local", FILE, "browser")                          # no address: never counted
    # Never more remembered than MOST in a day: past it, nothing counts.
    once.MOST = 2
    assert once.first("192.0.2.9", FILE, "browser") is True
    assert once.first("192.0.2.10", FILE, "browser") is False


def test_nginx_asks_and_an_ipv6_asker_counts_by_its_64():
    donate = _donate()
    from http.server import ThreadingHTTPServer
    srv = ThreadingHTTPServer(("127.0.0.1", 0), donate.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def ask(ip: str, name: str = FILE, kind: str = "browser") -> tuple:
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
        conn.request("GET", "/dl-once", headers={"X-Real-IP": ip, "X-Dl-File": name, "X-Dl-Kind": kind})
        r = conn.getresponse()
        r.read()
        conn.close()
        return r.status, r.getheader("X-Count")
    try:
        got = [ask("198.51.100.7") for _ in range(120)]
        assert got[0] == (204, "1") and set(got[1:]) == {(204, "0")}
        assert ask("2001:db8:5:6::1") == (204, "1")
        assert ask("2001:db8:5:6:aaaa::2") == (204, "0")                     # the same /64
        assert ask("2001:db8:5:7::1") == (204, "1")
        assert ask("203.0.113.8", kind="app") == (204, "0")
    finally:
        srv.shutdown()


# -- the owner's hint and Stripe.js --------------------------------------------------

def _load_stripe() -> str:
    with open(os.path.join(ROOT, "public", "nav.js"), encoding="utf-8") as fh:
        js = fh.read()
    return re.search(r"  function loadStripe\(\) \{\n.*?\n    return stripeLoading;\n  \}\n", js, re.S).group(0)


def test_the_owners_note_says_what_was_given():
    # Stripe counts forints and rupiahs in hundredths; the browser writes them
    # without: the note said a hundred times what was given.
    with open(os.path.join(ROOT, "public", "nav.js"), encoding="utf-8") as fh:
        js = fh.read()
    note = js[js.index("(function ownerNote()"):js.index("function ago(t)")]
    whole = [re.search(r"ZERO_DECIMAL = (/\^\(.*?\)\$/)", text).group(1) for text in (note, js[js.index(note) + len(note):])]
    assert whole[0] == whole[1]                          # the tip dialog's own list
    if shutil.which("node") is None:
        return
    fn = note[note.index("    var ZERO_DECIMAL"):]
    out = subprocess.run(["node", "-e", fn + """
      const plain = (t) => t.replace(/[^0-9.,]/g, "").replace(/[.,]00$/, "").replace(/[.,]/g, "");
      console.log([[200000, "HUF"], [5000000, "IDR"], [500, "JPY"], [500, "SEK"], [2000, "EUR"]]
        .map(([n, c]) => plain(money(n, c))).join(" "));"""], capture_output=True, text=True, timeout=30)
    assert out.stdout.split() == ["2000", "50000", "500", "5", "20"], out.stderr


def test_the_owners_hint_goes_before_stripe_js_comes():
    fn = _load_stripe()
    assert fn.index('document.cookie = "iptv_admin_hint=; Max-Age=0; Path=/; Secure; SameSite=Lax"') \
        < fn.index("document.head.appendChild(s)")
    if shutil.which("node") is None:
        return
    # Run as the page runs it: what the document's cookie holds when the
    # script is put in.
    harness = """
const jar = {"iptv_admin_hint": "1", "lang": "sv"};
const document = {
  get cookie() { return Object.entries(jar).map(([k, v]) => k + "=" + v).join("; "); },
  set cookie(text) {
    const [pair, ...attrs] = text.split(";");
    const [k, v] = pair.split("=");
    if (attrs.some((a) => a.trim().toLowerCase() === "max-age=0")) { delete jar[k.trim()]; } else { jar[k.trim()] = v; }
  },
  createElement() { return { remove() {} }; },
  head: { appendChild(s) { console.log(JSON.stringify({ src: s.src, cookie: document.cookie })); } },
};
const window = {};
var stripeLoading = null, STRIPE_JS = "https://js.stripe.com/endive/stripe.js";
""" + fn + "\nloadStripe();\n"
    out = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    seen = json.loads(out.stdout)
    assert seen["src"].startswith("https://js.stripe.com/") and "iptv_admin_hint" not in seen["cookie"]
    assert "lang=sv" in seen["cookie"]


# -- the push subscriptions -----------------------------------------------------------

def _keys() -> dict:
    return {"p256dh": base64.urlsafe_b64encode(b"\x04" + b"k" * 64).decode().rstrip("="),
            "auth": base64.urlsafe_b64encode(b"a" * 16).decode().rstrip("=")}


def test_a_push_goes_only_to_a_browsers_push_service():
    donate = _donate()
    for good in ("https://fcm.googleapis.com/fcm/send/abc", "https://updates.push.services.mozilla.com/wpush/v2/x",
                 "https://web.push.apple.com/QGx", "https://wns2-db5p.notify.windows.com/w/?token=x"):
        assert donate.push_host_ok(good), good
        assert donate.push_add({"endpoint": good, "keys": _keys()}, "phone"), good
    for bad in ("https://example.org/push", "http://fcm.googleapis.com/fcm/send/abc",
                "https://fcm.googleapis.com:8443/x", "https://user:pw@fcm.googleapis.com/x",
                "https://fcm.googleapis.com.example.org/x", "https://127.0.0.1/x", "https://evil-push.apple.com.x/y",
                "https://push.apple.com.evil.example/x", "https://[::1]/x"):
        assert not donate.push_host_ok(bad), bad
        assert not donate.push_add({"endpoint": bad, "keys": _keys()}, "phone"), bad
    assert all(donate.push_host_ok(s["endpoint"]) for s in donate.push_subs())
    # One kept from before, to anywhere else: never sent to.
    subs = donate.push_subs() + [{"endpoint": "https://example.org/inbox", **_keys(), "label": "x", "added": 1}]
    donate._save_subs(subs)
    # (Python's cryptography package stood in for: only where a push goes counts.)
    donate.push_ready = lambda: True
    donate._encrypt = lambda p256dh, auth, payload: b"sealed"
    donate._vapid_auth = lambda endpoint: "vapid stand-in"
    reached = []
    real = donate.urllib.request.urlopen
    donate.urllib.request.urlopen = lambda req, timeout=0: reached.append(req.full_url) or (_ for _ in ()).throw(
        donate.urllib.error.URLError("stand-in"))
    try:
        donate.push("t", "b")
    finally:
        donate.urllib.request.urlopen = real
    assert reached and "https://example.org/inbox" not in reached


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
