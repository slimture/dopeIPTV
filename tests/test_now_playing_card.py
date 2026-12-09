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
