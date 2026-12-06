"""The adverts in a recording (core/comskip.py): comskip run only where it
is installed, off the window's thread, one at a time, at the lowest
priority, within a time limit, on the recording's absolute path through an
argument list; its output read as from outside into "Skip ad" marks kept
by the file in the app's cache - never for what played privately, never
the recording changed - and the power off when done waits for it."""
from __future__ import annotations

import os
import random
import sys
import threading
import time

import pytest

from dopeiptv.core import comskip, power_off, skip_marks
from tests import fuzz_util as fz

EDL = b"0.00\t59.86\t0\n574.37\t862.13\t0\n1500.5 1720.0 3\n10 20 1\n"
TXT = (b"FILE PROCESSING COMPLETE  53999 FRAMES AT  2500\n-------------------\n"
       b"1\t1496\n14360\t21553\n")


def test_an_edls_breaks_are_ad_marks():
    marks = comskip.read_edl(EDL)
    assert [(m.kind, m.start, m.end) for m in marks] == [
        (skip_marks.AD, 0.0, 59.86), (skip_marks.AD, 574.37, 862.13),
        (skip_marks.AD, 1500.5, 1720.0)], "a mute (1) is no break"


def test_the_frames_list_is_read_by_its_own_frame_rate():
    marks = comskip.read_txt(TXT)
    assert [(round(m.start, 2), round(m.end, 2)) for m in marks] == [(0.0, 59.8), (574.36, 862.08)]
    assert comskip.read_txt(b"no header\n1\t100\n") == []
    assert comskip.read_txt(TXT.replace(b"2500", b"0")) == [], "no frame rate, no marks"


def test_fuzz_comskip_output():
    def target(data: bytes) -> None:
        for reader in (comskip.read_edl, comskip.read_txt):
            got = reader(data)
            assert len(got) <= skip_marks.ADS_MAX
            for m in got:
                assert m.kind == skip_marks.AD and 0 <= m.start < m.end <= comskip.TIME_MOST
                assert skip_marks.LEAST_S <= m.end - m.start <= skip_marks.MOST_S

    fz.fuzz("comskip-output", target,
            lambda rng: fz.mutate_bytes(rng, rng.choice((EDL, TXT)), tokens=[b"\t", b"\n", b"e9"]),
            seeds=[EDL, TXT, b"", b"\n" * 100_000, b"1e999 1e999 0\n", b"nan inf 0\n"])
    # A huge output is read no further than its cap, in time with it.
    fz.linear(lambda d: comskip.read_edl(d), lambda n: b"10 20 0\n" * n, 50_000)


def test_the_command_is_an_argument_list_on_the_absolute_path():
    argv = comskip.command("/usr/bin/comskip", "-rf rec.ts", "/cache/run", "/cache/run/i.ini")
    assert argv[0] == "/usr/bin/comskip" and argv[-1] == os.path.abspath("-rf rec.ts")
    assert argv[-1].startswith(os.sep) or ":" in argv[-1], "never read as an option"
    assert argv[1:3] == ["--ini=/cache/run/i.ini", "--output=/cache/run"]
    assert comskip.timeout_for(0) == comskip.LEAST_S
    assert comskip.timeout_for(10 ** 15) == comskip.MOST_S


class FakeProc:
    def __init__(self, argv, cwd, out, rc=1, hang=False):
        self.argv, self.cwd, self.rc, self.hang = argv, cwd, rc, hang
        self.pid = os.getpid() + 999_999        # no such process
        self.killed = False
        if out is not None:
            stem = os.path.splitext(os.path.basename(argv[-1]))[0]
            with open(os.path.join(cwd, stem + ".edl"), "wb") as f:
                f.write(out)

    def wait(self, timeout=None):
        import subprocess
        if self.hang and not self.killed:
            time.sleep(min(timeout or 0, 0.01))
            raise subprocess.TimeoutExpired("comskip", timeout)
        return self.rc

    def kill(self):
        self.killed = True


