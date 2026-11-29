#!/usr/bin/env python3
"""Does a domain take e-mail? The waiting list's check (waitlist.py) that an
address can be written to, with nothing beyond the standard library (the
service has no DNS library): the system's resolver asked over UDP for the
domain's MX records - a null MX (RFC 7505, "." alone) says it takes none -,
and without any, for an address of its own (RFC 5321's implicit MX).

Only a definite answer turns an address away - the name does not exist, a
null MX, or neither an MX nor an address. A resolver that does not answer
in time, answers too long for one datagram, or in a way this cannot read
lets it through (None): the visitor is never refused for this server's
trouble.

What comes back is read as from outside: the answer must come from the
resolver asked, carry the question's id and the question itself, and is
read within its own length - a name's pointers followed a bounded number of
times, never past the message. Nothing here is logged: the domain is part
of somebody's address.
"""

from __future__ import annotations

import ipaddress
import secrets
import socket
import struct
import time

RESOLV_CONF = "/etc/resolv.conf"
#: The resolvers asked, in the order resolv.conf names them.
MOST_SERVERS = 2
#: All the asking together - a sign-up waits no longer than this.
TIMEOUT = 3.0
#: What one answer may be: EDNS is not asked for, so 512 is the most a
#: resolver sends over UDP; more is not read.
MOST_BYTES = 4096
#: Records read in one section, pointers followed in one name.
MOST_RECORDS = 64
MOST_JUMPS = 32

MX, A, AAAA, IN = 15, 1, 28, 1


def servers(path: str = RESOLV_CONF) -> list[str]:
    """The resolvers resolv.conf names - addresses only, the first
    MOST_SERVERS."""
    found: list[str] = []
    try:
        with open(path, encoding="ascii", errors="replace") as fh:
            lines = fh.read(65536).splitlines()
    except OSError:
        return found
    for line in lines:
        words = line.split()
        if len(words) >= 2 and words[0] == "nameserver":
            try:
                found.append(str(ipaddress.ip_address(words[1].split("%")[0])))
            except ValueError:
                continue
        if len(found) >= MOST_SERVERS:
            break
    return found


def question(qid: int, name: str, qtype: int) -> bytes:
    """A query for *name* (letters, digits, hyphens and dots; already in
    its ASCII form), recursion asked."""
    out = [struct.pack("!HHHHHH", qid, 0x0100, 1, 0, 0, 0)]
    for label in name.rstrip(".").split("."):
        raw = label.encode("ascii")
        if not 0 < len(raw) < 64:
            raise ValueError("label")
        out.append(bytes([len(raw)]) + raw)
    out.append(b"\x00" + struct.pack("!HH", qtype, IN))
    return b"".join(out)


def read_name(msg: bytes, at: int) -> tuple[str, int]:
    """The name at *at*, and where the record goes on after it. Pointers
    followed at most MOST_JUMPS times, never beyond the message; a name
    longer than 255 octets is no name. ValueError for anything else."""
    labels: list[str] = []
    end = -1
    jumps = 0
    size = 0
    while True:
        if at >= len(msg):
            raise ValueError("past the end")
        n = msg[at]
        if n == 0:
            if end < 0:
                end = at + 1
            return ".".join(labels), end
        if n & 0xC0 == 0xC0:
            if at + 1 >= len(msg):
                raise ValueError("past the end")
            jumps += 1
            if jumps > MOST_JUMPS:
                raise ValueError("pointers")
            if end < 0:
                end = at + 2
            at = ((n & 0x3F) << 8) | msg[at + 1]
            continue
        if n & 0xC0:
            raise ValueError("label kind")
        size += n + 1
        if size > 255 or at + 1 + n > len(msg):
            raise ValueError("too long")
        labels.append(msg[at + 1:at + 1 + n].decode("ascii", "replace"))
        at += 1 + n


def answer(msg: bytes, qid: int, name: str, qtype: int) -> tuple[str, list] | None:
    """What a resolver said: ("none", []) the name does not exist,
    ("ok", records) - each record's (type, data) of the question's type,
    an MX's data its exchange's name - or None for anything not a whole,
    readable answer to this very question."""
    try:
        if len(msg) < 12:
            return None
        rid, flags, qd, an, _ns, _ar = struct.unpack("!HHHHHH", msg[:12])
        if rid != qid or not flags & 0x8000 or qd != 1 or flags & 0x0200:
            return None                     # not ours, not an answer, or cut short
        asked, at = read_name(msg, 12)
        if at + 4 > len(msg):
            return None
        a_type, a_class = struct.unpack("!HH", msg[at:at + 4])
        if asked.lower() != name.rstrip(".").lower() or a_type != qtype or a_class != IN:
            return None
        at += 4
        code = flags & 0x000F
        if code == 3:
            return ("none", [])
        if code != 0:
            return None
        found: list = []
        for _ in range(min(an, MOST_RECORDS)):
            _owner, at = read_name(msg, at)
            if at + 10 > len(msg):
                return None
            r_type, r_class, _ttl, length = struct.unpack("!HHIH", msg[at:at + 10])
            at += 10
            if at + length > len(msg):
                return None
            if r_class == IN and r_type == qtype:
                if r_type == MX:
                    if length < 3:
                        return None
                    exchange, _ = read_name(msg, at + 2)
                    found.append((MX, exchange))
                else:
                    found.append((r_type, msg[at:at + length]))
            at += length
        return ("ok", found)
    except (ValueError, struct.error, IndexError):
        return None


def ask(name: str, qtype: int, until: float, where: list[str] | None = None) -> tuple[str, list] | None:
    """*name*'s records of *qtype* from the first resolver that answers
    before *until* (time.monotonic()), or None."""
    for server in (servers() if where is None else where):
        left = until - time.monotonic()
        if left <= 0:
            return None
        qid = secrets.randbits(16)
        try:
            packet = question(qid, name, qtype)
        except (ValueError, UnicodeError):
            return None
        family = socket.AF_INET6 if ":" in server else socket.AF_INET
        try:
            with socket.socket(family, socket.SOCK_DGRAM) as s:
                s.connect((server, 53))     # only the resolver's own answer is read
                s.send(packet)
                while True:
                    left = until - time.monotonic()
                    if left <= 0:
                        break
                    s.settimeout(min(left, TIMEOUT))
                    msg = s.recv(MOST_BYTES)
                    got = answer(msg, qid, name, qtype)
                    if got is not None:
                        return got
        except OSError:
            continue                        # this resolver did not answer: the next
    return None


def takes_mail(domain: str, timeout: float = TIMEOUT, where: list[str] | None = None) -> bool | None:
    """True when *domain* (its ASCII form) takes e-mail, False when the DNS
    says plainly it does not, None when that could not be found out."""
    until = time.monotonic() + timeout
    got = ask(domain, MX, until, where)
    if got is None:
        return None
    kind, records = got
    if kind == "none":
        return False
    hosts = [r[1] for r in records]
    if hosts:
        return any(h not in ("", ".") for h in hosts)
    # No MX: mail goes to the domain's own address, if it has one.
    unknown = False
    for qtype in (A, AAAA):
        got = ask(domain, qtype, until, where)
        if got is None:
            unknown = True
            continue
        if got[0] == "none":
            return False
        if got[1]:
            return True
    return None if unknown else False
