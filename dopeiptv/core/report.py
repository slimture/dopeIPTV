"""Error reports and feedback, sent only when the person asks, with nothing
in them that identifies a stream or a person.

What goes in: the app's and the system's versions, what happened (a
Python traceback, or what the native crash handler wrote when the app
went down last time - with, before it, what played then in technical
words: core/crash_note.py, ``note_playing``), the last log lines, and the
person's own words.
What is taken out before they see it: every address (a URL keeps only its
scheme), IP and MAC addresses, e-mail addresses, logins and tokens in
key=value form, the home folder and the account name in paths, and every
value the app knows to be personal - its sources' names, servers, user
names, passwords and box MACs, the channels in the list and the titles in
the history. The person sees the whole report, can change or delete any
of it, and nothing is sent until they press Send.
"""

from __future__ import annotations

import getpass
import json
import os
import platform
import re
import sys
import threading
import weakref
from collections import deque
from typing import Any, Callable, Iterable

from . import build_check
from .log import (URL_IN_TEXT, base64_masked, basic_forms, encoded_forms, log, open_private,
                  private_folder, recent_lines)

ENDPOINT = "https://dopeiptv.org/feedback/report"
REPLIES = "https://dopeiptv.org/feedback/replies"
#: How long the app asks whether a report was answered, and keeps its answers.
ASK_DAYS, KEEP_DAYS = 30, 90
MAX_TEXT = 48_000
#: What the native crash handler writes to, in the log folder.
CRASH_FILE = "last-crash.txt"

_URL = URL_IN_TEXT
_IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
# IPv6 in full (six groups or more, so a time like 21:05:03 is left alone)
# or shortened with "::" (fe80::1, ::1, 2001:db8:: and fe80:: too), an IPv4
# at its end with it (::ffff:192.0.2.7). "::" alone names nothing.
_IPV6 = re.compile(r"(?<![\w:])(?:(?:(?:[0-9A-Fa-f]{1,4}:){5,7}[0-9A-Fa-f]{1,4}"
                   r"|[0-9A-Fa-f:]{0,30}::[0-9A-Fa-f:]{0,30}[0-9A-Fa-f])(?:(?:\.\d{1,3}){3})?"
                   r"|[0-9A-Fa-f:]{0,30}[0-9A-Fa-f]::)(?![\w:])")
_MAC = re.compile(r"(?<![0-9A-Fa-f])(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f])")
_EMAIL = re.compile(r"[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63})+")
# A login written name=value or name: value - a quoted name or value too, as
# JSON and config files write them ("password": "x y"); the quotes stay.
# (The log's filter masks the same, core/log.py, all but the login and host.)
_KEYVAL = re.compile(r"(?i)\b(user(?:name)?|pass(?:word)?|pwd|(?:access_|refresh_|play_)?token|key|"
                     r"api[_-]?key|secret|auth|sid|session|mac|login|host)([\"']?\s*[=:]\s*)"
                     r"(\"[^\"\n]{0,200}\"|'[^'\n]{0,200}'|[^\s&'\",;]+)")
# A header that carries a login, to the end of its line, and a bearer token
# wherever it stands.
_AUTH_LINE = re.compile(r"(?i)\b((?:proxy-)?authorization|(?:set-)?cookie)([\"']?\s*[:=]\s*)[^\r\n]*")
_BEARER = re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{8,}")
# A server written without its scheme ("iptv.example.com/live/..."): a name
# with a dot and a top-level domain, then a path. Not a file's path (one
# after a slash or a dot is part of it) and not a version (no letters).
_HOST_PATH = re.compile(r"(?<![\w@/.:-])(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}"
                        r"(?::\d{1,5})?/[^\s'\"<>()\[\]]*", re.IGNORECASE)


# A login told in words: "my password is hunter2", "lösenord: x",
# "username kalle" - the word after the name, on the same line, in the
# languages most reports come in. ("login" and "pin" are left: "login
# failed", "the PIN was wrong".) Never across a line: "my password" at the
# end of the person's words took the first word of the report below them.
_SAID = re.compile(r"(?i)\b(password|passwd|passcode|username|user name|"
                   r"l\u00f6senord|anv\u00e4ndarnamn|passwort|benutzername|kennwort|"
                   r"mot de passe|identifiant|contrase\u00f1a|usuario|senha|usu\u00e1rio|"
                   r"wachtwoord|gebruikersnaam|has\u0142o|parola|salasana|adgangskode|passord)"
                   r"([^\S\r\n]*[:=][^\S\r\n]*|[^\S\r\n]+(?:is now|is|was|\u00e4r|var|ist|est|es|\u00e9)?"
                   r"[^\S\r\n]*)"
                   r"(?![\"']?<)([^\s,;.!?]{2,128})")