def _video(tmp_path, name="News 2026-12-06 21.00.ts"):
    path = tmp_path / "rec" / name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b"\x47" * 188 * 10)
    return str(path)


def test_a_run_keeps_its_marks_by_the_file_and_leaves_nothing_beside_it(tmp_path):
    video = _video(tmp_path)
    folder = str(tmp_path / "cache" / "comskip")
    seen = []

    def popen(argv, cwd=None, **kw):
        seen.append((argv, cwd, kw))
        return FakeProc(argv, cwd, EDL)

    assert comskip.analyse(video, "/usr/bin/comskip", folder, popen=popen) == (3, "")
    argv, cwd, kw = seen[0]
    assert "shell" not in kw and kw["stdin"] is not None and cwd.startswith(folder)
    assert not os.path.exists(cwd), "its run's folder gone once read"
    assert sorted(os.listdir(os.path.dirname(video))) == [os.path.basename(video)]
    rows = comskip.marks_for(folder, video)
    assert [r[0] for r in rows] == [skip_marks.AD] * 3 and comskip.known(folder, video)
    if os.name == "posix":
        assert os.stat(comskip.kept_path(folder, video)).st_mode & 0o077 == 0
    # Another file at its path: its marks are not that one's.
    with open(video, "ab") as f:
        f.write(b"more")
    assert comskip.marks_for(folder, video) == [] and not comskip.known(folder, video)


def test_a_run_that_hangs_is_killed_and_one_that_fails_keeps_nothing(tmp_path):
    video = _video(tmp_path)
    folder = str(tmp_path / "c")
    procs = []

    def hang(argv, cwd=None, **kw):
        procs.append(FakeProc(argv, cwd, None, hang=True))
        return procs[-1]

    clock = iter([0.0, 0.0] + [comskip.MOST_S * 2] * 10)
    n, why = comskip.analyse(video, "comskip", folder, popen=hang, clock=lambda: next(clock))
    assert (n, why) == (-1, "timed out") and procs[0].killed
    n, why = comskip.analyse(video, "comskip", folder,
                             popen=lambda a, cwd=None, **k: FakeProc(a, cwd, EDL, rc=7))
    assert why == "exit 7" and comskip.marks_for(folder, video) == []
    stop = threading.Event()
    stop.set()
    n, why = comskip.analyse(video, "comskip", folder, stop=stop, popen=hang)
    assert why == "stopped"


def test_one_at_a_time_held_while_powering_off_and_counted_for_it(tmp_path):
    folder = str(tmp_path / "c")
    gate = threading.Event()
    running = []

    def popen(argv, cwd=None, **kw):
        running.append(argv[-1])
        gate.wait(5)
        return FakeProc(argv, cwd, EDL)

    r = comskip.Runner(folder, find=lambda: "/usr/bin/comskip", popen=popen)
    a, b = _video(tmp_path, "a.ts"), _video(tmp_path, "b.ts")
    assert r.add(a) and r.add(b) and not r.add(a)
    for _ in range(200):
        if running:
            break
        time.sleep(0.01)
    assert running == [a] and r.busy() == 2
    assert power_off.blocker([], 0.0, analysing=r.busy()) == power_off.ANALYSING
    r.hold(True)
    assert r.busy() == 1, "what waits does not keep the computer on once held"
    gate.set()
    for _ in range(300):
        if r.busy() == 0:
            break
        time.sleep(0.01)
    assert r.busy() == 0 and running == [a], "nothing new while held"
    r.hold(False)
    for _ in range(300):
        if comskip.known(folder, b):
            break
        time.sleep(0.01)
    assert running == [a, b] and comskip.known(folder, b)
    assert power_off.blocker([], 0.0, analysing=r.busy()) == ""


def test_not_installed_nothing_runs(tmp_path):
    r = comskip.Runner(str(tmp_path / "c"), find=lambda: None,
                       popen=lambda *a, **k: pytest.fail("never run"))
    video = _video(tmp_path)
    r.add(video)
    for _ in range(100):
        if r.busy() == 0:
            break
        time.sleep(0.01)
    assert r.busy() == 0 and not comskip.known(str(tmp_path / "c"), video)


