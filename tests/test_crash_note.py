"""A crash outside Python told with what played and the graphics driver:
the crash file's technical note (core/crash_note.py, core/report.py's
note_playing, ui/mw_crash_note.py) and the report's Graphics line
(core/hwdec.gpu_line) - never a name, an address or anything of the person,
nothing while what plays is private."""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap

import pytest

from dopeiptv.core import crash_note, hwdec, privacy, report

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TITLE = "Secret Film Title"
URL = "http://alice:hunter2@provider.example.net:8080/live/alice/hunter2/12345.ts"


# -- the words ----------------------------------------------------------------

def test_the_note_says_what_plays_in_technical_words():
    lines = crash_note.words(group="live", route="bridge", container="hls", video="h264",
                             width=1920, height=1080, audio="aac",
                             asked="auto-safe,auto-copy-safe",
                             decoding="the graphics card, directly (vaapi)",
                             picture="own thread", platform="wayland",
                             beside=["music (sound only)"])
    assert lines == [
        "Playing: a live channel, through the app's bridge",
        "Stream: container hls; video h264 1920x1080; sound aac",
        "Hardware decoding: asked of mpv auto-safe,auto-copy-safe; "
        "now the graphics card, directly (vaapi)",
        "Picture: own thread; Qt platform wayland",
        "Beside it: music (sound only)",
    ]


def test_a_line_with_nothing_to_say_is_left_out():
    assert crash_note.words(group="vod") == ["Playing: a film"]
    assert crash_note.words(group="nonsense", route="nowhere") == ["Playing: something"]
    assert crash_note.beside_words([]) == []


def test_no_address_or_login_passes_as_a_word():
    for odd in (URL, "file:///home/alice/Films/x.mkv", "user@example.net", "a:b"):
        got = crash_note.word(odd)
        assert ":" not in got and "@" not in got and "/" not in got, got
    assert crash_note.word(True) == "" and crash_note.word(None) == ""
    assert len(crash_note.word("x" * 500)) == crash_note.WORD_MAX
    assert crash_note.size_words(99999, 5) == "" and crash_note.size_words("a", 2) == ""


def test_the_note_is_written_only_when_it_changes_and_says_a_close():
    written = []
    note = crash_note.Note(lambda lines: written.append(list(lines)) or True)
    assert note.update(["Playing: a film"])
    assert not note.update(["Playing: a film"]), "the same note again writes nothing"
    assert note.closing() and written[-1] == [crash_note.CLOSING, "Playing: a film"]
    assert not note.closing(), "said once"
    assert note.clear() and written[-1] == []


# -- the crash file -----------------------------------------------------------

@pytest.fixture
def crash_file(tmp_path, monkeypatch):
    fh = report.open_crash_file(str(tmp_path))
    yield tmp_path
    fh.close()
    monkeypatch.setattr(report, "_crash_fh", None)


def test_a_run_that_ends_well_leaves_no_crash(crash_file):
    assert report.note_playing(["Playing: a live channel"])
    assert report.note_playing(["Playing: a film", "Stream: container mpegts"])
    with open(report.crash_path(str(crash_file))) as fh:
        text = fh.read()
    assert text.startswith(report.NOTE_HEAD) and "a live channel" not in text, "written in place"
    assert report.take_last_crash(str(crash_file)) == "", "a note alone is no crash"
    assert report.note_playing([]) is True


def test_no_crash_file_no_note(monkeypatch):
    monkeypatch.setattr(report, "_crash_fh", None)
    assert report.note_playing(["Playing: a film"]) is False


def test_a_crash_outside_python_carries_the_note_before_the_stack(tmp_path):
    """The real handler, in a process of its own: the note stays ahead of
    what faulthandler writes when the process goes down."""
    script = textwrap.dedent(f"""
        import faulthandler, sys
        sys.path.insert(0, {ROOT!r})
        from dopeiptv.core import report
        fh = report.open_crash_file({str(tmp_path)!r})
        faulthandler.enable(file=fh, all_threads=True)
        report.note_playing(["Playing: a live channel, through the app's bridge"])
        faulthandler._sigsegv()
    """)
    out = subprocess.run([sys.executable, "-c", script], capture_output=True, timeout=60)
    assert out.returncode != 0
    text = report.take_last_crash(str(tmp_path))
    assert text.startswith(report.NOTE_HEAD), text[:400]
    assert "a live channel" in text and "Fatal Python error" in text
    assert text.index("a live channel") < text.index("Fatal Python error")


# -- the graphics driver ------------------------------------------------------

