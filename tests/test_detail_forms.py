"""The detail column's forms (1.7.2): a film's, a series' or an episode's
(ui/detail_media.py), a live channel's card and its programmes
(ui/detail_channel.py), a cast member's page (ui/person_page.py), and the
window's side of them (mw_detail_media, mw_detail_channel, mw_person):
one rating, the cast once, nothing played by a pick, words as words."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_REPO_ROOT = str(Path(__file__).resolve().parents[1])


@pytest.fixture(scope="module")
def app():
    pytest.importorskip("PyQt6")
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


# -- the film's form -------------------------------------------------------------------

def test_the_film_form_shows_one_rating_and_its_own_words(app):
    from PyQt6.QtCore import Qt

    from dopeiptv.ui import a11y
    from dopeiptv.ui.detail_media import MediaDetail
    md = MediaDetail()
    md.resize(420, 600)
    md.show()
    md.set_head("<b>Dune</b>", "2021 · 2 h 35 min", "")
    assert md.title.text() == "<b>Dune</b>"                 # words, never markup
    assert md.title.textFormat() == Qt.TextFormat.PlainText
    assert md.rating.isHidden()
    md.set_rating("7.8", "TMDB", "Rating on TMDB")
    assert not md.rating.isHidden()
    md.set_rating("", "", "")
    assert md.rating.isHidden()
    for kind, word in (("play", "Play"), ("continue", "Continue"), ("pause", "Pause"),
                       ("episodes", "Episodes")):
        md.set_primary(kind, word)
        assert md.primary_kind() == kind and md.play.accessibleName() == word
    md.set_download(None)
    assert md.download.isHidden()
    for kind in ("download", "ring", "paused", "alert", "check"):
        md.set_download(kind, 0.4, "Words")
        assert not md.download.isHidden() and md.download.kind == kind
    md.set_toggles(None, True)
    assert md.favorite.isHidden() and not md.later.isHidden() and md.later.isChecked()
    md.set_extra(cast=True, more=True)
    md.set_plot('A <img src="http://x/p.png"> plot')
    assert md.plot.label.textFormat() == Qt.TextFormat.PlainText
    assert a11y.unnamed(md) == [], a11y.unnamed(md)


def test_the_cast_is_one_row_until_opened_and_clickable_only_with_tmdb(app):
    from dopeiptv.ui.detail_media import TILE_W, CastGrid
    grid = CastGrid()
    grid.resize(300, 300)
    grid.show()
    people = [(f"Person {i}", f"Role {i}", None, i) for i in range(8)]
    clicked = []
    grid.person.connect(lambda n, i: clicked.append((n, i)))
    grid.set_people(people)
    app.processEvents()
    shown = [t for t in grid.tiles if t.isVisibleTo(grid)]
    assert 0 < len(shown) < 8 and not grid.toggle.isHidden()
    grid.toggle.click()
    assert all(t.isVisibleTo(grid) for t in grid.tiles)
    grid.tiles[2].clicked.emit()
    assert clicked == [("Person 2", 2)]
    grid.set_people(people[:2], None, clickable=False)
    grid.tiles[0].clicked.emit()
    assert clicked == [("Person 2", 2)]                      # no page without TMDB
    assert grid.tiles[0].toolTip() == ""
    grid.set_people([])
    assert grid.isHidden()
    # A wider column holds more of them in its row - never six with ever
    # wider gaps - and the chevron goes once every one fits.
    grid.set_people(people)
    grid.resize(1100, 300)
    app.processEvents()
    shown = [t for t in grid.tiles if t.isVisibleTo(grid)]
    assert len(shown) == 8 and grid.toggle.isHidden(), len(shown)
    gaps = {shown[i + 1].x() - shown[i].x() for i in range(len(shown) - 1)}
    assert max(gaps) < 2 * TILE_W + 16, gaps
    grid.resize(500, 300)
    app.processEvents()
    assert len([t for t in grid.tiles if t.isVisibleTo(grid)]) == (500 + 8) // (TILE_W + 8)
    assert not grid.toggle.isHidden()


def test_nothing_in_the_column_is_ever_a_window_of_its_own(app):
    """A widget shown before it has a parent is a window of its own for a
    moment: on GNOME the pointer then spins for the activation token it
    never uses. The cast's part line was one - each film whose cast TMDB
    named spun the pointer as its form filled in."""
    from PyQt6.QtCore import QEvent, QObject
    from PyQt6.QtWidgets import QVBoxLayout, QWidget

    from dopeiptv.ui.detail_channel import ChannelCard, ProgrammeList
    from dopeiptv.ui.detail_media import MediaDetail
    host = QWidget()
    lay = QVBoxLayout(host)
    md, card, progs = MediaDetail(), ChannelCard(), ProgrammeList()
    for w in (md, card, progs):
        lay.addWidget(w)
    host.resize(520, 900)
    host.show()
    app.processEvents()
    windows = []

    class Spy(QObject):
        def eventFilter(self, obj, ev):
            if ev.type() == QEvent.Type.Show and isinstance(obj, QWidget) \
                    and obj.isWindow() and obj is not host:
                windows.append(type(obj).__name__)
            return False
    spy = Spy()
    app.installEventFilter(spy)
    try:
        people = [(f"Person {i}", f"Role {i}", None, i) for i in range(9)]
        for look in ("photos", "names", "off", "photos"):
            md.set_cast_look(look)
            md.set_people(people, None, True)
            app.processEvents()
        md.people.toggle.click()
        md.set_people([(n, "", u, i) for n, _r, u, i in people], None, False)
        md.set_progress(0.4, "32 min left")
        md.set_progress(None)
        app.processEvents()
    finally:
        app.removeEventFilter(spy)
    assert windows == [], windows
    host.close()


# -- the channel's card and its programmes ---------------------------------------------

def test_a_programme_to_come_offers_record_and_remind_only_while_the_keys_are_on_it(app):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest

    from dopeiptv.ui.detail_channel import ProgrammeList
    lst = ProgrammeList()
    lst.resize(400, 400)
    lst.show()
    got = []
    lst.record.connect(lambda d: got.append(("record", d)))
    lst.menu.connect(lambda d, _at: got.append(("menu", d)))
    lst.set_groups([("Later today", [
        {"when": "20:00", "title": "Quiz", "kind": "later", "booked": None, "data": 0},
        {"when": "21:00", "title": "News", "kind": "later", "booked": None, "data": 1},
        {"when": "22:00", "title": "Film", "kind": "later", "booked": "rec", "data": 2}]),
        ("Earlier today · archive", [
            {"when": "08:00", "title": "Morning", "kind": "past", "booked": None, "data": 3}])])
    app.processEvents()
    first, later, booked, past = lst.rows
    first.setFocus()                                   # the keys elsewhere
    app.processEvents()
    assert later.rec_btn.isHidden() and later.remind_btn.isHidden()
    later.setFocus()
    app.processEvents()
    assert not later.rec_btn.isHidden() and not later.remind_btn.isHidden()
    later.rec_btn.click()
    assert got[-1] == ("record", 1)
    QTest.keyClick(later, Qt.Key.Key_Return)
    assert got[-1] == ("menu", 1)
    assert not booked.mark.isHidden() and booked.mark.text()          # REC said
    assert not past.watch_btn.isHidden() and past.rec_btn.isHidden()
    lst.set_groups([("", [{"when": "1/1 10:00", "title": "Old", "kind": "old",
                           "booked": None, "data": 4}])], note="Old guide")
    (old,) = lst.rows
    old.setFocus()
    app.processEvents()
    assert old.rec_btn.isHidden() and old.watch_btn.isHidden()


def test_the_channel_card_hides_what_it_has_none_of(app):
    from dopeiptv.ui.detail_channel import ChannelCard
    card = ChannelCard()
    card.show()
    card.set_channel("SVT1", "Channel 1 · News")
    card.set_now(None)
    assert card.now.isHidden()
    card.set_now("21:00 – 22:00", "<i>Rapport</i>", 0.5, "Words")
    assert not card.now.isHidden() and card.now_title.text() == "<i>Rapport</i>"
    card.set_actions(record=False, start=False, favorite=None, guide=False)
    assert card._acts.isHidden()
    card.set_actions(record=True, start=False, favorite=True, guide=True)
    assert not card.record.isHidden() and card.start.isHidden() and card.favorite.isChecked()


def test_channel_without_guide_keeps_its_actions_in_the_header_when_they_fit(app):
    from PyQt6.QtCore import Qt

    from dopeiptv.i18n import tr
    from dopeiptv.ui.detail_channel import ChannelCard
    card = ChannelCard()
    card.set_channel("Curiosity Stream HD SE", "Sweden")
    card.set_now(None, no_guide=True)
    card.set_actions(False, False, False, True)
    card.show()
    hits = []
    card.favorite_toggled.connect(hits.append)
    for direction in (Qt.LayoutDirection.LeftToRight, Qt.LayoutDirection.RightToLeft):
        card.setLayoutDirection(direction)
        for width in (620, 320, 620):
            card.resize(width, card.heightForWidth(width))
            app.processEvents()
            actions = card._acts.geometry()
            assert not card.name.geometry().intersects(actions)
            assert not card.line.geometry().intersects(actions)
            assert card._acts.rect().contains(card.guide.geometry())
            assert card._acts.rect().contains(card.favorite.geometry())
            assert (actions.center().y() < card.art.geometry().bottom()) == (width >= 400)
            assert tr("epg_no_guide_available") in card.line.text()
    card.favorite.click()
    assert hits == [True]
    card.set_now("21:00 – 22:00", "News", 0.5)
    card.set_actions(True, False, True, True)
    app.processEvents()
    assert card.line.text() == "Sweden" and card.favorite.isChecked()
    assert card._acts.y() > card.now.y()
    card.close()


def test_the_channel_cards_buttons_are_one_height(app):
    """Record this programme and From the start as tall as Favorite and
    Show in the guide beside them - and the film form's buttons."""
    from dopeiptv.ui.detail_channel import ChannelCard
    from dopeiptv.ui.detail_media import ACTION_H
    card = ChannelCard()
    card.resize(560, 400)
    card.show()
    card.set_now("21:00 – 22:00", "Rapport", 0.5, "Words")
    card.set_actions(record=True, start=True, favorite=False, guide=True)
    app.processEvents()
    heights = {b.objectName() or type(b).__name__: b.height()
               for b in (card.record, card.start, card.favorite, card.guide)}
    assert set(heights.values()) == {ACTION_H}, heights
    card.start.setFocus()                    # the focus ring does not grow it
    app.processEvents()
    assert card.start.height() == ACTION_H
    tops = {b.geometry().top() for b in (card.record, card.start, card.favorite, card.guide)}
    assert len(tops) == 1                    # one row, lined up


