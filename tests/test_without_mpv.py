"""The app without mpv and FFmpeg: neither on the PATH, the mpv module not
to be had, and every program the app starts watched. What records,
downloads, repacks, copies and looks into a file does it with the app's own
player, or says why it could not in words that ask for neither program.

And the code itself: a new place that looks for ffmpeg or mpv, or a new
text that names them, fails here until it is one of those that only run
where they were asked for (player_exec.without_mpv)."""
from __future__ import annotations

import ast
import http.server
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from dopeiptv import i18n
from dopeiptv.core import downloads as dl
from dopeiptv.core import own_convert, own_recorder, player_exec, rec_mp4, recording
from tests.own_player import CLIP, needs_player, until

ROOT = Path(__file__).resolve().parent.parent / "dopeiptv"
CLIP_BYTES = Path(CLIP).read_bytes()
#: Twelve seconds in four pieces.
LIST = "#EXTM3U\n#EXT-X-TARGETDURATION:4\n" + "".join(
    f"#EXT-X-DISCONTINUITY\n#EXTINF:3,\nseg{n}.ts\n" for n in range(4)) + "#EXT-X-ENDLIST\n"


class Settings(dict):
    def value(self, key, default=None, type=None):  # noqa: A002 - Qt's name
        return self.get(key, default)

    def setValue(self, key, value):  # noqa: N802 - Qt's name
        self[key] = value

    def remove(self, key):
        self.pop(key, None)

    def sync(self):
        pass


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_a) -> None:
        pass

    def do_GET(self) -> None:  # noqa: N802
        name = self.path.rsplit("/", 1)[-1]
        body = LIST.encode() if name == "film.m3u8" else CLIP_BYTES if name.endswith(".ts") else b""
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "application/vnd.apple.mpegurl" if name.endswith("m3u8") else "video/mp2t")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass


@pytest.fixture
def qapp():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def base():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


@pytest.fixture(autouse=True)
def bare(monkeypatch, tmp_path):
    """A computer that has neither, and whatever is started all the same."""
    from dopeiptv.media import dope_core
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.delenv("DOPE_WITHOUT_MPV", raising=False)
    monkeypatch.setitem(sys.modules, "mpv", None)           # `import mpv` raises
    if own_convert.available():
        monkeypatch.setattr(player_exec, "own_core", lambda: dope_core.MPV)
    started: list = []
    real = subprocess.Popen.__init__

    def watch(self, args, *a, **kw):
        started.append(args)
        return real(self, args, *a, **kw)
    monkeypatch.setattr(subprocess.Popen, "__init__", watch)
    yield started
    assert not [a for a in started if re.search(r"(ffmpeg|ffprobe|mpv)(\.exe)?$", str(a if isinstance(a, str) else a[0]))]


def _seconds(path: str) -> float:
    got = own_convert.look(path)
    assert got is not None, path
    return got[0].seconds


# -- what the app does ----------------------------------------------------------------

@needs_player
@pytest.mark.parametrize("what, least", [("channel.ts", 2.5), ("film.m3u8", 11.0)])
def test_a_stream_is_recorded(base, tmp_path, what, least):
    out = str(tmp_path / "out.ts")
    rec = own_recorder.OwnRecorder(f"{base}/{what}", out, None)
    assert rec.wait(60) == 0, rec.error
    assert _seconds(out) >= least


@needs_player
def test_a_file_and_what_the_app_reads_itself_are_recorded(tmp_path, monkeypatch):
    out = str(tmp_path / "file.ts")
    assert own_recorder.takes(CLIP) and own_recorder.takes("file://" + CLIP)
    rec = own_recorder.OwnRecorder("file://" + CLIP, out)
    assert rec.wait(30) == 0, rec.error
    # A DVB tuner's channel: the app reads it and writes it to the recorder.
    from dopeiptv.core import dvb_tuner
    monkeypatch.setattr(dvb_tuner, "is_tuner", lambda url: str(url).startswith("tuner:"))
    assert own_recorder.takes("tuner:1")
    fed = str(tmp_path / "fed.ts")
    rec = own_recorder.OwnRecorder("tuner:1", fed)
    for at in range(0, len(CLIP_BYTES), 7000):
        rec.stdin.write(CLIP_BYTES[at:at + 7000])
    rec.stdin.close()
    assert rec.wait(30) == 0, rec.error
    assert _seconds(fed) == pytest.approx(_seconds(out), abs=0.3)


