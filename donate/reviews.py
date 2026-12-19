"""Reviews of dopeIPTV: a few stars and a few words, from the app or from
the site's front page, shown on the front page only once an admin has let
them.

The app and the front page's "Write a review" send POST /reviews/send
(donate.py): stars 1-5, optional topics for the admin, the words (at most
TEXT_MAX), a name if they give one (one line, at most NAME_MAX), the
language, where it came from (app or site), the app's version and
the system's name - and "consent": true, the box under the words that says
they may be shown. Nothing else is kept: no address, no IP, no user agent,
no cookie, no account. donate.py's limits hold the sender's network
(asker.network) in memory for the day alone, as feedback's do. The words
and the name are scrubbed as a report is (feedback.scrub); a name the
scrub would change is no name and is kept as none.

Kept one review a line in reviews.jsonl beside the statistics; an admin's
word on each in reviews-state.json - "waiting" (every review's at first),
"shown" or "hidden". Deleted: the line goes, the file rewritten whole and
swapped in, as feedback's are. A review is kept until it is deleted.

A review carries a little work, so a robot pays for every one it would
send (work_digest): "work", a number that, with what the review says,
makes SHA-256("r1:" + the first 40 hex digits of SHA-256(stars "\\n" words
"\\n" name) + ":" + the number) begin with WORK_BITS zero bits - about a
quarter of a million tries, a moment for the app (core/review.py work) and
the front page (public/nav.js reviewWork). One without it, or one taken
before (the digests of those taken since the service started, in memory,
at most SPENT_MOST), is refused (400 "work") before anything is counted;
the check and the taking are one step (work_claim), so the same work sent
many times at once is taken once, and it is spent whatever comes of the
review after it.
The app and the page change with this rule, together.

Not a way to fill the disk: a network's reviews past NET_DAY_MOST a day,
everyone's past DAY_MOST, are refused (429 "busy"), and so is everything
once the file reaches MAX_FILE; the same words twice within a day are kept
once.

What the front page shows (public(), written to the site's reviews.json
whenever a review comes in, is marked or deleted - sync-releases.sh renders
it): the shown reviews alone, their stars, words, name, language and month
(never the day, the version, the system or the build), the newest first,
at most SHOWN_MOST - and the average and count over every review kept,
whatever its state. Hiding a review never makes the average look better;
only deleting one takes it out, and that is for spam.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import secrets
import threading
import time

import feedback

#: What one review may hold.
TEXT_MAX = 1000
NAME_MAX = 40
VERSION_MAX = 32
#: Reviews from one network in a day (donate.py counts them in memory).
NET_DAY_MOST = 3
#: Reviews from everyone together in a day.
DAY_MOST = 200
#: The file's ceiling: past it, nothing more is taken until some are deleted.
MAX_FILE = 8 << 20
#: How many shown reviews the site's file holds.
SHOWN_MOST = 60
STATES = ("waiting", "shown", "hidden")
#: What the rating counts: the reviews an admin has read - shown or hidden,
#: so hiding one never makes it look better, and one nobody has read (a
#: robot's among them) never moves it.
JUDGED = ("shown", "hidden")
#: The work a review carries: its hash begins with this many zero bits
#: (the app's core/review.py WORK_BITS and public/nav.js say the same).
WORK_BITS = 18
#: The digests of the reviews taken, remembered so one is never taken twice.
SPENT_MOST = 20000
_SPENT: dict[str, None] = {}
_SURROGATE = re.compile("[\ud800-\udfff]")
SYSTEMS = ("Linux", "Windows", "macOS", "Web")
SOURCES = ("app", "site")
TOPICS = ("picture", "stability", "design", "server", "features", "usability")
BUILDS = feedback.BUILDS
#: The site's languages (site/lang/*.json); any other is English.
LANGS = ("ar", "de", "el", "en", "es", "fa", "fr", "he", "hi", "hr", "id", "it", "ja", "ko", "nl", "pl",
         "pt", "ru", "sr", "sv", "sw", "th", "tr", "uk", "ur", "vi", "zh")

_ID = re.compile(r"^[0-9a-f]{8,40}$")
_VERSION = re.compile(rf"^[0-9A-Za-z.+_-]{{1,{VERSION_MAX}}}$")
#: Control characters but the line break and the tab; Unicode's own line
#: and paragraph separators, and the marks that turn text around.
_CONTROL = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]")
_LOCK = threading.Lock()


def work_digest(body: dict) -> str | None:
    """The review's work checked: the hex digest it makes, or None when it
    carries none or not enough. What it says as it came, before anything is
    cleaned - a lone surrogate as U+FFFD, as a browser's encoder makes it."""
    n, stars = body.get("work"), body.get("stars")
    if type(n) is not int or not 0 <= n < 1 << 32 or type(stars) is not int:
        return None
    text, name = body.get("text") or "", body.get("name") or ""
    if not isinstance(text, str) or not isinstance(name, str):
        return None
    said = _SURROGATE.sub("\ufffd", f"{stars}\n{text}\n{name}").encode("utf-8")
    digest = hashlib.sha256(b"r1:" + hashlib.sha256(said).hexdigest()[:40].encode("ascii") + b":"
                            + str(n).encode("ascii")).digest()
    if int.from_bytes(digest[:4], "big") >> (32 - WORK_BITS):
        return None
    return digest.hex()


