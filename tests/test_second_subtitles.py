"""One more language without another load or a saved track choice."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytest.importorskip("PyQt6.QtWidgets")
from PyQt6.QtWidgets import QApplication, QMenu  # noqa: E402

from dopeiptv.i18n import tr  # noqa: E402
from dopeiptv.media import open_guard, second_subtitles  # noqa: E402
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
        self._ttx_is_track = lambda t: False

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


class Stream(Core):
    demuxer_via_network = True
    playlist_path = None

    def __init__(self, path):
        super().__init__(path)
        self.tracks.append({"type": "sub", "codec": "subrip", "lang": "fra", "id": 3})
        self.tracks.append({"type": "video", "codec": "h264", "id": 1})
        for track in self.tracks:
            track["external"] = False
        self.file_local["secondary-sub-visibility"] = True

    @property
    def secondary_sid(self):
        value = super().secondary_sid
        return 1 if value == "auto" else value

    @property
    def secondary_sub_visibility(self):
        return self.file_local["secondary-sub-visibility"]


@pytest.fixture
def stream(tmp_path, monkeypatch):
    from PyQt6.QtCore import QSettings

    p = Player("https://provider.example/movie/film.mkv")
    p._settings = QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat)
    p._settings.setValue("_prepare_second_subtitle", "true")
    p.video.mpv = m = Stream(p.current_url)
    open_guard.expect(m, m.path)
    p.install = Mock(return_value=True)
    monkeypatch.setattr(open_guard, "on_preloaded", p.install)
    return p, m


@pytest.mark.parametrize("reason", ["default", "tool", "off", "title", "web", "different", "old"])
def test_no_preload_hook_without_opt_in_or_on_another_stream(stream, reason):
    p, m = stream
    if reason == "default":
        p._settings.remove("_prepare_second_subtitle")
    elif reason == "tool":
        p._settings.setValue("optional_tool_subtitles", "false")
    elif reason == "off":
        p._settings.setValue("sub_mode", "off")
    elif reason == "title":
        p._sub_rule = None
        m["sub-visibility"] = False
    elif reason == "web":
        open_guard.expect(m, m.path, web=True)
    elif reason == "old":
        m.file_local = None
    else:
        open_guard.expect(m, m.path + ".other")
    second_subtitles.arm(p, m, m.path)
    p.install.assert_not_called()
    assert not p.menu()


@pytest.mark.parametrize("reason", ["hls", "dash", "playlist", "different", "external", "styled",
                                    "image", "missing", "unknown", "audio", "stale"])
def test_preload_only_embedded_plain_text_in_one_video(stream, reason):
    p, m = stream
    second_subtitles.arm(p, m, m.path)
    if reason in ("hls", "dash"):
        m.file_format = reason
    elif reason == "playlist":
        m.playlist_path = "https://provider.example/list.m3u"
    elif reason == "different":
        m.stream_open_filename = m.path + ".new"
    elif reason == "external":
        m.tracks[0].update(external=True, **{"external-filename": "/tmp/film.srt"})
    elif reason in ("styled", "image"):
        m.tracks[2]["codec"] = "ass" if reason == "styled" else "hdmv_pgs_subtitle"
    elif reason == "missing":
        del m.tracks[1:3]
    elif reason == "unknown":
        del m.tracks[2]["external"]
    elif reason == "audio":
        m.tracks[-1]["type"] = "audio"
    else:
        open_guard.expect(m, m.path)  # different play of the same URL
    p.install.call_args.args[1](m)
    assert m.file_local == {"secondary-sid": False, "secondary-sub-visibility": True}
    assert not p.menu()


def test_prepared_track_only_toggles_visibility_and_stays_out_of_the_primary_rule(stream):
    p, m = stream
    second_subtitles.arm(p, m, m.path)
    p.install.call_args.args[1](m)
    assert m.file_local == {"secondary-sid": "auto", "secondary-sub-visibility": False}
    p._sub_rule = ("lang", ["eng"])
    m["sub-visibility"] = False
    p._apply_sub_rule(m)
    assert m["sub-visibility"] and "sid" not in m
    # The third language would cause a refresh seek, so is never offered.
    off, other = p.menu()
    assert off.isChecked() and other.text() == "swe"
    other.trigger()
    assert m.file_local == {"secondary-sid": "auto", "secondary-sub-visibility": True}
    assert p.menu()[1].isChecked()
    off, other = p.menu()
    off.trigger()
    assert m.file_local == {"secondary-sid": "auto", "secondary-sub-visibility": False}
    other.trigger()
    p.track_selected.emit.assert_not_called()
    p._pick_track("sid", "no")
    assert not m.secondary_sub_visibility and not m["sub-visibility"]
    p._pick_track("sid", 2)
    assert m.secondary_sid == 1 and not m.secondary_sub_visibility
    p.menu()[1].trigger()
    p._pick_track("sid", 1)
    assert m.sid == 1 and not m.secondary_sid and not p.menu()


def test_disabling_subtitles_in_settings_does_not_reselect_a_stream_track(stream):
    from dopeiptv.media.embedded import EmbeddedPlayer

    p, m = stream
    p._apply_deinterlace = Mock()
    second_subtitles.arm(p, m, m.path)
    p.install.call_args.args[1](m)
    p.menu()[1].trigger()
    p._settings.setValue("sub_mode", "off")
    EmbeddedPlayer.apply_default_options(p)
    assert not m["sub-visibility"]
    assert m.file_local == {"secondary-sid": "auto", "secondary-sub-visibility": False}


def test_failed_hide_never_switches_a_prepared_stream_track(stream, monkeypatch):
    p, m = stream
    second_subtitles.arm(p, m, m.path)
    p.install.call_args.args[1](m)
    p.menu()[1].trigger()
    monkeypatch.setattr(second_subtitles, "_visibility", lambda *_: False)
    p.menu()[0].trigger()
    p.set_overlay_info.assert_called_once_with(tr("opt_sub_second_failed"))
    assert m.file_local["secondary-sid"] == "auto"


def test_prepared_off_and_next_play_with_the_same_address(stream):
    p, m = stream
    second_subtitles.arm(p, m, m.path)
    callback = p.install.call_args.args[1]
    callback(m)
    off, other = p.menu()
    old_menu = p.subs
    p._settings.setValue("_prepare_second_subtitle", "false")
    other.trigger()
    assert not m.secondary_sub_visibility and not p.menu()
    p._settings.setValue("_prepare_second_subtitle", "true")
    other.trigger()
    p._settings.setValue("_prepare_second_subtitle", "false")
    off, = p.menu()
    off.trigger()
    assert not m.secondary_sub_visibility
    second_subtitles.reset(p)
    p._play_gen += 1
    open_guard.expect(m, m.path)
    m.file_local = {"secondary-sid": False, "secondary-sub-visibility": True}
    callback(m)
    other.trigger()
    assert old_menu.actions() and not m.secondary_sid and not p.menu()
    p._settings.setValue("_prepare_second_subtitle", "true")
    second_subtitles.arm(p, m, m.path)
    p.install.assert_called_once()
    callback(m)
    assert m.secondary_sid == 1 and not m.secondary_sub_visibility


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