@needs_player
def test_the_recordings_own_way_and_its_mp4(base, tmp_path, qapp):
    from PyQt6.QtCore import QSettings
    settings = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    settings.setValue("recordings_dir", str(tmp_path / "rec"))
    settings.setValue(rec_mp4.SETTING, "true")
    rec = recording.RecordingManager(settings)
    try:
        assert rec.recorder()[0] == "dopeplayer" and rec.ffmpeg() is None and rec.other_recorder() == (None, None)
        job = rec.add_job(f"{base}/film.m3u8", "Film", time.time(), None)

        def over():
            qapp.processEvents()
            rec.tick()
            return job["status"] in ("done", "failed") and not job.get("remux") == "running" \
                and (job["status"] == "failed" or job["path"].endswith(".mp4"))
        assert until(over, 60), (job["status"], job.get("error"), job.get("remux_error"), job.get("path"))
        assert job["status"] == "done", job["error"]
        assert _seconds(job["path"]) >= 11
    finally:
        rec.shutdown()


@needs_player
def test_an_address_the_player_does_not_take_is_said_as_it_is(tmp_path, qapp):
    from PyQt6.QtCore import QSettings

    from dopeiptv.ui.mw_recording import rec_reason
    settings = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    settings.setValue("recordings_dir", str(tmp_path / "rec"))
    rec = recording.RecordingManager(settings)
    try:
        job = rec.add_job("mms://h.example/live", "Gammal", time.time(), None)
        until(lambda: rec.tick() or job["status"] == "failed", 10)
        assert job["status"] == "failed"
        assert rec_reason(job["error"]) == i18n.tr("own_why_denied")
    finally:
        rec.shutdown()


def _download(base, tmp_path, monkeypatch, full):
    monkeypatch.setattr(dl, "PACE_MIN", 40_000)
    monkeypatch.setattr(dl, "PACE_UNKNOWN", 40_000)
    monkeypatch.setattr(dl, "PACE_BURST_S", 0.2)
    s = Settings({dl.DIR_KEY: str(tmp_path / "Downloads"), dl.FULL_KEY: "true" if full else "false"})
    m = dl.Downloads(s, resolve=lambda _j: (f"{base}/film.m3u8", None), gated=False, free=lambda _p: 10 ** 13)
    m.start()
    begun = time.monotonic()
    try:
        job = m.add("movie", "a1b2c3d4", "77", title="Testbild")
        until(lambda: m.find("a1b2c3d4", "movie", "77") or m.job(job.id).state == dl.FAILED, 60)
        item = m.find("a1b2c3d4", "movie", "77")
        assert item is not None, (m.job(job.id).why, m.job(job.id).detail)
        return time.monotonic() - begun, item
    finally:
        m.close()


@needs_player
def test_an_hls_film_is_downloaded_at_its_pace(base, tmp_path, monkeypatch):
    took, item = _download(base, tmp_path, monkeypatch, full=False)
    assert item.path.endswith(".mp4") and _seconds(item.path) >= 11
    # 160 kB at 40 kB a second, less the first burst.
    assert took >= 2.5


@needs_player
def test_an_hls_film_at_full_speed_waits_for_nothing(base, tmp_path, monkeypatch):
    waits = []
    real = dl.Pace.wait_after
    monkeypatch.setattr(dl.Pace, "wait_after", lambda self, n: waits.append(n) or real(self, n))
    _took, item = _download(base, tmp_path, monkeypatch, full=True)
    assert _seconds(item.path) >= 11 and not waits