# -- a cast member's page ---------------------------------------------------------------

def test_a_click_on_a_title_of_theirs_picks_it_and_never_plays(app):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest

    from dopeiptv.ui.person_page import PersonPage, poster_card
    page = PersonPage()
    page.resize(700, 600)
    page.show()
    page.set_person("Jane Doe")
    picked, played, back = [], [], []
    page.picked.connect(picked.append)
    page.activated.connect(played.append)
    page.back_requested.connect(lambda: back.append(1))
    page.set_counts(2, 0)
    assert page.chips["vod"].isHidden() and page.chips["all"].isHidden()   # one kind: no chips
    page.set_counts(2, 1)
    assert not page.chips["vod"].isHidden() and not page.chips["series"].isHidden()
    page.set_cards([poster_card("Film A", "2020", "", "vod:1", ({"stream_id": 1}, "vod")),
                    poster_card("Show B", "2021", "", "series:2", ({"series_id": 2}, "series"))])
    app.processEvents()
    v = page.view
    QTest.mouseClick(v.viewport(), Qt.MouseButton.LeftButton,
                     pos=v.visualRect(v.model_.index(1, 0)).center())
    app.processEvents()
    assert picked and picked[-1][1] == "series" and played == []
    QTest.keyClick(page, Qt.Key.Key_Escape)
    assert back == [1]


