"""Error reports and feedback from the app, and the admin's view of them.

The app sends POST /feedback/report - kind, version, system and the text
the person read, changed and sent (the site's footer sends feedback the
same way, marked "from": "site") (core/report.py there scrubs it of
anything that identifies a stream or a person first). Nothing else is
kept: no address, no IP (the rate limit holds it in memory only), no
user agent. The text is scrubbed once more here, in case an older app or
a hand-made request sends something it should not.

Stored one report a line in feedback.jsonl beside the statistics; what an
admin marked (seen, fixed) in feedback-state.json.

Not a way to fill the disk or the inbox: a text is kept to what the app
or the site's box can send, counted in bytes (MAX_BYTES, SITE_BYTES,
THREAD_BYTES - letters outside ASCII take several); the same report twice
in a day is kept once; past SAME_SIG_DAY reports of one problem in a day
the rest are only counted (no text); once a day's texts together reach
DAY_BYTES, the day's later ones keep their first LATE_BYTES; and the file
never grows past MAX_FILE - the oldest reports go first to make room
(make_room), so a full file never refuses what comes. (The app waits a
minute between two and stops at a few a day; nginx and donate.py limit
each address as well, and donate.py sends the admins one notice at a time,
a few minutes apart.)

Nor a way for a few addresses to keep everyone else out. A day keeps the
text of DAY_MOST reports, everyone together, and donate.py says how many
reports the sender's network (asker.network: an IPv4 address's /24, an
IPv6 one's /64) has sent today, holding it in memory for that day alone:
one network's reports keep their text up to NET_DAY_MOST a day, and the
day's last quarter (past DAY_SHARED) is kept for networks that have sent
NET_FEW or fewer. Past either, an error or crash report is still counted
- its problem's number stays right - without its text, and feedback is
refused (429) until the next day; past ROWS_MOST rows a day, everyone
together, nothing more is taken.

Answers, without a support desk: the app keeps a random code for a report
the person wants an answer to and sends only its SHA-256 ("reply"). An
admin may answer one report, or a whole group - every report of one
problem, those to come included ("fixed in 1.5.1" reaches all of them) -
with a few fixed answers the app shows in its own language (REPLY_CODES)
and words of their own. The app asks now and then with its codes (POST
/feedback/replies) and is told the answers to the reports they hash to.
Nobody is named anywhere: the code is the only link, and it never leaves
the person's computer. Kept in feedback-replies.json.

A reply to an answer, still anonymous: an answer to one report may let the
person reply ("open", the admin's switch - on by default for "needinfo",
never for a group). The app then sends a follow-up to /feedback/report with
"thread" = the report's code hash. It is taken only while the report's
latest answer lets them reply and they have not replied to it yet - one
question, one answer at a time - else 409 "closed" and nothing is kept. A
follow-up is a row of its own in feedback.jsonl with "thread_of" (the
report's id) and "to" (the answer's id), never the hash: the report keeps
that. It goes when its report goes (prune, delete). The app is told whether
the latest answer lets them reply (replies_for's "open"); it keeps its own
words, so they are never sent back. A follow-up is unread until the admin
opens its report, and takes an archived report out of the archive.

Archived (the admin's choice, in feedback-state.json beside the marks):
out of the lists and the unread count, under Archived. Deleted: a report
for good, with its answers, follow-ups and code hash - or every report of a
problem - the file rewritten whole and swapped in, as prune does.

For the ones who answer, several of them (feedback-desk.json): who has a
report or a problem in hand ("who", an admin's name for signing in), what
they write to each other about it ("notes"), one put back to be answered
("todo"), and the answers they saved to use again ("canned", shared). An
answer keeps who wrote it ("by"). None of it ever leaves the admin page:
the app is told an answer's own words alone (_for_app), and the plain text
and the export are without it. The notes go when their report goes. An
answer says how many the page had seen ("known"): one written meanwhile by
somebody else stops it (Changed), so nobody is answered twice.

Which build sent it: the app's X-dopeIPTV-Build header (official.py) -
"official" or "source"; "unknown" for none (apps from before it, the
site's footer). A modified build is refused before anything is read
(donate.py), so none is kept. Reports from before the header are unknown.
The admin page shows "source" and filters by it, and its Copy takes a
report as plain text (plain()).
"""

from __future__ import annotations

import datetime as dt
import errno
import hashlib
import json
import math
import os
import re
import sys
import threading
import time
import uuid

KINDS = ("error", "crash", "feedback")
#: A report's text, in characters as the app cuts it, and in bytes: the
#: app's whole request is at most 56 000 (core/report.py, MAX_BODY).
MAX_TEXT = 48_000
MAX_BYTES = 56_000
#: The site's box takes 4000 characters, at most three bytes each.
SITE_BYTES = 12_000
#: A follow-up is the person's words only, kept short (the app's box takes as many).
THREAD_TEXT = 2000
THREAD_BYTES = 6000
#: The texts kept in a day, everyone together; past it a report keeps its start.
DAY_BYTES = 4 << 20
LATE_BYTES = 2000
#: What feedback is about, where, how often: the app's short lists, nothing else kept.
CHOICES = {"topic": ("bug", "idea", "like", "question"),
           "area": ("playback", "guide", "recording", "lists", "settings", "cast", "updates", "other",
                    "website"),
           "often": ("always", "sometimes", "once")}
REPLY_CODES = ("thanks", "known", "fixed", "needinfo", "note")
#: The build kinds a report is kept with (official.py says which came).
BUILDS = ("official", "source", "unknown")
_HASH = re.compile(r"^[0-9a-f]{64}$")
_ID = re.compile(r"^[0-9a-f]{8,40}$")
#: Half an emoji (a text cut in the middle of one), which UTF-8 cannot keep.
_SURROGATE = re.compile("[\ud800-\udfff]")
DAY_MOST = 2000
#: Past this many texts a day only networks that have sent little keep one:
#: the day's last quarter is theirs.
DAY_SHARED = DAY_MOST * 3 // 4
#: Reports a day from one network (asker.network) that keep their text.
NET_DAY_MOST = 50
#: A network with this many reports today or fewer is one that has sent little.
NET_FEW = 3
#: Rows a day, everyone together, the ones counted without text included.
ROWS_MOST = 10 * DAY_MOST
SAME_SIG_DAY = 50
MAX_FILE = 64 << 20
_LOCK = threading.Lock()
# What the limits remember (a day back), read from the file once.
_seen: dict[str, dict] = {}

_URL = re.compile(r"\b([a-zA-Z][a-zA-Z0-9+.-]{1,15})://[^\s'\"<>()\[\]]+")
_IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
# IPv6 as the app's core/report.py finds it: in full (six groups or more, so
# a time like 21:05:03 is left alone) or shortened with "::" (fe80::1, ::1,
# 2001:db8:: and fe80:: too), an IPv4 at its end with it (::ffff:192.0.2.7).
_IPV6 = re.compile(r"(?<![\w:])(?:(?:(?:[0-9A-Fa-f]{1,4}:){5,7}[0-9A-Fa-f]{1,4}"
                   r"|[0-9A-Fa-f:]{0,30}::[0-9A-Fa-f:]{0,30}[0-9A-Fa-f])(?:(?:\.\d{1,3}){3})?"
                   r"|[0-9A-Fa-f:]{0,30}[0-9A-Fa-f]::)(?![\w:])")
_EMAIL = re.compile(r"[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63})+")
_MAC = re.compile(r"(?<![0-9A-Fa-f])(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f])")
# As the app's core/report.py: a login written name=value or name: value, a
# quoted name or value too (JSON's "password": "x y"; the quotes stay), a
# header that carries one to the end of its line, a bearer token, and a
# server written without its scheme (iptv.example.com/live/...).
_KEYVAL = re.compile(r"(?i)\b(user(?:name)?|pass(?:word)?|pwd|token|key|api_key|apikey|secret|"
                     r"auth|sid|session|mac|play_token|login|host)([\"']?\s*[=:]\s*)"
                     r"(\"[^\"\n]{0,200}\"|'[^'\n]{0,200}'|[^\s&'\",;]+)")
_AUTH_LINE = re.compile(r"(?i)\b((?:proxy-)?authorization|(?:set-)?cookie)([\"']?\s*[:=]\s*)[^\r\n]*")
_BEARER = re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{8,}")
_HOST_PATH = re.compile(r"(?<![\w@/.:-])(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}"
                        r"(?::\d{1,5})?/[^\s'\"<>()\[\]]*", re.IGNORECASE)
