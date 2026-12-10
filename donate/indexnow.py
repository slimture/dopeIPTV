"""Tell search engines which of the site's pages changed (IndexNow).

    python3 -I donate/indexnow.py --base BASE --changed FILE [--all] [--dry-run]

sync-releases.sh writes a page only when its content changed, and hands
this the list of those it wrote (FILE: one path under public/ per line,
i18n/<lang>/<page>/index.html). Each becomes its address - the page's
canonical one, https://dopeiptv.org/<page>/ or ...?lang=<lang> - and only
an address the sitemap lists is told: never a 404 page, a legal page in a
language it is not written in, or anything off dopeiptv.org. They go in one
POST to IndexNow's shared endpoint (ENDPOINT), which hands them on to Bing,
Yandex, Naver, Seznam and Yep; Bing's index is the one ChatGPT's search,
Copilot and DuckDuckGo read. Google does not take IndexNow: it reads the
sitemap.

What is sent: the site's host, the key and the addresses. Nothing about a
visitor - there is nothing of one here to send.

The same address is told at most once a day (GAP): the front page's
download count changes it many times a day, and IndexNow asks not to be
told one address over and over. One that changed again meanwhile waits
in the state and goes with the next run after its day is over. A failure
keeps every address waiting and asks again after RETRY (TOO_MANY for a 429);
--all queues every address the sitemap lists, for a first round by hand.

The key proves the site is ours: a random one made here on the first run,
kept in BASE/.indexnow-key (never in git), and served as IndexNow asks at
https://dopeiptv.org/<key>.txt from public/<key>.txt. IndexNow reads that
file before it takes anything; a 403 says it could not.

INDEXNOW=off in the server's /usr/local/etc/iptv-site.conf (or the
environment's IPTV_INDEXNOW=off) turns it off; sync-releases.sh then does
not call this. A failure here never fails the sync: it says why and exits 0.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.request

SITE = "https://dopeiptv.org"
HOST = "dopeiptv.org"
ENDPOINT = "https://api.indexnow.org/indexnow"
USER_AGENT = "dopeiptv-site-sync"
KEY_FILE = ".indexnow-key"
STATE_FILE = ".indexnow.json"
#: One address told at most once in this many seconds.
GAP = 24 * 3600
#: After a failure, and after a 429 (too many requests).
RETRY = 3600
TOO_MANY = 6 * 3600
#: IndexNow takes at most 10 000 addresses in one request.
MOST = 10_000
TIMEOUT = 20
_KEY = re.compile(r"[0-9a-f]{32}")
_PAGE = re.compile(r"i18n/([a-z]{2,3}(?:-[A-Za-z0-9]+)?)/((?:[a-z0-9-]+/)*)index\.html")
_LOC = re.compile(r"<loc>([^<]{1,2000})</loc>")


def say(text: str) -> None:
    print(f"[sync] indexnow: {text}", file=sys.stderr)


def address_of(path: str) -> str | None:
    """A rendered file's canonical address, or None for what is no page."""
    m = _PAGE.fullmatch(path.strip().lstrip("./"))
    if not m:
        return None
    lang, page = m.group(1), m.group(2)
    url = f"{SITE}/{page}"
    return url if lang == "en" else f"{url}?lang={lang}"


def sitemap_addresses(text: str) -> set[str]:
    """Every address the sitemap lists that is on dopeiptv.org."""
    found = set()
    for raw in _LOC.findall(text):
        url = html.unescape(raw).strip()
        if url == SITE or url.startswith(SITE + "/"):
            found.add(url)
    return found


