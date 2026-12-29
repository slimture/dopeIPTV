"""Teletext and DVB subtitles as subtitle tracks (core/teletext_subs.py):
what a track is called in the menu, a page picked by language, and the page
kept per channel."""
from __future__ import annotations

from dopeiptv.core import teletext_subs as ts


class Settings(dict):
    def value(self, key, default=None):
        return self.get(key, default)

    def setValue(self, key, value):  # noqa: N802 - Qt's name
        self[key] = value


SWE = {"id": 3, "type": "sub", "codec": "dvb_teletext", "lang": "swe", "teletext-page": "199"}
HOH = {"id": 6, "type": "sub", "codec": "dvb_teletext", "lang": "swe", "teletext-page": "198",
       "hearing-impaired": True}
FIN = {"id": 7, "type": "sub", "codec": "dvb_teletext", "lang": "fin", "teletext-page": "333"}
DVB = {"id": 4, "type": "sub", "codec": "dvb_subtitle", "lang": "fin", "hearing-impaired": True}
SRT = {"id": 5, "type": "sub", "codec": "subrip", "lang": "eng"}


def test_kinds_and_languages():
    assert ts.track_kind(SWE) == ts.TELETEXT and ts.track_kind(DVB) == ts.DVBSUB
    assert ts.track_kind(SRT) == ""
    assert ts.track_lang(SWE) == "swe" and ts.track_lang({"lang": "und"}) == "" and ts.track_lang({}) == ""


def test_a_track_is_an_entry_by_language_and_page():
    assert ts.choices([HOH, SWE, FIN, DVB, SRT, {"type": "video"}]) == [
        ts.Choice(6, ts.TELETEXT, "swe", 0x198, True), ts.Choice(3, ts.TELETEXT, "swe", 0x199),
        ts.Choice(7, ts.TELETEXT, "fin", 0x333), ts.Choice(4, ts.DVBSUB, "fin", None, True)]
    assert ts.choice(SRT) is None


def test_a_language_picks_its_page_for_everyone_first():
    options = ts.choices([HOH, SWE, FIN, DVB])
    assert ts.pick(options, ["swe"]).page == 0x199
    assert ts.pick(options, ["sv"]).page == 0x199          # however it is spelt
    assert ts.pick(options, ["eng", "fin"]).page == 0x333
    assert ts.pick(options, ["eng"]) is None
    assert ts.pick(options, ["", "fi"]).page == 0x333


def test_the_page_is_kept_per_channel():
    s = Settings()
    store = ts.PageStore(s, cap=3)
    options = ts.choices([HOH, SWE, FIN])
    assert store.find("a:1", options) is None
    store.put("a:1", options[2])                             # Finnish 333
    assert store.get("a:1") == (0x333, "")
    assert store.find("a:1", options) == options[2]
    assert store.find("a:1", ts.choices([SWE])) is None      # the page not sent
    # Picked with no page known: its language is kept instead.
    store.put("b:2", ts.Choice(3, ts.TELETEXT, "fin"))
    assert store.find("b:2", options).page == 0x333
    # DVB subtitles are not kept; forgetting; the cap keeps the newest.
    store.put("c:3", ts.choice(DVB))
    assert store.get("c:3") is None
    store.forget("a:1")
    assert store.get("a:1") is None
    for k in ("d:4", "e:5", "f:6"):
        store.put(k, options[0])
    assert store.get("b:2") is None and store.get("f:6") is not None
    # As 2.0 kept it, with the stream's PID.
    s["teletext_pages"] = '{"g:7": {"p": "199", "s": 258}}'
    assert ts.PageStore(s).find("g:7", options).track == 3
    s["teletext_pages"] = "not json"
    assert ts.PageStore(s).get("f:6") is None