_VERSION = re.compile(r"^[0-9A-Za-z.+_-]{1,40}$")
# A home folder's name is the person's account name: /home/<x>/, /Users/<x>/,
# C:\Users\<x>\ (a backslash doubled, as Python and JSON write it, too; a
# name of a few words where a folder follows it). The app writes ~ and
# <user> in their place; an older app or a hand-made request may not.
_HOME = re.compile(r"(?i)(?<![\w.~-])((?:[a-z]:)?(\\\\|[\\/])(?:home|users)\2)"
                   r"((?:[^\\/\s\"'<>|:*?]{1,64} ){1,3}[^\\/\s\"'<>|:*?]{1,64}(?=[\\/])"
                   r"|[^\\/\s\"'<>|:*?]{1,64}(?=[\\/\s\"'<>|:]|$))")


def _hide_value(m: re.Match) -> str:
    value = m.group(3)
    quote = value[0] if value[:1] in ("'", '"') else ""
    return f"{m.group(1)}{m.group(2)}{quote}<hidden>{quote}"


#: A test build's version, four numbers ("2.0.1.538"), as an address's.
_BUILD_VERSION = re.compile(r"^\d{1,3}(?:\.\d{1,4}){3}$")


def _kept(address: str, version: str) -> bool:
    """Loopback, or exactly the version the report says it came from where
    it has four numbers - the app keeps its own the same way
    (core/report._not_an_address); nothing that only begins as it does."""
    return address.startswith("127.") or (
        address == version and bool(_BUILD_VERSION.match(version)))


def scrub(text: str, version: str = "") -> str:
    """*version*: the report's own, kept where it stands."""
    out = _URL.sub(lambda m: f"{m.group(1)}://<address>", text or "")
    out = _HOME.sub(lambda m: f"{m.group(1)}<user>", out)
    out = _EMAIL.sub("<email>", out)
    out = _HOST_PATH.sub("<address>", out)
    out = _MAC.sub("<mac>", out)
    out = _IPV6.sub("<ip>", out)
    out = _IPV4.sub(lambda m: m.group(0) if _kept(m.group(0), version) else "<ip>", out)
    out = _AUTH_LINE.sub(lambda m: f"{m.group(1)}{m.group(2)}<hidden>", out)
    out = _BEARER.sub(lambda m: f"{m.group(1)} <hidden>", out)
    return _KEYVAL.sub(_hide_value, out)


def _paths(stats_dir: str) -> tuple[str, str]:
    return os.path.join(stats_dir, "feedback.jsonl"), os.path.join(stats_dir, "feedback-state.json")


def signature(kind: str, text: str) -> str:
    """What makes two reports the same problem: the exception line (with
    numbers and addresses set aside) and, for a crash, the first frame of
    the thread that crashed - or, when Python names none, that it was a
    thread outside Python (libmpv, Qt, a driver): the first frame then is
    only another thread's, whichever started last."""
    if kind == "feedback":
        return ""
    lines = [ln.strip() for ln in (text or "").splitlines()]
    if kind == "crash":
        head = next((ln for ln in lines if ln.startswith("Fatal Python error")), "Crash")
        current = next((i for i, ln in enumerate(lines) if ln.startswith("Current thread")), -1)
        if current < 0 and any(ln.startswith("Thread 0x") for ln in lines):
            return f"{head} | a thread outside Python"[:300]
        frame = next((ln for ln in lines[current + 1:] if ln.startswith('File "')), "")
        # The folder before the file's name set aside: what the pattern
        # File ".*[\\/] took, found in one look each way - the pattern took
        # time with the line's square (48 000 characters of File " held
        # the service for seconds).
        i = frame.find('File "')
        j = max(frame.rfind("/"), frame.rfind("\\"))
        if i >= 0 and j >= i + 6:
            frame = frame[:i] + 'File "' + frame[j + 1:]
        return f"{head} | {frame}"[:300]
    exc = ""
    for ln in lines:
        if re.match(r"^[A-Za-z_][\w.]*(Error|Exception|Warning|Exit|Interrupt)\b", ln):
            exc = ln
    exc = exc or next((ln for ln in lines if ln), "")
    return re.sub(r"\d+", "N", exc)[:300]


def _same(kind: str, text: str, thread_of: str = "") -> str:
    """Two reports the same: the same words - a follow-up only within its
    own thread (a "thanks" there is not the same as one sent before)."""
    lead = kind + "\0" + (thread_of + "\0" if thread_of else "")
    return hashlib.sha256((lead + " ".join(text.lower().split())).encode("utf-8")).hexdigest()[:24]


def _bytes(text: str) -> int:
    return len(text.encode("utf-8"))


def _cut(text: str, most: int) -> str:
    """*text* in at most *most* bytes of UTF-8, never half a letter."""
    raw = text.encode("utf-8")
    return text if len(raw) <= most else raw[:most].decode("utf-8", "ignore")


def _head(text: str, most: int) -> str:
    """*text* to at most *most* characters before it is cleaned, so the
    cleaning never reads more than a report can keep (a request may carry
    four times as much). Ended at a line's end where there is one, else at
    a space: nothing the cleaning looks for spans a line, so nothing is
    left cut in two where it would no longer be found."""
    if len(text) <= most:
        return text
    text = text[:most]
    end = text.rfind("\n")
    if end < most // 2:
        end = max(text.rfind(" "), text.rfind("\t"))
    return text[:end] if end >= most // 2 else text


def _memory(stats_dir: str, now: float) -> dict:
    """The limits' memory for *stats_dir*: hashes of the last day's
    reports, today's count (rows, and those with their text), today's count
    per problem, today's texts' bytes. Under _LOCK."""
    today = dt.date.fromtimestamp(now).isoformat()
    mem = _seen.get(stats_dir)
    if mem is None:
        mem = {"hashes": {}, "day": today, "n": 0, "kept": 0, "sigs": {}, "bytes": 0}
        for r in _rows(stats_dir):
            if not isinstance(r, dict):
                continue
            t = _t(r)
            if t == float("inf") or now - t >= 86400:
                continue
            if r.get("text"):
                mem["hashes"][_same(r.get("kind", ""), str(r["text"]), str(r.get("thread_of") or ""))] = t
            if dt.date.fromtimestamp(t).isoformat() == today:
                mem["n"] += 1
                mem["kept"] += bool(r.get("text"))
                sig = r.get("sig") or ""
                mem["sigs"][sig] = mem["sigs"].get(sig, 0) + 1
                mem["bytes"] += _bytes(str(r.get("text") or ""))
        _seen[stats_dir] = mem
    if mem["day"] != today:
        mem.update(day=today, n=0, kept=0, sigs={}, bytes=0)
    if len(mem["hashes"]) > 20000 or any(now - t >= 86400 for t in list(mem["hashes"].values())[:1]):
        mem["hashes"] = {h: t for h, t in mem["hashes"].items() if now - t < 86400}
    return mem