# A token whatever it is called: a JSON web token, a GitHub or Slack token,
# and any run of 32 or more letters and digits with both in it (a key, a
# hash that would name a file).
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
_PREFIXED = re.compile(r"\b(?:gh[pousr]|xox[abprs]|sk|pk|rk)[-_][A-Za-z0-9_-]{16,}")
_LONG = re.compile(r"(?<![A-Za-z0-9_/-])(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])"
                   r"[A-Za-z0-9_-]{32,}(?![A-Za-z0-9_-])")
# Another account's home folder (Windows, macOS, Linux): its name.
_HOME_DIR = re.compile(r"(?i)((?:[A-Z]:)?[\\/](?:Users|home|Documents and Settings)[\\/])"
                       r"([^\\/\s:*?\"<>|]{1,64})")
# A phone number written as one usually is: with a + or 00 first.
_PHONE = re.compile(r"(?<![\w+])(?:\+|00)\d{1,3}(?:[ .-]?\d){6,13}(?!\d)")


def _hide_value(m: re.Match[str]) -> str:
    value = m.group(3)
    quote = value[0] if value[:1] in ("'", '"') else ""
    return f"{m.group(1)}{m.group(2)}{quote}<hidden>{quote}"


def _not_an_address(text: str) -> bool:
    """Loopback - or exactly this build's own version where it has four
    numbers ("1.6.8.259": a test build's run). Nothing else that only
    begins as the version does: 1.6.8.10 can be someone's address."""
    from .. import __version__
    return text.startswith("127.") or (text == __version__ and text.count(".") == 3)


class Secret(str):
    """A login among the person's values (personal_values): hidden wherever
    it stands, with the word around it."""


#: A login this short is hidden where it stands as a word of its own, as a
#: name is: inside other words ("a" in every word that has one) it would
#: blank the whole report out. core/log.py draws the same line (_short).
SHORT_SECRET = 3


def _own_value(value: str, secret: bool) -> str:
    """The pattern one of the person's values is hidden by. A name - a
    source's, a channel's, a title, a server - only where it stands as a
    word of its own: hidden inside another word it told what it was ("not
    st<private>d yet" with a channel called Arte), and that word was never
    it. A login wherever it stands, with the whole word around it, so no
    part of a word is left to tell where it began - one of SHORT_SECRET
    characters or fewer as a word of its own, however short."""
    body = re.escape(value)
    if secret and len(value) > SHORT_SECRET:
        return rf"\w*{body}\w*"
    head = r"(?<!\w)" if re.match(r"\w", value) else ""
    tail = r"(?!\w)" if re.search(r"\w$", value) else ""
    return head + body + tail


def _holds_login(logins: list[str]) -> Callable[[str], bool]:
    """Whether a text holds one of *logins* - one of SHORT_SECRET characters
    or fewer as a word of its own - whatever its case."""
    pats = [re.compile(_own_value(v, True), re.IGNORECASE) for v in logins]
    return lambda text: any(p.search(text) for p in pats)


#: The letters beyond ASCII that re.IGNORECASE takes for an ASCII one: the
#: dotless and the dotted i, the long s, the Kelvin sign.
_LIKE_ASCII = {0x131: "i", 0x130: "i", 0x17F: "s", 0x212A: "k"}


def _ascii_folded(text: str) -> str:
    """*text* as an ASCII value in lower case is looked for in it."""
    return text.translate(_LIKE_ASCII).lower()


