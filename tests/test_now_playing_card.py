"""Now playing for everything that is sound alone: a podcast's episode with
its show under it, a station with what it says is on, one's own song with
its artist, album and what comes next; and a station or an episode mpv
finds a picture in gives the picture its place (media/audio_only.py ->
the player's card)."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QWidget  # noqa: E402

from dopeiptv.media.now_playing import NowPlaying, NowPlayingMixin  # noqa: E402
from dopeiptv.ui.mw_now_playing import _NowPlayingMixin, split_icy  # noqa: E402

app = QApplication.instance() or QApplication([])


class Win(_NowPlayingMixin):
    AUDIO_EXTS = (".mp3", ".flac")

    def __init__(self, lp, queue=(), index=-1):
        self._last_playback = lp
        self._track_queue = list(queue)
        self._track_index = index
        self._np_gen = 0
        self.fetched = []

    def _np_fetch(self, icon, gen):
        self.fetched.append(icon)


def test_a_podcast_episode_with_its_show_under_it():
    win = Win({"kind": "podcast", "title": "Fråga Lund · Avsnitt 12", "url": "https://x/e.mp3",
               "item": {"name": "Avsnitt 12", "podcast": "Fråga Lund",
                        "stream_icon": "https://x/show.jpg"}})
    np = win._np_from_row(win._last_playback)
    assert np.title == "Avsnitt 12" and np.lines == ["Fråga Lund"]
    assert np.logo is False and win.fetched == ["https://x/show.jpg"]


def test_a_station_and_what_it_says_is_on():
    win = Win({"kind": "radio", "title": "P3", "url": "https://x/p3",
               "item": {"name": "P3", "country": "Sweden,SE"}})
    np = win._np_from_row(win._last_playback)
    assert np.title == "P3" and np.lines == ["Sweden"] and np.logo
    win._radio_icy_now = "Robyn - Dancing On My Own"
    np = win._np_from_row(win._last_playback)
    assert np.title == "Dancing On My Own" and np.lines == ["Robyn", "P3"]
    assert split_icy("Ingen paus") == ("Ingen paus", "")


def test_a_song_with_its_artist_album_and_what_comes_next():
    q = [{"name": "Första", "_title": "Första"}, {"name": "Andra", "_title": "Andra"}]
    win = Win({"kind": "local", "title": "Första", "url": "/m/01.flac",
               "item": {"_title": "Första", "_artist": "Kent", "_album": "Isola"}}, q, 0)
    np = win._np_from_row(win._last_playback)
    assert np.title == "Första" and np.lines == ["Kent", "Isola"] and np.coming == "Andra"
    assert win._np_kind_sound("/m/01.flac", "local") and not win._np_kind_sound("/m/a.mkv",
                                                                               "local")
    assert win._np_kind_sound("https://x/e.mp4", "podcast")


class Player(NowPlayingMixin, QWidget):
    def __init__(self):
        super().__init__()
        self.video = QWidget(self)
        self.resize(320, 180)
        self.video.resize(320, 180)


def test_a_picture_after_all_takes_the_card_down():
    pl = Player()
    pl.show()
    pl.set_now_playing(NowPlaying("Avsnitt 12", ["Fråga Lund"]))
    assert pl.now_playing() is not None
    pl._np_picture_seen()
    assert pl.now_playing() is None
    pl._np_picture_seen()                    # nothing up: nothing to do
    assert pl.now_playing() is None
    pl.close()


# -- the pop-out: full screen on macOS is the pop-out's ------------------------------

_POPOUT_CHILD = r"""
import os, sys, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6 import sip
from PyQt6.QtCore import QPoint, QRect, QSettings
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tempfile.mkdtemp())
from PyQt6.QtWidgets import QApplication, QVBoxLayout, QWidget
from dopeiptv.media.embedded import EmbeddedPlayer
from dopeiptv.media.now_playing import NowPlaying

app = QApplication.instance() or QApplication([])
settings = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
p = EmbeddedPlayer(settings=settings)


def wait(ms):
    end = time.monotonic() + ms / 1000
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.003)


def over(card, surface):
    # As large as the picture, right over it, under what floats over it.
    par = card.parentWidget()
    area = QRect(surface.mapTo(par, QPoint(0, 0)), surface.size())
    assert card.geometry() == area, (card.geometry(), area)
    assert not card.isHidden() and card.isVisible()
    kids = [w for w in par.children() if isinstance(w, QWidget)]
    holder = surface
    while holder.parentWidget() is not par:
        holder = holder.parentWidget()
    assert kids.index(card) > kids.index(holder), "the card is over the picture"
    for ov in (p._ld_overlay, p.seek_overlay, p.sleep_badge):
        if ov is not None and ov.parentWidget() is par:
            assert kids.index(card) < kids.index(ov), ("under what floats", ov)


p.resize(640, 420)
p.show()
p.set_now_playing(NowPlaying("Aurora", ["Lumen", "Northern Lights"]))
wait(30)
card = p._np_card
assert card.parentWidget() is p
over(card, p.video)

