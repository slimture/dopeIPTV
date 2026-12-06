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


# -- Schedules Direct's answers (providers/schedules_direct.py) ---------------------------

SD_STATUS = {"code": 0, "account": {"expires": "2027-06-01T00:00:00Z", "messages": []},
             "lineups": [{"lineup": "USA-NY-X", "modified": "2026-01-01T00:00:00Z"}],
             "systemStatus": [{"status": "Online"}]}
SD_LINEUP = {"map": [{"stationID": "10001", "channel": "7"}],
             "stations": [{"stationID": "10001", "name": "WABC", "callsign": "WABC", "affiliate": "ABC"}]}
SD_MD5 = {"10001": {"2027-01-15": {"code": 0, "md5": "abc"}, "2027-01-16": {"code": 7020}}}
SD_SCHED = [{"stationID": "10001", "metadata": {"startDate": "2027-01-15", "md5": "abc"},
             "programs": [{"programID": "EP0001", "airDateTime": "2027-01-15T18:00:00Z",
                           "duration": 3600, "md5": "p1", "new": True}]}]
SD_PROGS = [{"programID": "EP0001", "md5": "p1", "titles": [{"title120": "Show"}],
             "episodeTitle150": "Pilot", "genres": ["Sports"], "showType": "Series",
             "descriptions": {"description1000": [{"description": "D"}]},
             "metadata": [{"Gracenote": {"season": 1, "episode": 2}}], "originalAirDate": "2020-01-01"}]
SD_READERS = (("status", "read_status", SD_STATUS), ("lineup", "read_lineup", SD_LINEUP),
              ("md5", "read_md5s", SD_MD5), ("sched", "read_schedules", SD_SCHED),
              ("progs", "read_programs", SD_PROGS), ("token", "read_token", {"code": 0, "token": "abcdefgh12"}))


def test_fuzz_schedules_direct_answers():
    from dopeiptv.providers import schedules_direct as sd
    for name, fn, seed in SD_READERS:
        reader = getattr(sd, fn)
        fz.fuzz(f"sd_{name}", reader, lambda rng, seed=seed: fz.json_value(rng, seed),
                allowed=(sd.SdError,), check=fz.bounded(), seeds=[seed, None, [], {}, "x", 7])


def test_fuzz_schedules_direct_cache_and_xmltv():
    import gzip
    import json

    from dopeiptv.providers import epg
    from dopeiptv.providers import schedules_direct as sd
    good = sd.Cache(account="a", fetched=1.8e9)
    good.lineups["L"] = ("m", [sd.Station("1", "A", "", "", ("7",))])
    good.days["1"] = {"2027-01-15": ("d", [sd.Airing("P", 1.8e9, 60, "pm", True)])}
    good.programs["P"] = sd.Program("pm", "T", "S", "D", ("Sports",), 1, 2, "2020-01-01")
    doc = json.loads(gzip.decompress(good.to_json()))

    def target(data):
        c = sd.Cache.from_json(data)
        xml = sd.to_xmltv(c.stations(), {sid: [a for d in days.values() for a in d[1]]
                                         for sid, days in c.days.items()}, c.programs)
        epg.parse_xmltv_full(xml, 100000)           # what it writes always parses
        return c
    fz.fuzz("sd_cache", target, lambda rng: fz.json_body(rng, doc), check=fz.bounded())


def test_fuzz_schedules_direct_answers_written_as_xmltv():
    """What their answers say goes on into the XMLTV the guide reads: a
    schedule and its programmes, however odd, are written and parse (an
    airing in the year 9999 once made the writer raise)."""
    from dopeiptv.providers import epg
    from dopeiptv.providers import schedules_direct as sd
    seed = {"sched": SD_SCHED, "progs": SD_PROGS, "lineup": SD_LINEUP}
    odd = {"sched": [{"stationID": "10001", "metadata": {"startDate": "2027-01-15"},
                      "programs": [{"programID": "EP0001", "airDateTime": t, "duration": 86400}
                                   for t in ("9999-12-31T23:59:59Z", "0001-01-01T00:00:00Z",
                                             "1969-12-31T23:59:59Z", "3300-01-01T00:00:00Z")]}],
           "progs": SD_PROGS, "lineup": SD_LINEUP}

    def target(doc):
        doc = doc if isinstance(doc, dict) else {}
        try:
            stations = sd.read_lineup(doc.get("lineup"))
            days = sd.read_schedules(doc.get("sched"))
            progs = sd.read_programs(doc.get("progs"))
        except sd.SdError:
            return None
        airings: dict = {}
        for (sid, _day), (_md5, airs) in days.items():
            airings.setdefault(sid, []).extend(airs)
        xml = sd.to_xmltv(stations, airings, progs)
        epg.parse_xmltv_full(xml, 100000)
        return xml
    fz.fuzz("sd_to_xmltv", target, lambda rng: fz.json_value(rng, seed), check=fz.bounded(),
            seeds=[seed, odd])
