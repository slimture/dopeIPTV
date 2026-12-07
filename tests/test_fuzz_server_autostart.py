"""Fuzzing what Start with the computer reads back (tests/fuzz_util.py):
a systemd unit of our name (core/server_autostart.read_unit), a
LaunchAgent of our name (read_plist), a Run value of our name
(read_run_value, split_command_line) - each a file or value anyone with the
user's account, or another program, may have written - and what the
desktop's Background portal answers (services/background_portal.
read_response, _handle_of). Each says ours or not ours, with words of their
type and in proportion - never an exception, a hang or a RecursionError -
and our own entries read back as what they start."""
from __future__ import annotations

import plistlib
import random

from dopeiptv.core import server_autostart as sa
from dopeiptv.services import background_portal as bp
from tests import fuzz_util as fz

ARGV = ["/home/me/My Apps/50%off/dopeIPTV-1.7.0-x86_64.AppImage", "--server"]
UNIT = sa.unit_text(ARGV).encode()
PLIST = sa.plist_bytes(ARGV)
WIN = ["C:\\Program Files\\dopeIPTV\\dopeiptv.exe", "--server"]
RUN = sa.run_value(WIN)
RUN_CO = sa.run_value(["C:\\Python312\\pythonw.exe", "C:\\src\\dope IPTV\\dopeiptv.py", "--server"])


def _entry(e: sa.Entry, raw_len: int) -> None:
    assert isinstance(e, sa.Entry) and e.state in (sa.OURS, sa.NOT_OURS), e
    assert isinstance(e.argv, list) and all(isinstance(a, str) for a in e.argv)
    assert e.state == sa.OURS or e.argv == []
    assert sum(len(a) for a in e.argv) <= raw_len + 16


def test_our_own_entries_read_back_as_what_they_start():
    assert sa.read_unit(UNIT) == sa.Entry(sa.OURS, ARGV)
    assert sa.read_plist(PLIST) == sa.Entry(sa.OURS, ARGV)
    assert sa.read_run_value(RUN) == sa.Entry(sa.OURS, WIN)
    assert sa.read_run_value(RUN_CO).state == sa.OURS


def test_fuzz_a_unit_of_our_name():
    tokens = ["[Unit]", "[Service]", "[Install]", sa.UNIT_MARK, "ExecStart=", "\n", '"', "\\",
              "%%", "$$", "\\\"", " ", "\t", "\r\n", "X-dopeIPTV-Generated=false"]

    def target(data: bytes) -> object:
        got = sa.read_unit(data)
        _entry(got, len(data))
        return got

    def make(rng: random.Random) -> bytes:
        if rng.random() < 0.5:
            return fz.mutate_bytes(rng, UNIT, tokens=tokens)
        return fz.mutate_text(rng, UNIT.decode(), tokens=tokens).encode("utf-8", "surrogatepass")
    fz.fuzz("autostart-unit", target, make, allowed=(), seeds=[UNIT, b"", b"[Unit]\n" + sa.UNIT_MARK.encode()])
    fz.linear(sa.read_unit, lambda n: (b"[Unit]\n" + sa.UNIT_MARK.encode() + b"\n[Service]\nExecStart="
                                       + b'"a" ' * n), 1500)
    fz.linear(sa.read_unit, lambda n: b"[Unit]\n" * n, 1500)


def test_fuzz_a_launch_agent_of_our_name():
    vocab = ["key", "string", "array", "dict", "true", "false", "integer", "data", "date", "real"]
    tokens = [sa.LABEL, sa.PLIST_MARK, "<true/>", "<false/>", "<array>", "</array>", "<!ENTITY a 'b'>",
              "<!DOCTYPE plist [", "]>", "&a;"]

    def target(data: bytes) -> object:
        got = sa.read_plist(data)
        _entry(got, len(data))
        assert len(got.argv) <= 16
        return got

    def make(rng: random.Random) -> bytes:
        r = rng.random()
        if r < 0.4:
            return fz.mutate_xml(rng, PLIST, vocab=vocab)
        if r < 0.7:
            return fz.mutate_bytes(rng, PLIST, tokens=tokens)
        doc = fz.json_value(rng, {"Label": sa.LABEL, "ProgramArguments": ARGV, sa.PLIST_MARK: True})
        try:
            return plistlib.dumps(doc, fmt=plistlib.FMT_XML)
        except (TypeError, ValueError, OverflowError):
            return PLIST
    fz.fuzz("autostart-plist", target, make, seeds=[PLIST, b"", plistlib.dumps([])])
    fz.linear(sa.read_plist, lambda n: plistlib.dumps({"Label": sa.LABEL, sa.PLIST_MARK: True,
                                                       "ProgramArguments": ["a"] * n}), 200)


def test_fuzz_a_run_value_of_our_name():
    tokens = ['"', "\\", '\\"', "\\\\", " ", "\t", "--server", "dopeiptv.exe", "pythonw.exe",
              "dopeiptv.py", '""', "%", "C:\\"]

    def target(value: object) -> object:
        got = sa.read_run_value(value)
        _entry(got, len(value) if isinstance(value, str) else 0)
        if got.state == sa.OURS:
            assert got.argv[-1] == "--server" and len(got.argv) in (2, 3)
        words = sa.split_command_line(value) if isinstance(value, str) else None
        if words is not None:
            assert isinstance(words, list) and words and all(isinstance(w, str) for w in words)
            assert sum(len(w) for w in words) <= len(value)
        return got

    def make(rng: random.Random) -> object:
        r = rng.random()
        if r < 0.85:
            return fz.mutate_text(rng, rng.choice((RUN, RUN_CO)), tokens=tokens)
        return fz.odd_value(rng)
    fz.fuzz("autostart-run-value", target, make, seeds=[RUN, RUN_CO, "", None, 5, b"x"])
    fz.linear(sa.split_command_line, lambda n: "C:\\x.exe " + '\\\\\\"a ' * n, 400)
    fz.linear(sa.split_command_line, lambda n: 'C:\\x.exe "' + "\\" * n + '"', 400)


def test_fuzz_the_background_portal_s_answer():
    good = [0, {"background": True, "autostart": True}]

    def target(args: object) -> object:
        for wanted in (True, False):
            got = bp.read_response(args, wanted)
            assert isinstance(got, bp.Answer)
            assert got.outcome in (bp.ALLOWED, bp.REFUSED, bp.CANCELLED, bp.FAILED)
            assert got.on in (True, False, None) and len(got.detail) <= 40
            if wanted and got.outcome == bp.ALLOWED:
                assert got.on is True
            if not wanted and got.outcome == bp.ALLOWED:
                assert got.on in (True, False)
        path = bp._handle_of(args)
        assert isinstance(path, str) and len(path) <= 512
        assert path == "" or (path.startswith("/") and "//" not in path)
        return path

    def make(rng: random.Random) -> object:
        r = rng.random()
        if r < 0.5:
            return fz.json_value(rng, good)
        if r < 0.75:
            return fz.mutate_json(rng, good)
        return [fz.mutate_text(rng, "/org/freedesktop/portal/desktop/request/1_42/dopeiptv_ab")]
    fz.fuzz("background-portal-answer", target, make,
            seeds=[good, [1, {}], [2, {}], None, [], ["/org/freedesktop/portal/desktop/request/x/y"]])
