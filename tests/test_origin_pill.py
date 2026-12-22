"""Whose stream it is, in the picture's corner (media/origin_pill.py), and
the card where the picture would be while nothing plays
(ui/server_activity.py).

The pill is the player's: a sibling of the video like the TIMESHIFT pill,
up with the controls - in the docked player while the pointer moves over the
picture and a moment after, with full screen's and an auto-hiding pop-out's
bar - and for its first moments whatever they do;
never for another stream than the one it was told of, never with stats for
nerds in the same corner; the TIMESHIFT and speed pills beside it; a click
opens the window's menu; one line in the picture's middle while the window
waits. Nothing of it is told to mpv: the picture is drawn as it was.
"""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_PLAYER = r"""
import os, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QApplication, QWidget
app = QApplication.instance() or QApplication([])
s = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
from dopeiptv.media import origin_pill
from dopeiptv.media.embedded import EmbeddedPlayer


class Core(dict):
    # mpv as far as the player asks it here: everything it is told noted.
    def __init__(self):
        super().__init__()
        object.__setattr__(self, "told", [])
        object.__setattr__(self, "duration", 5400.0)
        object.__setattr__(self, "pause", False)
    def __setitem__(self, k, v):
        self.told.append(("set", k, v))
        super().__setitem__(k, v)
    def __getattr__(self, name):
        return None
    def command(self, *a):
        self.told.append(("command",) + a)
    def play(self, url):
        self.told.append(("play", url))


def pump(n=5):
    for _ in range(n):
        app.processEvents()


p = EmbeddedPlayer(settings=s)
core = Core()
p.video.mpv = core
p.resize(640, 420)
p.show()
pump(20)
URL = "http://127.0.0.1:9/w_0/x.ts"
p.current_url = URL
p.set_seek_mode("vod")
b, wait = p.origin_btn, p.origin_wait
drawn, filled = [], []


def icon(colour):
    drawn.append(colour)
    pm = QPixmap(14, 14)
    pm.fill()
    return pm


def fill(menu):
    filled.append(menu)
    menu.addAction("Watch only here")
    menu.addAction("Stop here")


def corner():
    tl = p.video.geometry().topLeft()
    return tl.x() + 12, tl.y() + 12


# Nothing told: nothing shown. Siblings of the video, never its children.
assert b.isHidden() and wait.isHidden() and p.origin_name() == "" and not p.origin_waiting()
assert b.parent() is p and wait.parent() is p

# Told: the pill in the picture's top-left corner, named for a screen reader
# by where the stream is from and what it is - and nothing told to mpv.
before = list(core.told)
p.set_origin("Home", tip="Streaming from Home · C1", icon=icon, menu=fill)
pump()
assert p.origin_name() == "Home" and b.isVisible() and b.name() == "Home" and b.has_menu()
assert b.accessibleName() == "Streaming from Home · C1" and b.toolTip() == b.accessibleName()
# A title is a provider's word: its tooltip never reads it as markup.
from PyQt6.QtCore import Qt as _Qt
p.set_origin("Home", tip="Streaming from Home · <img src=x>", icon=icon, menu=fill)
assert not _Qt.mightBeRichText(b.toolTip()) or "&lt;img" in b.toolTip(), b.toolTip()
assert "<img" not in b.toolTip() and b.accessibleName().endswith("<img src=x>")
p.set_origin("Home", tip="Streaming from Home · C1", icon=icon, menu=fill)
assert (b.x(), b.y()) == corner(), (b.geometry(), corner())
assert core.told == before, core.told[len(before):]
b.grab()
assert drawn, "the window's own mark is drawn in it"

# The TIMESHIFT pill and the speed's go beside it, on its middle line.
live, speed = p.live_badge, p.speed_badge
p.set_live_badge("timeshift")
assert live.isVisible() and live.x() >= b.geometry().right() + 8, (live.geometry(), b.geometry())
assert abs(live.geometry().center().y() - b.geometry().center().y()) <= 1
assert p.set_speed(1.5)
assert speed.isVisible() and speed.x() >= live.geometry().right() + 8
p.set_live_badge(None)
assert speed.x() == b.geometry().right() + 8, "right after the origin's pill then"
p.set_live_badge("timeshift")
# Without it they are where they always were.
p.clear_origin()
assert b.isHidden() and p.origin_name() == ""
assert (live.x(), live.y()) == corner() and speed.x() >= live.geometry().right() + 8
p.set_live_badge(None)
p.set_speed(1.0)
told_by_speed = [t for t in core.told[len(before):] if t[:2] != ("set", "speed")]
assert told_by_speed == [], told_by_speed

# It names one stream: another one in the player is nobody's until told.
p.set_origin("Home", tip="Streaming from Home · C1", icon=icon, menu=fill)
assert b.isVisible()
p.current_url = "http://192.0.2.1/live/u/p/7.ts"
p._origin_sync()
assert b.isHidden() and p.origin_name() == ""
p.current_url = URL
p._origin_sync()
assert b.isVisible() and p.origin_name() == "Home"

# Stats for nerds lie in the same corner: theirs while they show.
p._stats_timer.start()
p.stats_shown.emit(True)
assert b.isHidden()
p._stats_timer.stop()
p.stats_shown.emit(False)
assert b.isVisible()

# Full screen: with the controls, and gone with them.
p._origin_first.stop()
p.set_fullscreen_ui(True)
assert not p.fs_controls.isHidden() and b.isVisible()
p._hide_fs_ui()
assert p.fs_controls.isHidden() and b.isHidden()
p._pointer_over_picture()
assert not p.fs_controls.isHidden() and b.isVisible()
# A stream told of while the controls are away says where it is from all
# the same, for its first moments.
p._hide_fs_ui()
assert b.isHidden()
p.set_origin("Home", tip="Streaming from Home · C2", icon=icon, menu=fill)
assert b.isVisible() and p._origin_first.isActive()
assert p._origin_first.interval() == origin_pill.FIRST_MS >= 5000
p._origin_first.stop()
p._origin_sync()
assert b.isHidden()
# The same words again are no new stream: no second showing.
p.set_origin("Home", tip="Streaming from Home · C2", icon=icon, menu=fill)
assert not p._origin_first.isActive() and b.isHidden()
p.set_fullscreen_ui(False)
# A stream slow to start (the server opening a channel nobody watched
# there): its first moments are its picture's - up again as the first
# picture comes, for the stream the pill names alone.
p._origin_hover.stop()
p._origin_sync()
assert b.isHidden()
p.first_frame.emit(0.0)
assert b.isVisible() and p._origin_first.isActive()
p._origin_first.stop()
p.current_url = "http://192.0.2.1/live/u/p/7.ts"
p.first_frame.emit(0.0)
assert b.isHidden() and not p._origin_first.isActive()
p.current_url = URL
p._origin_sync()
# Docked: up while the pointer moves over the picture and a moment after,
# as the scrubber - never there all the time.
p._origin_hover.stop()
p._origin_sync()
assert b.isHidden(), "past its first moments with no move over the picture"
p._pointer_over_picture()
assert b.isVisible() and (b.x(), b.y()) == corner()
assert p._origin_hover.isActive() and p._origin_hover.interval() == origin_pill.HOVER_MS
p._origin_hover.stop()
p._origin_sync()
assert b.isHidden(), "gone again once the pointer rests"
p._pointer_over_picture()
assert b.isVisible()

# A click opens the window's menu, filled as it opens; the pill stays up
# while it is open.
b.click()
pump()
menu = p._origin_menu
assert filled == [menu] and [a.text() for a in menu.actions()] == ["Watch only here", "Stop here"]
assert menu.isVisible() and p._origin_menu_open()
p._origin_hover.stop()
p._origin_sync()
assert b.isVisible(), "up while its menu is open, the pointer resting or not"
menu.close()
pump()
p._origin_sync()
assert not p._origin_menu_open() and b.isHidden()
p._pointer_over_picture()
assert b.isVisible()
# With no menu it only says where the stream is from: no chevron, no click.
with_menu = b.width()
p.set_origin("Home", tip="Streaming from Home · C2", icon=icon, menu=None)
assert not b.has_menu() and b.width() < with_menu
b.click()
pump()
assert len(filled) == 1
# A long name ends where the picture's room does.
p.set_origin("A very long name for a server " * 5, tip="x", icon=icon, menu=fill)
assert b.width() <= p.video.width() - 24 and b.isVisible()
p.set_origin("Home", tip="Streaming from Home · C2", icon=icon, menu=fill)

# The pop-out: it rides into the pop-out's window with the picture, and
# goes with an auto-hiding bar there.
p._origin_first.stop()            # past its first moments
host = QWidget()
host.resize(900, 560)
p.start_mirror(host)
p._pointer_over_picture()
assert b.parent() is host and wait.parent() is host and not b.isHidden()
p.set_popout_autohide(True)
p._hide_popout_bar()
assert p.bar.isHidden() and b.isHidden()
p.reveal_pop_overlays()
assert not p.bar.isHidden() and not b.isHidden()
p.stop_mirror()
p._pointer_over_picture()
assert b.parent() is p and wait.parent() is p and not b.isHidden()
pump()
assert (b.x(), b.y()) == corner()

# The window-thread surface taking the picture's place keeps it on top.
import inspect
assert "self.origin_btn, self.origin_wait" in inspect.getsource(EmbeddedPlayer._video_fallback)

# Stop: no stream, no pill (the window clears what it said).
p.stop()
assert b.isHidden() and p.current_url is None

# Waiting for the other computer: one line in the picture's middle and its
# one way out.
left = []
p.set_origin_waiting("Waiting for playback on Home", "Stop waiting", lambda: left.append(1), icon)
pump()
assert p.origin_waiting() and wait.isVisible() and b.isHidden() and p.origin_name() == ""
g, v = wait.geometry(), p.video.geometry()
assert abs(g.center().x() - v.center().x()) <= 1 and abs(g.center().y() - v.center().y()) <= 1
assert wait.words.text() == "Waiting for playback on Home" and not wait.words.wordWrap()
assert wait.leave.text() == wait.leave.accessibleName() == "Stop waiting"
assert wait.leave.accessibleDescription() == "Waiting for playback on Home"
wait.leave.click()
assert left == [1]
# A narrow picture: wrapped inside it, never past its edges.
p.resize(250, 320)
pump()
v = p.video.geometry()
assert wait.words.wordWrap() and wait.width() <= v.width() - 24, (wait.geometry(), v)
assert wait.geometry().left() >= v.left() + 12 and wait.geometry().right() <= v.right() - 11
# Something plays: the line goes; cleared: all of it.
p.current_url = URL
p._origin_sync()
assert wait.isHidden()
p.current_url = None
p._origin_sync()
assert wait.isVisible()
p.clear_origin()
assert wait.isHidden() and not p.origin_waiting()
print("PILL_OK", flush=True)
os._exit(0)
"""

