"""The guide coloured by genre (core/genres.py, ui/genre_colours.py,
ui/epg_grid.py): the broad genre of a programme from its categories in
several languages, a calm tint per genre that keeps every theme's words
readable, the switch in Settings > Guide and in the guide's own menu with
its legend, and what the guide says of a programme ("S2 E5 · Thin Ice · New") on its
card, in the guide's menu and on the channel card."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

from dopeiptv.core import genres as g
from dopeiptv.ui import genre_colours as gc
from dopeiptv.ui import theme

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.mark.parametrize("cats, want", [
    (["Movie / Drama"], g.FILM), (["Spielfilm"], g.FILM), (["Película"], g.FILM),
    (["Series"], g.SERIES), (["Serie", "Komedi"], g.SERIES), (["Drama"], g.SERIES),
    (["Sports"], g.SPORT), (["Fotboll"], g.SPORT), (["Deportes"], g.SPORT),
    (["News / Current affairs"], g.NEWS), (["Nyheter"], g.NEWS), (["Nachrichten"], g.NEWS),
    (["Children's / Youth programmes"], g.KIDS), (["Barn"], g.KIDS), (["Jeunesse"], g.KIDS),
    (["Documentary"], g.DOCUMENTARY), (["Dokumentär"], g.DOCUMENTARY), (["Belgesel"], g.DOCUMENTARY),
    (["Music / Ballet / Dance"], g.MUSIC), (["Musik"], g.MUSIC), (["Музыка"], g.MUSIC),
    (["Show / Game show"], g.OTHER), (["Kidnapped"], g.OTHER),
    # Strong before weak, and the order: a children's film is kids'.
    (["Film", "Children"], g.KIDS), (["Sport", "News"], g.SPORT), (["Thriller"], g.FILM),
    (["Science fiction"], g.FILM), (["Sci-Fi"], g.FILM), (["Science"], g.DOCUMENTARY),
])
def test_a_programmes_genre_from_its_categories(cats, want):
    assert g.genre_of(cats) == want


def test_no_category_is_no_genre_and_an_episode_alone_a_series():
    assert g.genre_of([]) is None
    assert g.genre_of([], episode=True) == g.SERIES
    assert g.genre_of(["Show"], episode=True) == g.SERIES
    assert g.genre_of_entry({"title": "x"}) is None
    assert g.genre_of_entry({"categories": ("Sport",), "episode": 3}) == g.SPORT
    assert g.genre_of_entry({"categories": "Sport"}) is None      # no tuple: no category


def _card_colours(key: str) -> tuple[str, str, bool]:
    """A theme's card and board as the guide makes them (EpgGrid._tone)."""
    t = theme.THEMES[key]
    light = theme.is_light(key)
    pane, text = t["pane"], t["text"]
    if light:
        return pane, theme._mix(text, pane, 0.09), True
    h = pane.lstrip("#")
    r, gg, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    board = f"#{round(r / 1.12):02X}{round(gg / 1.12):02X}{round(b / 1.12):02X}"
    return theme._mix(text, pane, 0.08), board, False


@pytest.mark.parametrize("key", list(theme.THEMES))
def test_every_genres_card_keeps_the_words_readable_in_every_theme(key):
    t = theme.THEMES[key]
    block, board, light = _card_colours(key)
    plain_past = theme._mix(block, board, 0.45)
    tints = set()
    for genre in g.GENRES:
        fill, past = gc.fills(genre, block, board, light, t)
        assert theme.contrast(t["text"], fill) >= 4.5, (key, genre)
        assert theme.contrast(t["muted"], past) >= min(3.0, theme.contrast(t["muted"], plain_past)), \
            (key, genre)
        assert fill != block, (key, genre)          # a tint there is
        tints.add(fill)
    assert len(tints) == len(g.GENRES), key        # each told apart
    assert gc.fills(None, block, board, light, t) == (block, plain_past)


def test_the_hues_are_the_themes_own():
    for genre, name in gc.HUES.items():
        assert gc.hue(genre) == theme.ACCENTS[name][1]
    assert gc.hue(g.OTHER, {"muted": theme.THEMES["nord"]["muted"]}) == theme.THEMES["nord"]["muted"]


def test_the_switch_is_on_unless_turned_off():
    class S(dict):
        def value(self, key, default=None):
            return self.get(key, default)
    assert gc.on(S()) and gc.on(None)
    assert not gc.on(S({gc.KEY: "false"})) and gc.on(S({gc.KEY: "true"}))


def test_what_the_guide_says_in_words():
    from dopeiptv.i18n import tr
    assert gc.facts_words({}) == ""
    assert gc.facts_words({"season": 10, "episode": 3, "subtitle": "Thin Ice", "new": True}) == \
        f"{tr('sp_se', s=10, e=3)} · Thin Ice · {tr('pill_new')}"
    assert gc.facts_words({"subtitle": "Thin Ice"}) == "Thin Ice"
    assert gc.facts_words({"season": 2, "episode": 5, "new": True}) == \
        f"{tr('sp_se', s=2, e=5)} · {tr('pill_new')}"
    assert gc.facts_words({"episode": 12, "premiere": True}) == \
        f"{tr('sp_episode_short', n=12)} · {tr('guide_premiere')}"
    assert gc.facts_words({"categories": ("Sport",)}, genre=True) == tr("genre_sport")
    assert gc.facts_words({"episode": True}) == ""


