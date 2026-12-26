"""The Sport view (core/sport.py, providers/epg.XmltvGuide.airings_where,
ui/sport_list.py, ui/epg_grid.py's Sport button, TV mode Home's Sport
shelf): what sport is on now and later, from the guide's categories, across
the channels the lists show; the guide offset counted; nothing loaded for
it; one event per title and start whatever channels carry it."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from datetime import datetime, timezone

from dopeiptv.core import genres, sport
from dopeiptv.providers.epg import XmltvGuide, parse_xmltv_full

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _p(title, start, stop, cats=("Sports",)):
    return {"title": title, "start_timestamp": start, "stop_timestamp": stop,
            "categories": cats}


def test_events_one_per_title_and_start_on_now_first():
    now = 1_000_000.0
    a, b, c = {"name": "A HD"}, {"name": "A SD"}, {"name": "B"}
    airs = [
        (a, _p("Derby", now - 600, now + 3000)),
        (b, _p("derby", now - 600, now + 3000)),          # the same, another copy
        (c, _p("Later match", now + 7200, now + 9000)),
        (c, _p("Earlier", now + 3600, now + 5400)),
        (c, _p("Over", now - 7200, now - 60)),            # over
        (c, _p("Far", now + sport.AHEAD_S + 60, now + sport.AHEAD_S + 999)),
        (c, _p("", now, now + 60)),                        # no title
        (c, {"title": "Bad", "start_timestamp": "x", "stop_timestamp": None}),
    ]
    evs = sport.events(airs, now)
    assert [e.title for e in evs] == ["Derby", "Earlier", "Later match"]
    assert evs[0].channels == (a, b) and evs[0].channel is a
    assert evs[0].on_now(now) and evs[0].progress(now) == 600 / 3600
    assert evs[1].progress(now) is None
    assert sport.events(airs, now, most=1) == evs[:1]


def test_the_guide_offset_moves_what_is_on_now():
    now = 1_000_000.0
    airs = [({"name": "A"}, _p("Match", now - 1800, now - 60))]
    assert sport.events(airs, now) == []
    # The guide runs ten minutes early: it airs until now + 9 min.
    evs = sport.events(airs, now, delay_s=600)
    assert evs and evs[0].on_now(now) and evs[0].stop == now + 540
    start, stop = sport.window(now, 600)
    assert (start, stop) == (now - 600, now - 600 + sport.AHEAD_S)


def test_sport_refresh_keeps_the_channel_and_source_behind_the_row_current():
    a = {"name": "One", "stream_id": 1, "_xs": "first"}
    b = dict(a, stream_id=2)
    p = _p("Cup", 900, 1200)

    def rows(*channels):
        return sport.events([(ch, p) for ch in channels], now=1000)

    assert not sport.changed(rows(a), rows(dict(a)))
    assert sport.changed(rows(a), rows(b))
    assert sport.changed(rows(a), rows(dict(a, _xs="second")))
    assert sport.changed(rows(a, b), rows(b, a))
    assert sport.changed(rows(a, b), rows(a, dict(b, _xs="second")))


def test_sport_actions_use_the_first_channels_clock_without_changing_the_guide():
    first = _p("Cup", 1000, 1300)
    second = _p("Cup", 1000, 1500)
    for delay in (-120, 0, 120):
        ev, = sport.events([({"name": "One"}, first), ({"name": "Two"}, second)],
                           now=500, delay_s=delay)
        assert ev.channel["name"] == "One"
        assert (ev.start, ev.stop) == (1000 + delay, 1300 + delay)
        assert ev.entry == _p("Cup", ev.start, ev.stop)
    assert first == _p("Cup", 1000, 1300) and second == _p("Cup", 1000, 1500)


def test_sections_by_the_local_calendar():
    noon = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0).timestamp()
    ch = {"name": "A"}
    evs = sport.events([(ch, _p("Now", noon - 60, noon + 60)),
                        (ch, _p("Tonight", noon + 3600 * 8, noon + 3600 * 9)),
                        (ch, _p("Tomorrow", noon + 3600 * 14, noon + 3600 * 15))], noon)
    got = [(s, [e.title for e in items]) for s, items in sport.sections(evs, noon)]
    assert got == [(sport.NOW, ["Now"]), (sport.TODAY, ["Tonight"]),
                   (sport.TOMORROW, ["Tomorrow"])]
    assert not sport.changed(evs, list(evs)) and sport.changed(evs, evs[1:])


def test_fixture_titles_need_sport_evidence_and_two_opponents():
    for title, subtitle in [
        ("Allsvenskan", "Malmö - Kalmar 2–1"),
        ("Malmö FF–AIK", ""),
        ("AIK-Malmö FF", ""),
        ("IFK Göteborg - Malmö FF", ""),
        ("Fotboll: Sverige–Norge", ""),
        ("Premier League: Arsenal v Chelsea", ""),
        ("SHL", "HV71 – Rögle"),
        ("Lakers vs. Celtics", "NBA"),
        ("Live: UEFA Champions League", "Inter - Liverpool"),
    ]:
        assert sport.fixture(title, subtitle), (title, subtitle)
    for title, subtitle in [
        ("Allsvenskan", ""),
        ("AIK", "Malmö FF"),
        ("Malmö FF - Årsmöte", ""),
        ("Fotboll - Allsvenskan", ""),
        ("Premier League - Highlights", ""),
        ("NBA: Pre-game", ""),
        ("Ford v Ferrari", ""),
        ("Batman vs Superman", ""),
        ("Sverige - Norge", ""),
        ("Sportnytt", "AIK – Malmö FF"),
        ("Dokumentär: AIK–Malmö FF", ""),
        ("News", "Premier League: Arsenal vs Chelsea"),
        ("Allsvenskan", "Höjdpunkter: Malmö FF – AIK"),
        ("NBA", "2026-03-01"),
        ("SHL: 4–3", ""),
        ("AIK–Malmö FF" + "x" * 10000, ""),
    ]:
        assert not sport.fixture(title, subtitle), (title, subtitle)


def test_fixture_fallback_is_display_only_and_never_overrides_another_genre():
    now = time.time()
    guide = XmltvGuide(None)
    channels = [{"name": "First", "epg_channel_id": "one.se"},
                {"name": "Second", "epg_channel_id": "two.se"}]
    xml = _xmltv(now, [
        ("one.se", "AIK - Malmö FF", now - 60, now + 600, ""),
        ("one.se", "Batman vs Superman", now + 600, now + 1800, ""),
        ("two.se", "Premier League: Arsenal v Chelsea", now, now + 600, "<category>News</category>"),
        ("two.se", "SHL: HV71 - Rögle", now + 600, now + 1200, "<category>Children</category>"),
        ("two.se", "Allsvenskan", now + 1200, now + 1800,
         "<sub-title>Malmö - Kalmar</sub-title><category>Other</category>"),
        ("two.se", "Tennis", now + 1800, now + 2400, "<category>Tennis</category>"),
        ("two.se", "AIK – Malmö FF", now + 2400, now + 3000,
         '<episode-num system="xmltv_ns">0.1.</episode-num>'),
    ])
    guide._by_id, guide._by_name, guide._meta = parse_xmltv_full(xml, 7)
    guide._loaded = True
    bounds = (now, now + 86400, genres.SPORT)

    def titles(**options):
        return [p["title"] for _, p in guide.airings_where(channels, *bounds, **options)]

    assert titles() == ["Tennis"]
    assert titles(fallback=sport.fixture) == ["AIK - Malmö FF", "Allsvenskan", "Tennis"]
    assert titles(fallback=sport.fixture, limit=1, keep=lambda p: p.get("subtitle")) == ["Allsvenskan"]
    assert not guide._meta.get("one.se")  # no XMLTV facts on that entire channel


def _xmltv(now: float, progs=None) -> bytes:
    def t(ts):
        return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y%m%d%H%M%S +0000")
    progs = progs or [
        ("one.se", "Allsvenskan", now - 600, now + 3000, "<category>Fotboll</category>"),
        ("one.se", "Nyheter", now + 3000, now + 3600, "<category>News</category>"),
        ("two.se", "Kids football", now - 60, now + 600,
         "<category>Children</category><category>Sport</category>"),
        ("two.se", "No category", now - 60, now + 600, ""),
        ("two.se", "Tennis", now + 7200, now + 9000, "<category>Tennis</category>"),
    ]
    body = "".join(f'<programme channel="{c}" start="{t(a)}" stop="{t(b)}">'
                   f"<title>{title}</title>{cats}</programme>" for c, title, a, b, cats in progs)
    return (f'<?xml version="1.0"?><tv><channel id="one.se"><display-name>One</display-name>'
            f'</channel><channel id="two.se"><display-name>Two</display-name></channel>{body}</tv>'
            ).encode()


def test_the_guide_finds_sport_in_memory_only():
    now = time.time()
    g = XmltvGuide(None)
    chans = [{"name": "One", "epg_channel_id": "one.se"}, {"name": "Two", "epg_channel_id": "two.se"},
             {"name": "Gone", "epg_channel_id": "gone.se"}]
    assert g.airings_where(chans, now, now + 86400, genres.SPORT) == []     # nothing loaded
    g._by_id, g._by_name, g._meta = parse_xmltv_full(_xmltv(now), 7)
    g._loaded = True
    got = g.airings_where(chans, now, now + 86400, genres.SPORT)
    assert [(c["name"], p["title"]) for c, p in got] == [("One", "Allsvenskan"), ("Two", "Tennis")]
    assert g.airings_where(chans, now, now + 86400, genres.SPORT, limit=1)[0][1]["title"] == "Allsvenskan"
    # Only the channels handed in: a channel the lists hide is never looked at.
    assert [p["title"] for _c, p in g.airings_where(chans[1:], now, now + 86400, genres.SPORT)] == \
        ["Tennis"]


_CHILD = r"""
import os, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtCore import QEvent
from PyQt6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tmp)
s = QSettings(os.path.join(tmp, "s.ini"), QSettings.Format.IniFormat)
s.setValue("tv_inputs", "false")
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.providers.epg import parse_xmltv_full
from dopeiptv.ui import a11y
import dopeiptv.ui.main_window as mw
import dopeiptv.ui.epg_grid as eg
from tests.test_sport import _xmltv

