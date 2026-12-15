"""The home server's name as its admin types it on the server's page - read
as from outside (AGENTS.md rule 5): core/hdhr.own_name, the page's change
(services/home_server.changes_from_page), the mDNS instance's label
(services/server_mdns.instance_label) and the search's answer
(core/server_find.answer) never raise but as documented, never hang, and
never grow out of their bounds; plain text in linear time."""
from __future__ import annotations

import json
import random
import unicodedata

from dopeiptv.core import hdhr, server_find
from dopeiptv.providers import mdns
from dopeiptv.services import home_server as hs
from dopeiptv.services import server_mdns as sm
from tests import fuzz_util as fz

SID = "3f9c0b5e8d2a41c7b6e0f1a2d3c4b5a6"
NAMES = ["Living room", "Vardagsrum – NAS", "\U0001F4FA Den", "A & <B>", "dopeIPTV",
         "الغرفة", "客厅", "   ", ""]


def _plain(name: str) -> None:
    assert isinstance(name, str) and 0 < len(name) <= hdhr.NAME_MAX, repr(name)
    assert name == name.strip() and "  " not in name, repr(name)
    for ch in name:
        kind = unicodedata.category(ch)
        assert kind[0] != "C" and (ch == " " or not ch.isspace()), repr(name)


def test_fuzz_the_server_s_name():
    def target(text: str) -> object:
        name = hdhr.own_name(text)
        _plain(name)
        assert hdhr.own_name(name) == name, "made plain once is plain"
        label = sm.instance_label(name, SID[:8])
        assert len(label.encode("utf-8")) <= sm.LABEL_MAX and label.endswith(" " + SID[:8])
        mdns.encode_name((label,) + sm.SERVICE)
        raw = server_find.answer(SID, name, 3676)
        assert len(raw) <= server_find.DATAGRAM_MAX
        found = server_find.read_answer(raw, "192.168.1.9")
        assert found is not None and found.sid == SID
        return name

    def make(rng: random.Random) -> str:
        return fz.mutate_text(rng, rng.choice(NAMES), tokens=NAMES)
    fz.fuzz("server-name", target, make, seeds=NAMES)


def test_fuzz_the_page_s_change_of_the_name():
    bodies = [{"name": n} for n in NAMES] + [{"name": "Den", "tuners": 2}]

    def target(data: bytes) -> object:
        try:
            body = json.loads(data)
        except (ValueError, RecursionError):
            return None
        if not isinstance(body, dict):
            return None
        out = hs.changes_from_page(body, ["p1"])
        if hs.K_NAME in out:
            stored = out[hs.K_NAME]
            assert stored == "" or (stored != hdhr.FRIENDLY_NAME and hdhr.own_name(stored) == stored)
        return out

    def make(rng: random.Random) -> bytes:
        return fz.json_body(rng, rng.choice(bodies))
    fz.fuzz("server-name-page", target, make, allowed=(ValueError,),
            seeds=[json.dumps(b).encode() for b in bodies])


def test_the_name_is_made_plain_in_linear_time():
    fz.linear(hdhr.own_name, lambda n: ("‮\x00a ​" * n)[:n * 4], 20_000)
    fz.linear(lambda t: sm.instance_label(t, SID[:8]), lambda n: "\U0001F600" * n, 20_000)