def test_the_graphics_drivers_from_sysfs(tmp_path):
    for node, driver in (("renderD129", "i915"), ("renderD128", "amdgpu"),
                         ("renderD130", "bad name!"), ("card0", "amdgpu")):
        dev = tmp_path / node / "device"
        dev.mkdir(parents=True)
        os.symlink(f"../../../bus/pci/drivers/{driver}", dev / "driver")
    (tmp_path / "renderD131").mkdir()            # no driver link
    found = hwdec.gpu_drivers(str(tmp_path))
    assert found == [("renderD128", "amdgpu"), ("renderD129", "i915")]
    assert hwdec.gpu_line(found) == "Graphics: amdgpu (renderD128), i915 (renderD129)"
    assert hwdec.gpu_drivers(str(tmp_path / "none")) == [] and hwdec.gpu_line([]) == ""


def test_the_report_names_the_graphics_driver(monkeypatch):
    monkeypatch.setattr(hwdec, "gpu_drivers", lambda root=hwdec.SYS_DRM: [("renderD128", "amdgpu")])
    assert "Graphics: amdgpu (renderD128)" in report.system_lines()


# -- the window's side ----------------------------------------------------------

class _Core:
    def __init__(self, proxy=""):
        self.file_format = "hls"
        self.video_format = "hevc"
        self.video_params = {"w": 3840, "h": 2160}
        self.audio_codec_name = "eac3"
        self.hwdec = "auto-safe,auto-copy-safe"
        self.hwdec_current = "vaapi"
        self.media_title = TITLE
        self._proxy = proxy

    def __getitem__(self, name):
        assert name == "http-proxy"
        return self._proxy


class _Player:
    def __init__(self, url, core, dvr=None):
        self.current_url = url
        self.video = type("V", (), {"mpv": core})()
        self._dvr = dvr


def _window(url=URL, core=None, dvr=None, group="live"):
    pytest.importorskip("PyQt6.QtCore")
    from dopeiptv.ui import mw_crash_note

    class _Win(mw_crash_note._CrashNoteMixin):
        _playing_group = group
        _multiview_win = None

        def _sm_on(self):
            return False

    w = _Win()
    w.player = _Player(url, core if core is not None else _Core(), dvr)
    return w


def test_the_window_notes_what_plays_without_its_name_or_address():
    lines = _window(dvr=object())._crash_note_lines()
    text = "\n".join(lines)
    assert lines[0] == "Playing: a live channel, from the rewind buffer on this computer"
    assert "video hevc 3840x2160" in text and "sound eac3" in text and "container hls" in text
    assert "now the graphics card, directly (vaapi)" in text
    for secret in (TITLE, "alice", "hunter2", "provider.example.net", "12345", "8080"):
        assert secret not in text, secret


def test_the_way_a_stream_comes():
    from dopeiptv.ui.mw_crash_note import route_of
    assert route_of(URL, True, "", False) == "buffer"
    assert route_of("http://127.0.0.1:41234/live.ts?token=x", False, "", False) == "local"
    assert route_of("/home/alice/Films/x.mkv", False, "", False) == "file"
    assert route_of("file:///home/alice/x.mkv", False, "", False) == "file"
    assert route_of(URL, False, "http://127.0.0.1:5000", True) == "bridge"
    assert route_of(URL, False, "http://proxy.example:3128", False) == "proxy"
    assert route_of(URL, False, "", False) == "direct"


def test_nothing_is_noted_while_what_plays_is_private():
    w = _window()
    try:
        privacy.set_private(True)
        assert w._crash_note_lines() == []
    finally:
        privacy.set_private(False)
    try:
        privacy.keep_nothing(True)
        assert w._crash_note_lines() == []
    finally:
        privacy.keep_nothing(False)
    assert w._crash_note_lines(), "noted again once it is not private"


def test_nothing_plays_nothing_noted():
    w = _window(url=None)
    assert w._crash_note_lines() == []


def test_the_window_writes_the_note_and_says_its_close(crash_file):
    w = _window(dvr=object())
    w._crash_note_tick()
    assert w._crash_note is None, "not armed: nothing made, nothing written"
    w._crash_note_on = True
    w._crash_note_tick()
    path = report.crash_path(str(crash_file))
    with open(path) as fh:
        text = fh.read()
    assert text.startswith(report.NOTE_HEAD) and "a live channel" in text
    w._crash_note_closing()
    with open(path) as fh:
        text = fh.read()
    assert crash_note.CLOSING in text and "a live channel" in text
    for secret in (TITLE, "alice", "hunter2", "provider.example.net"):
        assert secret not in text
    assert report.take_last_crash(str(crash_file)) == ""