mw.launch_window = lambda *a, **k: None
ROWS = [{"stream_id": 1, "num": 1, "name": "One", "stream_icon": "", "category_id": "1",
         "epg_channel_id": "one.se"},
        {"stream_id": 2, "num": 2, "name": "Two", "stream_icon": "", "category_id": "1",
         "epg_channel_id": "two.se"}]


class Client(DemoClient):
    def live_categories(self):
        return [{"category_id": "1", "category_name": "Sweden"}]

    def live_streams(self, category_id=None):
        return [dict(r) for r in ROWS]

    def live_url(self, sid, fmt="ts"):
        return f"http://tv.invalid/{sid}.ts"


w = mw.MainWindow(Client(), s, PlaylistStore(s))
now = time.time()
g = w.xmltv
g._by_id, g._by_name, g._meta = parse_xmltv_full(_xmltv(now), 7)
g._loaded = True
g._ensure = lambda *a, **k: None


def spin(secs=0.2):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)


def until(cond, secs=5.0):
    end = time.monotonic() + secs
    while not cond() and time.monotonic() < end:
        spin(0.02)
    return cond()


d = eg.EpgGridDialog(w, [dict(r) for r in ROWS])
grid = d.grid
d.resize(1100, 600)
d.show()
spin(0.3)
assert grid.sport_list is None                      # made only when asked for
grid.sport_btn.click()
lst = grid.sport_list
assert lst is not None and not lst.isHidden() and grid.view.isHidden()
assert until(lambda: lst.model_.rowCount() == 4), lst.model_.rows
kinds = [k for k, _v in lst.model_.rows]
assert kinds == ["head", "event", "head", "event"], kinds
assert lst.model_.event_at(1).title == "Allsvenskan"
assert not a11y.unnamed(grid, visible_only=True), a11y.unnamed(grid, visible_only=True)
assert "Allsvenskan" in lst.model_.data(lst.model_.index(1), Qt.ItemDataRole.AccessibleTextRole)

