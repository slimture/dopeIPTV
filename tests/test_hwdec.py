"""Hardware decoding as the player is asked for it (core/hwdec.py), and Qt
told to draw through EGL on X11 when any profile chose direct."""
from __future__ import annotations

import os


from dopeiptv.core import hwdec


def test_the_choice_as_the_player_is_asked():
    assert [hwdec.asked(v) for v in ("auto-safe", "auto-copy-safe", "no", "", None)] == [
        "auto-safe", "auto-copy-safe", "no", "no", "no"]
    # DOPEIPTV_HWDEC's own value goes through untouched.
    assert hwdec.asked("vaapi") == "vaapi"


def test_any_profile_choosing_direct_asks_qt_for_egl_on_x11():
    keys = ["hwdec_mode", "profiles/me/hwdec_mode", "profiles/kid/hwdec_mode",
            "profiles/me/volume", "nothwdec_mode_x"]
    values = {"hwdec_mode": "no", "profiles/me/hwdec_mode": "auto-copy-safe",
              "profiles/kid/hwdec_mode": "auto-safe"}
    found = hwdec.hwdec_values(keys, lambda k: values.get(k))
    assert sorted(map(str, found)) == ["auto-copy-safe", "auto-safe", "no"]
    assert hwdec.egl_wanted(found)
    assert not hwdec.egl_wanted(["no", "auto-copy-safe", None, ""])

    env: dict[str, str] = {}
    assert hwdec.choose_egl(env, True, "linux") and env == {hwdec.XCB_GL: hwdec.XCB_EGL}
    # Not wanted, not Linux: nothing.
    env = {}
    assert not hwdec.choose_egl(env, False, "linux") and env == {}
    assert not hwdec.choose_egl(env, True, "darwin") and env == {}
    # The person's own choice stays theirs; hardware decoding turned off
    # by the environment asks for nothing.
    env = {hwdec.XCB_GL: "xcb_glx"}
    assert not hwdec.choose_egl(env, True, "linux") and env == {hwdec.XCB_GL: "xcb_glx"}
    env = {"DOPEIPTV_HWDEC": "no"}
    assert not hwdec.choose_egl(env, True, "linux") and hwdec.XCB_GL not in env


def test_egl_is_asked_for_only_where_the_system_has_one():
    assert hwdec.egl_present(lambda name: object())

    def missing(name):
        raise OSError(name)
    assert not hwdec.egl_present(missing)


def test_the_surface_plays_with_the_env_over_the_setting(monkeypatch):
    from dopeiptv.media import video_surface as vs

    class _Owner:
        hwdec_pref = "auto-safe"

    monkeypatch.delenv("DOPEIPTV_HWDEC", raising=False)
    assert vs.hwdec_choice(_Owner()) == "auto-safe"
    assert vs.hwdec_choice(object()) == "no"
    monkeypatch.setenv("DOPEIPTV_HWDEC", "vaapi-copy")
    assert vs.hwdec_choice(_Owner()) == "vaapi-copy"


def test_the_app_chooses_egl_before_qt_starts():
    # Qt's X11 plugin reads QT_XCB_GL_INTEGRATION as QApplication connects:
    # chosen after it, it would do nothing.
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "dopeiptv", "app.py"), encoding="utf-8") as fh:
        src = fh.read()
    choose = src.index("hwdec.choose_egl(os.environ, True)")
    assert src.index('os.environ["QT_QPA_PLATFORM"] = "xcb"') < choose
    assert choose < src.index("app = QApplication(")
    assert "hwdec.egl_present()" in src[choose - 200:choose]


# -- what decodes now, and a processor that does not keep up ---------------------

def test_what_decodes_now_is_said_from_mpvs_hwdec_current():
    assert hwdec.in_use("nvdec", True) == (hwdec.ZERO_COPY, "nvdec")
    assert hwdec.in_use("vaapi", True) == (hwdec.ZERO_COPY, "vaapi")
    assert hwdec.in_use("videotoolbox", True) == (hwdec.ZERO_COPY, "videotoolbox")
    assert hwdec.in_use("vaapi-copy", True) == (hwdec.COPY, "vaapi-copy")
    assert hwdec.in_use("nvdec-copy", True) == (hwdec.COPY, "nvdec-copy")
    assert hwdec.in_use("no", True) == (hwdec.CPU, "")
    assert hwdec.in_use("", True) == (hwdec.CPU, "")
    # Nothing with a picture plays, or mpv has not said yet: nothing to say.
    assert hwdec.in_use("nvdec", False) == (hwdec.IDLE, "")
    assert hwdec.in_use(None, True) == (hwdec.IDLE, "")
    # A name from mpv is shown as words, never longer than a name is.
    assert len(hwdec.in_use("x" * 500, True)[1]) == 40