def scrub(text: str, personal: Iterable[str] = (), *, account: bool = True) -> str:
    """*text* without anything that identifies a stream or a person.
    *account*: this computer's account name hidden too where it stands as a
    word of its own (a log's lines name it); False for words a person writes
    to be shown - a review's name is theirs to give, and often that very
    name (core/review.py). Paths under a home folder are hidden either way."""
    # Whole addresses first (a login or a name inside one goes with it),
    # then the person's own values, longest first (a name inside another).
    out = _URL.sub(lambda m: f"{m.group(1)}://<address>", text or "")
    kinds: dict[str, bool] = {}
    for v in personal:
        value = v.strip() if v else ""
        # A name of one or two characters is a word anyone writes ("TV",
        # "a"); a login is hidden however short it is.
        if len(value) >= 3 or (value and isinstance(v, Secret)):
            kinds[value] = kinds.get(value, False) or isinstance(v, Secret)
    logins = [value for value, secret in kinds.items() if secret]
    for value in logins:
        # A login as an address, a form or JSON writes it too; a short one's
        # forms hidden as words of their own, as it is.
        for form in encoded_forms(value):
            kinds.setdefault(form, len(value) > SHORT_SECRET)
    # A value whose letters are nowhere in the text has nothing to hide, and
    # tens of thousands of channel names each made a pattern of its own: a
    # second and more with the window standing still. Only for ASCII values,
    # by every letter re.IGNORECASE takes for one of theirs; "<private>" is in
    # the text once anything was hidden.
    there = _ascii_folded(out + "<private>")
    for value in sorted(kinds, key=len, reverse=True):
        if value.isascii() and value.lower() not in there:
            continue
        out = re.sub(_own_value(value, kinds[value]), "<private>", out, flags=re.IGNORECASE)
    if logins:
        out = base64_masked(out, _holds_login(logins), "<private>")
    out = _EMAIL.sub("<email>", out)
    out = _HOST_PATH.sub("<address>", out)
    out = _MAC.sub("<mac>", out)
    out = _IPV6.sub("<ip>", out)
    out = _IPV4.sub(lambda m: m.group(0) if _not_an_address(m.group(0)) else "<ip>", out)
    out = _AUTH_LINE.sub(lambda m: f"{m.group(1)}{m.group(2)}<hidden>", out)
    out = _BEARER.sub(lambda m: f"{m.group(1)} <hidden>", out)
    out = _KEYVAL.sub(_hide_value, out)
    out = _SAID.sub(lambda m: f"{m.group(1)}{m.group(2)}<hidden>", out)
    out = _JWT.sub("<token>", out)
    out = _PREFIXED.sub("<token>", out)
    out = _LONG.sub("<token>", out)
    out = _PHONE.sub("<phone>", out)
    home = os.path.expanduser("~")
    if len(home) > 1:
        out = out.replace(home, "~")
    out = _HOME_DIR.sub(lambda m: f"{m.group(1)}<user>", out)
    if not account:
        return out
    try:
        user = getpass.getuser()
    except Exception:
        user = ""
    if user and len(user) >= 3:
        out = re.sub(rf"(?<![\w]){re.escape(user)}(?![\w])", "<user>", out)
    return out


def personal_values(playlists: Iterable[dict], channels: Iterable[str] = (),
                    titles: Iterable[str] = ()) -> list[str]:
    """What the app knows to be someone's: sources' names, servers, logins
    and boxes; channel names; titles watched."""
    out: list[str] = []
    for p in playlists or []:
        for key in ("name", "server", "username", "password", "mac", "epg_url"):
            v = str(p.get(key) or "")
            if v:
                out.append(Secret(v) if key in ("username", "password", "mac") else v)
                if key == "server":
                    host = re.sub(r"^[a-z]+://", "", v).split("/")[0].split("@")[-1].split(":")[0]
                    out.append(host)
        user, password = str(p.get("username") or ""), str(p.get("password") or "")
        if user and password:
            # The two as HTTP Basic sends them (a box's, a media server's).
            out += [Secret(b) for b in sorted(basic_forms(user, password))]
    out += [str(c) for c in channels if c]
    out += [str(t) for t in titles if t]
    return out


def qt_line(running: str | None, built: str, pyqt: str) -> str:
    """The Qt that runs (qVersion), and the one PyQt was built against when it
    is another: a Flatpak's wheel ran Qt 6.9.2 under a PyQt built for 6.9.0,
    and the report said 6.9.0. qVersion() may answer None (PyQt's stubs say
    so): the built one is said then."""
    now = str(running or built)
    if built and built != now:
        return f"Qt {now} (PyQt built for {built}), PyQt {pyqt}"
    return f"Qt {now}, PyQt {pyqt}"


