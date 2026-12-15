"""Fuzzing what the home server's wake-up reads (tests/fuzz_util.py;
core/server_wake.py): a neighbour table as each system prints it - Linux's
/proc/net/arp, macOS's and Windows' arp - and what was kept of it in the
settings. Each gives one usable network card's address or None, never
another exception, a hang or time that grows faster than its input."""
from __future__ import annotations

import json
import random

from dopeiptv.core import server_link as sl
from dopeiptv.core import server_wake as sw
from tests import fuzz_util as fz

IP = "192.168.1.20"
LINUX = ("IP address       HW type     Flags       HW address            Mask     Device\n"
         "192.168.1.20     0x1         0x2         00:11:22:33:44:55     *        eth0\n")
MACOS = "? (192.168.1.20) at 0:11:22:33:44:55 on en0 ifscope [ethernet]\n"
WINDOWS = ("Interface: 192.168.1.10 --- 0xb\n"
           "  Internet Address      Physical Address      Type\n"
           "  192.168.1.20          00-11-22-33-44-55     dynamic\n")
TOKENS = ["192.168.1.20", "0x1", "0x2", "0x6", "00:11:22:33:44:55", "00-11-22-33-44-55",
          "ff:ff:ff:ff:ff:ff", "00:00:00:00:00:00", "(incomplete)", " at ", " on ", "(", ")",
          "eth0", "docker0", "bridge100", "dynamic", "static", "?", "*"]
SID = "a" * 32
KEPT = {"id": SID, "ip": IP, "mac": "00:11:22:33:44:55"}


class _Paired:
    sid = SID


class _Settings:
    def __init__(self, value: object) -> None:
        self.v = value

    def value(self, _key: str, default: object = None) -> object:
        return self.v if self.v is not None else default


def _card(got: object) -> None:
    assert got is None or (isinstance(got, bytes) and sw.usable(got))


def test_fuzz_a_neighbour_table_as_printed():
    def target(text: str) -> object:
        out = []
        for parse in (sw.parse_proc_arp, sw.parse_arp_bsd, sw.parse_arp_windows):
            got = parse(text, IP)
            _card(got)
            out.append(got)
        return out

    def make(rng: random.Random) -> str:
        return fz.mutate_text(rng, rng.choice([LINUX, MACOS, WINDOWS]), tokens=TOKENS)
    fz.fuzz("server-wake-tables", target, make, seeds=[LINUX, MACOS, WINDOWS, "", "\n" * 9000])


def test_fuzz_a_network_card_s_address():
    def target(text: str) -> object:
        got = (sw.parse_mac(text), sw.parse_mac(text, short=True))
        for mac in got:
            _card(mac)
            if mac is not None:
                assert sw.parse_mac(sw.mac_text(mac)) == mac
                assert len(sw.packet(mac)) == 102
        return got

    def make(rng: random.Random) -> str:
        return fz.mutate_text(rng, rng.choice(["00:11:22:33:44:55", "0:1:2:3:4:5",
                                               "00-11-22-33-44-55"]), tokens=TOKENS)
    fz.fuzz("server-wake-mac", target, make, seeds=["00:11:22:33:44:55", "", ":::::"])


def test_fuzz_what_was_kept_to_wake_it():
    def target(data: object) -> object:
        got = sw.read(_Settings(data), _Paired())
        if got is not None:
            assert got.sid == SID and sw.usable(got.mac)
            assert sw._ipv4(got.ip) is not None
            json.loads(sw.stored(got))
        return got

    def make(rng: random.Random) -> object:
        if rng.random() < 0.2:
            return fz.odd_value(rng)
        return fz.to_json(fz.mutate_json(rng, KEPT))
    fz.fuzz("server-wake-kept", target, make,
            seeds=[json.dumps(KEPT), "", "[]", "x" * 9000, fz.deep_json(random.Random(1))])
    assert sl.K_WAKE == "home_server_wake"


def test_a_long_table_is_read_in_linear_time():
    def run(text: str) -> object:
        return (sw.parse_proc_arp(text, IP), sw.parse_arp_bsd(text, IP),
                sw.parse_arp_windows(text, IP))

    def make(n: int) -> str:
        return "? (" + "9" * min(n, 200) + ") at " + "0:" * n + "\n" + \
            ("x" * 400 + " ") * (n // 40) + "\n" + (LINUX + MACOS + WINDOWS) * (n // 100)
    fz.linear(run, make, 4000)