def work_claim(digest: str) -> bool:
    """A review's work taken: True the first time since the start, False
    ever after - checked and taken in one step, whatever then comes of the
    review."""
    with _LOCK:
        if digest in _SPENT:
            return False
        _SPENT[digest] = None
        while len(_SPENT) > SPENT_MOST:
            del _SPENT[next(iter(_SPENT))]
        return True


def _paths(stats_dir: str) -> tuple[str, str]:
    return os.path.join(stats_dir, "reviews.jsonl"), os.path.join(stats_dir, "reviews-state.json")


def _clean_text(text: str) -> str:
    """The words as they are kept: no control characters, no run of blank
    lines, scrubbed as a report is, at most TEXT_MAX; a lone surrogate (no
    character UTF-8 can keep) as U+FFFD."""
    text = _SURROGATE.sub("\ufffd", text)
    out = _CONTROL.sub("", text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " "))
    out = re.sub(r"[ \u00a0]+\n", "\n", out)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    # Cut first with room for what the scrub shortens, then to what is kept.
    return feedback.scrub(out[:TEXT_MAX * 2]).strip()[:TEXT_MAX].strip()


def _clean_name(name: str) -> str:
    """A name as it is kept: one line, at most NAME_MAX, plain words - one
    the scrub would change (an address, an e-mail) is no name."""
    out = " ".join(_CONTROL.sub("", _SURROGATE.sub("\ufffd", name)).split())[:NAME_MAX].strip()
    return out if out and feedback.scrub(out) == out else ""


def _same(text: str) -> str:
    """What makes two reviews' words the same: their letters, case and
    spacing aside."""
    return hashlib.sha256(" ".join(text.casefold().split()).encode("utf-8")).hexdigest()


def _rows(stats_dir: str) -> list[dict]:
    out: list[dict] = []
    try:
        with open(_paths(stats_dir)[0], encoding="utf-8") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and _ID.match(str(row.get("id") or "")):
                    out.append(row)
    except OSError:
        pass
    return out


def _state(stats_dir: str) -> dict:
    try:
        with open(_paths(stats_dir)[1], encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if v in STATES} if isinstance(data, dict) else {}


def _t(row: dict) -> int:
    try:
        return int(row.get("t") or 0)
    except (TypeError, ValueError):
        return 0


def _stars(row: dict) -> int:
    s = row.get("stars")
    return s if type(s) is int and 1 <= s <= 5 else 0


def _topics(value: object) -> list[str] | None:
    """Selected IDs in display order. Unknown or repeated entries leave
    fewer matches than entries and invalidate the selection."""
    if not isinstance(value, list) or len(value) > len(TOPICS):
        return None
    selected = [topic for topic in TOPICS if topic in value]
    return selected if len(selected) == len(value) else None


