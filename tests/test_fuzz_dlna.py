"""Fuzzing what server mode's DLNA side reads from a device at home
(tests/fuzz_util.py; services/server_dlna.py): a SOAP request - read with
no DTD or entity, within SOAP_MAX, then a Browse answered from it - and an
SSDP M-SEARCH. Each gives what it promises or None, never another
exception, a hang or time that grows faster than its input."""
from __future__ import annotations

import random

from dopeiptv.services import server_dlna as sd
from dopeiptv.services import server_library as sl
from tests import fuzz_util as fz

SOAP = (f'<?xml version="1.0" encoding="utf-8"?><s:Envelope xmlns:s="{sd._SOAP_NS}"><s:Body>'
        f'<u:Browse xmlns:u="{sd.CDS}"><ObjectID>0</ObjectID>'
        "<BrowseFlag>BrowseDirectChildren</BrowseFlag><Filter>*</Filter>"
        "<StartingIndex>0</StartingIndex><RequestedCount>10</RequestedCount>"
        "<SortCriteria></SortCriteria></u:Browse></s:Body></s:Envelope>").encode()
VOCAB = ["Envelope", "Body", "Browse", "ObjectID", "BrowseFlag", "BrowseMetadata",
         "BrowseDirectChildren", "StartingIndex", "RequestedCount", "0", "-1", "4294967296",
         "f_1", "f_1.films", "l_" + "a" * 20, sd.CDS, sd.CMS, "GetProtocolInfo"]
SEARCH = (b'M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: "ssdp:discover"\r\n'
          b"MX: 2\r\nST: ssdp:all\r\n\r\n")
TOKENS = [b"M-SEARCH * HTTP/1.1", b"\r\n", b"\n", b"MAN:", b'"ssdp:discover"', b"ST:",
          b"ssdp:all", b"upnp:rootdevice", sd.DEVICE.encode(), b"MX: 99999", b":", b"\x00"]


def _tree() -> sd.Tree:
    folder = sl.Folder("f_1", "/srv/media", "media", False)
    films = [sl.Item(f"l_{i:020x}", f"/srv/media/{i}.mkv", "f_1", sl.FILM, f"Film {i}", size=i)
             for i in range(30)]
    snap = sl.Snapshot(folders=[folder], items={f.iid: f for f in films}, films=films,
                       version="v1")
    return sd.Tree(snap, "dopeIPTV")


TREE = _tree()


def test_fuzz_a_soap_request_and_the_browse_it_asks():
    def target(data: bytes) -> object:
        got = sd.read_soap(data)
        if got is None:
            return None
        ns, action, args = got
        assert isinstance(ns, str) and isinstance(action, str) and len(args) <= sd.ARGS_MAX
        assert all(len(v) <= sd.ARG_MAX for v in args.values())
        code, values = sd.browse(TREE, args, "http://192.168.1.10:3675")
        assert code in (0, 402, 701)
        if code == 0:
            assert int(values["NumberReturned"]) <= sd.COUNT_MAX
            sd.answer(ns, action, values)
        return code

    def make(rng: random.Random) -> bytes:
        if rng.random() < 0.2:
            return fz.mutate_bytes(rng, SOAP, tokens=VOCAB)
        return fz.mutate_xml(rng, SOAP, VOCAB)
    fz.fuzz("dlna-soap", target, make,
            seeds=[SOAP, b"", b"<a/>", SOAP.replace(b"<ObjectID>0", b"<ObjectID>f_1.films"),
                   b'<!DOCTYPE a [<!ENTITY x "y">]>' + SOAP])


def test_fuzz_an_m_search():
    def target(data: bytes) -> object:
        st = sd.read_search(data)
        assert st is None or (isinstance(st, str) and 0 < len(st) <= 200)
        return st

    def make(rng: random.Random) -> bytes:
        return fz.mutate_bytes(rng, SEARCH, tokens=TOKENS)
    fz.fuzz("dlna-search", target, make, seeds=[SEARCH, b"", b"\n" * 5000, SEARCH * 20])


def test_reading_grows_with_its_input_alone():
    fz.linear(sd.read_search, lambda n: SEARCH[:-2] + b"X: y\r\n" * (n // 8) + b"\r\n", 200)
    fz.linear(sd.read_soap, lambda n: SOAP.replace(b"<Filter>*", b"<Filter>" + b"a" * n), 1500)
