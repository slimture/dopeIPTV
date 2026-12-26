"""Automatic channel matching (core/guide_match.py): a source's channels
matched to the guide channels the person has, by guide id spelt another
way, then by name, then by name loosely (a country's prefix, a quality
word), then by logo; each with a confidence, the surest first; what the
guide finds by itself left alone; "+1" never another channel's guide; and
linear for 20 000 channels against 20 000 guide channels."""
from __future__ import annotations

import time

from dopeiptv.core import guide_match as gm

G = gm.GuideChannel


def _row(sid, name, tvg="", logo=""):
    return {"stream_id": sid, "name": name, "epg_channel_id": tvg, "stream_icon": logo}


def test_keys():
    assert gm.name_key("SVT 1 HD") == "svt1hd"
    assert gm.loose_key("SE| SVT 1 HD") == "svt1"
    assert gm.loose_key("[DE] Das Erste FHD") == "daserste"
    assert gm.loose_key("BBC One (UK)") == "bbcone"
    assert gm.loose_key("svt1hd") == "svt1"                        # a guide's folded name
    assert gm.loose_key("UK: BBC One +1") == "bbconeplus1"         # an hour later: its own
    assert gm.loose_key("BBC: One") == "bbcone"                    # BBC is no country
    assert gm.name_key("Canal+") == "canalplus" != gm.name_key("Canal")
    assert gm.loose_key("Ünïcödé TV") == "unicodetv"
    assert gm.id_key("SVT1HD.se") == "svt1" == gm.id_key("svt1.se")
    assert gm.country_of("SE| SVT1") == "se" and gm.country_of("TV4 - Sport") == ""
    assert gm.loose_key("HD") == "hd"                              # nothing else: kept


def test_suggestions_in_order_and_what_the_guide_finds_left_alone():
    guide = [G("svt1.se", ("svt1",)), G("svt2.se", ("svt2hd",)), G("bbc1.uk", ("bbcone",)),
             G("bbc1plus1.uk", ("bbconeplus1",)), G("daserste.de", ("daserste",)),
             G("logo.tv", ("something else",), "http://x/logo.png"),
             G("kanal5.se", ("kanal5",)), G("kanal5.dk", ("kanal5",))]
    rows = [
        _row(1, "SVT1 Sverige", "SVT1HD.se"),        # guide id spelt another way
        _row(2, "SVT 2 HD"),                          # its name, folded as the guide has it
        _row(3, "UK: BBC One"),                       # loosely
        _row(4, "UK: BBC One +1"),                    # an hour later: its own guide channel
        _row(5, "Unknown"),                           # nothing
        _row(6, "Weird name", logo="http://x/logo.png"),
        _row(7, "Das Erste", "daserste.de"),          # the guide finds it by itself
        _row(8, "SE| Kanal 5"),                       # two alike: the source's country's
        _row(9, "Kanal 5"),                           # two alike, no country: unsure
        _row(10, "Found by hand"),
        {"name": "no id"},
    ]
    got = {s.stream_id: s for s in gm.suggest(rows, guide, found={"10": "svt1.se"})}
    assert set(got) == {"1", "2", "3", "4", "6", "8", "9"}, got
    assert (got["1"].guide_id, got["1"].how, got["1"].confidence) == ("svt1.se", gm.ID, 92)
    assert (got["2"].guide_id, got["2"].how, got["2"].confidence) == ("svt2.se", gm.NAME, 85)
    assert (got["3"].guide_id, got["3"].how, got["3"].confidence) == ("bbc1.uk", gm.LOOSE, 70)
    assert got["4"].guide_id == "bbc1plus1.uk"
    assert (got["6"].guide_id, got["6"].how) == ("logo.tv", gm.LOGO)
    assert (got["8"].guide_id, got["8"].confidence) == ("kanal5.se", 70)
    assert got["9"].confidence == gm.CONFIDENCE[gm.NAME] - gm.AMBIGUOUS
    order = [s.confidence for s in gm.suggest(rows, guide)]
    assert order == sorted(order, reverse=True)


def test_the_guide_in_memory_as_the_match_reads_it():
    chans = gm.guide_channels(["a.se", "b.se"], {"alpha": "a.se", "alfa": "a.se"})
    assert chans == [G("a.se", ("alpha", "alfa")), G("b.se", ())]


class _Settings(dict):
    def value(self, k, d=None):
        return self.get(k, d)

    def setValue(self, k, v):
        self[k] = v

    def remove(self, k):
        self.pop(k, None)