def accept(stats_dir: str, body: dict, build: str = "unknown", today: int = 1,
           public_path: str = "", kept: list | None = None) -> tuple[int, dict]:
    """One review; (status, answer). *build*: what the request's
    X-dopeIPTV-Build header said (official.kind). *today*: how many reviews
    its sender's network has sent today, this one counted (donate.py).
    *public_path*: the site's file, written again once it is kept. *kept*
    gets the new review's id when one was written (not for words kept once
    already today), so the caller reads no file to know."""
    stars = body.get("stars")
    if body.get("consent") is not True or type(stars) is not int or not 1 <= stars <= 5:
        return 400, {"error": "bad"}
    topics = _topics(body.get("topics", []))
    if topics is None:
        return 400, {"error": "bad"}
    text, name = body.get("text", ""), body.get("name", "")
    if not isinstance(text if text is not None else "", str) or not isinstance(name if name is not None else "", str):
        return 400, {"error": "bad"}
    text = _clean_text(text or "")
    name = _clean_name(name or "")
    version = str(body.get("version") or "")
    lang = body.get("lang") if body.get("lang") in LANGS else "en"
    row = {"id": secrets.token_hex(8), "t": int(time.time()), "stars": stars, "text": text, "name": name,
           "lang": lang, "from": "site" if body.get("from") == "site" else "app",
           "version": version if _VERSION.match(version) else "?",
           "os": body.get("os") if body.get("os") in SYSTEMS else "",
           "build": build if build in BUILDS else "unknown"}
    if topics:
        row["topics"] = topics
    if today > NET_DAY_MOST:
        return 429, {"error": "busy"}
    path = _paths(stats_dir)[0]
    os.makedirs(stats_dir, exist_ok=True)
    with _LOCK:
        try:
            if os.path.getsize(path) >= MAX_FILE:
                return 429, {"error": "busy"}
        except OSError:
            pass
        since = row["t"] - 86400
        recent = [r for r in _rows(stats_dir) if _t(r) > since]
        if text and any(_same(str(r.get("text") or "")) == _same(text) for r in recent if r.get("text")):
            return 200, {"ok": True}
        if len(recent) >= DAY_MOST:
            return 429, {"error": "busy"}
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        _publish(stats_dir, public_path)
    if kept is not None:
        kept.append(row["id"])
    return 200, {"ok": True}


def judged(rows: list[dict], state: dict) -> list[dict]:
    """The rows an admin has read (JUDGED): what the rating counts."""
    return [r for r in rows if state.get(r["id"]) in JUDGED]


def rating(rows: list[dict]) -> dict:
    """The average and count over *rows*, every state alike."""
    by_star = {str(s): 0 for s in range(1, 6)}
    for r in rows:
        s = _stars(r)
        if s:
            by_star[str(s)] += 1
    n = sum(by_star.values())
    avg = round(sum(int(k) * v for k, v in by_star.items()) / n, 1) if n else None
    return {"avg": avg, "n": n, "by_star": by_star}


def view(stats_dir: str) -> dict:
    """What the admin's Reviews tab shows: every review, the newest first,
    with its state, how many are in each, and the rating as the site has it
    (over the ones read, shown or hidden: judged)."""
    rows = [r for r in _rows(stats_dir) if _stars(r)]
    state = _state(stats_dir)
    counts = dict.fromkeys(STATES, 0)
    out = []
    for r in sorted(rows, key=lambda r: -_t(r)):
        st = state.get(r["id"], "waiting")
        counts[st] += 1
        review = {"id": r["id"], "t": _t(r), "stars": _stars(r), "text": str(r.get("text") or ""),
                  "name": str(r.get("name") or ""), "lang": str(r.get("lang") or "en"),
                  "from": str(r.get("from") or "app"), "version": str(r.get("version") or "?"),
                  "os": str(r.get("os") or ""), "build": str(r.get("build") or "unknown"), "state": st}
        topics = _topics(r.get("topics", []))
        if topics:
            review["topics"] = topics
        out.append(review)
    return {"reviews": out, "counts": counts, "rating": rating(judged(rows, state))}


