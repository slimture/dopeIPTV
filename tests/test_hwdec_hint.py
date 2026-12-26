"""Hardware decoding in the window: suggested once where the processor does
not keep up (ui/mw_hwdec_hint.py), what decodes now said under Settings'
choice, and the choice's section before Video on Picture and sound."""
from __future__ import annotations

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtCore import QObject, QSettings  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from dopeiptv.core import hwdec  # noqa: E402
from dopeiptv.i18n import tr  # noqa: E402
from dopeiptv.ui import mw_hwdec_hint  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class _Mpv:
    def __init__(self, **kw):
        self.pause = False
        self.paused_for_cache = False
        self.seeking = False
        self.core_idle = False
        self.video_params = {"w": 3840, "h": 2160}
        self.frame_drop_count = 0
        self.decoder_frame_drop_count = 0
        self.hwdec_current = "no"
        self.video_format = "hevc"
        self.container_fps = 25.0
        self.__dict__.update(kw)


class _Video:
    def __init__(self, mpv):
        self.mpv = mpv
        self.hwdec_pref = None

    def isVisible(self):
        return True


class _Player:
    def __init__(self, mpv):
        self.video = _Video(mpv)
        self.current_url = "http://example.invalid/film.mkv"

    def audio_only(self):
        return False


class _Win(mw_hwdec_hint._HwdecHintMixin, QObject):
    def __init__(self, settings, kids=False):
        QObject.__init__(self)
        self.settings = settings
        self.kids = kids
        self.cards: list[tuple] = []
        self.notes: list[str] = []
        self.player = _Player(_Mpv())

    def _profile_kids(self):
        return self.kids

    def isVisible(self):
        return True

    def isMinimized(self):
        return False

    def _show_action_toast(self, text, ms, on_click, label=None, decide=False, key=None):
        self.cards.append((text, on_click, label, decide, key))

    def _flash_status(self, text, ms=4000):
        self.notes.append(text)


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.delenv("DOPEIPTV_HWDEC", raising=False)
    return QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)