# The filter narrows it to the channels it leaves.
grid.filter.setText("two")
assert until(lambda: lst.model_.rowCount() == 2), lst.model_.rows
grid.filter.setText("")
assert until(lambda: lst.model_.rowCount() == 4)

# Enter on an event on now tunes its channel; a later one asks its menu.
tuned, menus = [], []
grid._tune = lambda ch: tuned.append(ch["name"])
eg.popup_menu_over_video = lambda m, pos: menus.append([a.text() for a in m.actions()])
lst.setFocus()
lst.step(1)
lst.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
assert tuned == ["One"], tuned
assert lst.step(1) and lst.current_event().title == "Tennis"     # over the heading
lst.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
assert tuned == ["One"] and menus and tr("reminder_add") in menus[-1], menus
assert tr("genre_sport") in menus[-1], menus            # the switch, where the bar has no room
assert not lst.step(1)
grid.sport_btn.click()
assert lst.isHidden() and not grid.view.isHidden()
d.close()

# Nothing in the guide yet: said, never a spinner; nothing loaded for it.
g._loaded = False
d2 = eg.EpgGridDialog(w, [dict(r) for r in ROWS])
d2.grid._set_sport(True)
assert d2.grid.sport_list.model_.rowCount() == 0
d2.close()
g._loaded = True