def accept(stats_dir: str, body: dict, build: str = "unknown", today: int = 1) -> tuple[int, dict]:
    """One report from the app; (status, answer). *build*: what its
    X-dopeIPTV-Build header said (official.kind), never the body's word.
    *today*: how many reports its sender's network has sent today, this one
    counted (donate.py) - past NET_DAY_MOST, or past NET_FEW once the day
    holds DAY_SHARED texts, an error or crash report is counted without
    its text and feedback is refused. A report already taken answers ok
    with "duplicate" (the app need not try again), and is not kept twice.

    With "thread" (a report's code hash) it is a follow-up to that report's
    latest answer: taken only while that answer lets them reply and they
    have not yet (409 "closed" otherwise, nothing kept); kept as a row of
    its own, tied to the report by its id, never by the hash."""
    thread = str(body.get("thread") or "")
    if thread and not _HASH.match(thread):
        return 400, {"error": "thread"}
    kind = "feedback" if thread else str(body.get("kind") or "feedback")
    if kind not in KINDS:
        kind = "feedback"
    version = str(body.get("version") or "")
    if not _VERSION.match(version):
        version = "?"
    system = re.sub(r"[^A-Za-z0-9 ._-]", "", str(body.get("os") or ""))[:24] or "?"
    site = kind == "feedback" and not thread and body.get("from") == "site"
    most = THREAD_TEXT if thread else MAX_TEXT
    # Cut before it is cleaned, with room for what the cleaning shortens
    # (an address to <address>), then again to what is kept.
    said = _SURROGATE.sub("\ufffd", _head(str(body.get("text") or "").lstrip(), 2 * most))
    text = _cut(scrub(said, version).strip()[:most],
                THREAD_BYTES if thread else SITE_BYTES if site else MAX_BYTES)
    if not text:
        return 400, {"error": "empty"}
    now = time.time()
    row = {"id": uuid.uuid4().hex[:12], "t": int(now), "kind": kind,
           "version": version, "os": system, "build": build if build in BUILDS else "unknown",
           "sig": "" if thread else signature(kind, text), "text": text}
    if not thread and _HASH.match(str(body.get("reply") or "")):
        row["reply"] = str(body["reply"])
    if kind == "feedback" and not thread:
        row.update({k: str(body.get(k)) for k, allowed in CHOICES.items() if body.get(k) in allowed})
        if site:
            row["from"] = "site"
    os.makedirs(stats_dir, exist_ok=True)
    path, _state = _paths(stats_dir)
    make_room(stats_dir)
    with _LOCK:
        try:
            if os.path.getsize(path) >= MAX_FILE:
                # Nothing could go (no report in it can be read): never past it.
                return 503, {"error": "full"}
        except OSError:
            pass
        mem = _memory(stats_dir, now)
        rid = to = None
        if thread:
            rid, to = _thread_of(stats_dir, thread)
            if rid is None:
                return 409, {"error": "closed"}
        same = _same(kind, text, rid or "")
        if same in mem["hashes"]:
            return 200, {"ok": True, "duplicate": True}
        if thread:
            if to is None:
                return 409, {"error": "closed"}
            row.update(thread_of=rid, to=to)
        if mem["n"] >= ROWS_MOST:
            return 429, {"error": "enough for today"}
        crowded = (mem["kept"] >= DAY_MOST or today > NET_DAY_MOST
                   or (mem["kept"] >= DAY_SHARED and today > NET_FEW))
        if crowded and kind == "feedback":
            return 429, {"error": "enough for today"}
        sig = row["sig"]
        if crowded:
            # Counted, so the problem's number stays right - but the day's
            # texts are not this network's to take.
            row["text"], row["counted"] = "", True
        elif kind != "feedback" and mem["sigs"].get(sig, 0) >= SAME_SIG_DAY:
            # Counted, so the problem's number stays right; its text is
            # already here many times over today.
            row["text"], row["counted"] = "", True
        elif mem["bytes"] + _bytes(row["text"]) > DAY_BYTES:
            # The day's room is used up (many long reports, or someone
            # filling it): this one keeps its start, enough to read it by.
            short = _cut(row["text"], LATE_BYTES)
            if short != row["text"]:
                row["text"], row["cut"] = short.rstrip() + " …", True
        _append(path, row)
        # Remembered once it is written: a report the disk had no room for
        # is not here, and its next try is no duplicate.
        mem["hashes"][same] = now
        mem["n"] += 1
        mem["kept"] += bool(row["text"])
        mem["sigs"][sig] = mem["sigs"].get(sig, 0) + 1
        mem["bytes"] += _bytes(row["text"])
    if row["sig"]:
        # The report is kept, whatever becomes of the marks.
        try:
            _back_again(stats_dir, row)
        except OSError as e:
            print(f"[feedback] the marks could not be written: {type(e).__name__}", file=sys.stderr, flush=True)
    if rid:
        # A reply waits to be read: out of the archive, unread (its own id
        # has no mark yet) - its problem too, which the admin page shows an
        # error or a crash under.
        with _LOCK:
            sigs = {str(r["sig"]) for r in _asking_rows(stats_dir) if r.get("id") == rid and r.get("sig")}
        archive(stats_dir, [rid, *map(_sig_key, sigs)], False)
    return 200, {"ok": True, "id": row["id"]}


#: How long a report is kept: the privacy policy says 12 months.
KEEP_DAYS = 365
#: How long a report keeps the hash of its code ("reply") after the last
#: word in its thread: the app asks for answers 30 days and keeps them 90,
#: so after this nothing will ask again - the hash, which ties the report to
#: the copy of the app that sent it, goes, and the report stays unlinked.
CODE_DAYS = 120