# -- the window's side --------------------------------------------------------------------

_CHILD = r"""
import os, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["XDG_DATA_HOME"] = tempfile.mkdtemp()
from datetime import datetime, timedelta
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tmp)
s = QSettings(os.path.join(tmp, "s.ini"), QSettings.Format.IniFormat)
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui.main_window import MainWindow

def settle(cond, secs=10):
    end = time.time() + secs
    while not cond() and time.time() < end:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()
    assert cond(), "timed out"

class FakeTmdb:
    asked = []
    def get(self, *a, **k): return None
    def is_resolved(self, *a, **k): return False
    def get_full(self, title, kind, cb): return None
    def flush(self): pass
    def resolve_person_id(self, name, cb):
        self.asked.append(("id", name)); return 77
    def get_person_credits(self, pid, cb):
        self.asked.append(("credits", pid)); return ["Sintel", "Not In The Source"]
    def __getattr__(self, name): return lambda *a, **k: None

w = MainWindow(DemoClient(), s, PlaylistStore(s))
w.cover.resolver = FakeTmdb()
w.resize(1440, 900)
w.show()
settle(lambda: w.list_model.rowCount() > 0)
md = w.media_detail

# -- one rating: TMDB's in place of the provider's, never the other way ------------------
film = {"stream_id": 902, "name": "Sintel", "rating": "6.1", "year": "2010"}
w._current_key = w._item_key(film)
w._detail_name = "Sintel"
w._detail_frame("media", "Sintel")
w._md_begin(film, "vod")
assert not md.rating.isHidden() and md.rating.toolTip() == tr("detail_rating_provider"), md.rating.toolTip()
w._apply_media_card({"rating": 7.4, "imdb_id": "tt1727587",
                     "cast": [{"name": "Halina Reijn", "character": "Sintel", "person_id": 5,
                               "profile_url": None}]})
assert md.rating.toolTip() == tr("detail_rating_tmdb") and not md.imdb.isHidden()
w._md_from_info({"rating": "3.0", "cast": "Someone Else, Another One", "plot": "A girl and a dragon."})
assert md.rating.toolTip() == tr("detail_rating_tmdb")             # still TMDB's: one rating
# -- the cast once: TMDB's, with the part each plays --------------------------------------
assert [t.name for t in md.people.tiles] == ["Halina Reijn"], [t.name for t in md.people.tiles]
assert md.people.tiles[0].role == "Sintel"
assert md.plot.text() == "A girl and a dragon."
import dopeiptv.core.xdg as xdg
opened = []
xdg.open_url = opened.append
md.imdb.click()                                                    # the browser, nothing fetched
assert opened == ["https://www.imdb.com/title/tt1727587/"], opened
# -- a cast member's page: their titles at the source, a pick plays nothing ---------------
before = (getattr(w, "_last_playback", None) or {}).get("key")
place = w._place
md.people.tiles[0].clicked.emit()
assert w._person_page_showing()
page = w._person_page
settle(lambda: page.view.model_.rowCount() == 1)
card = page.view.item_at(0)
assert card.title == "Sintel", card.title
assert ("credits", 5) in FakeTmdb.asked                           # by its TMDB id, no name lookup
page.picked.emit(card.data)
app.processEvents()
assert w._detail_mode == "media" and md.title.text() == "Sintel" and w._md_elsewhere
assert (getattr(w, "_last_playback", None) or {}).get("key") == before   # nothing played
assert w._person_page_showing()                                     # the page stays
w._leave_person_page()
assert not w._person_page_showing() and w._place == place
# A provider's name with no TMDB id is looked up first.
w._open_person_page("Plain Name", None)
assert ("id", "Plain Name") in FakeTmdb.asked
w._pages_give_way()
assert not w._person_page_showing()

# -- TMDB's answer kept from before: the poster asks TMDB first, the answer comes
# at once, and the form begins after it - the cast with their photos stays ---------------
kept = {"rating": 8.1, "imdb_id": "tt0000001",
        "cast": [{"name": "Kept Person", "character": "Lead", "person_id": 9,
                  "profile_url": "https://image.tmdb.org/t/p/w185/kept.jpg"}]}
FakeTmdb.get_full = lambda self, title, kind, cb: kept
photos = []
w.poster_art.get = lambda url, cb, *a, **k: photos.append(url)
film2 = {"stream_id": 903, "name": "Kept Film"}
w._tmdb_details = None
w._current_key = w._item_key(film2)
w._detail_name = "Kept Film"
w._detail_frame("media", "Kept Film")
w._load_detail_poster(film2, True, "vod")                          # TMDB answers at once
w._md_begin(film2, "vod")                                          # ...and the form begins after
assert [t.name for t in md.people.tiles] == ["Kept Person"], [t.name for t in md.people.tiles]
assert md.people.tiles[0].role == "Lead"
assert "https://image.tmdb.org/t/p/w185/kept.jpg" in photos, photos  # the photo asked for
assert md.rating.toolTip() == tr("detail_rating_tmdb") and not md.imdb.isHidden()
w._md_from_info({"cast": "Provider Name"})                         # the provider's names come later
assert [t.name for t in md.people.tiles] == ["Kept Person"]
assert not w.play_mpv.isHidden()                                   # the poster keeps its button
# The cast as Settings says (Posters and info > Cast under a title): a line
# of names under the director - each its titles on a click -, or none.
from dopeiptv.ui.detail_media import CAST_KEY, PHOTO
assert PHOTO <= 48, "small enough to sit under the plot"
md.set_cast_look("names")
assert not md.people.tiles and not md.cast_line.isHidden()
assert [b.accessibleName() for b in md.cast_line.names] == ["Kept Person"]
asked = []
md.person_clicked.connect(lambda n, i: asked.append(n))
md.cast_line.names[0].click()
assert asked == ["Kept Person"], asked
md.set_cast_look("off")
assert not md.people.tiles and md.cast_line.isHidden() and md.people.isHidden()
md.set_cast_look("photos")
assert [t.name for t in md.people.tiles] == ["Kept Person"] and md.cast_line.isHidden()
s.setValue(CAST_KEY, "names")                                      # the form reads it as it begins
w._md_begin(film2, "vod")
assert md._cast_look == "names"
s.setValue(CAST_KEY, "photos")
w._md_begin(film2, "vod")
assert md._cast_look == "photos"
# ...while the film is not what plays: playing or paused, its Pause is the
# form's own button and the player's - the poster's goes, and comes back.
_real_state = w._overlay_state
for state, hidden in (("pause", True), ("resume", True), ("play", False)):
    w._overlay_state = lambda s=state: s
    w._apply_play_icon()
    assert w.play_mpv.isHidden() is hidden, state
# How far it got and the minutes left: only while the film is not what
# plays - the player's own timeline says it then, and moves - and read
# again once it stops.
_real_progress = w._film_progress
w._film_progress = lambda it: (600.0, 1500.0)
w._overlay_state = lambda: "play"
w._md_begin(film2, "vod")
assert not md.bar.isHidden() and md.bar.value() == 400 and not md.left.isHidden()
for state in ("pause", "resume"):
    w._overlay_state = lambda s=state: s
    w._apply_play_icon()
    assert md.bar.isHidden() and md.left.isHidden(), state
w._film_progress = lambda it: (1200.0, 1500.0)                      # watched on
w._overlay_state = lambda: "play"
w._apply_play_icon()
assert not md.bar.isHidden() and md.bar.value() == 800
w._film_progress = _real_progress
w._overlay_state = _real_state
del w.poster_art.get
FakeTmdb.get_full = lambda self, title, kind, cb: None
# -- an episode: a film's buttons - Favorite and Watch later its series', Cast its own -----
series = {"series_id": 31, "name": "Some Show", "cover": ""}
ep = {"id": "4401", "title": "Pilot", "episode_num": 1, "season": 1, "container_extension": "mkv"}
w._md_begin(ep, "episode", series)
assert not md.favorite.isHidden() and not md.later.isHidden() and not md.cast.isHidden()
assert not md.favorite.isChecked() and not w.series_favs.is_favorite(31)
md.favorite.click()
assert w.series_favs.is_favorite(31) and md.favorite.isChecked()
md.later.click()
assert w.is_on_watchlist(series, "series") and md.later.isChecked()
cast_to = []
_real_cast = w._open_cast_dialog
w._open_cast_dialog = lambda it, *a: cast_to.append((dict(it), w.series_ctx))
md.cast.click()
assert cast_to and cast_to[0][0]["id"] == "4401" and cast_to[0][1] is series, cast_to
assert "_series_ctx" not in cast_to[0][0]
w._open_cast_dialog = _real_cast
md.favorite.click()
md.later.click()
assert not w.series_favs.is_favorite(31) and not w.is_on_watchlist(series, "series")
# The series itself on its page: its Favorite, nothing to cast.
w._md_begin({"name": "Some Show", "_kind": "episode", "_series_ctx": series}, "episode", series)
assert not md.favorite.isHidden() and not md.later.isHidden() and md.cast.isHidden()
# A local library's episode: none of them, as a local film.
w._md_begin({"id": "x", "_path": "/v/a.mkv"}, "episode", {"name": "Local", "_local": True})
assert md.favorite.isHidden() and md.later.isHidden() and md.cast.isHidden()
# -- a channel: its programmes under their days, a booked one marked ----------------------
ch = {"name": "Kanal Ett", "stream_id": 7, "stream_icon": "", "category_id": "x"}
w._current_key = w._item_key(ch)
w._detail_frame("channel", "Kanal Ett")
w._dc_begin(ch)
now = datetime.now().astimezone().replace(second=0, microsecond=0)
def entry(title, start, stop):
    return {"_plain": True, "title": title, "description": title + " words",
            "start_timestamp": int(start.timestamp()), "stop_timestamp": int(stop.timestamp())}
later = now + timedelta(minutes=50)
tomorrow = (now + timedelta(days=1)).replace(hour=20, minute=0)
w.rec.jobs.append({"id": "j1", "status": "scheduled", "stream_key": "7",
                   "prog_start": float(int(later.timestamp())), "title": "Next"})
w._show_epg([entry("On now", now - timedelta(minutes=10), now + timedelta(minutes=20)),
             entry("Next", later, later + timedelta(minutes=30)),
             entry("Tomorrow's", tomorrow, tomorrow + timedelta(hours=1))], w._current_key)
card = w.channel_card
assert card.now_title.text() == "On now" and card.desc.text() == "On now words"
heads = [p.accessibleName() for p in w.prog_list._parts if p not in w.prog_list.rows]
assert tr("detail_tomorrow") in heads, heads
rows = {r._full_title: r for r in w.prog_list.rows}
assert rows["Next"].booked == "rec" and rows["Tomorrow's"].booked is None
assert not card.record.isHidden()
w._dc_show(None, [], [], [])
assert not w.prog_list._parts and tr("epg_no_guide_available") in card.line.text()
w._dc_show(None, [{"title": "Next", "start": later, "stop": tomorrow}], [], [])
assert w.prog_list.rows and tr("epg_no_guide_available") not in card.line.text()
w.rec.jobs.pop()
# -- a programme ends, the guide has a gap, the next one begins: the minute's tick alone ------
import dopeiptv.ui.mw_detail as _md, dopeiptv.ui.mw_detail_channel as _mdc
class Clock(datetime):
    at = now
    @classmethod
    def now(cls, tz=None):
        return cls.at if tz is None else cls.at.astimezone(tz)
_md.datetime = _mdc.datetime = Clock
asked = []
w._request_epg = lambda it=None: asked.append(it)
def at(minutes):
    Clock.at = now + timedelta(minutes=minutes)
    w._refresh_progress()
    return card.now_title.text() if not card.now.isHidden() else None
def fresh(ask=True):
    w._dc_begin(ch)
    w._dc_ask = ask
    Clock.at = now
    w._show_epg([entry("On now", now - timedelta(minutes=10), now + timedelta(minutes=20)),
                 entry("Next", later, later + timedelta(minutes=30)),
                 entry("Last", later + timedelta(minutes=40), later + timedelta(minutes=60))],
                w._current_key)
fresh()
assert at(19) == "On now"
assert at(20) is None and card.record.isHidden(), "the ended one is shown as if on now"
assert [r._full_title for r in w.prog_list.rows] == ["Next", "Last"]
assert at(49) is None and at(50) == "Next" and not card.record.isHidden()
assert [r._full_title for r in w.prog_list.rows] == ["Last"]
assert at(80) is None and at(90) == "Last" and asked == []
# The programmes used up: the provider asked once, then left alone.
assert at(110) is None and at(111) is None and at(112) is None and asked == [ch], asked
# The words over the picture follow: the channel's name alone in the gap.
said = []
class Words:
    def set_overlay_info(self, text): said.append(text)
    def __getattr__(self, _n): return lambda *a, **k: None
kept, w.player = w.player, Words()
w._playing_group, w._playing_key = "live", w._current_key
fresh()
assert "On now" in said[-1]
at(20)
assert said[-1] == w._detail_name, said[-1]
at(50)
assert "Next" in said[-1]
# No guide at hand says nothing of the programme: the words stay.
n = len(said)
w._show_epg([], w._current_key)
assert len(said) == n
w._playing_group = w._playing_key = None
fresh()
at(20)
assert len(said) == n, "a channel only picked says nothing over the picture"
w.player = kept
asked.clear()
# What plays privately: never asked - the guide in memory has more, or nothing does.
asked.clear()
fresh(ask=False)
assert at(110) is None and asked == []
fresh()
w.xmltv.is_loaded = lambda: True
w._dc_guide_rows = lambda it, since: [
    entry("More", now + timedelta(minutes=110), now + timedelta(minutes=140))]
assert at(110) == "More" and asked == []
# Another source's channel: from its own guide, never left as it was.
xs, w._xs_listings = [], lambda it: xs.append(it)
w._dc_item = dict(ch, _xs="other")
assert at(140) is None and len(xs) == 1 and asked == []
del w._request_epg
w._dc_item, w._dc_ask = ch, False
from dopeiptv.ui import mw_detail as _m
_m.run_async = lambda *a, **k: asked.append(a)
Clock.at = now + timedelta(minutes=111)
w._request_epg()                    # a guide came in: the private one's from memory too
assert asked == [] and card.now_title.text() == "More"
# The rows of a list that is no TV place are painted again each minute.
painted = []
w.mode, w.listw.isVisible = "fav", lambda: True
w.listw.viewport = lambda: type("V", (), {"update": lambda self: painted.append(1)})()
w._refresh_progress()
assert painted == [1]
print("ok", flush=True)
os._exit(0)
"""


def test_the_window_side_of_the_forms():
    pytest.importorskip("PyQt6")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen",
               PYTHONPATH=_REPO_ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""))
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                         capture_output=True, text=True, timeout=180)
    assert out.returncode == 0 and out.stdout.strip().endswith("ok"), \
        out.stdout[-3000:] + out.stderr[-4000:]


def test_a_cast_members_part_from_tmdb_is_one_short_line():
    from dopeiptv.providers.metadata import ROLE_MAX, _role
    assert _role("  Paul\n Atreides ") == "Paul Atreides"
    assert _role(None) == "" and _role(5) == ""
    assert len(_role("x" * 500)) == ROLE_MAX

