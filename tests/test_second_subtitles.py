"""One more language without another load or a saved track choice."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytest.importorskip("PyQt6.QtWidgets")
from PyQt6.QtWidgets import QApplication, QMenu  # noqa: E402

from dopeiptv.i18n import tr  # noqa: E402
from dopeiptv.media import second_subtitles  # noqa: E402
from dopeiptv.media.tracks import TracksMixin  # noqa: E402
from dopeiptv.ui.mw_tv import _TvMixin  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def app():
    return QApplication.instance() or QApplication([])


class Core(dict):
    file_format = "mkv"
    demuxer_via_network = False
    secondary_sub_visibility = True
    refuse = False

    def __init__(self, path):
        super().__init__({"sub-visibility": True})
        self.path = self.stream_open_filename = path
        self.sid = 2
        self.file_local = {"secondary-sid": False}
        self.tracks = [{"type": "sub", "codec": "subrip", "lang": "swe", "id": 1},
                       {"type": "sub", "codec": "subrip", "lang": "eng", "id": 2}]

    @property
    def secondary_sid(self):
        value = self.file_local["secondary-sid"]
        return False if self.refuse or value == "no" else value

    @property
    def track_list(self):
        return [dict(t, selected=t["id"] in (self.sid, self.secondary_sid)) for t in self.tracks]


class Player(TracksMixin):
    _seek_mode = "vod"
    _play_gen = 1
    _ttx_live = False
    _settings = None
    _sub_rule = ("lang", ["swe"])

    def __init__(self, path):
        self.current_url = path
        self.video = SimpleNamespace(mpv=Core(path))
        self.track_selected = Mock()
        self.set_overlay_info = Mock()
        self._ttx_forget = Mock()
        self._ttx_add_entry = lambda menu, t, shown: False

    def _set_mpv(self, prop, value):
        m = self.video.mpv
        if prop == "sid":
            assert value != m.secondary_sid
            m.sid = value
        m[prop] = value

    def menu(self):
        self.subs = QMenu()
        second_subtitles.add_menu(self, self.subs, self._tracks_of("sub"))
        if self.subs.actions():
            assert self.subs.actions()[0].text() == tr("opt_sub_second")
            return self.subs.actions()[0].menu().actions()
        return []


@pytest.fixture
def player(tmp_path):
    return Player(str(tmp_path / "film.mkv"))


def test_second_below_or_above_primary_in_list_and_off(player):
    m = player.video.mpv
    for first, second in ((2, 1), (1, 2)):
        m.sid = first
        off, other = player.menu()
        assert off.isChecked() and other.text() == m.tracks[second - 1]["lang"]
        other.trigger()
        assert m.secondary_sid == second and m.sid == first
        assert player._sub_rule is None
        off, other = player.menu()
        assert other.isChecked() and not off.isChecked()
        off.trigger()
        assert not m.secondary_sid and m.sid == first and m["sub-visibility"]
    player.track_selected.emit.assert_not_called()
    assert m == {"sub-visibility": True}


def test_promote_second_and_hide_both(player):
    m = player.video.mpv
    player.menu()[1].trigger()
    player._pick_track("sid", 1)
    assert m.sid == 1 and not m.secondary_sid
    player.track_selected.emit.assert_called_once_with("sid", 1)
    player.menu()[1].trigger()
    player._pick_track("sid", "no")
    assert not m["sub-visibility"] and not m.secondary_sid and m.sid == 1
    hint, = player.menu()
    assert not hint.isEnabled() and hint.text() == tr("opt_sub_second_first")


def test_local_sidecar_and_private_phone_sheet_follow_primary(player, tmp_path):
    m = player.video.mpv
    m.tracks[0].update(lang="ara", title="خاص", external=True,
                       **{"external-filename": str(tmp_path / "film.ar.srt")})
    action = player.menu()[1]
    assert "خاص" in action.text()
    action.trigger()
    assert m.secondary_sid == 1
    sheet = QMenu()
    player.fill_sub_tracks(sheet, own_titles=False)
    assert len(sheet.actions()) == 3 and not any("خاص" in a.text() for a in sheet.actions())
    assert [a.text() for a in sheet.actions() if a.isChecked()] == ["eng"]

    class TV(_TvMixin):
        pass

    tv = TV()
    tv.player = player
    assert tv._tv_track_label("sub") == "eng"
    tv._tv_cycle_track("sub")
    player.track_selected.emit.assert_called_once_with("sid", "no")
    assert not m["sub-visibility"] and not m.secondary_sid


@pytest.mark.parametrize("codec", ["ass", "dvd_subtitle", "dvb_teletext", "hdmv_pgs_subtitle", None])
def test_no_second_menu_for_styled_image_or_unknown_tracks(player, codec):
    player.video.mpv.tracks[0]["codec"] = codec
    assert not player.menu()


def test_no_second_menu_for_network_live_or_missing_support(player):
    m = player.video.mpv
    player.current_url = m.path = m.stream_open_filename = "https://example.org/film.mkv"
    assert not player.menu()
    player.current_url = m.path = m.stream_open_filename = str(__file__)
    m.demuxer_via_network = True
    assert not player.menu()
    m.demuxer_via_network = False
    m.file_format = "hls"
    assert not player.menu()
    m.file_format = "mkv"
    player._ttx_live = True
    assert not player.menu()
    player._ttx_live = False
    m.tracks[0].update(external=True, **{"external-filename": "https://example.org/track.srt"})
    assert not player.menu()
    m.tracks.pop()
    assert not player.menu()
    player.video.mpv = Core(player.current_url)
    player.video.mpv.file_local = {}
    assert not player.menu()


def test_stale_menu_does_not_change_the_next_play_or_a_changed_track(player):
    m = player.video.mpv
    action = player.menu()[1]
    player._play_gen += 1
    action.trigger()
    assert not m.secondary_sid
    action = player.menu()[1]
    m.sid = 1
    action.trigger()
    assert not m.secondary_sid
    action = player.menu()[1]
    m.stream_open_filename = "https://example.org/film.mkv"
    action.trigger()
    assert m.file_local == {"secondary-sid": False}


def test_rejected_second_track_is_reported_without_changing_primary(player):
    m = player.video.mpv
    m.refuse = True
    player.menu()[1].trigger()
    assert m.sid == 2 and player._second_sid is None and player._sub_rule
    assert m.file_local["secondary-sid"] == "no"
    player.set_overlay_info.assert_called_once_with(tr("opt_sub_second_failed"))


def test_disabled_feature_keeps_only_off_for_existing_second_track(player, tmp_path):
    from PyQt6.QtCore import QSettings

    from dopeiptv.core.optional_tools import set_enabled

    player._settings = QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat)
    m = player.video.mpv
    stale = player.menu()[1]
    set_enabled(player._settings, "subtitles", False)
    stale.trigger()
    assert not m.secondary_sid and not player.menu()
    set_enabled(player._settings, "subtitles", True)
    player.menu()[1].trigger()
    assert m.secondary_sid == 1
    set_enabled(player._settings, "subtitles", False)
    off, = player.menu()
    assert off.text() == tr("opt_off") and off.isEnabled()
    off.trigger()
    assert m.sid == 2 and not m.secondary_sid and m["sub-visibility"]
    assert not player.menu()


def test_the_players_own_two_languages_on_one_http_request(tmp_path, monkeypatch):
    """The real player, a film with two languages inside: the menu shows and
    hides the second above the picture. The first stays, and the server is
    never asked again."""
    import shutil
    import subprocess
    import time

    from PyQt6.QtGui import QImage

    from tests.test_stream_guard import Server

    try:
        from dopeiptv.media.dope_core import MPV
    except (ImportError, OSError) as e:
        pytest.skip(f"no player here: {e}")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("needs ffmpeg to make a clip")
    for language, text in (("en", "Hello"), ("sv", "Hej")):
        (tmp_path / f"{language}.srt").write_text(f"1\n00:00:00,000 --> 00:00:30,000\n{text}\n")
    made = subprocess.run(
        [ffmpeg, "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=black:s=320x180:r=8:d=30",
         "-i", "sv.srt", "-i", "en.srt", "-map", "0", "-map", "1", "-map", "2",
         "-c:v", "mpeg2video", "-threads", "1", "-c:s", "srt", "-metadata:s:s:0", "language=swe",
         "-metadata:s:s:1", "language=eng", "film.mkv"],
        cwd=tmp_path, capture_output=True, timeout=30, check=False)
    if made.returncode:
        pytest.skip("this ffmpeg cannot make the clip")
    monkeypatch.delenv("http_proxy", raising=False)
    server = Server({"/film.mkv": (200, {"Accept-Ranges": "bytes"}, (tmp_path / "film.mkv").read_bytes())})
    m = MPV(vo="null", ao="null")

    def written() -> tuple[bool, bool]:
        """Whether there is text in the upper and in the lower half."""
        m.command("screenshot-to-file", str(tmp_path / "still.png"), "subtitles")
        image = QImage(str(tmp_path / "still.png"))
        half = image.height() // 2
        assert half
        return tuple(any(image.pixelColor(x, y).lightness() > 128 for y in rows for x in range(image.width()))
                     for rows in (range(half), range(half, image.height())))

    def becomes(want: tuple[bool, bool]) -> None:
        until = time.monotonic() + 6
        while (now := written()) != want and time.monotonic() < until:
            time.sleep(0.05)
        assert now == want

    try:
        m["sid"] = 2
        p = Player(f"http://127.0.0.1:{server.port}/film.mkv")
        p.video.mpv = m
        m.play(p.current_url)
        until = time.monotonic() + 6
        while time.monotonic() < until and (m.core_idle or len(p._tracks_of("sub")) < 2):
            time.sleep(0.02)
        becomes((False, True))
        for _ in range(2):
            off, show = p.menu()
            assert off.isChecked()
            show.trigger()
            assert m.sid == 2 and m.secondary_sid == 1
            becomes((True, True))
            off, show = p.menu()
            assert show.isChecked()
            off.trigger()
            assert m.sid == 2 and not m.secondary_sid
            becomes((False, True))
        assert [r["path"] for r in server.seen] == ["/film.mkv"]
    finally:
        m.terminate()
        server.close()
