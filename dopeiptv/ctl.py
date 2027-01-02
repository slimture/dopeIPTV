"""``dopeiptvctl``: the home server's API (services/server_api.py) from a
terminal on the server's own computer - ``status``, ``devices`` (``list``,
``revoke ID``), ``pair new`` (docs/design/server-api.md, sections 13.2
and 17: the code, and its QR drawn in the terminal - 7.3), ``xtream`` and ``metrics`` (``list``, ``new NAME``, ``revoke ID``:
a player's Xtream login, a token for Prometheus - its secret printed once,
as it is made), ``events`` (the event stream followed, a line an event) and
``page``: a browser that asks to open the server's page, shown
by the code it shows and allowed on y alone; ``web`` the same for a browser
that asks to watch in the web player (``--profile NAME``: for a child, as
that kids profile); ``--demo-folder DIR`` speaks
to the throwaway demo server (``dopeiptv --server --demo``) whose folder
that is. Installed beside ``dopeiptv`` as a command of its own, and run by
the app itself as ``dopeiptv --ctl ...`` where there is no such command (an
AppImage, the Flatpak, a frozen build; ``docker exec dopeiptv dopeiptvctl``
in the image).

It speaks to the running server over loopback alone, with the credential
the server writes for each of its runs beside its key (server_api.LOCAL_FILE:
0600 in the 0700 folder beside the settings) - whoever can read the
settings file is the server's admin already. It trusts that server's very
certificate, read from the same folder, checks the name in it and then the
pin of its key (core/server_identity.client_context, ``pinned``): a program
that took the port in the server's place is not believed. Nothing secret is
ever in its arguments (AGENTS.md rule 8): it takes none.

What the server says is printed with its control characters written out
(terminal.printable); ``--json`` prints the API's own answer for scripts.
Exit status: 0 done, 1 the server refused, 2 no server to ask (or a usage
error, argparse's own). No Qt but QtCore for where the settings are; no
widget, no player, no network beyond 127.0.0.1.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import http.client
import json
import os
import re
import socket
import ssl
import sys
from dataclasses import dataclass, field
from datetime import datetime
from typing import IO, Any

from .core import num, safe_json, server_identity

#: An answer is read no further than this.
ANSWER_MAX = 4 * 1024 * 1024
#: Seconds for each step of a call (pair new waits for PBKDF2 on the server).
TIMEOUT = 60.0
_PIN = re.compile(r"sha256/[A-Za-z0-9+/]{43}=")
_SID = re.compile(r"[0-9a-f]{32}")
_TOKEN = re.compile(r"dpl1_[A-Za-z0-9_-]{43}")


class CtlError(Exception):
    """What the command says instead of an answer, and its exit status."""

    def __init__(self, message: str, status: int = 2) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Credential:
    """dopeiptvctl's credential of the server's run, as read and checked."""
    port: int
    sid: str
    pin: bytes
    cert_pem: str
    token: str = field(repr=False)


def settings_folder() -> str:
    """The server's identity folder for this user's settings (as the server
    finds it: core/server_identity.folder_for, on core/app_folders' main
    settings - a demo's own, once ``--demo-folder`` pointed there)."""
    from .core import app_folders
    return server_identity.folder_for(app_folders.main_settings())


def demo_folder(given: str) -> str:
    """The identity folder of the demo server whose folder is *given*
    (core/demo_folder.find - an existing demo's alone), its settings found
    as it finds them."""
    from .core import demo_folder as demo
    if not demo.available():
        raise CtlError(f"No demo server here: {demo.NOT_HERE}.")
    try:
        demo.point(demo.find(given))
    except (demo.DemoError, OSError) as e:
        raise CtlError(f"No demo server there: {e}") from None
    return settings_folder()


def read_credential(folder: str) -> Credential:
    """The credential in *folder*, every field checked - CtlError for none
    (the server's API does not run here) or one that does not read."""
    from .services.server_api import LOCAL_FILE
    try:
        raw = server_identity.read_private(os.path.join(folder, LOCAL_FILE), 4096)
        cert = server_identity.read_private(os.path.join(folder, server_identity.CERT_FILE))
    except server_identity.IdentityError as e:
        raise CtlError(f"The server's credential cannot be read: {e}") from None
    if raw is None or cert is None:
        raise CtlError("The server's API does not run on this computer for this user: start "
                       "dopeiptv --server, or turn server mode on in the app (Settings > Home "
                       "server).")
    try:
        doc = safe_json.loads(raw.decode("utf-8"))
        pem = cert.decode("ascii")
        ssl.PEM_cert_to_DER_cert(pem)
    except (ValueError, UnicodeDecodeError):
        raise CtlError("The server's credential does not read - start the server again.") from None
    if not isinstance(doc, dict):
        raise CtlError("The server's credential does not read - start the server again.")
    port, sid, pin, token = doc.get("port"), doc.get("server"), doc.get("pin"), doc.get("token")
    if not (type(port) is int and 1 <= port <= 65535 and isinstance(sid, str)
            and _SID.fullmatch(sid) and isinstance(pin, str) and _PIN.fullmatch(pin)
            and isinstance(token, str) and _TOKEN.fullmatch(token)):
        raise CtlError("The server's credential does not read - start the server again.")
    try:
        pin_raw = base64.b64decode(pin[len("sha256/"):], validate=True)
    except (binascii.Error, ValueError):
        raise CtlError("The server's credential does not read - start the server again.") from None
    return Credential(port, sid, pin_raw, pem, token)


class _Connection(http.client.HTTPSConnection):
    """The server on this computer, by loopback: its certificate and name
    checked, then its key's pin."""

    def __init__(self, cred: Credential) -> None:
        self._tls = server_identity.client_context(cred.cert_pem)
        super().__init__("127.0.0.1", cred.port, timeout=TIMEOUT, context=self._tls)
        self._cred = cred

    def connect(self) -> None:
        sock = socket.create_connection(("127.0.0.1", self._cred.port), self.timeout)
        try:
            tls = self._tls.wrap_socket(sock, server_hostname=server_identity.server_name(
                self._cred.sid))
        except BaseException:
            sock.close()
            raise
        if not server_identity.pinned(tls, self._cred.pin):
            tls.close()
            raise ssl.SSLError("the server shows another key")
        self.sock = tls


def call(cred: Credential, method: str, path: str, body: Any = None) -> tuple[int, Any]:
    """One request to the API: (its status, its answer as JSON or None).
    CtlError when the server cannot be asked."""
    conn = _Connection(cred)
    headers = {"Authorization": f"Bearer {cred.token}", "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    try:
        conn.request(method, path, body=data, headers=headers)
        r = conn.getresponse()
        raw = r.read(ANSWER_MAX + 1)
        status = r.status
    except ssl.SSLCertVerificationError:
        raise CtlError("Something on the server's port shows another certificate than the "
                       "server's own - not asked.") from None
    except ssl.SSLError as e:
        raise CtlError(f"The server's connection failed ({e.reason or e}) - not asked.") from None
    except (ConnectionRefusedError, socket.timeout, TimeoutError):
        raise CtlError(f"The server does not answer on port {cred.port} - is it running?") from None
    except (OSError, http.client.HTTPException) as e:
        raise CtlError(f"The server could not be asked ({type(e).__name__}).") from None
    finally:
        conn.close()
    if len(raw) > ANSWER_MAX:
        raise CtlError("The server's answer is larger than any is.")
    if not raw:
        return status, None
    try:
        return status, safe_json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise CtlError("The server's answer does not read.") from None


def _ok(status: int, answer: Any, *expected: int) -> Any:
    if status in expected:
        return answer
    err = answer.get("error") if isinstance(answer, dict) else None
    message = err.get("message") if isinstance(err, dict) else None
    raise CtlError(f"The server said no ({status}): {message or 'no reason given'}", 1)


# -- what it prints --------------------------------------------------------------------------

def _plain(value: Any) -> str:
    from .terminal import printable
    return printable("" if value is None else value)


def _size(n: Any) -> str:
    f = num.number(n, None, lo=0, hi=1e18)
    if f is None:
        return "?"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if f < 1000 or unit == "TB":
            return f"{f:.1f} {unit}" if unit != "B" else f"{int(f)} B"
        f /= 1000
    return "?"


def _span(seconds: Any) -> str:
    s = num.whole(seconds, None, lo=0, hi=10 ** 10)
    if s is None:
        return "?"
    h, m = divmod(s // 60, 60)
    return f"{h} h {m} min" if h else f"{m} min"


def _when(t: Any) -> str:
    try:
        return datetime.fromtimestamp(int(t)).strftime("%a %H:%M")
    except (TypeError, ValueError, OverflowError, OSError):
        return "?"


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _rows(value: Any) -> list[dict[str, Any]]:
    """The objects of a list in an answer, at most 1000; [] for no list."""
    return [r for r in value[:1000] if isinstance(r, dict)] if isinstance(value, list) else []


def show_status(st: Any, out: IO[str]) -> None:
    if not isinstance(st, dict):
        raise CtlError("The server's answer does not read.")
    srv = _dict(st.get("server"))
    tuners = _dict(st.get("tuners"))
    out.write(f"{_plain(srv.get('name'))} - up {_span(srv.get('uptime'))} "
              f"(server {_plain(str(srv.get('id') or '')[:8])})\n")
    out.write(f"Tuners: {_plain(tuners.get('in_use'))} of {_plain(tuners.get('total'))} in use\n")
    for s in _rows(tuners.get("sources")):
        out.write(f"  {_plain(s.get('source'))}: {_plain(s.get('in_use'))} of "
                  f"{_plain(s.get('limit'))}\n")
    if "channels" in st:
        chans = _rows(st.get("channels"))
        out.write("Watching now:" + ("" if chans else " nothing") + "\n")
        for c in chans:
            if c.get("private"):
                out.write("  (private)\n")
                continue
            n = c.get("viewers") if type(c.get("viewers")) is int else 0
            out.write(f"  {_plain(c.get('name'))} ({_plain(c.get('source'))}) - {n} "
                      f"viewer{'' if n == 1 else 's'}, {_span(c.get('since'))}\n")
    recs = st.get("recordings")
    if isinstance(recs, dict):
        for head, given in (("Recording now", recs.get("now")), ("Next", recs.get("next"))):
            rows = _rows(given)
            if not rows:
                continue
            out.write(f"{head}:\n")
            for r in rows:
                title = "(private)" if r.get("private") else _plain(r.get("title") or r.get("channel"))
                state = r.get("state")
                tail = "recording" if state == "recording" else \
                    "waiting for room" if state == "held" else _when(r.get("start"))
                out.write(f"  {title} - {_plain(tail)}\n")
        more = recs.get("more")
        if type(more) is int and 0 < more < 10 ** 9:
            out.write(f"  and {more} more\n")
    disk = _dict(st.get("disk")).get("recordings")
    if isinstance(disk, dict):
        out.write(f"Recordings: {_size(disk.get('free'))} free of {_size(disk.get('total'))}\n")


def show_devices(page: Any, out: IO[str]) -> None:
    items = page.get("items") if isinstance(page, dict) else None
    if not isinstance(items, list):
        raise CtlError("The server's answer does not read.")
    if not items:
        out.write("No paired devices - pair one with: dopeiptvctl pair new\n")
        return
    rows = [("ID", "NAME", "KIND", "MAY", "KIDS", "LAST SEEN")]
    for d in _rows(items):
        scopes: list[Any] = d["scopes"] if isinstance(d.get("scopes"), list) else []
        if d.get("download") is True:
            scopes = [*scopes[:7], "download"]
        rows.append((_plain(d.get("id")), _plain(d.get("name")), _plain(d.get("kind")),
                     _plain(",".join(str(s) for s in scopes[:8])),
                     "yes" if d.get("kids") is True else "no", _plain(d.get("seen") or "-")))
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    for r in rows:
        out.write("  ".join(v.ljust(w) for v, w in zip(r, widths, strict=True)).rstrip() + "\n")


def show_pairing(made: Any, cred: Credential, out: IO[str], profile: str = "") -> None:
    if not isinstance(made, dict) or not isinstance(made.get("code"), str):
        raise CtlError("The server's answer does not read.")
    from .core.remote_api import lan_addresses
    given: list[Any] = made["scopes"] if isinstance(made.get("scopes"), list) else []
    scopes = ", ".join(str(s) for s in given[:8])
    out.write(f"Pairing code: {_plain(made['code'])}\n")
    out.write(f"Type it on the device within 10 minutes (until {_when(made.get('expires'))}); "
              "it works once.\n")
    kids = " - a child's device" if made.get("kids") is True else ""
    if kids and profile:
        kids += f", the kids profile {_plain(profile)}'s"
    out.write(f"It may: {_plain(scopes)}{kids}\n")
    if "control" in given:
        out.write("It may change the channel this computer's window plays (--no-control "
                  "leaves that out; dopeiptvctl devices control <ID> off takes it away).\n")
    if made.get("away") is True:
        out.write("Reach from away turns on when the device pairs: the server then answers "
                  "paired devices on the internet.\n")
    where = ", ".join(f"{a}:{cred.port}" for a in lan_addresses()) or f"this computer, port {cred.port}"
    out.write(f"The server: {where}\n")
    out.write(f"Its key: {server_identity.pin_text(cred.pin)}\n")
    show_qr(made, cred, out)


def colours(out: IO[str]) -> bool:
    """Whether the terminal is told to draw the QR dark on light: only on a
    terminal (*out* a tty: never into a file or a pipe), and not with
    NO_COLOR, a dumb terminal or Windows' console (which may show the codes
    as text) - the QR's light modules drawn as the terminal's own light
    text instead."""
    try:
        tty = bool(out.isatty())
    except (AttributeError, ValueError, OSError):
        tty = False
    return tty and not (os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb"
                        or os.name == "nt")


def qr_lines(text: str, colour: bool) -> list[str]:
    """*text* as a QR code in the terminal (core/qr.py, half blocks):
    black on white where it may say so (*colour*), else its light modules
    in the terminal's own light text."""
    from .core import qr
    code = qr.encode(text, "M")
    if colour:
        return [f"\x1b[30;47m{line}\x1b[0m" for line in code.blocks(ink_dark=True)]
    return code.blocks(ink_dark=False)


def show_qr(made: dict[str, Any], cred: Credential, out: IO[str]) -> None:
    """The pairing QR (docs/design/server-api.md 7.3) under the code - only
    one that reads back to this very server, key and code; a word on why
    there is none."""
    from .core import server_pair as sp
    text = made.get("qr")
    got = sp.read_qr(text) if isinstance(text, str) else None
    if got is None or got.sid != cred.sid or got.pin != cred.pin \
            or sp.together.parse_code(str(made.get("code") or "")) != got.code:
        out.write("No QR: this computer has no address at home a device could reach - type "
                  "its address and the code on the device.\n")
        return
    assert isinstance(text, str)
    out.write("Or scan this with the dopeIPTV app on the device - the code, the server's key "
              "and its addresses are in it:\n")
    for line in qr_lines(text, colours(out)):
        out.write(line + "\n")


# -- the command -----------------------------------------------------------------------------

def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="dopeiptvctl",
                                description="The dopeIPTV home server's API, on its own computer.")
    p.add_argument("--json", action="store_true", help="print the API's own answer")
    p.add_argument("--demo-folder", metavar="DIR",
                   help="a demo server's folder (dopeiptv --server --demo says it)")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="tuners, what is watched, recordings, the disk")
    dev = sub.add_parser("devices", help="the paired devices; revoke one, or say whether it "
                                         "may change this computer's channel, "
                                         "record on the server, see its recordings or "
                                         "keep files")
    dev.add_argument("action", nargs="?", choices=("list", "revoke", "control", "record",
                                                     "recordings", "download"),
                     default="list")
    dev.add_argument("id", nargs="?", help="the device to revoke, or to set control, record, "
                                           "recordings or download for")
    dev.add_argument("onoff", nargs="?", choices=("on", "off"),
                     help="control: whether it may change this computer's channel; "
                          "record: whether it may schedule recordings on the server; "
                          "recordings: whether it may see and play the server's recordings; "
                          "download: whether its app may keep files to play without the server")
    pair = sub.add_parser("pair", help="a code to pair a device with")
    pair.add_argument("action", choices=("new",))
    pair.add_argument("--scope", choices=("watch", "record", "admin"), default="watch")
    pair.add_argument("--kids", action="store_true", help="a child's device: watch alone, "
                                                          "nothing for adults, no recordings")
    pair.add_argument("--profile", metavar="NAME",
                      help="the kids profile a child's device belongs to (its name)")
    pair.add_argument("--away", action="store_true",
                      help="also from away: reach from away turns on once the device pairs")
    pair.add_argument("--no-control", action="store_true",
                      help="the device may not change the channel this computer's window "
                           "plays (a child's device never may)")
    pair.add_argument("--recordings", action="store_true",
                      help="the device may see and play the server's recordings (one that "
                           "records or runs the server always may; a child's device never)")
    sub.add_parser("page", help="allow a browser that asks to open the server's page")
    web = sub.add_parser("web", help="allow a browser that asks to watch in the web player")
    web.add_argument("--profile", metavar="NAME",
                     help="for a child: the kids profile the browser watches as (its name)")
    xt = sub.add_parser("xtream", help="logins for IPTV apps that take an Xtream login")
    xt.add_argument("action", nargs="?", choices=("list", "new", "revoke"), default="list")
    xt.add_argument("arg", nargs="?", metavar="NAME|ID",
                    help="new: the player's name; revoke: the login's ID")
    xt.add_argument("--kids", action="store_true", help="a child's player: nothing for adults")
    xt.add_argument("--profile", metavar="NAME",
                    help="the kids profile a child's player belongs to (its name)")
    me = sub.add_parser("metrics", help="tokens for Prometheus' /metrics")
    me.add_argument("action", nargs="?", choices=("list", "new", "revoke"), default="list")
    me.add_argument("arg", nargs="?", metavar="NAME|ID",
                    help="new: its name; revoke: the token's ID")
    sub.add_parser("events", help="follow the server's events (Ctrl+C to stop)")
    return p


def _kids_profile(cred: Credential, given: str) -> tuple[str, str]:
    """(id, name) of the household's kids profile *given* names - by its
    name, any case, or its id. CtlError naming them for none or another."""
    page = _ok(*call(cred, "GET", "/api/v1/profiles"), 200)
    items = [p for p in _rows(_dict(page).get("items"))
             if isinstance(p.get("id"), str) and isinstance(p.get("name"), str)]
    names = ", ".join(_plain(p["name"]) for p in items)
    if not items:
        raise CtlError("A child's device belongs to a kids profile, and the household has none "
                       "yet: make one in dopeIPTV under Settings > Profiles.")
    if not given:
        raise CtlError(f"A child's device belongs to a kids profile: name it with --profile "
                       f"({names}).")
    want = given.strip().casefold()
    found = [p for p in items if p["id"] == given or p["name"].casefold() == want]
    if len(found) != 1:
        raise CtlError(f"No kids profile is called {_plain(given)} - the household's: {names}.")
    return found[0]["id"], found[0]["name"]


def run(args: argparse.Namespace, cred: Credential, out: IO[str],
        inp: IO[str] | None = None) -> int:
    if args.command == "status":
        st = _ok(*call(cred, "GET", "/api/v1/status"), 200)
        if args.json:
            out.write(json.dumps(st, indent=2) + "\n")
        else:
            show_status(st, out)
    elif args.command == "devices" and args.action in ("control", "record", "recordings", "download"):
        if not args.id or not re.fullmatch(r"d_[0-9a-f]{16}", args.id) or not args.onoff:
            raise CtlError("Name the device by its ID and say on or off: "
                           f"dopeiptvctl devices {args.action} <ID> on")
        on = args.onoff == "on"
        got = _ok(*call(cred, "PATCH", f"/api/v1/devices/{args.id}", {args.action: on}), 200)
        if args.json:
            out.write(json.dumps(got, indent=2) + "\n")
        else:
            out.write(f"{args.id} {'may' if on else 'may not'} "
                      + ("record on the server" if args.action == "record" else
                         "see the server's recordings" if args.action == "recordings" else
                         "keep files to play without the server" if args.action == "download" else
                         "change this computer's channel") + " now.\n")
    elif args.command == "devices" and args.action == "revoke":
        if not args.id or not re.fullmatch(r"d_[0-9a-f]{16}", args.id):
            raise CtlError("Name the device to revoke by its ID (dopeiptvctl devices).")
        _ok(*call(cred, "DELETE", f"/api/v1/devices/{args.id}"), 204)
        out.write(f"Revoked {args.id}: its token opens nothing from now on.\n")
    elif args.command == "devices":
        items: list[Any] = []
        cursor: Any = ""
        for _ in range(20):
            page = _ok(*call(cred, "GET", "/api/v1/devices?limit=500"
                                           + (f"&cursor={cursor}" if cursor else "")), 200)
            if not isinstance(page, dict):
                break
            items += [d for d in page.get("items") or [] if isinstance(d, dict)]
            cursor = page.get("next")
            if not isinstance(cursor, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", cursor):
                break
        doc = {"items": items}
        if args.json:
            out.write(json.dumps(doc, indent=2) + "\n")
        else:
            show_devices(doc, out)
    elif args.command == "pair":
        kids = bool(args.kids or args.profile)
        scopes = ["watch" if kids else args.scope]
        if not kids and not args.no_control:
            scopes.append("control")    # ticked by default, as on the server's page
        if not kids and args.recordings and args.scope == "watch":
            scopes.append("recordings")
        body: dict[str, Any] = {"scopes": scopes, "kids": kids}
        if args.away:
            body["away"] = True
        name = ""
        if kids:
            body["profile"], name = _kids_profile(cred, args.profile or "")
        made = _ok(*call(cred, "POST", "/api/v1/pairings", body), 201)
        if args.json:
            out.write(json.dumps(made, indent=2) + "\n")
        else:
            show_pairing(made, cred, out, name)
    elif args.command == "page":
        if args.json:
            out.write(json.dumps(_ok(*call(cred, "GET", "/api/v1/page_requests"), 200),
                                 indent=2) + "\n")
        else:
            return run_page(cred, out, inp)
    elif args.command == "web":
        if args.json:
            out.write(json.dumps(_ok(*call(cred, "GET", "/api/v1/web_requests"), 200),
                                 indent=2) + "\n")
        else:
            kid = _kids_profile(cred, args.profile) if args.profile else None
            return run_web(cred, out, inp, kid)
    elif args.command in ("xtream", "metrics"):
        return run_logins(args, cred, out)
    elif args.command == "events":
        return follow_events(cred, out, args.json)
    return 0


# -- logins made, not paired: Xtream players and Prometheus ------------------------------------

_ID = re.compile(r"d_[0-9a-f]{16}")


def _all_devices(cred: Credential) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    cursor: Any = ""
    for _ in range(20):
        page = _ok(*call(cred, "GET", "/api/v1/devices?limit=500"
                                       + (f"&cursor={cursor}" if cursor else "")), 200)
        if not isinstance(page, dict):
            break
        items += _rows(page.get("items"))
        cursor = page.get("next")
        if not isinstance(cursor, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", cursor):
            break
    return items


def run_logins(args: argparse.Namespace, cred: Credential, out: IO[str]) -> int:
    """``xtream`` and ``metrics``: their logins listed, one made - its secret
    printed this once -, one revoked by its ID."""
    kind = args.command
    what = "Xtream login" if kind == "xtream" else "metrics token"
    if args.action == "list":
        rows = [d for d in _all_devices(cred) if d.get("kind") == kind]
        if args.json:
            out.write(json.dumps({"items": rows}, indent=2) + "\n")
            return 0
        if not rows:
            out.write(f"No {what}s - make one with: dopeiptvctl {kind} new NAME\n")
            return 0
        show_devices({"items": rows}, out)
        return 0
    if args.action == "revoke":
        did = args.arg or ""
        if not _ID.fullmatch(did):
            raise CtlError(f"Name the {what} to revoke by its ID (dopeiptvctl {kind}).")
        if not any(d.get("id") == did and d.get("kind") == kind for d in _all_devices(cred)):
            raise CtlError(f"No {what} has the ID {did} (dopeiptvctl {kind}).", 1)
        _ok(*call(cred, "DELETE", f"/api/v1/devices/{did}"), 204)
        out.write(f"Revoked {did}: it opens nothing from now on.\n")
        return 0
    body: dict[str, Any] = {"kind": kind, "name": args.arg or ""}
    name = ""
    if kind == "xtream" and (getattr(args, "kids", False) or getattr(args, "profile", None)):
        body["kids"] = True
        body["profile"], name = _kids_profile(cred, args.profile or "")
    made = _ok(*call(cred, "POST", "/api/v1/devices", body), 201)
    if args.json:
        out.write(json.dumps(made, indent=2) + "\n")
        return 0
    show_login(made, kind, out, name)
    return 0


def show_login(made: Any, kind: str, out: IO[str], profile: str = "") -> None:
    if not isinstance(made, dict):
        raise CtlError("The server's answer does not read.")
    from .core.remote_api import lan_addresses
    dev = _dict(made.get("device"))
    port = made.get("port") if type(made.get("port")) is int else 3675
    hosts = lan_addresses() or ["<this computer's address>"]
    if kind == "xtream":
        user, password = made.get("username"), made.get("password")
        if not (isinstance(user, str) and isinstance(password, str)):
            raise CtlError("The server's answer does not read.")
        out.write(f"Xtream login for {_plain(dev.get('name'))} ({_plain(dev.get('id'))}):\n")
        out.write(f"  Server:    http://{_plain(hosts[0])}:{port}\n")
        out.write(f"  User name: {_plain(user)}\n")
        out.write(f"  Password:  {_plain(password)}\n")
        if profile:
            out.write(f"A child's player - the kids profile {_plain(profile)}'s.\n")
        out.write("Shown this once - type it into the player now. It watches the channels, "
                  "films and series the server serves and nothing more, from the home network "
                  "alone; it crosses the network as plain "
                  "http, readable by whoever reads your home network's traffic.\n")
        if made.get("on") is not True:
            out.write("The Xtream output is off: turn it on on the server's page (Settings), or "
                      "in dopeIPTV under Settings > Nerd > Remote and automation.\n")
        return
    token = made.get("token")
    if not isinstance(token, str):
        raise CtlError("The server's answer does not read.")
    out.write(f"Metrics token for {_plain(dev.get('name'))} ({_plain(dev.get('id'))}):\n")
    out.write(f"  {_plain(token)}\n")
    out.write(f"Prometheus reads http://{_plain(hosts[0])}:{port}/metrics with it, in "
              "Authorization: Bearer (authorization: credentials: in its scrape config).\n")
    out.write("Shown this once. It opens the counts alone - no title, channel or device.\n")
    if made.get("on") is not True:
        out.write("The metrics are off: turn them on on the server's page (Settings), or in "
                  "dopeIPTV under Settings > Nerd > Remote and automation.\n")


# -- the event stream --------------------------------------------------------------------------

#: A line of the event stream, read no further than this.
EVENT_LINE_MAX = 64 * 1024


def follow_events(cred: Credential, out: IO[str], as_json: bool = False) -> int:
    """``events``: the server's event stream (services/server_events.py)
    followed until it ends or Ctrl+C - each event a line: its time and
    kind and what it says, printable; ``--json`` the event as a JSON line."""
    conn = _Connection(cred)
    try:
        conn.request("GET", "/api/v1/events", headers={
            "Authorization": f"Bearer {cred.token}", "Accept": "text/event-stream"})
        r = conn.getresponse()
        if r.status != 200:
            raw = r.read(ANSWER_MAX)
            try:
                answer = safe_json.loads(raw.decode("utf-8")) if raw else None
            except (ValueError, UnicodeDecodeError):
                answer = None
            _ok(r.status, answer, 200)
        out.write("Following the server's events (Ctrl+C to stop)...\n")
        out.flush()
        kind, data, eid = "", "", ""
        while True:
            line = r.readline(EVENT_LINE_MAX + 1)
            if not line:
                break
            text = line.decode("utf-8", "replace").rstrip("\r\n")
            if text == "":
                if kind and data:
                    _show_event(out, eid, kind, data, as_json)
                kind, data = "", ""
            elif text.startswith(":"):
                continue
            elif text.startswith("event: "):
                kind = text[7:71]
            elif text.startswith("data: "):
                data = text[6:EVENT_LINE_MAX]
            elif text.startswith("id: "):
                eid = text[4:48]
    except ssl.SSLError as e:
        raise CtlError(f"The server's connection failed ({e.reason or e}).") from None
    except (socket.timeout, TimeoutError):
        raise CtlError("The server stopped sending.") from None
    except ConnectionRefusedError:
        raise CtlError(f"The server does not answer on port {cred.port} - is it running?") from None
    except (OSError, http.client.HTTPException) as e:
        raise CtlError(f"The server could not be asked ({type(e).__name__}).") from None
    finally:
        conn.close()
    out.write("The server ended the stream.\n")
    return 0


def _show_event(out: IO[str], eid: str, kind: str, data: str, as_json: bool) -> None:
    try:
        what = safe_json.loads(data)
    except ValueError:
        return
    if not isinstance(what, dict):
        return
    if as_json:
        out.write(json.dumps({"id": eid, "event": kind, "data": what}, ensure_ascii=False) + "\n")
        out.flush()
        return
    t = num.whole(what.get("at"), None, lo=0, hi=10 ** 11)
    when = datetime.fromtimestamp(t).strftime("%H:%M:%S") if t is not None else "--:--:--"
    shown = ", ".join(f"{_plain(k)}={_plain(v)}" for k, v in list(what.items())[:12]
                      if k != "at" and not isinstance(v, (dict, list)))
    dev = what.get("device")
    if isinstance(dev, dict):
        shown = f"device={_plain(dev.get('name'))} ({_plain(dev.get('kind'))})" + \
            (", " + shown if shown else "")
    out.write(f"{when}  {_plain(kind)}  {shown}\n")
    out.flush()


_CODE = re.compile(r"[23456789ABCDEFGHJKMNPQRSTUVWXYZ]{4,6}")
_PAGE = re.compile(r"http://[0-9A-Fa-f.:\[\]]{3,47}:[0-9]{1,5}/")
#: How long ``page`` waits for a browser to ask, and how often it looks.
PAGE_WAIT_S = 120.0
PAGE_LOOK_S = 1.0


def page_requests(doc: Any) -> list[tuple[str, str]]:
    """(code, address) of each browser an answer says waits - only a code
    of the page's own form, at most 8, the address printable."""
    out = []
    for r in _rows(_dict(doc).get("items"))[:8]:
        code, who = r.get("code"), r.get("from")
        if isinstance(code, str) and _CODE.fullmatch(code):
            out.append((code, _plain(who[:64]) if isinstance(who, str) else "?"))
    return out


def page_addresses(doc: Any) -> list[str]:
    given = _dict(doc).get("page")
    return [x for x in (given[:8] if isinstance(given, list) else [])
            if isinstance(x, str) and _PAGE.fullmatch(x)]


def run_page(cred: Credential, out: IO[str], inp: IO[str] | None,
             clock: Any = None, sleep: Any = None) -> int:
    """``dopeiptvctl page``: the browsers waiting to open the server's page,
    each asked about here - allowed only on y (No by default, and when no
    answer can be read). With none waiting, the page's address, and a wait
    for one to ask (PAGE_WAIT_S)."""
    import time
    clock, sleep = clock or time.monotonic, sleep or time.sleep
    doc = _ok(*call(cred, "GET", "/api/v1/page_requests"), 200)
    waiting = page_requests(doc)
    if not waiting:
        out.write("No browser waits to be allowed. Open the server's page in a browser on the "
                  "home network - it shows a code:\n")
        for where in page_addresses(doc):
            out.write(f"  {where}\n")
        out.write("Waiting for it for 2 minutes (Ctrl+C to stop)...\n")
        out.flush()
        end = clock() + PAGE_WAIT_S
        while not waiting and clock() < end:
            sleep(PAGE_LOOK_S)
            waiting = page_requests(_ok(*call(cred, "GET", "/api/v1/page_requests"), 200))
        if not waiting:
            raise CtlError("No browser asked within 2 minutes.", 1)
    for code, who in waiting:
        where = "localhost (127.0.0.1)" if who in ("127.0.0.1", "::1") else who
        out.write(f"Allow the browser at {where} that shows {code}? [y/N] ")
        out.flush()
        try:
            line = inp.readline(64) if inp is not None else ""
        except (OSError, ValueError):
            line = ""
        allow = str(line).strip().lower() in ("y", "yes")
        status, answer = call(cred, "POST", "/api/v1/page_requests",
                              {"code": code, "allow": allow})
        if status == 404:
            out.write("Its code ran out meanwhile - nothing allowed.\n")
            continue
        _ok(status, answer, 200)
        out.write("Allowed: that browser opens the server's page now.\n" if allow
                  else "Denied: that browser opens nothing.\n")
    return 0


_WEB = re.compile(r"http://[0-9A-Fa-f.:\[\]]{3,47}:[0-9]{1,5}/web/")
#: What a browser says it is, as the server names it (services/web_asks.
#: browser_label): its own list's words alone.
_LABEL = re.compile(r"[A-Za-z0-9 .\u00b7-]{1,40}")


def web_requests(doc: Any) -> list[tuple[str, str, str]]:
    """(code, address, what it says it is) of each browser an answer says
    asks to watch - only a code of the page's own form, at most 8, the
    address printable, a label of the server's own form or none."""
    out = []
    for r in _rows(_dict(doc).get("items"))[:8]:
        code, who, said = r.get("code"), r.get("from"), r.get("browser")
        if isinstance(code, str) and _CODE.fullmatch(code):
            label = said if isinstance(said, str) and _LABEL.fullmatch(said) else ""
            out.append((code, _plain(who[:64]) if isinstance(who, str) else "?", label))
    return out


def run_web(cred: Credential, out: IO[str], inp: IO[str] | None,
            kid: tuple[str, str] | None = None, clock: Any = None, sleep: Any = None) -> int:
    """``dopeiptvctl web``: the browsers asking to watch in the web player,
    each asked about here - allowed only on y (No by default, and when no
    answer can be read); *kid* (id, name): allowed for that kids profile.
    With none waiting, the web player's address, and a wait for one to ask
    (PAGE_WAIT_S)."""
    import time
    clock, sleep = clock or time.monotonic, sleep or time.sleep
    doc = _ok(*call(cred, "GET", "/api/v1/web_requests"), 200)
    waiting = web_requests(doc)
    if not waiting:
        given = _dict(doc).get("web")
        where = [x for x in (given[:8] if isinstance(given, list) else [])
                 if isinstance(x, str) and _WEB.fullmatch(x)]
        if not where:
            raise CtlError("The web player is off: turn it on among the server's outputs "
                           "first.", 1)
        out.write("No browser asks to watch. Open the web player in a browser on the home "
                  "network and choose Ask to watch - it shows a code:\n")
        for w in where:
            out.write(f"  {w}\n")
        out.write("Waiting for it for 2 minutes (Ctrl+C to stop)...\n")
        out.flush()
        end = clock() + PAGE_WAIT_S
        while not waiting and clock() < end:
            sleep(PAGE_LOOK_S)
            waiting = web_requests(_ok(*call(cred, "GET", "/api/v1/web_requests"), 200))
        if not waiting:
            raise CtlError("No browser asked within 2 minutes.", 1)
    for code, who, said in waiting:
        where_ = "localhost (127.0.0.1)" if who in ("127.0.0.1", "::1") else who
        says = f" - it says it is {said}, which any browser can say" if said else ""
        whom = f" for {_plain(kid[1])}" if kid else ""
        out.write(f"Allow the browser at {where_} that shows {code} to watch{whom}{says}? "
                  "[y/N] ")
        out.flush()
        try:
            line = inp.readline(64) if inp is not None else ""
        except (OSError, ValueError):
            line = ""
        allow = str(line).strip().lower() in ("y", "yes")
        body: dict[str, Any] = {"code": code, "allow": allow}
        if allow and kid:
            body["profile"] = kid[0]
        status, answer = call(cred, "POST", "/api/v1/web_requests", body)
        if status == 404:
            out.write("Its code ran out meanwhile - nothing allowed.\n")
            continue
        _ok(status, answer, 200)
        if not allow:
            out.write("Denied: that browser opens nothing.\n")
        elif kid:
            out.write(f"Allowed: that browser watches now, as {_plain(kid[1])}.\n")
        else:
            out.write("Allowed: that browser watches now.\n")
    return 0


def main(argv: list[str] | None = None, folder: str | None = None,
         out: IO[str] | None = None, err: IO[str] | None = None,
         inp: IO[str] | None = None) -> int:
    out = out or sys.stdout or open(os.devnull, "w")
    err = err or sys.stderr or out
    inp = inp if inp is not None else sys.stdin
    args = _parser().parse_args(sys.argv[1:] if argv is None else argv)
    try:
        if folder is None and args.demo_folder:
            folder = demo_folder(args.demo_folder)
        where = folder or settings_folder()
        return run(args, read_credential(where), out, inp)
    except KeyboardInterrupt:
        out.write("\n")
        return 130
    except CtlError as e:
        err.write(f"dopeiptvctl: {e}\n")
        return e.status
    except server_identity.IdentityError as e:
        err.write(f"dopeiptvctl: the server's folder cannot be found ({e})\n")
        return 2


if __name__ == "__main__":
    # ``python3 -m dopeiptv.ctl ...`` from a checkout, as the installed
    # dopeiptvctl and ``dopeiptv --ctl`` run it.
    sys.exit(main())