# Two channels carry the same guide. Changing only the filter must also
# change which channel Enter and the programme menu act on.
copies = [dict(ROWS[0], name="One HD", stream_id=11, tvg_shift=120),
          dict(ROWS[0], name="One SD", stream_id=12, tvg_shift=120)]
d3 = eg.EpgGridDialog(w, copies)
grid = d3.grid
grid.filter.setText("HD")
grid.sport_btn.click()
lst = grid.sport_list
assert until(lambda: lst.model_.rowCount() == 2)
assert lst.step(1) and lst.current_event().channel["stream_id"] == 11
grid.filter.setText("SD")
assert until(lambda: grid._sport_events and grid._sport_events[0].channel["stream_id"] == 12)
grid._tune = lambda ch: tuned.append(ch["stream_id"])
lst.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
assert tuned[-1] == 12, tuned

# The provider's time has passed but the match is still to come on the
# clock. Count both the playlist shift and the guide offset exactly once.
w.settings.setValue("epg_delay_min", 15)
grid._sport_refresh()
start, end = int(now) - 600 + 120 + 900, int(now) + 3000 + 120 + 900
assert until(lambda: lst.model_.event_at(1).start == start)
actions, bookings, boxes = {}, [], []
eg.popup_menu_over_video = lambda m, pos: actions.update({a.text(): a for a in m.actions()})
w._box_record_action = lambda m, ch, title, a, b: boxes.append((ch["stream_id"], a, b))
w.rec.add_job = lambda url, title, a, b, **kw: bookings.append((url, a, b))
assert lst.step(1)
lst.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
actions[tr("reminder_add")].trigger()
assert w.reminders.has(12, start) and w.reminders.all()[0]["stop"] == end
assert boxes == [(12, start, end)], boxes
actions[tr("rec_record_programme")].trigger()
assert bookings == [("http://tv.invalid/12.ts", start, end)], bookings
actions.clear()
lst.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
actions[tr("reminder_remove")].trigger()
assert not w.reminders.has(12, start)
w.settings.setValue("epg_delay_min", 0)
d3.close()

# TV mode: its guide has no Sport button; Home has a Sport shelf.
if w.player is not None:
    w.player.play = lambda *a, **k: True
    w.wake.acquire = w.wake.release = lambda *a, **k: None
    w.show()
    spin(0.4)
    assert w.handle_command({"tv": True})["ok"]
    spin(0.3)
    page = w._tv_page
    home = page.screen("home")
    page.show_screen("home")
    assert until(lambda: home._sport is not None and home._sport.tiles()), "the Sport shelf fills"
    titles = [t.title for t in home._sport.tiles()]
    assert titles == ["Allsvenskan", "Tennis"], titles
    assert home._sport.tiles()[0] in home.focusables()
    played = []
    w._tv_play_channel = lambda ch, lineup=None: played.append(ch["name"])
    questions = []
    w._tv_ask = lambda title, message, options: questions.append((title, message, options))
    home._sport.tiles()[1].click()
    assert not played and questions[0][0] == "Tennis", (played, questions)
    assert tr("reminder_add") in [label for label, _kind in questions[0][2]]
    home._sport.tiles()[0].click()
    assert played == ["One"], played
    page.show_screen("guide")
    gs = page.screen("guide")
    if until(lambda: gs.grid is not None, 3):
        assert gs.grid.sport_btn.isHidden()
print("SPORT_OK", flush=True)
os._exit(0)
"""


def test_the_sport_view_in_the_guide_and_tv_mode():
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=_REPO_ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""))
    r = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                       capture_output=True, text=True, timeout=180)
    assert "SPORT_OK" in r.stdout, r.stdout[-3000:] + r.stderr[-6000:]