def system_lines() -> list[str]:
    from .. import __version__
    lines = [f"dopeIPTV {__version__}", build_check.verdict().line(),
             f"System: {platform.system()} {platform.release()} ({platform.machine()})",
             f"Python {platform.python_version()}, frozen: {bool(getattr(sys, 'frozen', False))}"]
    try:
        from PyQt6.QtCore import PYQT_VERSION_STR, QT_VERSION_STR, qVersion
        lines.append(qt_line(qVersion(), QT_VERSION_STR, PYQT_VERSION_STR))
    except Exception:
        pass
    api = None
    try:
        import mpv  # type: ignore[import-not-found]
        api = getattr(mpv, "MPV_VERSION", None)
        lines.append(f"python-mpv {getattr(mpv, '__version__', '?')}")
    except Exception:
        lines.append("libmpv: not loaded")
    from . import host_libs, player_info, video_mode
    # The libmpv that plays, what decodes the picture now, Sharpen when it
    # is on - as Nerd > Diagnostics says them (core/player_info).
    lines += player_info.lines(api=api)
    lines.append(video_mode.line())
    if host_libs.line():
        lines.append(host_libs.line())
    from .hwdec import gpu_line
    graphics = gpu_line()
    if graphics:
        lines.append(graphics)
    return lines


# -- the part of a log that matters -------------------------------------------------

#: What a log line's message starts with, for each answer to "Where?" in the
#: feedback window (the app's own prefixes: "play: ...", "EPG: ...").
AREA_WORDS: dict[str, tuple[str, ...]] = {
    "playback": ("play", "mpv", "stream", "eof", "embedded playback", "dvr", "local buffer", "gl context",
                 "opengl", "vid", "mirror", "subtitle", "audio", "resume", "failover", "nerd stream", "retry",
                 "qt platform"),
    "guide": ("epg", "xmltv", "guide"),
    "recording": ("record", "dvr recording", "stream-record", "rec "),
    "lists": ("m3u", "xtream", "stalker", "enigma2", "tvheadend", "hdhomerun", "jellyfin", "emby", "plex",
              "vdr", "dvbviewer", "nextpvr", "mythtv", "satip", "dvb", "lan scan", "queue",
              "playlist", "channel", "categor", "source", "tmdb", "popular"),
    "settings": ("nerd", "settings", "i18n", "icon theme", "desktop entry", "remote", "share"),
    "cast": ("cast", "dlna", "chromecast"),
    "updates": ("update", "self-check", "download", "signature"),
}
_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
_LOUD = ("WARNING", "ERROR", "CRITICAL")


def _parts(line: str) -> tuple[str, str]:
    """(level, message) of a log line, in this run's form ("21:04:11 INFO
    play: ...") or the file's ("2026-11-14 21:04:11,123 INFO play: ...")."""
    words = line.split(" ", 4)
    for i, w in enumerate(words[:4]):
        if w in _LEVELS:
            return w, " ".join(words[i + 1:])
    return "", line


def relevant_log(lines: list[str], area: str = "", most: int = 120, tail: int = 15) -> list[str]:
    """The lines of *lines* that matter: every warning and error with two
    lines either side, the lines of *area* (AREA_WORDS), and the last
    *tail* lines - what happened just before. The same line over and over
    becomes one, with how many; a gap between kept lines is shown as "…".
    At most *most* lines, the latest kept when there are more."""
    words = AREA_WORDS.get(area, ())
    keep: set[int] = set(range(max(0, len(lines) - tail), len(lines)))
    for i, line in enumerate(lines):
        level, msg = _parts(line)
        if level in _LOUD or msg.startswith(("Traceback", "  File ")):
            keep.update(range(max(0, i - 2), min(len(lines), i + 3)))
        elif words and msg.lower().startswith(words):
            keep.add(i)
    out: list[str] = []
    last, same, prev_key = -2, 0, None
    for i in sorted(keep):
        key = re.sub(r"\d+", "N", _parts(lines[i])[1])
        if i == last + 1 and key == prev_key:
            same += 1
            last = i
            continue
        if same:
            out.append(f"   … the same line ×{same + 1}")
            same = 0
        if out and i != last + 1:
            out.append("…")
        out.append(lines[i])
        last, prev_key = i, key
    if same:
        out.append(f"   … the same line ×{same + 1}")
    return out[-most:]


#: The log a crash report carries is the next start's, said so: the run that
#: went down kept its lines in memory only (a log file is Nerd's choice).
CRASH_LOG_TITLE = "Log since the next start (the crash was in the run before it):"