def test_a_match_kept_applies_for_everyone_nerd_by_hand_over_it_while_on(monkeypatch):
    from dopeiptv.core import nerd, nerd_lists
    s = _Settings()
    monkeypatch.setattr(nerd, "_current", nerd.Nerd(s))
    gm.keep(s, "pa", {"1": "SVT1.se", "2": "tv4.se", "3": ""})
    assert gm.accepted(s, "pa") == {"1": "svt1.se", "2": "tv4.se"}
    nerd_lists.set_epg_map(s, "pa", 2, "hand.se")
    rows = lambda: [_row(1, "SVT 1"), _row(2, "TV4", "tv4own.se"), _row(3, "Other", "x.se")]  # noqa: E731
    # Nerd off: the matches kept, Nerd's own chosen by hand not.
    got = nerd_lists.decorate(rows(), None, "pa")
    assert [r["epg_channel_id"] for r in got] == ["svt1.se", "tv4.se", "x.se"]
    assert got[1]["_epg_own"] == "tv4own.se"
    assert nerd_lists.guide_map("pa") == {"1": "svt1.se", "2": "tv4.se"}
    # Nerd on: a channel's guide chosen by hand goes over its match.
    s["nerd_enabled"] = "true"
    got = nerd_lists.decorate(rows(), None, "pa")
    assert [r["epg_channel_id"] for r in got] == ["svt1.se", "hand.se", "x.se"]
    # A match kept since lets the one chosen by hand go; Automatic by hand the match.
    nerd_lists.drop_epg_maps(s, "pa", ["2"])
    assert nerd_lists.epg_map("pa") == {}
    gm.forget(s, "pa", 1)
    assert gm.accepted(s, "pa") == {"2": "tv4.se"}
    gm.forget(s, "pa", 2)
    assert "guide_match_pa" not in s
    assert nerd_lists.decorate([_row(1, "SVT 1")], None, "pa")[0]["epg_channel_id"] == ""
    # Read as from outside: what is no match left out, never an error.
    for raw in ("[1, 2]", "{bad", '{"1": 5, "2": "", "3": "ok.se"}', "x" * (gm.STORED_MAX + 1), 7):
        s["guide_match_pb"] = raw
        assert gm.accepted(s, "pb") in ({}, {"3": "ok.se"})
    assert gm.accepted(None, "pa") == {} and gm.accepted(s, "") == {}
    # Never synced, as Nerd's own map is not.
    from dopeiptv.core import sync
    assert not sync.syncable("guide_match_pa") and not sync.syncable("nerd_epg_map_pa")


def test_a_stored_text_is_read_once_and_handed_out_as_a_copy(monkeypatch):
    s = _Settings({"guide_match_pc": '{"7": "Once.se", "8": "twice.se"}'})
    reads = []
    real = gm.safe_json.loads
    monkeypatch.setattr(gm.safe_json, "loads", lambda raw: reads.append(raw) or real(raw))
    first = gm.accepted(s, "pc")
    first["7"] = "changed.se"                       # the caller's copy, not the kept reading
    assert gm.accepted(s, "pc") == {"7": "once.se", "8": "twice.se"}
    assert len(reads) == 1
    gm.keep(s, "pc", {"9": "new.se"})               # a new text: read anew
    assert gm.accepted(s, "pc")["9"] == "new.se" and len(reads) == 2


def test_fuzz_the_matches_kept_read_back():
    import json

    from tests import fuzz_util as fz

    def target(raw):
        s = _Settings({"guide_match_pa": raw})
        got = gm.accepted(s, "pa")
        assert all(isinstance(k, str) and isinstance(v, str) and v for k, v in got.items())
        return got
    fz.fuzz("guide_match_kept", target,
            lambda rng: fz.json_body(rng, json.loads('{"1": "svt1.se", "22": "tv4.se"}')).decode(
                "utf-8", "replace"), check=fz.bounded())


def test_twenty_thousand_against_twenty_thousand_is_quick():
    def make(n):
        guide = [G(f"ch{i}.se", (f"Channel {i}",)) for i in range(n)]
        rows = [_row(i, f"SE| Channel {i} HD") for i in range(n)]
        return rows, guide
    rows, guide = make(20_000)
    t0 = time.perf_counter()
    got = gm.suggest(rows, guide)
    assert len(got) == 20_000 and time.perf_counter() - t0 < 10.0
    # Linear: eight times the channels, not much more than eight times the time.
    from tests import fuzz_util as fz
    fz.linear(lambda d: gm.suggest(*d), make, 1000)