_CHILD = r"""
import os, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tempfile.mkdtemp())
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QApplication, QCheckBox, QDialog, QMenu

from dopeiptv.core import genres
from dopeiptv.core import series_rules as sr
from dopeiptv.i18n import tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import genre_colours as gc
from dopeiptv.ui.epg_grid import EpgGridDialog
from dopeiptv.ui.main_window import MainWindow

app = QApplication.instance() or QApplication([])
settings = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
w = MainWindow(DemoClient(), settings)
now = time.time()
chans = [{"name": "One", "stream_id": 1, "num": 1, "epg_channel_id": "x.se"}]

def progs(ch, a, b, keep=None):
    return [
        {"_plain": True, "title": "Match", "description": "", "categories": ("Sports",),
         "start_timestamp": now + 1800, "stop_timestamp": now + 3600},
        {"_plain": True, "title": "Show", "subtitle": "Ice & Snow", "description": "", "season": 2, "episode": 5, "new": True,
         "start_timestamp": now + 3600, "stop_timestamp": now + 5400},
        {"_plain": True, "title": "Plain", "description": "",
         "start_timestamp": now + 5400, "stop_timestamp": now + 7200},
    ]
w.xmltv.programmes_in = progs
w.xmltv.is_loaded = lambda: True
w.xmltv._loaded = True
d = EpgGridDialog(w, chans)
grid = d.grid
d.resize(1200, 500)
d.show()
for _ in range(20):
    app.processEvents()
    time.sleep(0.02)
blocks = {rb["data"]["prog"]["title"]: rb for _c, bl in grid._rows for rb in bl if rb["data"]["prog"]}
assert blocks["Match"]["genre"] == genres.SPORT and blocks["Show"]["genre"] == genres.SERIES
assert blocks["Plain"]["genre"] is None
plain = blocks["Plain"]["item"].brush().color().name()
sport = blocks["Match"]["item"].brush().color().name()
assert sport == grid._genre_tone(genres.SPORT, False).name() and sport != plain
assert "Ice" in blocks["Show"]["item"].toolTip()
assert "S2" in blocks["Show"]["item"].toolTip() or tr("sp_se", s=2, e=5) in blocks["Show"]["item"].toolTip()

# The guide's menu: the switch and the legend, every genre's swatch.
m = QMenu()
grid._genre_menu(m)
sub = m.actions()[0].menu()
names = [a.text() for a in sub.actions() if not a.isSeparator()]
assert names[0] == tr("set_guide_genre") and sub.actions()[0].isChecked()
assert names[1:] == [gc.genre_name(x) for x in genres.GENRES], names
assert all(not a.isEnabled() for a in sub.actions()[2:])
# Off from the menu: kept, and the cards plain.
sub.actions()[0].toggle()
assert settings.value(gc.KEY) == "false" and not grid._genre_on
assert blocks["Match"]["item"].brush().color().name() == plain
m2 = QMenu()
grid._genre_menu(m2)
assert len(m2.actions()[0].menu().actions()) == 1     # the switch alone
grid.set_genre_colours(True)
assert blocks["Match"]["item"].brush().color().name() == sport

# The programme's menu says what the guide says of it, at its head.
from PyQt6.QtCore import QPoint
shown = []
import dopeiptv.ui.epg_grid as eg
eg.popup_menu_over_video = lambda menu, pos: shown.append([a.text() for a in menu.actions()])
grid._block_at = lambda pos: blocks["Show"]["data"]
grid._context_at(None, QPoint(0, 0))
assert shown[0][0] == gc.facts_words(blocks["Show"]["data"]["prog"], genre=True).replace("&", "&&"), shown[0]
d.deleteLater()
app.processEvents()

# The channel card says it beside what is on now.
w.channel_card.set_now("21:00", "Show", 0.5, "", facts="S2 E5 · Thin Ice · New")
assert w.channel_card.now_facts.text() == "S2 E5 · Thin Ice · New" and not w.channel_card.now_facts.isHidden()
w.channel_card.set_now("21:00", "Show", 0.5, "")
assert w.channel_card.now_facts.isHidden()

# Record series: "Only new episodes" kept with the rule, said in its row.
def answer(self):
    if self.windowTitle() == tr("series_title"):
        box = [c for c in self.findChildren(QCheckBox) if c.text() == tr("series_new_only")][0]
        assert box.accessibleDescription()
        box.setChecked(True)
        return 1
    return 0
QDialog.exec = answer
rule = w._record_series(w.client.live_streams(None)[0], "The Show")
assert rule and sr.new_only(rule), rule
assert tr("series_new_only") in w._series_rule_label(rule)
print("GENRES_OK", flush=True)
"""


def test_the_guide_colours_its_cards_and_says_what_it_knows():
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    for _attempt in (1, 2):
        out = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                             capture_output=True, text=True, timeout=180)
        if "GENRES_OK" in out.stdout:
            return
        if "AssertionError" in out.stderr:
            break
    raise AssertionError(out.stdout + out.stderr[-4000:])