def waiting(stats_dir: str) -> int:
    """How many reviews wait for an admin's word."""
    state = _state(stats_dir)
    return sum(1 for r in _rows(stats_dir) if _stars(r) and state.get(r["id"], "waiting") == "waiting")


def revision(stats_dir: str) -> str:
    """A word that changes whenever a review comes, goes or is marked."""
    parts = []
    for path in _paths(stats_dir):
        try:
            st = os.stat(path)
            parts.append(f"{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            parts.append("-")
    return hashlib.sha1("|".join(parts).encode("ascii")).hexdigest()[:16]


def mark(stats_dir: str, rid: str, state: str, public_path: str = "") -> bool:
    """A review shown, hidden or back to waiting. False for no such review
    or no such state."""
    if not isinstance(rid, str) or not _ID.match(rid) or state not in STATES:
        return False
    with _LOCK:
        if not any(r["id"] == rid for r in _rows(stats_dir)):
            return False
        data = _state(stats_dir)
        if state == "waiting":
            data.pop(rid, None)
        else:
            data[rid] = state
        feedback._write_json(_paths(stats_dir)[1], data)
        _publish(stats_dir, public_path)
    return True


def delete(stats_dir: str, rid: str, public_path: str = "") -> bool:
    """A review gone for good: its line out of the file (written whole and
    swapped in) and its mark with it. False for no such review."""
    if not isinstance(rid, str) or not _ID.match(rid):
        return False
    path, state_path = _paths(stats_dir)
    with _LOCK:
        try:
            with open(path, encoding="utf-8") as fh:
                lines = fh.readlines()
        except OSError:
            return False
        keep = []
        gone = False
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                row = None
            if isinstance(row, dict) and row.get("id") == rid:
                gone = True
                continue
            keep.append(line if line.endswith("\n") else line + "\n")
        if not gone:
            return False
        feedback._write(path, lambda fh: fh.writelines(keep))
        data = _state(stats_dir)
        if data.pop(rid, None) is not None:
            feedback._write_json(state_path, data)
        _publish(stats_dir, public_path)
    return True


def _month(t: int) -> str:
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m")


def public(stats_dir: str) -> dict:
    """What the front page may show: the shown reviews' stars, words, name,
    language and month, the newest first, at most SHOWN_MOST - and the
    average and count over every review an admin has read and kept, shown
    or hidden (judged): never one still waiting."""
    rows = [r for r in _rows(stats_dir) if _stars(r)]
    state = _state(stats_dir)
    shown = [r for r in sorted(rows, key=lambda r: -_t(r)) if state.get(r["id"]) == "shown"]
    rate = rating(judged(rows, state))
    return {"reviews": [{"stars": _stars(r), "text": str(r.get("text") or ""), "name": str(r.get("name") or ""),
                         "lang": r.get("lang") if r.get("lang") in LANGS else "en", "month": _month(_t(r))}
                        for r in shown[:SHOWN_MOST]],
            "avg": rate["avg"], "n": rate["n"]}


def _publish(stats_dir: str, public_path: str) -> None:
    """The site's file written again whole and swapped in, readable by the
    web server (0644). Under _LOCK. A file that cannot be written leaves
    the old one: the reviews themselves are kept all the same."""
    if not public_path:
        return
    tmp = public_path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(public(stats_dir), fh, ensure_ascii=False, indent=1)
            fh.write("\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, public_path)
    except OSError as e:
        import sys
        print(f"[reviews] the site's file not written: {type(e).__name__}", file=sys.stderr, flush=True)


def publish(stats_dir: str, public_path: str) -> None:
    """The site's file written again (at the service's start: one deleted
    or never made comes back)."""
    with _LOCK:
        _publish(stats_dir, public_path)