@needs_player
def test_a_stop_is_heard_while_a_download_waits(base, tmp_path, monkeypatch):
    monkeypatch.setattr(dl, "PACE_MIN", 1000)
    monkeypatch.setattr(dl, "PACE_UNKNOWN", 1000)
    s = Settings({dl.DIR_KEY: str(tmp_path / "Downloads")})
    m = dl.Downloads(s, resolve=lambda _j: (f"{base}/film.m3u8", None), gated=False, free=lambda _p: 10 ** 13)
    m.start()
    try:
        job = m.add("movie", "a1b2c3d4", "77", title="Testbild")
        assert until(lambda: m.job(job.id).done > 0, 30)
        begun = time.monotonic()
        m.pause(job.id)
        assert until(lambda: m.job(job.id).state == dl.PAUSED, 10) and time.monotonic() - begun < 6
        assert not [n for _d, _s, names in os.walk(tmp_path / "Downloads") for n in names if n.endswith(dl.PART)]
    finally:
        m.close()


@needs_player
def test_a_download_that_fails_names_the_reason(tmp_path):
    s = Settings({dl.DIR_KEY: str(tmp_path / "Downloads")})
    m = dl.Downloads(s, gated=False)
    job = dl.Job(id="1", kind="movie", source="a1b2c3d4", stream_id="1", key="", title="Film")
    from dopeiptv.ui.mw_downloads import _DownloadsMixin
    job.why, job.detail = dl.WHY_PLAYER, "13"
    assert _DownloadsMixin._dl_why(m, job) == i18n.tr("own_why_key")
    job.detail = ""
    assert "ffmpeg" not in _DownloadsMixin._dl_why(m, job)


@needs_player
def test_a_clip_and_a_recording_become_mp4(tmp_path):
    src = tmp_path / "klipp.ts"
    src.write_bytes(CLIP_BYTES)
    result = rec_mp4.remux(str(src), "")
    assert result.ok and result.path.endswith(".mp4"), result.why
    broken = tmp_path / "trasig.ts"
    broken.write_bytes(b"\x47" + b"\xff" * 5000)
    result = rec_mp4.remux(str(broken), "")
    assert not result.ok and broken.exists() and "ffmpeg" not in result.why


@needs_player
def test_a_file_is_looked_into_and_a_channel_copied_on(base):
    assert own_convert.duration(CLIP) and own_convert.picture(CLIP, 1.0, 64)
    from dopeiptv.core import restream
    resp = restream.own_opener(None)(f"{base}/film.m3u8")
    try:
        assert next(iter(resp.iter_content(188)))[0] == 0x47
    finally:
        resp.close()


@needs_player
def test_a_recording_that_cannot_begin_says_why(tmp_path, base):
    out = tmp_path / "there.ts"
    out.write_bytes(b"something")
    with pytest.raises(RuntimeError) as told:
        own_recorder.OwnRecorder(f"{base}/channel.ts", str(out))
    assert own_convert.why_key(told.value.reason) == "own_why_disk" and out.read_bytes() == b"something"


def test_no_player_at_all_is_said_without_asking_for_another(monkeypatch, tmp_path, qapp):
    from PyQt6.QtCore import QSettings

    from dopeiptv.ui.mw_recording import rec_reason
    monkeypatch.setattr(player_exec, "own_core", None)
    settings = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    settings.setValue("recordings_dir", str(tmp_path / "rec"))
    rec = recording.RecordingManager(settings)
    try:
        assert rec.recorder() == (None, None)
        job = rec.add_job("http://h.example/live.ts", "Kanal", time.time(), None)
        until(lambda: rec.tick() or job["status"] == "failed", 10)
        assert rec_reason(job["error"]) == i18n.tr("rec_reason_no_recorder")
    finally:
        rec.shutdown()


# -- the code itself --------------------------------------------------------------------