def _struggle(win, monkeypatch, seconds=120, drops_per_s=10, cores=3.0):
    """Tick the window as a processor that does not keep up would look."""
    clock = {"t": 1000.0, "cpu": 0.0}
    monkeypatch.setattr(mw_hwdec_hint.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(mw_hwdec_hint.time, "process_time", lambda: clock["cpu"])
    m = win.player.video.mpv
    for _ in range(int(seconds / 2)):
        win._hwdec_tick()
        clock["t"] += 2
        clock["cpu"] += cores * 2
        m.frame_drop_count += int(drops_per_s * 2)


def test_a_processor_that_does_not_keep_up_is_told_once_and_turn_on_chooses_safe(app, settings, monkeypatch):
    win = _Win(settings)
    win._hwdec_hint_arm()
    assert win._hwdec_timer is not None                    # watching: off, never told
    _struggle(win, monkeypatch)
    assert len(win.cards) == 1
    text, on_click, label, decide, key = win.cards[0]
    assert text == tr("hwdec_struggle") and label == tr("hwdec_struggle_on") and decide
    assert key == "hwdec_struggle"
    assert settings.value(hwdec.SUGGESTED_KEY) == "1"      # once, whatever the answer
    assert win._hwdec_timer is None                       # and the look stops
    on_click()
    assert settings.value("hwdec_mode") == hwdec.SAFE
    assert win.player.video.hwdec_pref == hwdec.SAFE
    assert win.notes == [tr("hwdec_struggle_done")]
    # Another start: nothing watches any more.
    again = _Win(settings)
    again._hwdec_hint_arm()
    assert again._hwdec_timer is None


def test_nothing_is_watched_with_hardware_decoding_on_or_told_before(app, settings, monkeypatch):
    for key, value in (("hwdec_mode", hwdec.SAFE), ("hwdec_mode", hwdec.DIRECT),
                       (hwdec.SUGGESTED_KEY, "1")):
        settings.clear()
        settings.setValue(key, value)
        win = _Win(settings)
        win._hwdec_hint_arm()
        assert win._hwdec_timer is None, (key, value)
    settings.clear()
    monkeypatch.setenv("DOPEIPTV_HWDEC", "no")
    win = _Win(settings)
    win._hwdec_hint_arm()
    assert win._hwdec_timer is None


def test_a_kids_profile_is_told_nothing(app, settings, monkeypatch):
    win = _Win(settings, kids=True)
    win._hwdec_hint_arm()
    _struggle(win, monkeypatch)
    assert win.cards == [] and settings.value("hwdec_mode") is None


def test_drops_while_the_processor_idles_or_with_the_gpu_decoding_say_nothing(app, settings, monkeypatch):
    win = _Win(settings)
    win._hwdec_hint_arm()
    _struggle(win, monkeypatch, cores=0.1)                 # a window nobody draws
    assert win.cards == []
    win = _Win(settings)
    win.player.video.mpv.hwdec_current = "vaapi-copy"      # chosen by mpv anyway
    win._hwdec_hint_arm()
    _struggle(win, monkeypatch)
    assert win.cards == []


def test_settings_says_what_decodes_now(app, settings):
    win = _Win(settings)
    m = win.player.video.mpv
    for current, words in (("nvdec", tr("hwdec_now_direct").format(name="nvdec")),
                           ("vaapi-copy", tr("hwdec_now_copy").format(name="vaapi-copy")),
                           ("no", tr("hwdec_now_cpu"))):
        m.hwdec_current = current
        assert mw_hwdec_hint.decoder_words(*win._decoder_now()) == words
    win.player.current_url = None                          # nothing plays
    assert mw_hwdec_hint.decoder_words(*win._decoder_now()) == tr("hwdec_now_idle")
    win.player.current_url = "http://example.invalid/radio"
    win.player.audio_only = lambda: True                   # sound alone: no picture to decode
    assert mw_hwdec_hint.decoder_words(*win._decoder_now()) == tr("hwdec_now_idle")
    win.player = None
    assert win._decoder_now() == (hwdec.IDLE, "")


def test_off_is_no_longer_called_recommended_in_any_language():
    import glob
    import json
    import os
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    from dopeiptv.i18n import _STRINGS
    assert "recommended" not in _STRINGS["option_hwdec_off"]["en"]
    for path in glob.glob(os.path.join(here, "dopeiptv", "locale", "*.json")):
        with open(path, encoding="utf-8") as fh:
            words = json.load(fh)
        for key in ("hwdec_now_direct", "hwdec_now_copy"):
            assert "{name}" in words[key], (path, key)
        # The label is the old one with its parenthesis' second part gone.
        assert words["option_hwdec_off"].count(",") + words["option_hwdec_off"].count("،") \
            + words["option_hwdec_off"].count("、") + words["option_hwdec_off"].count("，") == 0, path


def test_picture_and_sound_puts_decoding_before_video():
    import inspect

    from dopeiptv.ui import set_watch
    src = inspect.getsource(set_watch.build_audio)
    decode = src.index('audio.card(tr("set_card_decoding"), section=3)')
    video = src.index('audio.card(tr("sec_video"), section=3)')
    assert decode < video
    assert "below=hwdec_now" in src


def test_a_player_without_hardware_decoding_is_not_suggested_it(app, tmp_path, monkeypatch):
    """Windows: the processor decodes whatever is chosen, so nothing offers it."""
    win = _Win(QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat))
    monkeypatch.delenv("DOPEIPTV_HWDEC", raising=False)
    monkeypatch.setattr(mw_hwdec_hint, "lacks", lambda option: False)
    assert win._hwdec_hint_wanted()
    monkeypatch.setattr(mw_hwdec_hint, "lacks", lambda option: option == "hwdec")
    assert not win._hwdec_hint_wanted()