def load_state(path: str) -> dict:
    """The state kept between runs; anything unreadable is a fresh one."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {"sent": {}, "pending": [], "retry_after": 0}
    if not isinstance(data, dict):
        data = {}
    sent, pending, retry = data.get("sent"), data.get("pending"), data.get("retry_after")
    number = (int, float)
    return {
        "sent": {k: int(v) for k, v in sent.items()
                 if isinstance(v, number) and not isinstance(v, bool)}
                if isinstance(sent, dict) else {},
        "pending": [u for u in pending if isinstance(u, str)] if isinstance(pending, list) else [],
        "retry_after": int(retry) if isinstance(retry, number) and not isinstance(retry, bool) else 0,
    }


def save_state(path: str, state: dict) -> None:
    tmp = f"{path}.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, sort_keys=True)
    os.replace(tmp, path)


def site_key(base: str, public: str) -> str:
    """The site's key, made on the first run, and its file served from public/."""
    path = os.path.join(base, KEY_FILE)
    try:
        with open(path, encoding="utf-8") as fh:
            key = fh.read().strip()
    except OSError:
        key = ""
    if not _KEY.fullmatch(key):
        key = secrets.token_hex(16)
        tmp = f"{path}.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(key + "\n")
        os.replace(tmp, path)
        say("made the site's key")
    served = os.path.join(public, f"{key}.txt")
    try:
        with open(served, encoding="utf-8") as fh:
            ok = fh.read() == key
    except OSError:
        ok = False
    if not ok:
        tmp = f"{served}.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(key)
        os.chmod(tmp, 0o644)
        os.replace(tmp, served)
    return key


def body_of(key: str, urls: list[str]) -> bytes:
    return json.dumps({"host": HOST, "key": key, "keyLocation": f"{SITE}/{key}.txt",
                       "urlList": urls}).encode("utf-8")


def post(key: str, urls: list[str], opener=urllib.request.urlopen) -> int:
    """POST the addresses; the HTTP status, or 0 when nothing answered."""
    req = urllib.request.Request(ENDPOINT, data=body_of(key, urls), method="POST", headers={
        "Content-Type": "application/json; charset=utf-8", "User-Agent": USER_AGENT})
    try:
        with opener(req, timeout=TIMEOUT) as resp:
            return int(resp.status)
    except urllib.error.HTTPError as err:
        return int(err.code)
    except (urllib.error.URLError, OSError, ValueError) as err:
        say(f"no answer from {ENDPOINT} ({type(err).__name__})")
        return 0


WHY = {
    400: "the request was refused as malformed",
    403: "the key was not accepted - is https://dopeiptv.org/<key>.txt served?",
    422: "an address was refused as not this site's",
    429: "too many requests - asking again later",
}


def run(base: str, changed: list[str], every: bool = False, dry_run: bool = False,
        now: float | None = None, opener=urllib.request.urlopen) -> list[str]:
    """One round: the addresses told (or that would be, with dry_run)."""
    now = int(time.time() if now is None else now)
    public = os.path.join(base, "public")
    try:
        with open(os.path.join(public, "i18n", "sitemap.xml"), encoding="utf-8") as fh:
            listed = sitemap_addresses(fh.read())
    except OSError:
        say("no sitemap - nothing told")
        return []
    state_path = os.path.join(base, STATE_FILE)
    state = load_state(state_path)
    fresh = listed if every else {u for u in map(address_of, changed) if u in listed}
    pending = [u for u in state["pending"] if u in listed]
    pending += sorted(fresh - set(pending))
    sent = {u: t for u, t in state["sent"].items() if u in listed}
    due = [u for u in pending if u not in sent or now - sent[u] >= GAP][:MOST]
    state.update(sent=sent, pending=pending)
    if not due or now < state["retry_after"]:
        if not dry_run:
            save_state(state_path, state)
        return []
    if dry_run:
        for u in due:
            print(u)
        return due
    key = site_key(base, public)
    status = post(key, due, opener)
    if status in (200, 202):
        for u in due:
            sent[u] = now
        state.update(sent=sent, pending=[u for u in pending if u not in set(due)], retry_after=0)
        say(f"told {len(due)} changed page{'s' if len(due) != 1 else ''}")
    else:
        state["retry_after"] = now + (TOO_MANY if status == 429 else RETRY)
        say(f"{WHY.get(status, f'answer {status}') if status else 'not told'}; "
            f"{len(due)} waiting")
    save_state(state_path, state)
    return due if status in (200, 202) else []


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--base", required=True)
    ap.add_argument("--changed", help="the files the sync wrote, one per line")
    ap.add_argument("--all", action="store_true", help="queue every page the sitemap lists")
    ap.add_argument("--dry-run", action="store_true", help="print what would be told")
    args = ap.parse_args(argv)
    changed: list[str] = []
    if args.changed:
        try:
            with open(args.changed, encoding="utf-8") as fh:
                changed = fh.read().splitlines()
        except OSError:
            changed = []
    try:
        run(args.base, changed, every=args.all, dry_run=args.dry_run)
    except Exception as err:  # never fail the sync for this
        say(f"skipped ({type(err).__name__}: {err})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