# The pop-out, in the order the window builds it (_popout_macos): mirror
# made, the window shown and laid out after. Full screen on macOS is this.
win = QWidget()
QVBoxLayout(win).setContentsMargins(0, 0, 0, 0)
mirror = p.start_mirror(win)
win.layout().addWidget(mirror, 1)
win.setGeometry(100, 100, 960, 540)
win.show()
mirror.show()
wait(60)
assert card.parentWidget() is win, "the card follows the picture into the pop-out"
over(card, mirror)
assert p.now_playing() is not None
# The window resized (full screen on, the bar coming back): it follows.
win.resize(1280, 720)
wait(60)
over(card, mirror)
# Drawn there: the window's own picture is not the empty mirror's black.
img = win.grab().toImage()
c = img.pixelColor(img.width() // 2, img.height() // 2)
assert (c.red(), c.green(), c.blue()) != (0, 0, 0), "the pop-out is not black"
p.stop_mirror()
wait(60)
assert card.parentWidget() is p
over(card, p.video)
win.close()
win.deleteLater()
wait(30)
assert not sip.isdeleted(card), "the card never goes with the pop-out window"

# Sound that starts while the picture is in the pop-out shows there; gone
# (a picture after all) it comes home all the same, not deleted with it.
p.set_now_playing(None)
win2 = QWidget()
QVBoxLayout(win2).setContentsMargins(0, 0, 0, 0)
m2 = p.start_mirror(win2)
win2.layout().addWidget(m2, 1)
win2.setGeometry(100, 100, 800, 450)
win2.show()
m2.show()
wait(40)
assert card.isHidden(), "no sound alone: no card"
p.set_now_playing(NowPlaying("P3", ["Sweden"]))
wait(40)
assert card.parentWidget() is win2
over(card, m2)
p._np_picture_seen()
assert p.now_playing() is None
p.stop_mirror()
win2.close()
win2.deleteLater()
wait(30)
assert not sip.isdeleted(card) and card.parentWidget() is p and card.isHidden()
print("NP_POPOUT_OK", flush=True)
os._exit(0)
"""


def test_now_playing_follows_the_picture_into_the_pop_out_and_back():
    """Full screen on macOS is the pop-out's: the card went no further than
    the docked player, under its placeholder, and full screen was black for
    music (reported on 2.0.0's test build)."""
    import subprocess
    import sys
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", _POPOUT_CHILD], cwd=root, env=env,
                         capture_output=True, text=True, timeout=180)
    assert "NP_POPOUT_OK" in out.stdout, out.stdout + out.stderr[-3000:]


def test_a_long_queue_s_songs_are_made_only_as_they_are_drawn():
    """A whole library may be the queue: a hundred thousand rows made anew at
    each song held the window for most of a second."""
    from dopeiptv.ui.mw_now_playing import _NowPlayingMixin

    asked, marks = [], []
    w = _NowPlayingMixin()
    w._track_queue = [{"name": f"S{i}", "_artist": f"A{i}", "_seconds": i, "_song_id": f"k{i}",
                       "stream_icon": f"c{i}", "_srv_song": i == 3} for i in range(5000)]
    w._track_index = 0
    w._np_cached = lambda icon: asked.append(icon)
    w._action_pixmap = lambda *a: marks.append(a) or "mark"
    rows = w._np_song_rows()
    assert len(rows) == 4999 and asked == [] and marks == []
    assert (rows[0].artist, rows[0].seconds, rows[0].key, rows[0].mark) == ("A1", 1, "k1", None)
    assert (rows[2].key, rows[2].mark) == ("", "mark")
    assert set(asked) == {"c1", "c3"} and rows[-1].artist == "A4999"


def test_the_queues_words_stand_in_the_middle_beside_their_arrow():
    """The arrow at the end took its room from one side alone, and the words
    stood left of the pause button over them."""
    from types import SimpleNamespace

    from PyQt6.QtCore import QRect, Qt

    from dopeiptv.core.lyrics import Lyrics
    from dopeiptv.media.song_controls import SongControls
    from dopeiptv.ui.theme import P

    for way in (Qt.LayoutDirection.LeftToRight, Qt.LayoutDirection.RightToLeft):
        for wide in (300, 569):
            for words in (None, Lyrics([(0.0, "la")], True)):
                host = QWidget()
                host.setLayoutDirection(way)
                host.resize(wide, 800)
                c = SongControls(host, None)
                np = NowPlaying("Song", ["Artist", "Album"], coming="Next", following=("More",),
                                music=True, song_key="k", words=words)
                card = SimpleNamespace(geometry=lambda: QRect(0, 0, wide, 800), showing=np, full_song=lambda: True)
                c.place(card, QRect(40, 480, wide - 80, 300), P)
                tabs = c.upcoming.geometry().united(c.lyrics.geometry() if words else QRect())
                pause = c.pause.geometry()
                assert abs(tabs.left() + tabs.right() - pause.left() - pause.right()) <= 2, (way, wide, words)
                assert not tabs.intersects(c.queue.geometry())
                host.deleteLater()