_CHILD = r"""
import json, os, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QMenu

app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tmp)
s = QSettings(os.path.join(tmp, "s.ini"), QSettings.Format.IniFormat)
s.setValue("nerd_enabled", "true")
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.providers.epg import parse_xmltv_full
from dopeiptv.ui import a11y
from dopeiptv.ui import guide_match_dialog as gmd
import dopeiptv.ui.main_window as mw
import dopeiptv.ui.epg_grid as eg

ROWS = [{"stream_id": 1, "name": "SE| SVT 1 HD", "category_id": "1", "epg_channel_id": ""},
        {"stream_id": 2, "name": "Kanal Okänd", "category_id": "1", "epg_channel_id": ""},
        {"stream_id": 3, "name": "TV4", "category_id": "1", "epg_channel_id": "tv4.se"}]


class Client(DemoClient):
    def live_categories(self):
        return [{"category_id": "1", "category_name": "Sweden"}]

    def live_streams(self, category_id=None):
        return ROWS


store = PlaylistStore(s)
store.add({"id": "pa", "name": "Pirat", "kind": "m3u", "url": "http://pa.invalid/l.m3u"})
w = mw.MainWindow(Client(), s, store)
g = w.xmltv
g._by_id, g._by_name, g._meta = parse_xmltv_full(
    b'<tv><channel id="svt1.se"><display-name>SVT1</display-name></channel>'
    b'<channel id="tv4.se"><display-name>TV4</display-name></channel></tv>', 7)
g._all_ids = frozenset(("svt1.se", "tv4.se"))
g._loaded = True
shown = []


def fake_exec(self):
    shown.append([(x.channel_name, x.guide_id, x.confidence) for x in self.suggestions])
    assert not a11y.unnamed(self)
    self._keep_all()
    return 1
gmd.GuideMatchDialog.exec = fake_exec

# The guide's menu has it while Nerd is on.
m = QMenu()
d = eg.EpgGridDialog(w, list(ROWS))
d.grid._match_entry(m)
assert tr("gm_menu") in [a.text() for a in m.actions()]
d.close()

w._match_guide_channels()
end = time.monotonic() + 5
while not shown and time.monotonic() < end:
    app.processEvents()
    time.sleep(0.01)
assert shown == [[("SE| SVT 1 HD", "svt1.se", 70)]], shown
# Kept for everyone, not as Nerd's guide channel chosen by hand.
assert json.loads(s.value("guide_match_pa")) == {"1": "svt1.se"}
assert not s.value("nerd_epg_map_pa")
assert ROWS[0]["epg_channel_id"] == "svt1.se" and ROWS[0]["_epg_own"] == ""

# Nerd off: the guide's menu still offers it, and the match still holds.
s.setValue("nerd_enabled", "false")
from dopeiptv.core import nerd
nerd.install(s)
m2 = QMenu()
d = eg.EpgGridDialog(w, list(ROWS))
d.grid._match_entry(m2)
assert tr("gm_menu") in [a.text() for a in m2.actions()]
# ... and the match kept still gives the channel its guide.
from dopeiptv.core import nerd_lists
again = nerd_lists.decorate([dict(r, epg_channel_id="") for r in ROWS], None, "pa")
assert again[0]["epg_channel_id"] == "svt1.se"
# Its way back, for everyone: the channel's Edit menu, not Nerd's.
if w.mode != "live":
    w.switch_mode("live")
menus = []
def edit_entries(row):
    m3 = QMenu()
    menus.append(m3)                    # kept: its actions die with it
    w._menu_edit(m3, row)
    sub = next(a.menu() for a in m3.actions() if a.menu() is not None)
    return {a.text(): a for a in sub.actions()}
assert tr("gm_back_auto") not in edit_entries(ROWS[2])          # nothing kept for TV4
entries = edit_entries(ROWS[0])
assert tr("gm_back_auto") in entries
entries[tr("gm_back_auto")].trigger()
assert not s.value("guide_match_pa")
assert ROWS[0]["epg_channel_id"] == "" and "_epg_own" not in ROWS[0]
assert tr("gm_back_auto") not in edit_entries(ROWS[0])
# A row read again keeps its own guide id, not the match it had.
read_again = nerd_lists.decorate([dict(ROWS[0], epg_channel_id="svt1.se", _epg_own="")], None, "pa")
assert read_again[0]["epg_channel_id"] == "" and "_epg_own" not in read_again[0]
print("MATCH_OK", flush=True)
os._exit(0)
"""


def test_the_window_shows_and_keeps_what_is_ticked():
    import os
    import subprocess
    import sys
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=root + os.pathsep + os.environ.get("PYTHONPATH", ""))
    r = subprocess.run([sys.executable, "-c", _CHILD], cwd=root, env=env,
                       capture_output=True, text=True, timeout=180)
    assert "MATCH_OK" in r.stdout, r.stdout[-3000:] + r.stderr[-6000:]