def test_marks_move_and_go_with_their_recording(tmp_path):
    folder = str(tmp_path / "c")
    video = _video(tmp_path)
    comskip.store(folder, video, comskip.read_edl(EDL))
    new = video.replace("News", "Nyheter")
    os.rename(video, new)
    comskip.move(folder, video, new)
    assert len(comskip.marks_for(folder, new)) == 3 and comskip.marks_for(folder, video) == []
    comskip.drop(folder, new)
    assert comskip.marks_for(folder, new) == []


def test_a_kept_file_is_read_as_from_outside(tmp_path):
    folder = str(tmp_path / "c")
    video = _video(tmp_path)
    comskip.store(folder, video, comskip.read_edl(EDL))
    path = comskip.kept_path(folder, video)
    good = open(path, "rb").read()
    rng = random.Random(7)
    for _ in range(300):
        with open(path, "wb") as f:
            f.write(fz.mutate_bytes(rng, good))
        rows = comskip.marks_for(folder, video)
        assert all(r[0] == skip_marks.AD for r in rows) and len(rows) <= skip_marks.ADS_MAX


# -- the recorder -------------------------------------------------------------------------


@pytest.fixture(scope="module")
def app():
    pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def rec(app, tmp_path, monkeypatch):
    from PyQt6.QtCore import QSettings

    from dopeiptv.core.recording import RecordingManager
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    s.setValue("recordings_dir", str(tmp_path / "rec"))
    s.setValue(comskip.SETTING, "true")
    m = RecordingManager(s)
    m._timer.stop()
    added: list = []
    monkeypatch.setattr(m, "comskip_folder", lambda: str(tmp_path / "cache"))
    monkeypatch.setattr(comskip.Runner, "add", lambda self, p: added.append(p) or True)
    m.added = added
    yield m
    m.shutdown()


def test_a_finished_recording_is_looked_through_never_one_of_a_private_playback(rec, tmp_path,
                                                                                monkeypatch):
    from dopeiptv.core import privacy
    video = _video(tmp_path)
    rec._after({"id": "a", "path": video, "status": "done"})
    assert rec.added == [video]
    other = _video(tmp_path, "b.ts")
    rec._after({"id": "b", "path": other, "status": "done", "_private": True})
    monkeypatch.setattr(privacy, "playing_private", lambda: True)
    third = _video(tmp_path, "c.ts")
    rec._after({"id": "c", "path": third, "status": "done", "inplayer": True})
    assert rec.added == [video], "never what played privately"
    job = rec.add_inplayer_job("Show", _video(tmp_path, "d.ts"), None)
    assert job["_private"] is True, "private from its start to its end"
    rec.settings.setValue(comskip.SETTING, "false")
    monkeypatch.setattr(privacy, "playing_private", lambda: False)
    rec._after({"id": "e", "path": _video(tmp_path, "e.ts"), "status": "done"})
    assert rec.added == [video], "off: nothing looked through"


def test_after_the_mp4_the_mp4_is_looked_through(rec, tmp_path):
    from dopeiptv.core import rec_mp4
    rec.settings.setValue(rec_mp4.SETTING, "true")
    video = _video(tmp_path)
    rec._remux = lambda path, *a, **k: None
    rec._after({"id": "a", "path": video, "status": "done"})
    assert rec.added == [] and video in rec._analyse_later
    mp4 = video[:-3] + ".mp4"
    open(mp4, "wb").write(b"x" * 100)
    rec._remux_done(video, mp4, "")
    assert rec.added == [mp4]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths")
def test_a_deleted_recording_takes_its_marks_with_it(rec, tmp_path):
    video = _video(tmp_path)
    comskip.store(rec.comskip_folder(), video, comskip.read_edl(EDL))
    assert rec.ad_marks(video)
    rec.delete_recording(video)
    assert not os.path.exists(comskip.kept_path(rec.comskip_folder(), video))