def test_the_suggestion_is_watched_for_only_while_it_could_be_made():
    assert hwdec.suggest_wanted("no", {}, None)
    assert hwdec.suggest_wanted("", {}, "")
    assert hwdec.suggest_wanted(None, {}, None)
    assert not hwdec.suggest_wanted("auto-copy-safe", {}, None)     # already on
    assert not hwdec.suggest_wanted("auto-safe", {}, None)
    assert not hwdec.suggest_wanted("no", {"DOPEIPTV_HWDEC": "no"}, None)   # the environment chose
    assert not hwdec.suggest_wanted("no", {}, "1")                  # told before: once
    assert not hwdec.suggest_wanted("no", {}, "true")


def _run(s, seconds, drops_per_s, cores, *, start=0.0, drops0=0, cpu0=0.0, step=2.0,
         playing=True, software=True, codec="hevc", fps=25):
    """Feed *s* every *step* seconds; the first time it says True, or None."""
    t, n, c = start, drops0, cpu0
    while t <= start + seconds:
        if s.feed(t, int(n), c, playing=playing, software=software, codec=codec, fps=fps):
            return t
        t += step
        n += drops_per_s * step
        c += cores * step
    return None


def test_a_busy_processor_dropping_frames_is_said_once_after_grace_and_window():
    s = hwdec.Struggle()
    when = _run(s, 120, drops_per_s=8, cores=3.0)
    # Not before the grace and (most of) the window have passed.
    assert when is not None and when >= hwdec.Struggle.GRACE_S + hwdec.Struggle.WINDOW_S * 0.9
    assert s.told
    # Once: the same struggle again says nothing more.
    assert _run(s, 120, drops_per_s=8, cores=3.0, start=200) is None


def test_drops_with_an_idle_processor_are_not_its_fault():
    # A compositor that stopped drawing a covered window, a slow screen:
    # frames dropped, the processor idle.
    assert _run(hwdec.Struggle(), 120, drops_per_s=12, cores=0.2) is None


def test_a_busy_processor_that_keeps_up_is_left_alone():
    assert _run(hwdec.Struggle(), 120, drops_per_s=0.1, cores=4.0) is None
    # Under a tenth of the frames: a few drops while decoding 4K is no reason.
    assert _run(hwdec.Struggle(), 120, drops_per_s=1.5, cores=4.0, fps=25) is None


def test_only_software_decoding_of_a_codec_a_gpu_decodes_while_it_plays():
    for kw in ({"software": False}, {"codec": "prores"}, {"codec": ""}, {"playing": False}):
        assert _run(hwdec.Struggle(), 120, drops_per_s=10, cores=3.0, **kw) is None, kw


def test_a_pause_or_seek_starts_the_grace_over():
    s = hwdec.Struggle()
    # 40 s struggling, then paused, then struggling again for less than
    # grace + window: nothing yet.
    assert _run(s, 40, drops_per_s=10, cores=3.0) is None
    assert not s.feed(42, 999, 999.0, playing=False, software=True, codec="hevc")
    assert _run(s, 40, drops_per_s=10, cores=3.0, start=44, drops0=1000, cpu0=1000.0) is None
    assert not s.told


def test_a_counter_that_starts_over_is_not_read_as_negative_or_huge():
    s = hwdec.Struggle()
    assert _run(s, 30, drops_per_s=10, cores=3.0) is None
    # mpv's counter back at zero (another file in the same core): no spike.
    assert not s.feed(32, 0, 0.0, playing=True, software=True, codec="hevc")
    assert not s.feed(34, 5, 6.0, playing=True, software=True, codec="hevc")
    # Junk from the player is nothing.
    assert not s.feed(36, None, 9.0, playing=True, software=True, codec="hevc")
    assert not s.feed(38, "x", 9.0, playing=True, software=True, codec="hevc")