_CARD = r"""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QApplication, QVBoxLayout, QWidget
app = QApplication.instance() or QApplication([])
from dopeiptv.i18n import tr
from dopeiptv.ui import a11y
from dopeiptv.ui import server_activity as sa


def pump(n=5):
    for _ in range(n):
        app.processEvents()


def icon(_colour="#fff"):
    pm = QPixmap(16, 16)
    pm.fill()
    return pm


host = QWidget()
box = QVBoxLayout(host)
box.setContentsMargins(0, 0, 0, 0)
card = sa.ServerActivity(host)
card.set_icon(icon)
box.addWidget(card)
box.addStretch(1)
host.resize(500, 700)
host.show()
pump()
assert card.isHidden()
stepped, joined, here, stopped = [], [], [], []
card.step.connect(stepped.append)
card.join.clicked.connect(lambda: joined.append(1))
card.here.triggered.connect(lambda: here.append(1))
card.stop.triggered.connect(lambda: stopped.append(1))


def inside(part):
    g = part.geometry()
    return g.left() >= 0 and g.top() >= 0 and g.right() < card.width() and g.bottom() < card.height()


def apart(*parts):
    shown = [p for p in parts if not p.isHidden()]
    return all(not a.geometry().intersects(b.geometry())
               for i, a in enumerate(shown) for b in shown[i + 1:])


PARTS = (card.pill, card.live, card.channel, card.programme, card.join, card.devices,
         card.screen, card.prev, card.dots, card.next, card.note)

# A picture tall enough for the words in this computer's font: the card grows
# past a lower one, and how much its words need is the font's to say.
card.show_channel("Home", "SVT2 SE", "Aktuellt", "Kitchen, the server", 0, 3, True, icon(),
                  can_move=True, can_stop=True, tall=1)
pump()
TALL = max(230, card.height() + 20)

# Where the picture would be: as tall as it, the server's pill in the
# corner, what plays in the middle, one button.
card.show_channel("Home", "SVT2 SE", "Aktuellt", "Kitchen, the server", 0, 3, True, icon(),
                  can_move=True, can_stop=True, tall=TALL)
pump()
assert card.isVisible() and not card.is_row() and card.height() == TALL
assert card.pill.name() == "Home" and card.pill.has_menu()
assert (card.pill.x(), card.pill.y()) == (sa.MARGIN, sa.MARGIN)
assert card.channel.text() == "SVT2 SE" and card.programme.text() == "Aktuellt"
assert tr("mv_live") in card.live.text() and card.devices.text() == "Kitchen, the server"
assert card.join.isVisible() and card.join.text() == tr("together_join")
assert card.join.accessibleName() == tr("hsw_join", channel="SVT2 SE")
mid = card.width() // 2
for part in (card.live, card.channel, card.programme, card.join):
    assert abs(part.geometry().center().x() - mid) <= 1, (part, part.geometry())
assert card.live.y() < card.channel.y() < card.programme.y() < card.join.y() < card.devices.y()
assert all(inside(p) for p in PARTS if not p.isHidden()), [p.geometry() for p in PARTS]
assert apart(*PARTS)
# Three things play there: an arrow at each side of the card, one dot each
# along its foot with the shown one's place - no "1 / 3" to puzzle over.
assert card.next.isVisible() and card.prev.isVisible() and card.dots.isVisible()
assert card.dots.place() == (0, 3) and card.dots.span() == (0, 3)
assert card.prev.x() == sa.MARGIN and card.next.geometry().right() == card.width() - sa.MARGIN - 1
assert card.prev.y() == card.next.y() and abs(card.prev.geometry().center().y() - card.height() // 2) <= 1
assert abs(card.dots.geometry().center().x() - mid) <= 1
assert card.dots.y() > card.devices.geometry().bottom()
assert card.dots.geometry().bottom() == card.height() - sa.MARGIN - 1
assert card.prev.geometry().right() < card.channel.x()
assert card.channel.geometry().right() < card.next.x()
# The dots are a picture: a screen reader is told the place in figures.
assert card.dots.accessibleName() == "1 / 3" == card.next.accessibleDescription()
assert card.prev.accessibleName() == tr("tooltip_previous_channel") and card.prev.left is True
assert card.next.accessibleName() == tr("tooltip_next_channel") and card.next.left is False
card.next.click()
card.prev.click()
assert stepped == [1, -1]
card.join.click()
assert joined == [1]
# The pill's menu: what was two buttons - watch only here, stop on the server.
assert [a.text() for a in card.choices()] == [tr("hs_here"), tr("hs_stop_server")]
card.here.trigger()
card.stop.trigger()
assert here == [1] and stopped == [1]
# Every control has words a screen reader can say.
assert a11y.unnamed(card) == [], a11y.unnamed(card)

# A film the server plays: named as one; a viewer without control gets no menu.
card.show_channel("Home", "Dune", "", "The server", 0, 1, True, icon(), media="film", tall=TALL)
pump()
assert tr("nav_movies") in card.live.text() and card.programme.isHidden()
assert not card.pill.has_menu() and card.choices() == [] and card.next.isHidden()
card.pill.click()
pump()
assert QApplication.activePopupWidget() is None
assert apart(*PARTS) and all(inside(p) for p in PARTS if not p.isHidden())

# Not to be joined: no button, and why.
card.show_channel("Home", "Sports", "Final", "The server", 0, 1, False, icon(), unshared=True,
                  tall=TALL)
pump()
assert card.join.isHidden() and card.note.isVisible() and card.note.text() == tr("hs_unshared")
assert apart(*PARTS) and all(inside(p) for p in PARTS if not p.isHidden())

# A picture set lower than its words need: taller, never cut.
card.show_channel("Home", "SVT2 SE", "Aktuellt", "Kitchen", 0, 3, True, icon(), unshared=True,
                  tall=60)
pump()
assert card.height() > sa.TALL_LEAST and apart(*PARTS)
assert all(inside(p) for p in PARTS if not p.isHidden())

# A narrow pane: the words end in "…" inside the card.
host.resize(260, 700)
pump()
card.show_channel("Home " * 8, "A channel with a very long name indeed " * 3, "Programme " * 12,
                  "Kitchen, Bedroom, Hall, Office, the server", 1, 12, True, icon(),
                  can_move=True, can_stop=True, tall=TALL)
pump()
assert card.width() <= 260 and all(inside(p) for p in PARTS if not p.isHidden())
assert apart(*PARTS) and card.prev.isVisible()
# Twelve of them: the dots round the shown one, never a row of twelve.
assert card.dots.place() == (1, 12) and card.dots.span() == (0, sa.DOTS_MOST)
assert card.dots.width() < card.width() - 2 * sa.MARGIN
card.show_channel("Home", "SVT2 SE", "Aktuellt", "Kitchen", 9, 12, True, icon(), tall=TALL)
assert card.dots.span() == (5, sa.DOTS_MOST)
# Too narrow for words between two arrows: the arrows beside the dots, at the foot.
host.resize(170, 700)
pump()
card.show_channel("Home", "SVT2 SE", "Aktuellt", "Kitchen", 1, 3, True, icon(), tall=TALL)
pump()
assert card.prev.isVisible() and card.prev.y() == card.next.y() > card.join.geometry().bottom()
assert card.prev.geometry().right() < card.dots.x() and card.dots.geometry().right() < card.next.x()
assert abs(card.dots.geometry().center().x() - card.width() // 2) <= 1
assert apart(*PARTS) and all(inside(p) for p in PARTS if not p.isHidden()), \
    [(p.isHidden(), p.geometry()) for p in PARTS]
host.resize(500, 700)
pump()

# Nothing plays on the server either: the pill and one calm line.
card.show_idle("Home", TALL)
pump()
assert card.isVisible() and card.height() == TALL and card.pill.name() == "Home"
assert not card.pill.has_menu() and card.programme.text() == tr("toast_nothing_playing")
for part in (card.join, card.channel, card.live, card.devices, card.next, card.note):
    assert part.isHidden(), part
assert abs(card.programme.geometry().center().x() - card.width() // 2) <= 1

# Over a player that plays something of this computer's own: one row.
card.show_channel("Home", "SVT2 SE", "Aktuellt", "Kitchen", 0, 3, True, icon(),
                  can_move=True, can_stop=True, row=True)
pump()
assert card.is_row() and card.height() == sa.ROW_H
assert card.pill.x() == sa.MARGIN and card.pill.has_menu()
assert card.pill.geometry().right() < card.live.x() < card.channel.x() < card.programme.x()
assert card.programme.geometry().right() < card.prev.x() and card.next.geometry().right() < card.join.x()
assert card.prev.geometry().right() < card.dots.x() and card.dots.geometry().right() < card.next.x()
assert card.dots.place() == (0, 3)
assert card.join.geometry().right() <= card.width() - sa.MARGIN
assert card.devices.isHidden() and "Kitchen" in card.channel.toolTip()
assert apart(*PARTS) and all(inside(p) for p in PARTS if not p.isHidden())
assert a11y.unnamed(card) == []
host.resize(300, 700)
pump()
assert apart(*PARTS) and all(inside(p) for p in PARTS if not p.isHidden()), \
    [(p.isHidden(), p.geometry()) for p in PARTS]
host.resize(500, 700)
pump()
# With its note it is taller, never over the row.
card.show_channel("Home", "Sports", "Final", "The server", 0, 1, False, icon(), unshared=True,
                  row=True)
pump()
assert card.height() > sa.ROW_H and card.note.y() >= sa.ROW_H - 4 and card.join.isHidden()

# Right to left: the whole card mirrored, the same parts apart.
from PyQt6.QtCore import Qt
card.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
card.show_channel("Home", "SVT2 SE", "Aktuellt", "Kitchen", 0, 3, True, icon(),
                  can_move=True, can_stop=True, tall=TALL)
pump()
assert card.pill.geometry().right() == card.width() - sa.MARGIN - 1
assert card.prev.geometry().right() > card.next.geometry().right() and card.next.x() == sa.MARGIN
assert card.prev.left is False and card.next.left is True
assert abs(card.dots.geometry().center().x() - card.width() // 2) <= 1
assert abs(card.join.geometry().center().x() - card.width() // 2) <= 1
assert apart(*PARTS) and all(inside(p) for p in PARTS if not p.isHidden())
card.show_channel("Home", "SVT2 SE", "Aktuellt", "Kitchen", 0, 3, True, icon(),
                  can_move=True, can_stop=True, row=True)
pump()
assert card.join.x() == sa.MARGIN and card.pill.geometry().right() == card.width() - sa.MARGIN - 1
assert card.channel.x() > card.programme.x() and apart(*PARTS)
card.clear()
assert card.isHidden() and card.pill.name() == "" and not card.channel.text()
print("CARD_OK", flush=True)
os._exit(0)
"""


def _run(code: str, mark: str) -> None:
    pytest.importorskip("PyQt6.QtWidgets")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", code], cwd=_REPO_ROOT, env=env,
                         capture_output=True, text=True, timeout=240)
    assert mark in out.stdout, out.stdout[-2000:] + out.stderr[-4000:]


def test_the_pill_is_up_with_the_controls_and_never_touches_the_picture():
    _run(_PLAYER, "PILL_OK")


def test_the_card_where_the_picture_would_be_and_its_row():
    _run(_CARD, "CARD_OK")
