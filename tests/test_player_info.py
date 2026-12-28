"""What plays and how (core/player_info.py): the player that runs,
what decodes the picture now and Sharpen while it is on - in Stats for
nerds, Nerd > Diagnostics and the error report. Display only: nothing is
ever set on the core."""
from __future__ import annotations

import gc

import pytest

from dopeiptv.core import hwdec, player_info
from dopeiptv.media.players import throwaway_mpv
from tests.own_player import needs_player


class Core:
    """A core as python-mpv's: properties as attributes; any set is noted."""

    def __init__(self, **props):
        object.__setattr__(self, "_props", props)
        object.__setattr__(self, "sets", [])

    def __getattr__(self, name):
        props = object.__getattribute__(self, "_props")
        if name in props:
            value = props[name]
            if isinstance(value, Exception):
                raise value
            return value
        return None

    def __setattr__(self, name, value):
        self.sets.append((name, value))

    def __setitem__(self, key, value):
        self.sets.append((key, value))

    def command(self, *args):
        self.sets.append(("command", args))


PICTURE = {"w": 1920, "h": 1080}


def test_the_apps_own_player_as_a_report_says_it():
    """dopeplayer, and no FFmpeg: the version it names is only for the
    stream keys (media/dope_core.py)."""
    core = Core(mpv_version="dopeplayer", ffmpeg_version="8.1")
    assert player_info.version(core, (2, 5)) == player_info.version(core) == "dopeplayer"


@needs_player
def test_a_real_core_says_what_it_is():
    core = throwaway_mpv()
    try:
        assert player_info.lines(core)[0].startswith("Player: dopeplayer (library API ")
    finally:
        core.terminate()


def test_a_version_is_kept_printable_and_short():
    core = Core(mpv_version="mpv 0.37.0", ffmpeg_version="6.1.1-3ubuntu5")
    assert player_info.version(core, (2, 2)) == "mpv 0.37.0, FFmpeg 6.1.1-3ubuntu5 (client API 2.2)"
    assert player_info.version(core) == "mpv 0.37.0, FFmpeg 6.1.1-3ubuntu5"
    assert player_info.version(None, (2, 5)) == "not started yet (client API 2.5)"
    assert player_info.version(None, None) == "not started yet"
    assert player_info.version(Core(mpv_version=RuntimeError("gone"))) == "not started yet"
    # What mpv says is kept printable and short.
    odd = Core(mpv_version="mpv\x1b[31m 9" + "x" * 500)
    text = player_info.version(odd)
    assert "\x1b" not in text and len(text) <= player_info.TEXT_MAX


def test_what_decodes_now_is_hwdec_in_use():
    assert player_info.decoder(Core(video_params=PICTURE, hwdec_current="no")) == (hwdec.CPU, "")
    assert player_info.decoder(Core(video_params=PICTURE, hwdec_current="vaapi-copy")) == (
        hwdec.COPY, "vaapi-copy")
    assert player_info.decoder(Core(video_params=PICTURE, hwdec_current="nvdec")) == (
        hwdec.ZERO_COPY, "nvdec")
    # No picture (nothing plays, sound alone) or mpv not saying yet: idle.
    assert player_info.decoder(Core(hwdec_current="vaapi")) == (hwdec.IDLE, "")
    assert player_info.decoder(Core(video_params=PICTURE)) == (hwdec.IDLE, "")
    assert player_info.decoder(None) == (hwdec.IDLE, "")
    assert player_info.decoder_words(hwdec.CPU, "") == "the processor (software)"
    assert player_info.decoder_words(hwdec.COPY, "vaapi-copy") == \
        "the graphics card, copying back (vaapi-copy)"
    assert player_info.decoder_words(hwdec.ZERO_COPY, "nvdec") == "the graphics card, directly (nvdec)"
    assert player_info.decoder_words(hwdec.IDLE, "") == "nothing (no picture playing)"
    assert player_info.decoder_short(hwdec.CPU, "") == "software"
    assert player_info.decoder_short(hwdec.COPY, "vaapi-copy") == "vaapi-copy (GPU, copy-back)"
    assert player_info.decoder_short(hwdec.ZERO_COPY, "d3d11va") == "d3d11va (GPU, direct)"
    assert player_info.decoder_short(hwdec.IDLE, "") == "—"