def build(kind: str, message: str = "", trace: str = "", with_log: bool = True,
          personal: Iterable[str] = ()) -> str:
    """The report as the person will see it, already scrubbed."""
    parts = [f"Kind: {kind}", *system_lines()]
    if message.strip():
        parts += ["", "What happened:", message.strip()]
    if trace.strip():
        parts += ["", "Error:", trace.strip()]
    if with_log:
        tail = recent_lines(80)
        if tail:
            # A crash is told at the next start (its native handler's file):
            # the log in memory is that start's, not the run that went down.
            title = (CRASH_LOG_TITLE if kind == "crash" else "Recent log:")
            parts += ["", title, *tail]
    return scrub("\n".join(parts), personal)[:MAX_TEXT]


#: The most the site takes in one report, in bytes as sent.
MAX_BODY = 56_000


def _over_https(url: str) -> str:
    """*url* if it is https - or this computer, for the tests' own servers;
    anything else is refused before a connection is made."""
    if build_check.secure(url):
        return url
    raise ValueError("reports go over https only")


def _post(url: str, body: bytes, timeout: float) -> tuple[int, bytes]:
    """POST JSON with requests, whose certificates (certifi) travel with the
    app: urllib asks the system's OpenSSL for them, and a bundled Python on
    macOS has none, so every report failed there. Over https only, and to
    that address only: a redirect is not followed."""
    from .. import __version__
    from ._lazy_requests import requests
    r = requests.post(_over_https(url), data=body, timeout=timeout, allow_redirects=False, headers={
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": f"dopeIPTV/{__version__}", "X-Dopeiptv-Report": "1",
        **build_check.headers()})
    return r.status_code, r.content


def _fit(text: str, room: int) -> str:
    """The text cut to ``room`` bytes of UTF-8, on a character boundary."""
    raw = text.encode("utf-8")
    return text if len(raw) <= room else raw[:max(0, room)].decode("utf-8", "ignore")


def sent_beside() -> list[str]:
    """What every report carries beside its text, as send_status() writes
    it: the app's version and the system's name - so the window can show
    them before Send, word for word."""
    from .. import __version__
    return [f"dopeIPTV {__version__}", platform.system() or "?"]


def send(kind: str, text: str, *, personal: Iterable[str], timeout: float = 15.0,
         endpoint: str | None = None, extra: dict | None = None) -> bool:
    """POST the report as the person left it - scrubbed once more on its way
    out (send_status). True when it arrived - never from a modified build
    (its reports go to whoever made it)."""
    return 200 <= send_status(kind, text, personal=personal, timeout=timeout,
                              endpoint=endpoint, extra=extra) < 300


def send_status(kind: str, text: str, *, personal: Iterable[str], timeout: float = 15.0,
                endpoint: str | None = None, extra: dict | None = None) -> int:
    """send(), with the site's answer: its HTTP status - 409 for a reply to
    an answer whose thread is closed - or 0 when nothing reached it (never
    from a modified build). *personal*: what is the person's own
    (personal_values()) - required, so no way out sends without it."""
    from .. import __version__
    if not build_check.allowed():
        log.info("report: not sent - not an official build")
        return 0
    extra = extra or {}
    fields = {"kind": kind if kind in ("error", "crash", "feedback") else "feedback",
              "version": __version__, "os": platform.system(),
              # Scrubbed again here, whoever called, with the patterns and
              # what is the person's own: the last pass, so no way out
              # skips either.
              "text": scrub(text or "", personal)[:MAX_TEXT]}
    # What feedback is about (a topic, an area, how often): single words
    # from a short list.
    fields.update({k: v for k, v in extra.items()
                   if k in ("topic", "area", "often")
                   and isinstance(v, str) and v.isalpha() and len(v) <= 12})
    # The hash of the code this computer keeps to be told the answers - and
    # for a reply to an answer, the same hash as the thread it belongs to.
    for key in ("reply", "thread"):
        if re.fullmatch(r"[0-9a-f]{64}", str(extra.get(key) or "")):
            fields[key] = str(extra[key])
    # UTF-8 as it is (an escaped "å" is six bytes), and cut to what the site
    # takes - a long log once made the whole report too big to be kept.
    body = json.dumps(fields, ensure_ascii=False).encode("utf-8")
    if len(body) > MAX_BODY:
        fields["text"] = _fit(fields["text"], len(fields["text"].encode("utf-8")) - (len(body) - MAX_BODY) - 64)
        body = json.dumps(fields, ensure_ascii=False).encode("utf-8")
    try:
        status, _data = _post(endpoint or ENDPOINT, body, timeout)
    except Exception as e:
        log.info("report: not sent (%s)", type(e).__name__)
        return 0
    if not 200 <= status < 300:
        log.info("report: not sent (HTTP %s)", status)
        return status
    log.info("report: sent (%s%s)", kind, ", a reply" if "thread" in fields else "")
    return status