#: Every place that may look for one of the programs or start it, and why it
#: is none a person without them gets to: each asks RecordingManager.ffmpeg()
#: or other_recorder(), which give nothing unless they were asked for by name.
KNOWN = {
    "app.py": {"_media_readers_missing"},                       # --self-check, of what is there
    "core/recording.py": {"ffmpeg", "recorder", "other_recorder", "_remux", "_spawn", "_spawn_own", "_own_gave_up",
                          "_input_options"},                # ffmpeg's own words, asked by _spawn
    "core/downloads.py": {"_ffmpeg", "_fetch_hls", "_fetch_hls_own"},
    "ui/mw_player_tools.py": {"_save_clip"},                    # hands remux "" without it
}
CALLS = {"ffmpeg", "_ffmpeg", "ffmpeg_opener", "other_recorder", "bundled_or_system", "find_player_executable",
         "ffmpeg_lacks"}
FINDERS = {"find_program", "mac_program", "which", "Popen", "run", "check_output", "call"}
PROGRAMS = re.compile(r"(^|/)(ffmpeg|ffprobe|mpv)(\.exe)?$")


def _places():
    """(file, function, line) of whatever names one of the programs to find or start it."""
    for path in sorted(ROOT.rglob("*.py")):
        name = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        stack = [(tree, "<module>")]
        while stack:
            node, inside = stack.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                inside = node.name
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
                if any(n.split(".")[0] == "mpv" for n in names) and not getattr(node, "level", 0):
                    yield name, inside, node.lineno
            if isinstance(node, ast.Call):
                called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
                words = [c.value for a in node.args for c in ast.walk(a)
                         if isinstance(c, ast.Constant) and isinstance(c.value, str)]
                if called in CALLS or called in FINDERS and any(PROGRAMS.search(w) for w in words):
                    yield name, inside, node.lineno
            stack.extend((child, inside) for child in ast.iter_child_nodes(node))


def test_no_new_place_looks_for_ffmpeg_or_mpv():
    places = list(_places())
    new = [f"{name}:{line} ({inside})" for name, inside, line in places if inside not in KNOWN.get(name, ())]
    assert not new, f"these look for ffmpeg or mpv, which the app does without: {new}"
    gone = [(name, each) for name, known in KNOWN.items() for each in known
            if (name, each) not in {(n, i) for n, i, _l in places}]
    assert not gone, f"no longer there, so not to be let through: {gone}"


def test_the_guard_sees_what_it_is_there_for(tmp_path, monkeypatch):
    (tmp_path / "ny.py").write_text("import shutil, subprocess\nimport mpv\n"
                                    "def f():\n    return shutil.which('ffmpeg')\n"
                                    "def g():\n    subprocess.run(['/usr/bin/ffprobe', 'x'])\n"
                                    "def h():\n    subprocess.run(['true', 'mpv is a word here'])\n")
    monkeypatch.setitem(globals(), "ROOT", tmp_path)
    assert {(n, i) for n, i, _l in _places()} == {("ny.py", "<module>"), ("ny.py", "f"), ("ny.py", "g")}


def test_the_two_doors_give_nothing_unless_they_are_asked_for(monkeypatch, tmp_path):
    for name in ("ffmpeg", "mpv"):
        for ending in ("", ".exe"):
            (tmp_path / (name + ending)).write_text("#!/bin/sh\n")
            (tmp_path / (name + ending)).chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    for value in (None, "", "1", "yes"):
        if value is None:
            monkeypatch.delenv("DOPE_WITHOUT_MPV", raising=False)
        else:
            monkeypatch.setenv("DOPE_WITHOUT_MPV", value)
        assert recording.RecordingManager.ffmpeg() is None
        assert recording.RecordingManager.other_recorder() == (None, None)


#: Said only where ffmpeg was asked for by name.
SAID_WITH_IT = {"rec_reason_keys_ffmpeg"}


def test_no_text_names_mpv_or_ffmpeg():
    word = re.compile(r"(?<![a-z])(lib|python-)?(mpv|ffmpeg|ffprobe|libzvbi)(?![a-z])", re.I)
    every = {"en": {k: v["en"] for k, v in i18n._STRINGS.items()}}
    for path in (ROOT / "locale").glob("*.json"):
        every[path.stem] = json.loads(path.read_text(encoding="utf-8"))
    assert len(every) == 27
    wrong = [(lang, key) for lang, texts in every.items() for key, text in texts.items()
             if key not in SAID_WITH_IT and word.search(text)]
    assert not wrong