def test_sharpen_only_while_it_is_on():
    assert player_info.sharpen(Core(sharpen=0.0)) is None
    assert player_info.sharpen(Core(sharpen=0.01)) is None
    assert player_info.sharpen(Core(sharpen=0.5)) == 0.5
    assert player_info.sharpen(Core(sharpen="1.5")) == 1.5
    assert player_info.sharpen(Core()) is None                   # a libmpv without it
    assert player_info.sharpen(Core(sharpen=float("nan"))) is None
    assert player_info.sharpen(Core(sharpen=99.0)) is None       # no value Settings gives
    assert player_info.sharpen(None) is None


def test_the_lines_read_the_watched_players_core_and_set_nothing():
    core = Core(mpv_version="dopeplayer", ffmpeg_version="8.1", video_params=PICTURE,
                hwdec_current="vaapi", sharpen=0.0)

    class Video:
        mpv = core

    class Player:
        video = Video()
    p = Player()
    player_info.watch(p)
    assert player_info.lines() == [
        "Player: dopeplayer",
        "Decoding now: the graphics card, directly (vaapi)"]
    core._props["sharpen"] = 0.7
    assert player_info.lines()[-1] == "Sharpen: 0.7 (adds grain on compressed TV)"
    assert core.sets == []                                        # display only
    # Held weakly: a player gone is no core.
    del p
    gc.collect()
    assert player_info.watched_core() is None
    assert player_info.lines() == ["Player: not started yet",
                                   "Decoding now: nothing (no picture playing)"]
    player_info.watch(5)                                          # nothing to hold weakly: kept as was
    assert player_info.watched_core() is None


def test_stats_for_nerds_say_it(monkeypatch):
    from dopeiptv.core import nerd
    from dopeiptv.media.stats_overlay import StatsOverlayMixin
    monkeypatch.setattr(nerd, "current", lambda: nerd.Nerd(None))

    class Shown:
        def isVisible(self):
            return True

        def hide(self):
            pass

        def isActive(self):
            return True

    core = Core(mpv_version="dopeplayer", ffmpeg_version="8.1", video_params=PICTURE,
                hwdec_current="vaapi-copy", sharpen=0.0, track_list=[])

    class Player(StatsOverlayMixin):
        stats_extra: list = []
        _stats_overlay = Shown()
        _stats_timer = Shown()

        def __init__(self):
            self.video = type("V", (), {"mpv": core})()

        def _place_stats(self):
            pass

    p = Player()
    p._update_stats_text()
    rows = dict(p._stats_groups[0])
    assert rows["HW dec"] == "vaapi-copy (GPU, copy-back)"
    assert rows["Player"] == "dopeplayer"
    assert "Sharpen" not in rows                                   # 0: not said
    core._props["sharpen"] = 1.2
    core._props["video_params"] = None                             # sound alone now
    p._update_stats_text()
    names = [k for k, _v in p._stats_groups[0]]
    rows = dict(p._stats_groups[0])
    assert rows["Sharpen"] == "1.2" and names.index("Sharpen") == names.index("HW dec") + 1
    assert rows["HW dec"] == "—"
    assert core.sets == []                                        # display only


def test_diagnostics_and_the_report_carry_the_lines(monkeypatch):
    from types import SimpleNamespace

    from dopeiptv.core import report
    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.ui import nerd_settings
    core = Core(mpv_version="dopeplayer", ffmpeg_version="8.1", video_params=PICTURE,
                hwdec_current="no", sharpen=0.4)
    p = SimpleNamespace(video=SimpleNamespace(mpv=core))
    monkeypatch.setattr(player_info, "_watched", [lambda: p])
    text = "\n".join(report.system_lines())
    assert "Player: dopeplayer" in text and "mpv" not in text
    assert "Decoding now: the processor (software)" in text
    assert "Sharpen: 0.4 (adds grain on compressed TV)" in text
    diag = nerd_settings.diagnostics(None)
    assert "Player: dopeplayer" in diag
    assert "Decoding now: the processor (software)" in diag
    assert core.sets == []


def test_dolby_vision_and_atmos_are_said_where_they_are():
    own = {"hdr": 1, "matrix": 2020, "primaries": 2020, "range": 1, "dolby_vision": 8, "atmos": 1}
    assert player_info.colour(own) == "Dolby Vision 8 · HDR10 (PQ) · BT.2020 · limited range"
    assert player_info.colour({**own, "dolby_vision": 0}) == "HDR10 (PQ) · BT.2020 · limited range"
    # Profile 5 has a matrix of its own: Dolby Vision is said once.
    assert player_info.colour({**own, "matrix": 2, "dolby_vision": 5}).count("Dolby") == 1
    assert player_info.sound(own, "eac3") == "eac3 · Atmos"
    assert player_info.sound(own, "—") == "—" and player_info.sound({}, "eac3") == "eac3"
