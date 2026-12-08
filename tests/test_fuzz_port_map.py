"""Fuzzing what a router sends back (tests/fuzz_util.py;
providers/port_map.py): a PCP answer, a NAT-PMP answer, an IGD's
description, a routing table as each system prints it, and what was kept in
the settings (core/remote_find.router_kept, port_map.Mapping.from_dict).
Each gives values of its form - or None - and never another exception, a
hang or a RecursionError."""
from __future__ import annotations

import ipaddress
import json
import random
import struct

from dopeiptv.core import remote_find
from dopeiptv.providers import dlna
from dopeiptv.providers import port_map as pm
from tests import fuzz_util as fz

NONCE = bytes(range(12))
PCP = struct.pack("!BBBBII", 2, 0x81, 0, 0, 7200, 1) + bytes(12) + NONCE + \
    struct.pack("!B3xHH", 6, 3676, 3676) + pm._ip16("81.2.69.160")
PMP = struct.pack("!BBHIHHI", 0, 130, 0, 1, 3676, 3676, 7200)
PMP_OUT = struct.pack("!BBHI", 0, 128, 0, 1) + bytes([81, 2, 69, 160])
IGD = b"""<?xml version="1.0"?><root xmlns="urn:schemas-upnp-org:device-1-0"><URLBase>http://192.168.1.1:49000/</URLBase>
<device><serviceList><service><serviceType>urn:schemas-upnp-org:service:WANIPConnection:1</serviceType>
<controlURL>/ctl/ip</controlURL></service><service>
<serviceType>urn:schemas-upnp-org:service:WANIPv6FirewallControl:1</serviceType>
<controlURL>/ctl/fw</controlURL></service></serviceList></device></root>"""
ROUTE = ("Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\n"
         "eth0\t00000000\t0101A8C0\t0003\t0\t0\t100\t00000000\n")
ROUTE6 = ("00000000000000000000000000000000 00 00000000000000000000000000000000 00 "
          "fe800000000000000000000000000001 00000400 00000001 00000000 00000003 eth0\n")
WIN = "          0.0.0.0          0.0.0.0      192.168.1.1    192.168.1.23     25\n" \
      " 13    281 ::/0                     fe80::1\n"
MAC = "   route to: default\ngateway: fe80::1%en0\n  interface: en0\n"


def _home(text: str) -> bool:
    ip = ipaddress.ip_address(text)
    return not ip.is_global and not ip.is_loopback


def test_fuzz_a_routers_pcp_answer():
    def target(data: bytes) -> object:
        got = pm.parse_pcp(data)
        if isinstance(got, pm.PcpAnswer):
            assert 0 <= got.internal <= 65535 and 0 <= got.external <= 65535
            assert len(got.nonce) == 12 and 0 <= got.result <= 255
            ipaddress.ip_address(got.address)
        else:
            assert got in (None, pm.OLDER)
        return got

    def make(rng: random.Random) -> bytes:
        return fz.mutate_bytes(rng, PCP)
    fz.fuzz("port-map-pcp", target, make, seeds=[PCP, b"", b"\0", PCP + bytes(1100)])


def test_fuzz_a_routers_nat_pmp_answer():
    def target(data: bytes) -> object:
        got = pm.parse_pmp(data)
        assert got is None or all(0 <= v <= 2 ** 32 - 1 for v in got)
        out = pm.parse_pmp_outside(data)
        assert out is None or ipaddress.ip_address(out).version == 4
        return got, out

    def make(rng: random.Random) -> bytes:
        return fz.mutate_bytes(rng, rng.choice([PMP, PMP_OUT]))
    fz.fuzz("port-map-pmp", target, make, seeds=[PMP, PMP_OUT, b""])


def test_fuzz_an_igds_description():
    location = "http://192.168.1.1:49000/desc.xml"

    def target(data: bytes) -> object:
        try:
            root = dlna._parse_xml(data)
        except Exception:  # noqa: BLE001 - refused as a description: the reader's to say
            return None
        got = pm.parse_igd(root, location)
        if got is not None:
            for url in (got.wan_url, got.fw_url):
                assert url == "" or (url.startswith("http://") and
                                     dlna.host_of(url) == "192.168.1.1")
        return got

    def make(rng: random.Random) -> bytes:
        return fz.mutate_xml(rng, IGD, vocab=["service", "serviceType", "controlURL", "URLBase"])
    fz.fuzz("port-map-igd", target, make, seeds=[IGD, b"<root/>"])


def test_fuzz_a_routing_table_as_printed():
    def target(text: str) -> object:
        gw = pm.parse_route(text)
        assert gw == "" or _home(gw)
        gw6, iface = pm.parse_route6(text)
        assert gw6 == "" or (_home(gw6) and iface)
        for got in (pm.parse_route_get(text), pm.parse_route_print(text),
                    pm.parse_route_print(text, 6)):
            assert got[0] == "" or _home(got[0])
        return gw

    def make(rng: random.Random) -> str:
        return fz.mutate_text(rng, rng.choice([ROUTE, ROUTE6, WIN, MAC]))
    fz.fuzz("port-map-routes", target, make, seeds=[ROUTE, ROUTE6, WIN, MAC, ""])


class _Settings:
    def __init__(self, value: object) -> None:
        self.v = value

    def value(self, _key: str, default: object = None) -> object:
        return self.v if self.v is not None else default


KEPT = {"v4": pm.Mapping("pcp", 4, 3676, 3676, "81.2.69.160", 7200, "192.168.1.1",
                         nonce="ab" * 12, client="192.168.1.20").to_dict(),
        "v6": pm.Mapping("upnp", 6, 3676, 3676, "2001:db8::2", 3600,
                         "http://192.168.1.1:49000/ctl/fw",
                         service="urn:schemas-upnp-org:service:WANIPv6FirewallControl:1",
                         client="2001:db8::2", pinhole="17").to_dict()}


def test_fuzz_what_was_kept_of_the_router():
    def target(data: object) -> object:
        kept = remote_find.router_kept(_Settings(data))
        assert isinstance(kept, dict)
        out = []
        for key in ("v4", "v6"):
            m = pm.Mapping.from_dict(kept.get(key))
            if m is not None:
                assert m.way in pm.WAYS and m.family in (4, 6)
                assert 1 <= m.internal <= 65535 and 1 <= m.external <= 65535
                assert m.nonce == "" or len(m.nonce) == 24
                json.dumps(m.to_dict())
                out.append(m)
        return out

    def make(rng: random.Random) -> object:
        if rng.random() < 0.2:
            return fz.odd_value(rng)
        return fz.to_json(fz.mutate_json(rng, KEPT))
    fz.fuzz("port-map-kept", target, make,
            seeds=[json.dumps(KEPT), "", "[]", "x" * 9000, fz.deep_json(random.Random(1))])
