"""Fuzzing what the guide's helpers read from outside (tests/fuzz_util.py):
channel names and guide ids from a provider and a guide as the channel
match reads them (core/guide_match.py). Each holds to what it says it
raises - nothing -, never hangs, never grows faster than its input."""
from __future__ import annotations

import random

from dopeiptv.core import guide_match as gm
from tests import fuzz_util as fz

NAMES = ("SE| SVT 1 HD", "UK: BBC One +1", "[DE] Das Erste FHD", "BBC One (UK)", "svt1hd",
         "Canal+ HEVC", "TV4 - Sport", "I12345.json.schedulesdirect.org", "bbc.one.uk", "",
         "|SE| Kanal 5 4K", "(US) ABC 7 - NY", "Ünïcödé", "日本テレビ")
TOKENS = ("|", ":", "[", "]", "(", ")", "-", "+", "+1", " HD", " FHD", " 4K", ".se", ".uk", "SE|",
          "UK:", "&", "  ", "́", "plus", "hd")


def _name(rng: random.Random) -> str:
    return fz.mutate_text(rng, rng.choice(NAMES), tokens=TOKENS)


def test_fuzz_guide_match_keys():
    def target(text):
        for f in (gm.name_key, gm.loose_key, gm.id_key, gm.country_of):
            out = f(text)
            assert isinstance(out, str) and len(out) <= 8 * gm.TEXT_MAX
    fz.fuzz("guide_match_keys", target, _name, seeds=list(fz.ODD_TEXT))


def test_fuzz_guide_match_suggest():
    def make(rng):
        guide = [gm.GuideChannel(_name(rng), tuple(_name(rng) for _ in range(rng.randint(0, 3))),
                                 rng.choice(("", "http://x/a.png", _name(rng))))
                 for _ in range(rng.randint(0, 12))]
        rows = []
        for _ in range(rng.randint(0, 12)):
            row = {"stream_id": rng.choice((rng.randint(0, 9), "x", None, fz.odd_value(rng))),
                   "name": rng.choice((_name(rng), fz.odd_value(rng))),
                   "epg_channel_id": rng.choice((_name(rng), "", None)),
                   "stream_icon": rng.choice(("", "http://x/a.png", None))}
            rows.append(row)
        return rows, guide

    def target(data):
        rows, guide = data
        out = gm.suggest(rows, guide)
        assert all(0 <= s.confidence <= 100 for s in out)
        return out
    fz.fuzz("guide_match_suggest", target, make, check=fz.bounded())


def test_guide_match_keys_are_linear():
    fz.linear(lambda t: [gm.loose_key(x) for x in t],
              lambda n: [f"SE| Channel {'+' * (i % 7)}{i} HD (UK)" for i in range(n)], 2000)