# -- answers: a random code kept here, its hash sent with the report ---------------

def new_code() -> tuple[str, str]:
    """(code, its SHA-256): the code stays on this computer, the hash goes
    with the report - the one link between the two, naming nobody."""
    import hashlib
    import secrets
    code = secrets.token_urlsafe(24)
    return code, hashlib.sha256(code.encode("ascii")).hexdigest()


def code_hash(code: str) -> str:
    import hashlib
    return hashlib.sha256(code.encode("ascii")).hexdigest()


def tickets(settings: Any) -> list[dict]:
    """The reports this computer asked answers to: {"c": code, "t": sent,
    "w": the first words (kept here only), "r": answers, "seen": how many
    were shown, "f": the person's replies to answers - {"t": sent, "w":
    their words (kept here only), "a": how many answers there were}}. Old
    ones without answers drop off; a reply counts as new activity. The
    startup read also removes expired conversations from the settings
    even if no more answers come."""
    import time
    try:
        raw = json.loads(str(settings.value("feedback_tickets", "") or "[]"))
    except (ValueError, TypeError):
        raw = []
    now = time.time()
    out = []
    for t in raw if isinstance(raw, list) else []:
        if not isinstance(t, dict) or not isinstance(t.get("c"), str):
            continue
        age = now - _active(t)
        if age < ASK_DAYS * 86400 or (t.get("r") and age < KEEP_DAYS * 86400):
            out.append(t)
    kept = out[-20:]
    if isinstance(raw, list) and len(kept) < len(raw):
        save_tickets(settings, kept)
    return kept


def save_tickets(settings: Any, items: list[dict]) -> None:
    settings.setValue("feedback_tickets", json.dumps(items[-20:], ensure_ascii=False))


def fetch_replies(codes: list[str], timeout: float = 15.0, endpoint: str | None = None) -> dict | None:
    """{code: [answers]} for the codes whose reports were answered; None
    when the site could not be asked (never from a modified build). Only
    the hashes are sent."""
    if not build_check.allowed():
        return None
    by_hash = {code_hash(c): c for c in codes[:20]}
    try:
        status, data = _post(endpoint or REPLIES, json.dumps({"codes": list(by_hash)}).encode("utf-8"), timeout)
        if status != 200:
            raise OSError(f"HTTP {status}")
        got = json.loads(data or b"{}").get("replies") or {}
    except Exception as e:
        log.info("report: answers not asked (%s)", type(e).__name__)
        return None
    return {by_hash[h]: a for h, a in got.items() if h in by_hash and isinstance(a, list)}


#: The fixed answers an admin picks; the app says them in its own language.
REPLY_CODES = ("thanks", "known", "fixed", "needinfo", "note")

#: When answers are asked (seconds): soon after a report that wants one,
#: every five minutes while one sent in the last day waits for its first
#: answer, otherwise every two hours - and when the app comes to the front
#: (the window's own rule). Every six hours left an answer unseen for most
#: of a day. The site takes 60 asks in ten minutes from one address; this is
#: a few an hour at most.
ASK_FIRST, ASK_SOON, ASK_SOON_FOR, ASK_LATER = 120.0, 300.0, 86400.0, 2 * 3600.0


def _sent(t: dict) -> float:
    try:
        return float(t.get("t") or 0)
    except (TypeError, ValueError):
        return 0.0


def _answers(t: dict) -> list[dict]:
    return [a for a in t.get("r") or [] if isinstance(a, dict)]


def followups(t: dict) -> list[dict]:
    """The person's replies to answers on *t*, oldest first (kept here only)."""
    out = []
    for f in t.get("f") or []:
        if isinstance(f, dict) and isinstance(f.get("w"), str):
            try:
                out.append({"t": float(f.get("t") or 0), "w": f["w"], "a": max(0, int(f.get("a") or 0))})
            except (TypeError, ValueError):
                continue
    return sorted(out, key=lambda f: f["t"])