def _append(path: str, row: dict) -> None:
    """*row* as one line more at the end of *path*, or nothing at all: what
    a full disk took of it goes again. Never on the end of a line a stop of
    the computer cut short: neither could be read."""
    line = (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8")
    with open(path, "a+b", buffering=0) as fh:
        size = os.fstat(fh.fileno()).st_size
        if size and not _line_ends(fh, size):
            line = b"\n" + line
        try:
            if fh.write(line) != len(line):
                raise OSError(errno.ENOSPC, "not written whole")
        except OSError:
            os.truncate(path, size)
            raise


def _write(path: str, write) -> None:
    """*path* written whole beside itself and swapped in, never half."""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", errors="surrogateescape") as fh:
        write(fh)
    os.replace(tmp, path)


def _read_lines(path: str) -> list[tuple[str, dict | None]]:
    """Each line of *path* - as it is, to the byte, once _write writes it
    back - and the row it holds, None for one that cannot be read."""
    out: list[tuple[str, dict | None]] = []
    with open(path, encoding="utf-8", errors="surrogateescape", newline="\n") as fh:
        for line in fh:
            try:
                r = json.loads(line.encode("utf-8", "surrogateescape").decode("utf-8", "replace"))
            except ValueError:
                r = None
            out.append((line, r if isinstance(r, dict) else None))
    return out


def _write_json(path: str, data: dict) -> None:
    _write(path, lambda fh: json.dump(data, fh, ensure_ascii=False))


def _t(row: dict) -> float:
    try:
        return float(row.get("t") or 0)
    except (TypeError, ValueError):
        return float("inf")                      # never dropped for its age: it cannot be read


def _desk_path(stats_dir: str) -> str:
    return os.path.join(stats_dir, "feedback-desk.json")


def _desk(stats_dir: str, write: bool = False) -> dict:
    """Who has what in hand, the notes and the saved answers; *write* as for
    _state. "since": when the page began to keep what is read but not
    answered among what is to do - older ones are taken as done."""
    try:
        with open(_desk_path(stats_dir), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as e:
        if write and isinstance(e, OSError) and not isinstance(e, FileNotFoundError):
            raise
        if write and isinstance(e, ValueError):
            # Damaged: put aside, never written over - the notes may be saved by hand.
            os.replace(_desk_path(stats_dir), _desk_path(stats_dir) + ".bad")
            print("[feedback] the admins' notes could not be read: kept as feedback-desk.json.bad",
                  file=sys.stderr, flush=True)
        data = {}
    if not isinstance(data, dict):
        data = {}
    if not isinstance(data.get("case"), dict):
        data["case"] = {}
    if not isinstance(data.get("canned"), list):
        data["canned"] = []
    return data


def _case(desk: dict, key: str) -> dict:
    got = desk["case"].get(key)
    return got if isinstance(got, dict) else {}


def _case_set(desk: dict, key: str, case: dict) -> None:
    """*case* kept - or its row gone when it says nothing any more."""
    case = {k: v for k, v in case.items() if v}
    if case:
        desk["case"][key] = case
    else:
        desk["case"].pop(key, None)


def _remove(stats_dir: str, goes, groups: tuple[str, ...] = ()) -> int:
    """The reports *goes(row)* names taken out of feedback.jsonl, each with
    its follow-ups, the answers written to it and its marks - and for
    *groups* (problems' keys) their answers and marks too. Every file is
    rewritten whole and swapped in. How many reports went."""
    path, state_path = _paths(stats_dir)
    with _LOCK:
        data, state = _replies(stats_dir, write=True), _state(stats_dir, write=True)
        try:
            lines = _read_lines(path)
        except OSError:
            lines = []
        # (line, row, whether it goes): a line that cannot be read is never dropped.
        parsed = [(line, r, r is not None and not r.get("thread_of") and bool(goes(r))) for line, r in lines]
        gone = {str(r.get("id")) for _line, r, g in parsed if g and r}
        kept = {str(r.get("id")) for _line, r, g in parsed if r and not g and not r.get("thread_of")}
        keep, dropped = [], set()
        for line, r, g in parsed:
            # A follow-up goes with its report - and one whose report is no
            # longer there goes too: never a thread without its start.
            if g or (r is not None and r.get("thread_of") and str(r["thread_of"]) not in kept):
                dropped.add(str(r.get("id")) if r else "")
            else:
                keep.append(line)
        if dropped:
            _write(path, lambda fh: fh.writelines(keep))
            _ASKING["key"] = None                # read again, whatever the clock says
        if gone or groups:
            changed = False
            for rid in gone:
                changed = data["report"].pop(rid, None) is not None or changed
            for key in groups:
                changed = data["group"].pop(key, None) is not None or changed
            if changed:
                _write_json(_replies_path(stats_dir), data)
        marks = dropped | set(groups)
        arch = _archived(state)
        if marks & (set(state) | set(arch)):
            for key in marks:
                state.pop(key, None)
                arch.pop(key, None)
            state["archived"] = arch
            _write_json(state_path, state)
        # A problem with no report left: nobody has it in hand any more.
        left = {_sig_key(str(r["sig"])) for _line, r, g in parsed if r and not g and r.get("sig")}
        marks |= {_sig_key(str(r["sig"])) for _line, r, g in parsed if g and r and r.get("sig")} - left
        desk = _desk(stats_dir, write=True)
        if marks & set(desk["case"]):
            for key in marks:
                desk["case"].pop(key, None)
            _write_json(_desk_path(stats_dir), desk)
    return len(gone)


def prune(stats_dir: str, now: float | None = None) -> int:
    """Reports older than KEEP_DAYS go, with their follow-ups (a thread goes
    with its start, never kept past it), the answers written to them and
    their marks (each file rewritten whole and swapped in, never half); a
    thread quiet for CODE_DAYS loses its code's hash (forget_codes). How
    many reports went."""
    now = now if now is not None else time.time()
    cut = now - KEEP_DAYS * 86400
    gone = _remove(stats_dir, lambda r: _t(r) < cut)
    forget_codes(stats_dir, now)
    return gone


def forget_codes(stats_dir: str, now: float | None = None) -> int:
    """Each report whose thread has been quiet for CODE_DAYS - its last
    follow-up and the last answer written to it - without its code's hash
    ("reply"): nothing asks after it any more, and nothing links it to the
    copy of the app it came from. The file rewritten whole. How many."""
    cut = (now if now is not None else time.time()) - CODE_DAYS * 86400
    path, _state_path = _paths(stats_dir)
    with _LOCK:
        try:
            rows = _read_lines(path)
        except OSError:
            return 0
        last: dict[str, float] = {}
        for _line, r in rows:
            if r is not None:
                rid = str(r.get("thread_of") or r.get("id") or "")
                last[rid] = max(last.get(rid, 0.0), _t(r))
        answers = _replies(stats_dir, write=True).get("report") or {}
        for rid, said in answers.items():
            for a in said if isinstance(said, list) else []:
                if isinstance(a, dict):
                    last[str(rid)] = max(last.get(str(rid), 0.0), float(a.get("t") or 0))
        out, n = [], 0
        for line, r in rows:
            if r is not None and r.get("reply") and not r.get("thread_of") \
                    and last.get(str(r.get("id") or ""), 0.0) < cut:
                r = dict(r)
                r.pop("reply", None)
                out.append(json.dumps(r, ensure_ascii=False) + "\n")
                n += 1
            else:
                out.append(line)
        if n:
            _write(path, lambda fh: fh.writelines(out))
            _ASKING["key"] = None
    return n


def make_room(stats_dir: str) -> int:
    """A file at MAX_FILE brought down to three quarters of it: the oldest
    reports go first, each with its follow-ups, answers and marks, as prune
    takes them - so a full file never refuses what comes next, however it
    was filled. How many reports went (0 while there is room)."""
    path, _state = _paths(stats_dir)
    try:
        size = os.path.getsize(path)
    except OSError:
        return 0
    if size < MAX_FILE:
        return 0
    # Each report's share of the file: its own line and its follow-ups'.
    share: dict[str, int] = {}
    when: dict[str, float] = {}
    with open(path, "rb") as fh:
        for line in fh:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if not isinstance(r, dict):
                continue
            rid = str(r.get("thread_of") or r.get("id") or "")
            if not rid:
                continue
            share[rid] = share.get(rid, 0) + len(line)
            if not r.get("thread_of"):
                when[rid] = _t(r)
    need, goes = size - MAX_FILE * 3 // 4, set()
    for rid in sorted(when, key=when.__getitem__):
        if need <= 0 or when[rid] == float("inf"):
            break
        need -= share.get(rid, 0)
        goes.add(rid)
    if not goes:
        return 0
    gone = _remove(stats_dir, lambda r: str(r.get("id") or "") in goes)
    if gone:
        print(f"[feedback] the file was full: the oldest {gone} reports made room",
              file=sys.stderr, flush=True)
    return gone


#: The most keys one request acts on at once (the page lists at most 300
#: reports and 100 problems).
MANY = 300


def _keys(key) -> list[str] | None:
    """One key or a list of them, each a report's id, a follow-up's or a
    problem's key; None when one of them is not."""
    keys = [key] if isinstance(key, str) else list(key)[:MANY] if isinstance(key, (list, tuple)) else []
    if not keys or not all(isinstance(k, str) and _ID.match(k) for k in keys):
        return None
    return keys


def delete(stats_dir: str, key: str, group: bool = False) -> int:
    """For good: the report *key* with its thread - its answers, follow-ups
    and code hash, so the app that sent it finds nothing - or with *group*
    every report of the problem *key* and the problem's own answers. How
    many reports went; -1 for a key that is not one."""
    return delete_many(stats_dir, [], [key]) if group else delete_many(stats_dir, [key], [])


def delete_many(stats_dir: str, keys, groups) -> int:
    """For good, in one pass: the reports *keys*, each with its thread, and
    the problems *groups*, each with all its reports and its own answers -
    as delete() does one. How many reports went; -1 when nothing is asked
    or one key is not one (and then nothing goes)."""
    ks = _keys(keys) if keys else []
    gs = _keys(groups) if groups else []
    if ks is None or gs is None or not (ks or gs):
        return -1
    ids, sigs = set(ks), set(gs)
    return _remove(stats_dir, lambda r: str(r.get("id") or "") in ids
                   or (bool(sigs) and bool(r.get("sig")) and _sig_key(str(r["sig"])) in sigs), tuple(gs))


def _rows(stats_dir: str) -> list[dict]:
    path, _state = _paths(stats_dir)
    out: list[dict] = []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return out


def _state(stats_dir: str, write: bool = False) -> dict:
    """The marks. *write*: they are written again after this - a file that
    is there and cannot be opened just now raises, never reads as none."""
    try:
        with open(_paths(stats_dir)[1], encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError) as e:
        if write and isinstance(e, OSError) and not isinstance(e, FileNotFoundError):
            raise
        return {}


def _archived(state: dict) -> dict:
    """What the admin archived ({key: when}), in the state file beside the marks."""
    got = state.get("archived")
    return dict(got) if isinstance(got, dict) else {}


MARKS = ("new", "seen", "fixed")


def _numbers(version: str) -> tuple:
    """A version to compare by: its numbers, none for one that has none."""
    return tuple(int(n[:9]) for n in re.findall(r"[0-9]+", str(version))[:6])


def _back_again(stats_dir: str, row: dict) -> None:
    """A problem marked fixed or archived that comes again is new again -
    when a newer version than any that had it before reports it: an older
    one only says that somebody has not updated yet. A crash outside Python
    always is: every such crash is in the same row (signature), so it can
    well be another."""
    key = _sig_key(row["sig"])
    with _LOCK:
        data = _state(stats_dir)
        if data.get(key) != "fixed" and key not in _archived(data):
            return
        if not row["sig"].endswith("| a thread outside Python"):
            had = [_numbers(r.get("version") or "") for r in _rows(stats_dir)
                   if isinstance(r, dict) and r.get("sig") == row["sig"] and r.get("id") != row["id"]]
            if _numbers(row["version"]) <= max(had, default=()):
                return
        data = _state(stats_dir, write=True)
        arch = _archived(data)
        data.pop(key, None)
        if arch.pop(key, None) is not None:
            data["archived"] = arch
        _write_json(_paths(stats_dir)[1], data)


def mark(stats_dir: str, key, state: str, threads: bool = False) -> bool:
    """*key* - a report's id, a follow-up's, or a group's signature hash; or
    a list of them - seen, fixed or new; with *threads* each report's
    replies too (several marked at once from the list: none left unread)."""
    keys = _keys(key)
    if state not in MARKS or keys is None:
        return False
    if threads:
        asked = set(keys)
        keys += [str(r["id"]) for r in _rows(stats_dir) if isinstance(r, dict) and r.get("thread_of")
                 and str(r["thread_of"]) in asked and _ID.match(str(r.get("id") or ""))]
    with _LOCK:
        data = _state(stats_dir, write=True)
        for k in keys:
            if state == "new":
                data.pop(k, None)
            else:
                data[k] = state
        _write_json(_paths(stats_dir)[1], data)
    return True


def archive(stats_dir: str, key, on: bool) -> bool:
    """A report (its id) or a problem (its key) - or a list of them - into
    the archive, out of the lists and the unread count, or back out of it."""
    keys = _keys(key)
    if keys is None:
        return False
    with _LOCK:
        data = _state(stats_dir, write=True)
        arch = _archived(data)
        now = int(time.time())
        changed = False
        for k in keys:
            if on:
                arch[k] = now
                changed = True
            elif arch.pop(k, None) is not None:
                changed = True
        if not changed:
            return True                          # none archived: nothing to write
        data["archived"] = arch
        _write_json(_paths(stats_dir)[1], data)
        _no_todo(stats_dir, keys)
    return True


def _there(stats_dir: str, keys: list[str]) -> list[str]:
    """Those of *keys* that are still a report or a problem with one."""
    rows = [r for r in _rows(stats_dir) if isinstance(r, dict) and not r.get("thread_of")]
    known = {str(r.get("id")) for r in rows} | {_sig_key(str(r["sig"])) for r in rows if r.get("sig")}
    return [k for k in keys if k in known]


def _no_todo(stats_dir: str, keys: list[str], who: str = "") -> None:
    """Under _LOCK: *keys* no longer put back to be answered; *who*, when
    nobody has them in hand, has. What called it is done already, so a desk
    that cannot be written is said in the log and stops nothing."""
    try:
        _off_todo(stats_dir, keys, who)
    except OSError as e:
        print(f"[feedback] the desk could not be written: {type(e).__name__}", file=sys.stderr, flush=True)


def _off_todo(stats_dir: str, keys: list[str], who: str) -> None:
    desk = _desk(stats_dir, write=True)
    was = json.dumps(desk["case"], sort_keys=True)
    for k in keys:
        case = dict(_case(desk, k))
        case.pop("todo", None)
        if who and not case.get("who"):
            case["who"] = who
        _case_set(desk, k, case)
    if json.dumps(desk["case"], sort_keys=True) != was:
        _write_json(_desk_path(stats_dir), desk)


def todo(stats_dir: str, key) -> bool:
    """A report or a problem (or several) back to what is to do: out of the
    archive, and kept there until answered or done."""
    keys = _keys(key)
    keys = _there(stats_dir, keys or [])
    if not keys or not archive(stats_dir, keys, False):
        return False
    with _LOCK:
        desk = _desk(stats_dir, write=True)
        for k in keys:
            _case_set(desk, k, dict(_case(desk, k), todo=True))
        _write_json(_desk_path(stats_dir), desk)
    return True


#: An admin's name for signing in, as admin_auth and nginx have it.
_WHO = re.compile(r"^[A-Za-z0-9_.@-]{1,64}$")
NOTE_TEXT, NOTES_MOST = 2000, 100
CANNED_TITLE, CANNED_TEXT, CANNED_MOST = 60, 1500, 60


def assign(stats_dir: str, key, who: str) -> bool:
    """*who* has the reports or problems *key* in hand; "" for nobody."""
    keys = _keys(key)
    keys = _there(stats_dir, keys or [])
    if not keys or (who and not _WHO.match(who)):
        return False
    with _LOCK:
        desk = _desk(stats_dir, write=True)
        for k in keys:
            _case_set(desk, k, dict(_case(desk, k), who=who))
        _write_json(_desk_path(stats_dir), desk)
    return True


def _words(text, most: int) -> str:
    return _SURROGATE.sub("\ufffd", str(text or "").strip()[:most])


def note(stats_dir: str, key: str, text: str, by: str) -> bool:
    """A note on a report or a problem, for the other admins alone."""
    text = _words(text, NOTE_TEXT)
    if not _ID.match(key or "") or not text or not _WHO.match(by or "") or not _there(stats_dir, [key]):
        return False
    with _LOCK:
        desk = _desk(stats_dir, write=True)
        case = dict(_case(desk, key))
        notes = [n for n in case.get("notes") or [] if isinstance(n, dict)]
        if len(notes) >= NOTES_MOST:
            return False
        notes.append({"id": uuid.uuid4().hex[:10], "t": int(time.time()), "by": by, "text": text})
        case["notes"] = notes
        _case_set(desk, key, case)
        _write_json(_desk_path(stats_dir), desk)
    return True


def note_delete(stats_dir: str, key: str, nid: str, by: str) -> bool:
    """One's own note gone."""
    with _LOCK:
        desk = _desk(stats_dir, write=True)
        case = dict(_case(desk, key))
        notes = [n for n in case.get("notes") or [] if isinstance(n, dict)]
        keep = [n for n in notes if not (n.get("id") == nid and n.get("by") == by)]
        if len(keep) == len(notes):
            return False
        case["notes"] = keep
        _case_set(desk, key, case)
        _write_json(_desk_path(stats_dir), desk)
    return True


def canned_save(stats_dir: str, cid: str, title: str, text: str, by: str) -> str:
    """An answer saved to use again, shared by everyone who answers: a new
    one (*cid* empty) or that one with other words. Its id; "" when it was
    not saved."""
    text = _words(text, CANNED_TEXT)
    title = re.sub(r"\s+", " ", _words(title, CANNED_TITLE)) or re.sub(r"\s+", " ", text)[:40]
    if not text or not _WHO.match(by or ""):
        return ""
    with _LOCK:
        desk = _desk(stats_dir, write=True)
        rows = [c for c in desk["canned"] if isinstance(c, dict)]
        row = {"id": cid or uuid.uuid4().hex[:10], "title": title, "text": text, "by": by, "t": int(time.time())}
        if cid:
            if not any(c.get("id") == cid for c in rows):
                return ""
            rows = [row if c.get("id") == cid else c for c in rows]
        elif len(rows) >= CANNED_MOST:
            return ""
        else:
            rows.append(row)
        desk["canned"] = rows
        _write_json(_desk_path(stats_dir), desk)
    return row["id"]


def canned_delete(stats_dir: str, cid: str) -> bool:
    with _LOCK:
        desk = _desk(stats_dir, write=True)
        rows = [c for c in desk["canned"] if isinstance(c, dict)]
        keep = [c for c in rows if c.get("id") != cid]
        if len(keep) == len(rows):
            return False
        desk["canned"] = keep
        _write_json(_desk_path(stats_dir), desk)
    return True


def find(stats_dir: str, q: str) -> dict:
    """The reports and problems that hold every word of *q*: in what was
    written, the replies, the answers, the notes, the version, the system
    or the id."""
    words = [w for w in str(q or "").casefold().split() if w][:8]
    if not words:
        return {"items": [], "groups": []}
    rows = [r for r in _rows(stats_dir) if isinstance(r, dict)]
    data, desk, follows = _replies(stats_dir), _desk(stats_dir), _follows(rows)

    def notes(key: str) -> list[str]:
        return [str(n.get("text") or "") for n in _case(desk, key).get("notes") or [] if isinstance(n, dict)]
    items, groups = [], set()
    for r in rows:
        if r.get("thread_of"):
            continue
        rid, sig = str(r.get("id") or ""), str(r.get("sig") or "")
        key = _sig_key(sig) if sig or r.get("kind") != "feedback" else ""
        hay = [rid, str(r.get("text") or ""), sig, str(r.get("version") or ""), str(r.get("os") or ""), *notes(rid)]
        hay += [str(f.get("text") or "") for f in follows.get(rid, [])]
        hay += [said(a) for a in _answers(r, data)]
        if key:
            hay += notes(key)
        low = "\n".join(hay).casefold()
        if all(w in low for w in words):
            items.append(rid)
            if key:
                groups.add(key)
    return {"items": items, "groups": sorted(groups)}


def _sig_key(sig: str) -> str:
    return hashlib.sha1(sig.encode("utf-8")).hexdigest()[:16]


def _item_state(state: dict, r: dict) -> str:
    """A report's own state, else its problem's (a crash marked seen or fixed
    in Problems is no longer unread), else new."""
    own = state.get(r["id"])
    if own:
        return own
    sig = r.get("sig") or ""
    return (state.get(_sig_key(sig)) if sig else None) or "new"


def _is_archived(arch: dict, r: dict) -> bool:
    """Archived itself, or through its problem."""
    return r.get("id") in arch or (bool(r.get("sig")) and _sig_key(str(r["sig"])) in arch)


def revision(stats_dir: str) -> str:
    """A word that changes whenever anything the Feedback tab shows does - a
    report or a reply in, an answer, a mark: the admin page asks with it now
    and then and is told "same" without a report being read."""
    parts = []
    for path in (*_paths(stats_dir), _replies_path(stats_dir), _desk_path(stats_dir)):
        try:
            st = os.stat(path)
            parts.append(f"{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            parts.append("-")
    return hashlib.sha1("|".join(parts).encode("ascii")).hexdigest()[:16]


# -- answers -------------------------------------------------------------------------

def _replies_path(stats_dir: str) -> str:
    return os.path.join(stats_dir, "feedback-replies.json")


def _replies(stats_dir: str, write: bool = False) -> dict:
    """The answers; *write* as for _state."""
    try:
        with open(_replies_path(stats_dir), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as e:
        if write and isinstance(e, OSError) and not isinstance(e, FileNotFoundError):
            raise
        data = {}
    data.setdefault("report", {})
    data.setdefault("group", {})
    return data


class Changed(Exception):
    """Somebody else answered since the page was read."""


class Gone(Exception):
    """The report or the problem was deleted since the page was read."""


def add_reply(stats_dir: str, target: str, key: str, code: str, text: str = "", version: str = "",
              let_reply: bool | None = None, by: str = "", known: int | None = None) -> bool:
    """An answer to one report (*target* "report", its id) or to a group
    ("group", its key): one of REPLY_CODES, words of the admin's own, and
    for "fixed" the version it is fixed in (empty: the next one).
    *let_reply*: whether the person may reply to it - one report's answer
    only, never a group's; None: as its code has it ("needinfo" does).
    *by*: the admin who wrote it, for the admin page alone. *known*: how
    many answers to it the page had - Changed when there are others now, and
    Gone when what it answers is no longer kept."""
    if target not in ("report", "group") or code not in REPLY_CODES or not _ID.match(key or ""):
        return False
    text = _SURROGATE.sub("\ufffd", (text or "").strip()[:1500])
    version = version.strip() if _VERSION.match(version.strip() or "-") else ""
    if code == "note" and not text:
        return False
    entry: dict = {"id": uuid.uuid4().hex[:10], "t": int(time.time()), "code": code}
    if text:
        entry["text"] = text
    if version and code == "fixed":
        entry["version"] = version
    if target == "report" and (code == "needinfo" if let_reply is None else bool(let_reply)):
        entry["open"] = True
    if by and _WHO.match(by):
        entry["by"] = by
    with _LOCK:
        data = _replies(stats_dir, write=True)
        if known is not None and not _there(stats_dir, [key]):
            raise Gone
        if known is not None and len(data[target].get(key) or []) != known:
            raise Changed
        data[target].setdefault(key, []).append(entry)
        _write_json(_replies_path(stats_dir), data)
        _no_todo(stats_dir, [key], entry.get("by", ""))
    if code == "fixed" and target == "group":
        mark(stats_dir, key, "fixed")
    return True


def after_reply(stats_dir: str, key: str, group: bool, then: str) -> bool:
    """What follows an answer on the report, or the problem (*group*), it was
    written under: *then* "todo", "done", "fixed" - or "read", a problem
    answered. False when it could not be kept; the answer went all the same."""
    try:
        if then == "fixed":
            return mark(stats_dir, key, "fixed")
        if group:
            return mark(stats_dir, key, "new" if then == "todo" else "seen")
        return todo(stats_dir, key) if then == "todo" else archive(stats_dir, key, True)
    except OSError:
        return False


def _answers(row: dict, data: dict) -> list[dict]:
    """A report's answers, oldest first: its own and, for an error or a
    crash, its problem's (marked "group")."""
    out = [dict(a) for a in data["report"].get(row.get("id", ""), []) if isinstance(a, dict)]
    if row.get("kind") != "feedback" and row.get("sig"):
        out += [dict(a, group=True) for a in data["group"].get(_sig_key(row["sig"]), []) if isinstance(a, dict)]
    return sorted(out, key=lambda e: e.get("t", 0))


def _open_to(answers: list[dict], follows: list[dict]) -> str | None:
    """The answer the person may reply to now: the latest, while it lets
    them (never a group's) and they have not replied to it yet."""
    if not answers:
        return None
    last = answers[-1]
    aid = str(last.get("id") or "")
    if not last.get("open") or last.get("group") or not aid:
        return None
    return None if any(f.get("to") == aid for f in follows) else aid


def _follows(rows: list[dict]) -> dict[str, list[dict]]:
    """{report id: its follow-ups, oldest first}."""
    out: dict[str, list[dict]] = {}
    for r in rows:
        if r.get("thread_of"):
            out.setdefault(str(r["thread_of"]), []).append(r)
    for v in out.values():
        v.sort(key=lambda f: f.get("t", 0))
    return out


def _for_app(a: dict, to: str | None) -> dict:
    """An answer as the app is told it: nothing of the admin's bookkeeping."""
    out = {k: a[k] for k in ("t", "code", "text", "version") if k in a}
    if to and a.get("id") == to:
        out["open"] = True
    return out


def _thread_of(stats_dir: str, h: str) -> tuple[str | None, str | None]:
    """Under _LOCK: the id of the report whose code hashes to *h* (None for
    none), and the answer its sender may reply to now (None: they may not)."""
    rows = _asking_rows(stats_dir)
    reports = [r for r in rows if r.get("reply") == h]
    if not reports:
        return None, None
    data = _replies(stats_dir)
    follows = _follows(rows)
    for r in reports:
        to = _open_to(_answers(r, data), follows.get(str(r["id"]), []))
        if to:
            return str(r["id"]), to
    return str(reports[0]["id"]), None


def replies_for(stats_dir: str, hashes: list) -> dict:
    """{hash: [answers]} for the codes' hashes that have any (the app asks
    with up to 20); the latest says "open" while they may reply to it."""
    want = {h for h in hashes[:20] if isinstance(h, str) and _HASH.match(h)}
    if not want:
        return {}
    data = _replies(stats_dir)
    rows = _asking(stats_dir)
    follows = _follows(rows)
    out: dict[str, list] = {}
    for r in rows:
        h = r.get("reply")
        if h in want:
            got = _answers(r, data)
            if got:
                to = _open_to(got, follows.get(str(r.get("id")), []))
                out.setdefault(h, []).extend(_for_app(a, to) for a in got)
    return out


_ASKING: dict = {"key": None, "rows": [], "at": 0}


def _asking_rows(stats_dir: str) -> list[dict]:
    """Under _LOCK: the reports whose senders can be told answers, and the
    follow-ups to them - kept in memory (every copy of the app asks now and
    then, and the file may hold many megabytes). A report added is only
    appended, so only what came after the part already read is read; a
    rewrite (prune, delete, make_room) is another file and forgets them at
    once, and so does anything that does not line up."""
    path, _state = _paths(stats_dir)
    try:
        st = os.stat(path)
    except OSError:
        return []
    key = (path, st.st_dev, st.st_ino)
    at = int(_ASKING["at"])
    if _ASKING["key"] == key and at == st.st_size:
        return _ASKING["rows"]
    rows: list[dict] = _ASKING["rows"]
    try:
        with open(path, "rb") as fh:
            if _ASKING["key"] != key or not 0 < at <= st.st_size or not _line_ends(fh, at):
                rows, at = [], 0
            fh.seek(at)
            data = fh.read()
    except OSError:
        return []
    end = data.rfind(b"\n") + 1                  # a line still being written waits
    for line in data[:end].splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not isinstance(r, dict):
            continue
        if r.get("thread_of"):
            rows.append({"id": r.get("id"), "thread_of": r["thread_of"], "to": r.get("to"), "t": r.get("t", 0)})
        elif r.get("reply"):
            rows.append({"id": r.get("id"), "sig": r.get("sig"), "kind": r.get("kind"), "reply": r["reply"]})
    _ASKING.update(key=key, rows=rows, at=at + end)
    return rows


def _line_ends(fh, at: int) -> bool:
    """Whether the part already read ends a line where it ended."""
    fh.seek(at - 1)
    return fh.read(1) == b"\n"


def _asking(stats_dir: str) -> list[dict]:
    with _LOCK:
        return _asking_rows(stats_dir)


_WORD = re.compile(r"[^\W\d_]{3,}")
#: Everyday words that say nothing of what a message is about, in the
#: languages most write in.
_PLAIN = frozenset("""
    the and for that this with have has had not but you your are was were can could would should will just when what which
    from them they there then than also some any all one two out into only very much more like get got does did don doesn
    how why who its his her our been being about after before while since please thanks thank hello app apps dopeiptv iptv
    working work works good great best love lovely nice problem error issue
    och att det som jag har med för inte den till ett när kan men man var här där sedan bara från också skulle vill
    tack hej appen fungerar bra problem
    und der die das ich ist nicht ein eine mit auf für wenn aber auch wie kann habe hat danke hallo geht
    les des une pas est que qui pour dans avec sur mais merci bonjour vous quand plus
    los las una por con para que pero como cuando gracias hola muy tengo está
""".split())
#: How alike two messages are to be shown as such (0-1), and in how many
#: words of weight they must meet.
LIKE_FROM, LIKE_WORDS, LIKE_MOST = 0.3, 2, 8


def alike(rows: list[dict]) -> dict[str, list[str]]:
    """{id: [ids]} - which of the written messages say much the same, the
    most alike first: by the words they share, a rare one weighing more than
    one found in many (tf-idf, cut to a word's first six letters so its
    endings do not matter); the same topic or part of the app brings them a
    little closer. Words alone: two languages do not meet."""
    docs: list[tuple[str, dict, dict[str, float]]] = []
    df: dict[str, int] = {}
    for r in rows:
        words = {w[:6] for w in _WORD.findall(str(r.get("text") or "")[:2000].casefold()) if w not in _PLAIN}
        for w in words:
            df[w] = df.get(w, 0) + 1
        docs.append((str(r.get("id")), r, dict.fromkeys(words, 0.0)))
    most = max(3, len(docs) // 6)               # in more messages than this it says nothing of any of them
    where: dict[str, list[int]] = {}
    for n, (_i, _r, vec) in enumerate(docs):
        for w in list(vec):
            if df[w] < 2 or df[w] > most:
                vec[w] = 0.3 if df[w] < 2 else 0.0
            else:
                vec[w] = math.log((len(docs) + 1) / df[w])
                where.setdefault(w, []).append(n)
        size = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        for w in vec:
            vec[w] /= size
    score: dict[tuple[int, int], list[float]] = {}
    for w, ns in where.items():
        for i, a in enumerate(ns):
            for b in ns[i + 1:]:
                got = score.setdefault((a, b), [0.0, 0.0])
                got[0] += docs[a][2][w] * docs[b][2][w]
                got[1] += 1
    out: dict[str, list[tuple[float, str]]] = {}
    for (a, b), (s, n) in score.items():
        ra, rb = docs[a][1], docs[b][1]
        s += sum(0.05 for k in ("topic", "area") if ra.get(k) and ra.get(k) == rb.get(k))
        if n >= LIKE_WORDS and s >= LIKE_FROM:
            out.setdefault(docs[a][0], []).append((s, docs[b][0]))
            out.setdefault(docs[b][0], []).append((s, docs[a][0]))
    return {k: [i for _s, i in sorted(v, reverse=True)[:LIKE_MOST]] for k, v in out.items()}


def summary(stats_dir: str, days: int) -> dict:
    """What the Feedback page shows: the numbers, a row a day, the problems
    grouped, the latest reports (without their full text) - a report with a
    reply in the period among them, the most recent activity first."""
    rev = revision(stats_dir)
    every = [r for r in _rows(stats_dir) if isinstance(r, dict)]
    follows = _follows(every)
    reports = [r for r in every if not r.get("thread_of")]
    since = time.time() - days * 86400 if days > 0 else 0
    rows = [r for r in reports if r.get("t", 0) >= since]
    state = _state(stats_dir)
    arch = _archived(state)
    answered = _replies(stats_dir)
    desk = _desk(stats_dir)

    def hand(key: str) -> dict:
        case = _case(desk, key)
        return {"who": case.get("who") or "", "todo": bool(case.get("todo")), "notes": len(case.get("notes") or [])}

    def told(answers: list[dict]) -> dict:
        """Who answered last, and when."""
        a = answers[-1] if answers else None
        return {"told": {"by": a.get("by") or "", "t": a.get("t", 0)}} if a else {}
    per_day: dict[str, dict[str, int]] = {}
    by_version: dict[str, int] = {}
    by_os: dict[str, int] = {}
    by_build: dict[str, int] = {}
    kinds = dict.fromkeys(KINDS, 0)
    groups: dict[str, dict] = {}
    everywhere: dict[str, int] = {}                  # a problem's reports kept, whatever the period
    for r in reports:
        if r.get("kind") != "feedback":
            key = _sig_key(r.get("sig") or "")
            everywhere[key] = everywhere.get(key, 0) + 1
    for r in rows:
        day = dt.date.fromtimestamp(r["t"]).isoformat()
        d = per_day.setdefault(day, dict.fromkeys(KINDS, 0))
        d[r["kind"]] = d.get(r["kind"], 0) + 1
        kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
        by_version[r["version"]] = by_version.get(r["version"], 0) + 1
        by_os[r["os"]] = by_os.get(r["os"], 0) + 1
        build = _build(r)
        by_build[build] = by_build.get(build, 0) + 1
        if r["kind"] != "feedback":
            key = _sig_key(r.get("sig") or "")
            g = groups.setdefault(key, {"key": key, "sig": r.get("sig") or "", "kind": r["kind"], "count": 0,
                                        "first": r["t"], "last": r["t"], "versions": set(), "systems": set(),
                                        "latest": r["id"], "answerable": 0,
                                        "builds": dict.fromkeys(BUILDS, 0),
                                        "replies": len(answered["group"].get(key, []))})
            g["count"] += 1
            g["builds"][build] += 1
            g["answerable"] += 1 if r.get("reply") else 0
            g["first"] = min(g["first"], r["t"])
            if r["t"] >= g["last"]:
                g["last"] = r["t"]
                if r.get("text"):
                    g["latest"] = r["id"]
            g["versions"].add(r["version"])
            g["systems"].add(r["os"])
    group_list = []
    for g in groups.values():
        g["versions"] = sorted(g["versions"])
        g["systems"] = sorted(g["systems"])
        g["state"] = state.get(g["key"], "new")
        g["archived"] = g["key"] in arch
        g["all"] = everywhere.get(g["key"], g["count"])
        g.update(hand(g["key"]), **told(answered["group"].get(g["key"], [])))
        group_list.append(g)
    group_list.sort(key=lambda g: (g["archived"], g["state"] == "fixed", -g["count"], -g["last"]))
    topics: dict[str, int] = {}
    for r in rows:
        if r["kind"] == "feedback" and not _is_archived(arch, r):
            topics[r.get("topic") or ""] = topics.get(r.get("topic") or "", 0) + 1
    items = []
    for r in reports:
        if not r.get("text"):
            continue
        fl = follows.get(str(r.get("id")), [])
        last = max([r.get("t", 0)] + [f.get("t", 0) for f in fl])
        if last < since:
            continue
        answers = _answers(r, answered)
        latest = answers[-1].get("id") if answers else None
        unread = any(not state.get(str(f.get("id"))) for f in fl)
        items.append({"id": r["id"], "t": r["t"], "kind": r["kind"], "version": r["version"], "os": r["os"],
                      "build": _build(r), "sig": r.get("sig") or "", "preview": _preview(r),
                      "state": "new" if unread else _item_state(state, r),
                      "answerable": bool(r.get("reply")), "replies": len(answered["report"].get(r["id"], [])),
                      "thread": len(fl), "last": last, "said": _line(fl[-1].get("text") or "") if fl else "", "archived": _is_archived(arch, r),
                      "open": bool(_open_to(answers, fl)),
                      # They replied to the latest answer: the admin's turn.
                      "waiting": bool(fl and latest and fl[-1].get("to") == latest),
                      **hand(str(r["id"])), **told(answers),
                      **{k: r[k] for k in (*CHOICES, "from") if r.get(k)}})
    items = sorted(items, key=lambda i: -i["last"])[:300]
    # Who else wrote of the same thing.
    listed = {i["id"] for i in items if i["kind"] == "feedback"}
    like = alike([r for r in reports if r.get("id") in listed])
    for i in items:
        if like.get(i["id"]):
            i["like"] = like[i["id"]]
    open_groups = sum(1 for g in group_list if g["state"] != "fixed" and not g["archived"])
    return {"rev": rev, "total": len(rows), "kinds": kinds, "open_groups": open_groups, "topics": topics,
            "new": sum(1 for i in items if i["state"] == "new" and not i["archived"]),
            "archived": sum(1 for i in items if i["archived"] and i["kind"] == "feedback"),
            "per_day": [[day, v["error"], v["crash"], v["feedback"]] for day, v in sorted(per_day.items())],
            "by_version": sorted(by_version.items(), key=lambda kv: -kv[1]),
            "by_os": sorted(by_os.items(), key=lambda kv: -kv[1]),
            "by_build": sorted(by_build.items(), key=lambda kv: -kv[1]),
            "groups": group_list[:500], "items": items,
            "canned": [c for c in desk["canned"] if isinstance(c, dict)], "since": desk.get("since") or 0}


def desk_since(stats_dir: str) -> None:
    """The day the page began to keep what is read but not answered to do,
    written once."""
    if _desk(stats_dir).get("since"):
        return
    with _LOCK:
        desk = _desk(stats_dir, write=True)
        if not desk.get("since"):
            desk["since"] = int(time.time())
            _write_json(_desk_path(stats_dir), desk)


def _build(row: dict) -> str:
    b = row.get("build")
    return b if b in BUILDS else "unknown"


def _preview(row: dict) -> str:
    text = row.get("text") or ""
    if row.get("kind") == "feedback":
        first = text.split("\n\n", 1)[0]
    else:
        first = row.get("sig") or text
    return _line(first)


def _line(text) -> str:
    return re.sub(r"\s+", " ", str(text))[:160]


#: What the app's short lists mean, for the plain text (feedback.js shows the same).
_WORDS = {"topic": {"bug": "not working", "idea": "idea", "like": "likes", "question": "question"},
          "often": {"always": "every time", "sometimes": "sometimes", "once": "once"}}
#: An answer's fixed part as the admin page says it (feedback.js SAID).
_SAID = {"thanks": "Thank you - it has been read and noted.", "known": "This is a known problem and is being worked on.",
         "fixed": "This is fixed in version {v} - update dopeIPTV to get it.",
         "needinfo": "More details would help: "
                     "when it happens again, send feedback with the log attached "
                     "and say what you did just before.", "note": ""}


def _utc(t) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(int(t or 0)))
    except (TypeError, ValueError, OverflowError):
        return "?"


def said(a: dict) -> str:
    """An answer in words: its fixed part, then the admin's own."""
    code, version = str(a.get("code") or ""), str(a.get("version") or "")
    fixed = _SAID.get(code, "").replace("{v}", version) if version or code != "fixed" else "This is fixed in the next version."
    return " ".join(p for p in (fixed, str(a.get("text") or "").strip()) if p)


def _conversation(answers: list[dict], follows: list[dict]) -> list[dict]:
    """The answers and follow-ups in the order they came, each follow-up
    right after the answer it replies to ("who": "answer" or "reply")."""
    at = {str(a["id"]): (a.get("t", 0), i) for i, a in enumerate(answers) if a.get("id")}
    keyed = [((a.get("t", 0), i, 0, 0), dict(a, who="answer")) for i, a in enumerate(answers)]
    for f in follows:
        base = at.get(str(f.get("to") or ""))
        order = (base[0], base[1], 1, f.get("t", 0)) if base else (f.get("t", 0), len(answers), 1, f.get("t", 0))
        keyed.append((order, dict(f, who="reply")))
    return [e for _order, e in sorted(keyed, key=lambda kv: kv[0])]


def _plain_entry(e: dict) -> str:
    if e["who"] == "reply":
        return (f"Reply, {_utc(e.get('t'))} (dopeIPTV {e.get('version') or '?'}, {e.get('os') or '?'}):\n"
                + (str(e.get("text") or "").strip("\n") or "(empty)") + "\n")
    head = "Answer to everyone with this problem" if e.get("group") else "Answer"
    note = " (replies allowed)" if e.get("open") else ""
    return f"{head}, {_utc(e.get('t'))}{note}:\n" + (said(e) or "(no words)") + "\n"


def plain(row: dict, answers: list[dict] | None = None, follows: list[dict] | None = None) -> str:
    """A report as plain text, whole, for the admin page's Copy: what it is,
    when, the version, system and build it came from, what the person
    picked, and the text as sent - the error and its traceback, the recent
    log and their own words are in it, as the app wrote them. Then the
    conversation that followed, in order: each answer and each reply, with
    its time."""
    kind = row.get("kind") if row.get("kind") in KINDS else "feedback"
    t = int(row.get("t") or 0)
    lines = [f"dopeIPTV {kind} report {row.get('id', '')}".rstrip(),
             "Sent: " + _utc(t),
             f"Kind: {kind}",
             f"Version: {row.get('version') or '?'}",
             f"System: {row.get('os') or '?'}",
             f"Build: {_build(row)}",
             "From: " + ("the website" if row.get("from") == "site" else "the app")]
    for key, label in (("topic", "Topic"), ("area", "Area"), ("often", "How often")):
        if row.get(key):
            lines.append(f"{label}: " + _WORDS.get(key, {}).get(row[key], str(row[key])))
    if kind != "feedback" and row.get("sig"):
        lines.append(f"Problem: {row['sig']}")
    text = (row.get("text") or "").strip("\n")
    out = "\n".join(lines) + "\n\n" + (text or "(no text kept: the same problem many times that day)") + "\n"
    for e in _conversation(list(answers or []), list(follows or [])):
        out += "\n" + _plain_entry(e)
    return out


def plain_reply(f: dict, row: dict, answers: list[dict] | None = None) -> str:
    """A follow-up alone, for its own Copy: whose report it is, when, from
    which version, the answer it replies to, and the person's words."""
    kind = row.get("kind") if row.get("kind") in KINDS else "feedback"
    lines = [f"dopeIPTV reply {f.get('id', '')} to {kind} report {row.get('id', '')}",
             "Sent: " + _utc(f.get("t")),
             f"Version: {f.get('version') or '?'}",
             f"System: {f.get('os') or '?'}",
             f"Build: {_build(f)}"]
    out = "\n".join(lines) + "\n"
    to = next((a for a in answers or [] if a.get("id") and a.get("id") == f.get("to")), None)
    if to is not None:
        quote = "\n".join("> " + ln for ln in (said(to) or "(no words)").splitlines())
        out += f"\nIn reply to the answer of {_utc(to.get('t'))}:\n{quote}\n"
    return out + "\n" + (str(f.get("text") or "").strip("\n") or "(empty)") + "\n"


def _shown(a: dict, to: str | None) -> dict:
    """An answer as the admin page shows it: "open" as it was sent, "can"
    while they may still reply to it."""
    out = {k: a[k] for k in ("t", "code", "text", "version", "open", "group", "by") if k in a}
    out["can"] = bool(to) and a.get("id") == to
    return out


def item(stats_dir: str, rid: str, group: str = "") -> dict | None:
    """One report in full with its conversation: every answer and reply in
    order ("conversation"), which replies are unread, whether they may
    reply now - and its plain text (Copy), each reply's too."""
    rows = [r for r in _rows(stats_dir) if isinstance(r, dict)]
    r = next((x for x in rows if x.get("id") == rid and not x.get("thread_of")), None)
    if r is None:
        return None
    fl = _follows(rows).get(rid, [])
    data = _replies(stats_dir)
    state = _state(stats_dir)
    answers = _answers(r, data)
    to = _open_to(answers, fl)

    def reply(f: dict) -> dict:
        return {"who": "reply", "id": f.get("id"), "t": f.get("t", 0), "text": f.get("text") or "",
                "version": f.get("version") or "?", "os": f.get("os") or "?", "build": _build(f),
                "state": state.get(str(f.get("id"))) or "new", "copy": plain_reply(f, r, answers)}
    out = {k: v for k, v in r.items() if k != "reply"}
    out["build"] = _build(r)
    out["state"] = state.get(rid, "new")
    out["archived"] = rid in _archived(state)
    out["answerable"] = bool(r.get("reply"))
    out["replies"] = [_shown(a, to) for a in answers]
    out["conversation"] = [reply(e) if e["who"] == "reply" else dict(_shown(e, to), who="answer")
                           for e in _conversation(answers, fl)]
    out["unread"] = [str(f.get("id")) for f in fl if not state.get(str(f.get("id")))]
    out["open"] = bool(to)
    # What the admins say of it - the problem's where it is opened as one -
    # and how many answers it has, for the next one to say it knew.
    case = _case(_desk(stats_dir), group or rid)
    out["who"], out["notes"] = case.get("who") or "", [n for n in case.get("notes") or [] if isinstance(n, dict)]
    out["known"] = {"report": len(data["report"].get(rid, [])),
                    "group": len(data["group"].get(_sig_key(str(r.get("sig") or "")), []))}
    out["copy"] = plain(r, answers, fl)
    return out


COPY_MOST = 300


def copies(stats_dir: str, ids: list[str]) -> list[dict]:
    """[{"id", "copy"}] for the reports *ids* names, in that order (the
    admin page's "Copy all shown"; one read of the file for all of them) -
    each with its conversation; a follow-up's id gives that reply alone."""
    want = [i for i in dict.fromkeys(ids) if isinstance(i, str) and _ID.match(i)][:COPY_MOST]
    if not want:
        return []
    rows = [r for r in _rows(stats_dir) if isinstance(r, dict)]
    wanted = set(want)
    found = {r.get("id"): r for r in rows if r.get("id") in wanted}
    heads = {r.get("thread_of") for r in found.values() if r.get("thread_of")}
    reports = {r.get("id"): r for r in rows
               if not r.get("thread_of") and (r.get("id") in wanted or r.get("id") in heads)}
    follows = _follows(rows)
    data = _replies(stats_dir)
    out = []
    for i in want:
        r = found.get(i)
        if r is None:
            continue
        if r.get("thread_of"):
            head = reports.get(r["thread_of"])
            if head is not None:
                out.append({"id": i, "copy": plain_reply(r, head, _answers(head, data))})
            continue
        out.append({"id": i, "copy": plain(r, _answers(r, data), follows.get(i, []))})
    return out


def export(stats_dir: str, days: int, most: int = 200) -> dict:
    """For reading elsewhere with the read token (GET /feedback/export): the
    summary, and the latest reports with their whole text and the replies
    their senders wrote."""
    out = summary(stats_dir, days)
    # What the admins keep among themselves stays here.
    for k in ("canned", "since"):
        out.pop(k, None)
    for x in (*out["items"], *out["groups"]):
        for k in ("who", "todo", "notes", "told", "like"):
            x.pop(k, None)
    rows = [r for r in _rows(stats_dir) if isinstance(r, dict)]
    # The reply hashes stay here.
    texts = {r["id"]: r.get("text") or "" for r in rows if r.get("id") and not r.get("thread_of")}
    follows = _follows(rows)
    out["items"] = [dict(i, text=texts.get(i["id"], ""),
                         **({"follow_ups": [{"t": f.get("t", 0), "text": f.get("text") or ""}
                                            for f in follows[i["id"]]]} if follows.get(i["id"]) else {}))
                    for i in out["items"][:most]]
    return out
