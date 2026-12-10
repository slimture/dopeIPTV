"""donate/indexnow.py: the pages the sync wrote, told to IndexNow as their
canonical addresses - only those the sitemap lists, each at most once a
day, the rest waiting; a failure keeps them waiting and asks again later;
the key made once and served as IndexNow asks; nothing but the host, the
key and the addresses sent, and nothing sent to anyone but IndexNow."""
import json
import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import indexnow  # noqa: E402

SITEMAP = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://dopeiptv.org/</loc></url>
  <url><loc>https://dopeiptv.org/?lang=sv</loc></url>
  <url><loc>https://dopeiptv.org/server/</loc></url>
  <url><loc>https://dopeiptv.org/server/?lang=sv</loc></url>
  <url><loc>https://dopeiptv.org/apple/support/?lang=sv</loc></url>
  <url><loc>https://dopeiptv.org/privacy/</loc></url>
  <url><loc>https://elsewhere.example/page/</loc></url>
</urlset>
"""


class Answer:
    def __init__(self, status):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Opener:
    """Stands in for urlopen: keeps every request, answers with *status*."""

    def __init__(self, status=200):
        self.status = status
        self.requests = []

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        if isinstance(self.status, Exception):
            raise self.status
        if self.status >= 400:
            raise indexnow.urllib.error.HTTPError(req.full_url, self.status, "x", {}, None)
        return Answer(self.status)


@pytest.fixture()
def base(tmp_path):
    (tmp_path / "public" / "i18n").mkdir(parents=True)
    (tmp_path / "public" / "i18n" / "sitemap.xml").write_text(SITEMAP, encoding="utf-8")
    return str(tmp_path)


def _sent(opener):
    return [json.loads(r.data) for r in opener.requests]


def test_a_written_file_is_its_canonical_address():
    a = indexnow.address_of
    assert a("i18n/en/index.html") == "https://dopeiptv.org/"
    assert a("i18n/sv/index.html") == "https://dopeiptv.org/?lang=sv"
    assert a("i18n/en/server/index.html") == "https://dopeiptv.org/server/"
    assert a("i18n/sv/apple/support/index.html") == "https://dopeiptv.org/apple/support/?lang=sv"
    for not_a_page in ("i18n/sv/404.html", "i18n/sitemap.xml", "assets/style.1.css",
                       "i18n/sv/../x/index.html", "i18n/SV/index.html", ""):
        assert a(not_a_page) is None, not_a_page


def test_only_what_the_sitemap_lists_is_told(base):
    op = Opener()
    told = indexnow.run(base, ["i18n/sv/server/index.html", "i18n/sv/404.html",
                               "i18n/de/privacy/index.html", "i18n/en/index.html"],
                        now=1_000_000, opener=op)
    assert told == ["https://dopeiptv.org/", "https://dopeiptv.org/server/?lang=sv"]
    (body,) = _sent(op)
    assert set(body) == {"host", "key", "keyLocation", "urlList"}
    assert body["host"] == "dopeiptv.org"
    assert body["keyLocation"] == f"https://dopeiptv.org/{body['key']}.txt"
    assert body["urlList"] == told
    assert all(u.startswith("https://dopeiptv.org/") for u in body["urlList"])
    req = op.requests[0]
    assert req.full_url == "https://api.indexnow.org/indexnow" and req.get_method() == "POST"
    assert req.get_header("Content-type") == "application/json; charset=utf-8"


def test_the_key_is_made_once_and_served_from_public(base):
    op = Opener()
    indexnow.run(base, ["i18n/en/index.html"], now=1_000_000, opener=op)
    key = open(os.path.join(base, ".indexnow-key")).read().strip()
    assert len(key) == 32 and int(key, 16) >= 0
    served = os.path.join(base, "public", f"{key}.txt")
    assert open(served).read() == key
    assert oct(os.stat(served).st_mode & 0o777) == oct(0o644)
    indexnow.run(base, ["i18n/sv/index.html"], now=1_000_000 + 10, opener=op)
    assert {b["key"] for b in _sent(op)} == {key}
    assert open(os.path.join(base, ".indexnow-key")).read().strip() == key


def test_one_address_at_most_once_a_day_the_rest_waits(base):
    op = Opener()
    t = 1_000_000
    assert indexnow.run(base, ["i18n/en/index.html"], now=t, opener=op)
    # Changed again an hour later: it waits, nothing is sent.
    assert indexnow.run(base, ["i18n/en/index.html"], now=t + 3600, opener=op) == []
    assert len(op.requests) == 1
    # Another page meanwhile goes at once; the front page still waits.
    assert indexnow.run(base, ["i18n/en/server/index.html"], now=t + 7200,
                        opener=op) == ["https://dopeiptv.org/server/"]
    # Its day over, it goes with the next run though nothing changed then.
    assert indexnow.run(base, [], now=t + indexnow.GAP, opener=op) == ["https://dopeiptv.org/"]
    assert indexnow.run(base, [], now=t + indexnow.GAP + 60, opener=op) == []


@pytest.mark.parametrize("status,wait", [(403, indexnow.RETRY), (500, indexnow.RETRY),
                                         (429, indexnow.TOO_MANY), (OSError("down"), indexnow.RETRY)])
def test_a_failure_keeps_them_waiting_and_asks_again_later(base, status, wait):
    t = 1_000_000
    assert indexnow.run(base, ["i18n/en/index.html"], now=t, opener=Opener(status)) == []
    state = json.load(open(os.path.join(base, ".indexnow.json")))
    assert state["pending"] == ["https://dopeiptv.org/"] and state["retry_after"] == t + wait
    op = Opener()
    assert indexnow.run(base, [], now=t + wait - 1, opener=op) == [] and not op.requests
    assert indexnow.run(base, [], now=t + wait, opener=op) == ["https://dopeiptv.org/"]


def test_202_is_taken_as_told(base):
    assert indexnow.run(base, ["i18n/en/index.html"], now=1, opener=Opener(202))
    assert json.load(open(os.path.join(base, ".indexnow.json")))["pending"] == []


def test_all_queues_every_page_of_the_sitemap_and_dry_run_sends_nothing(base, capsys):
    op = Opener()
    would = indexnow.run(base, [], every=True, dry_run=True, now=1, opener=op)
    assert not op.requests and not os.path.exists(os.path.join(base, ".indexnow-key"))
    assert len(would) == 6 and "https://elsewhere.example/page/" not in would
    assert indexnow.run(base, [], every=True, now=1, opener=op) == sorted(would)


def test_an_unreadable_state_is_a_fresh_one(base):
    for junk in ("", "{", "[]", '{"sent": [1], "pending": {"a": 1}, "retry_after": "x"}',
                 '{"sent": {"https://dopeiptv.org/": "yesterday"}}'):
        with open(os.path.join(base, ".indexnow.json"), "w") as fh:
            fh.write(junk)
        assert indexnow.run(base, ["i18n/en/index.html"], now=5_000_000, opener=Opener()) \
            == ["https://dopeiptv.org/"], junk


def test_no_sitemap_tells_nothing_and_the_command_never_fails(tmp_path):
    op = Opener()
    assert indexnow.run(str(tmp_path), ["i18n/en/index.html"], opener=op) == []
    assert not op.requests
    done = subprocess.run([sys.executable, "-I", os.path.join(HERE, "indexnow.py"),
                           "--base", str(tmp_path / "nowhere"), "--changed", "/no/such/file"],
                          capture_output=True, text=True, timeout=30)
    assert done.returncode == 0


def test_the_sync_calls_it_after_the_pages_unless_turned_off():
    with open(os.path.join(ROOT, "sync-releases.sh"), encoding="utf-8") as fh:
        sync = fh.read()
    call = '"$PY" -I "$BASE/donate/indexnow.py" --base "$BASE" --changed "$TMP/changed" || true'
    assert call in sync
    assert sync.index('printf \'%s\\n\' "$f" >> "$TMP/changed"') < sync.index(call)
    assert sync.index('render sitemap en') < sync.index(call)
    assert '"${IPTV_INDEXNOW:-${indexnow:-on}}" != off' in sync
    with open(os.path.join(ROOT, ".gitignore"), encoding="utf-8") as fh:
        ignored = fh.read()
    assert "/.indexnow-key" in ignored and "/.indexnow.json" in ignored