def _active(t: dict) -> float:
    """When the report was last touched by its sender: sent, or replied to."""
    return max([_sent(t)] + [f["t"] for f in followups(t)])


def _waiting_since(t: dict) -> float | None:
    """Since when *t* waits for an answer: since it went while unanswered,
    since the person's reply to the latest answer; None while it does not."""
    if not _answers(t):
        return _sent(t)
    replies = followups(t)
    if replies and replies[-1]["a"] >= len(_answers(t)):
        return replies[-1]["t"]
    return None


#: A reply to an answer is the person's words only, as short as the site takes.
REPLY_MAX = 2000


def can_reply(t: dict) -> bool:
    """The latest answer lets the person reply (the site said "open") and
    they have not replied to it yet."""
    answers = _answers(t)
    if not answers or not answers[-1].get("open"):
        return False
    return not any(f["a"] >= len(answers) for f in followups(t))


def add_followup(t: dict, words: str, now: float) -> None:
    """The person's reply, sent, kept on its report: after the answers there
    are now (the card shows it there)."""
    t.setdefault("f", []).append({"t": int(now), "w": (words or "")[:REPLY_MAX], "a": len(_answers(t))})


def close_thread(t: dict) -> bool:
    """The site said the thread is closed (409): the latest answer no
    longer lets them reply here either. True when that changed it."""
    answers = _answers(t)
    if answers and answers[-1].get("open"):
        answers[-1].pop("open", None)
        return True
    return False


def conversation(t: dict) -> list[tuple[str, dict]]:
    """The answers and the person's replies in order: ("answer", a) and
    ("reply", f), each reply right after the answer it replied to."""
    answers = _answers(t)
    replies = followups(t)
    out: list[tuple[str, dict]] = [("reply", f) for f in replies if f["a"] == 0]
    for i, a in enumerate(answers, 1):
        out.append(("answer", a))
        out += [("reply", f) for f in replies if f["a"] == i]
    out += [("reply", f) for f in replies if f["a"] > len(answers)]
    return out


def open_codes(items: list[dict], now: float) -> list[str]:
    """The codes still asked about: reports sent - or replied to - in the
    last ASK_DAYS."""
    return [str(t["c"]) for t in items if now - _active(t) < ASK_DAYS * 86400]


def next_ask(items: list[dict], now: float, last: float = 0.0) -> float | None:
    """Seconds until answers are asked next (*last*: when they last were,
    0 for never); None while no report is asked about. A reply to an answer
    is asked about as a new report is."""
    asked = [t for t in items if now - _active(t) < ASK_DAYS * 86400]
    if not asked:
        return None
    waiting = [w for w in (_waiting_since(t) for t in asked) if w is not None and now - w < ASK_SOON_FOR]
    if waiting:
        newest = max(waiting)
        due = newest + ASK_FIRST if last < newest + ASK_FIRST else last + ASK_SOON
    else:
        due = last + ASK_LATER
    return max(0.0, due - now)


def unread(items: list[dict]) -> int:
    """Answers not shown yet."""
    out = 0
    for t in items:
        try:
            seen = int(t.get("seen") or 0)
        except (TypeError, ValueError):
            seen = 0
        out += max(0, len(t.get("r") or []) - seen)
    return out


def mark_seen(items: list[dict]) -> bool:
    """Every answer in *items* shown; True when that changed any."""
    changed = False
    for t in items:
        n = len(t.get("r") or [])
        if t.get("seen") != n:
            t["seen"] = n
            changed = True
    return changed


def merge_replies(items: list[dict], got: dict) -> int:
    """The site's answers (fetch_replies) into *items*; how many are new.
    The same answers told differently - the latest no longer letting them
    reply - replace the ones kept too, as nothing new."""
    fresh = 0
    for t in items:
        raw = got.get(t["c"])
        answers = [a for a in raw if isinstance(a, dict)] if isinstance(raw, list) else []
        had = len(t.get("r") or [])
        if len(answers) > had:
            fresh += len(answers) - had
            t["r"] = answers
        elif answers and len(answers) == had and answers != t.get("r"):
            t["r"] = answers
    return fresh


# -- not too many: feedback is a press of Send, not a stream ----------------------

