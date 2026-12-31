"""The captions in an American channel's picture shown by the setting that
asks for subtitles (media/tracks.py, #94): CC1 comes a while after the
picture, and says no language."""
from __future__ import annotations

import pytest

from dopeiptv.media import tracks

VIDEO = {"type": "video", "id": 1, "selected": True}


def cc(n=1, lang=None, codec="eia_608", id=1):
    t = {"type": "sub", "id": id, "codec": codec, "selected": False,
         "title": f"CC{n}" if codec == "eia_608" else f"Service {n}"}
    return {**t, "lang": lang} if lang else t


class Core(dict):
    track_list: list = [VIDEO]

    def command(self, *a):
        pass

    def __getattr__(self, name):
        return None


class Player(tracks.TracksMixin):
    def __init__(self, mode, *langs):
        from types import SimpleNamespace
        kept = dict(zip(("sub_lang", "sub_lang2"), langs, strict=False))
        self._settings = SimpleNamespace(value=lambda k, d=None: kept.get(k, d))
        self.core = Core()
        self.video = SimpleNamespace(mpv=self.core)
        self._sub_defaults(mode, True, self.core.__setitem__)

    def comes(self, *subs):
        self.core.track_list = [VIDEO, *subs]
        self._apply_sub_rule(self.core)
        return self.core["sid"]


@pytest.mark.parametrize("mode, langs, subs, shown", [
    ("lang", ("eng",), [cc()], 1),
    ("lang", (), [cc()], 1),                                   # "Auto"
    ("auto", ("eng",), [cc()], 1),
    ("lang", ("swe", "eng"), [cc()], 1),                       # the fallback language
    ("lang", ("eng",), [cc(3, id=5), cc(id=6)], 6),
    ("lang", ("eng",), [cc(codec="eia_708", id=7)], 7),
    ("lang", ("eng",), [cc(codec="eia_708", id=7), cc(id=8)], 8),
    ("lang", ("spa",), [cc(id=1), cc(3, "spa", id=2)], 2),     # by the language it says
    ("lang", ("eng",), [cc(id=1), cc(2, "eng", id=2)], 2),
    ("auto", (), [cc()], "auto"),                              # nothing asked for
    ("lang", ("swe",), [cc()], "auto"),
    ("lang", ("eng",), [cc(lang="fre")], "auto"),
    ("lang", ("eng",), [cc(3)], "auto"),
    ("off", ("eng",), [cc()], "no"),
])
def test_the_captions_that_are_shown(mode, langs, subs, shown):
    assert Player(mode, *langs).comes(*subs) == shown


def test_captions_that_come_with_the_first_words(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(tracks.time, "monotonic", lambda: now[0])
    p = Player("lang", "eng")
    now[0] += 90
    assert p.comes() == "auto"
    assert p.comes(cc()) == 1 and p.core["sub-visibility"] is True
    p.core["sid"] = "no"                                       # turned off: stays off
    assert p.comes(cc()) == "no"