#: A minute between two, a few a day, from one copy of the app (the site
#: has limits of its own - this one says why before anything is sent).
FEEDBACK_GAP = 60.0
FEEDBACK_PER_DAY = 8


def feedback_wait(sent: Iterable[float], now: float) -> str:
    """"" when feedback may go now; "wait" right after one, "day" when
    today's are used up."""
    recent = [t for t in sent if 0 <= now - t < 86400]
    if recent and now - max(recent) < FEEDBACK_GAP:
        return "wait"
    if len(recent) >= FEEDBACK_PER_DAY:
        return "day"
    return ""


def text_hash(text: str) -> str:
    """The same words, however spaced, give the same hash."""
    import hashlib
    return hashlib.sha256(" ".join((text or "").lower().split()).encode("utf-8")).hexdigest()[:24]


def sent_times(raw: object) -> list[float]:
    out: list[float] = []
    for part in str(raw or "").split(","):
        try:
            out.append(float(part))
        except ValueError:
            continue
    return out


# -- errors as they happen, and a crash from last time ------------------------------

_listeners: weakref.WeakSet[ErrorInbox] = weakref.WeakSet()
_listener_lock = threading.RLock()
_pending_crash = ""


class ErrorInbox:
    """A window takes traces on its own thread. The exception hooks can
    run on any thread, even while Qt destroys the window. A saved signal's
    emit can then crash the process before Python can catch anything."""

    def __init__(self) -> None:
        # Bound the backlog during an error storm. The log still gets every trace.
        self._traces: deque[str] = deque(maxlen=16)
        with _listener_lock:
            _listeners.add(self)

    def take(self) -> str | None:
        with _listener_lock:
            return self._traces.popleft() if self._traces else None

    def close(self) -> None:
        with _listener_lock:
            _listeners.discard(self)
            self._traces.clear()


def notify_error(trace: str) -> None:
    """Python data only. Never call into Qt from an exception hook."""
    if sys.is_finalizing():
        return
    with _listener_lock:
        for inbox in _listeners:
            inbox._traces.append(trace)


def set_pending_crash(text: str) -> None:
    global _pending_crash
    _pending_crash = text or ""


def pending_crash() -> str:
    """What the native crash handler wrote when the app last went down
    (once: asking takes it)."""
    global _pending_crash
    text, _pending_crash = _pending_crash, ""
    return text


# -- a crash the app could not catch (the native handler's file) -------------------

def crash_path(folder: str) -> str:
    return os.path.join(folder, CRASH_FILE)


def take_last_crash(folder: str) -> str:
    """What the native crash handler wrote while the app last ran, if it
    went down; the file is emptied (it is reused for this run)."""
    path = crash_path(folder)
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return ""
    try:
        open(path, "w").close()
    except OSError:
        pass
    return text.strip() if "Fatal Python error" in text or "Segmentation fault" in text \
        or "Current thread" in text else ""


def open_crash_file(folder: str) -> Any:
    """The file the native crash handler writes to this run (kept open),
    this user's alone (0600 in a 0700 folder): what was on the stack."""
    global _crash_fh
    private_folder(folder)
    _crash_fh = open_private(crash_path(folder), "w", encoding="utf-8")
    return _crash_fh


#: The crash file this run, while it is open (open_crash_file): None from a
#: terminal, where the handler writes to it.
_crash_fh: Any = None
#: What the note in it starts with, and the most it holds.
NOTE_HEAD = "What played when it went down (no name, no address):"
NOTE_LINES = 8
NOTE_LINE_MAX = 200


def note_playing(lines: Iterable[str]) -> bool:
    """The crash file's note of what plays - *lines*, core/crash_note's
    technical words - written in place of the one before it; none empties
    it. The handler writes after it, so a crash at the next start carries
    it before what was on the stack; a run that ends well leaves only the
    note, which take_last_crash reads as no crash and empties. Whether it
    was written (no crash file from a terminal)."""
    fh = _crash_fh
    if fh is None:
        return False
    kept = ["".join(c for c in str(ln) if c.isprintable())[:NOTE_LINE_MAX]
            for ln in lines][:NOTE_LINES]
    text = "".join(f"  {ln}\n" for ln in kept if ln.strip())
    try:
        fh.seek(0)
        fh.truncate()
        if text:
            fh.write(f"{NOTE_HEAD}\n{text}\n")
        fh.flush()
        return True
    except (OSError, ValueError):
        return False
