"""Nerd for recordings: the file name template, the command after a
recording, and their checks - and a real recording from a fake channel that
lands where the template says and runs the command when done."""
from __future__ import annotations

import os
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytest.importorskip("PyQt6.QtCore")

from PyQt6.QtCore import QSettings  # noqa: E402

from dopeiptv.core import nerd, rec_extras  # noqa: E402
from dopeiptv.core.nerd_check import FAIL, INFO, OK, WARN  # noqa: E402

WHEN = datetime(2026, 11, 14, 21, 5)
PY = sys.executable


@pytest.fixture
def settings(tmp_path):
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    s.setValue("nerd_enabled", "true")
    s.setValue("recordings_dir", str(tmp_path / "rec"))
    nerd.install(s)
    yield s
    nerd.install(None)


# -- names ---------------------------------------------------------------------

@pytest.mark.parametrize("template, want", [
    ("{title} {date} {time}", "Nyheterna 2026-11-14 21.05"),
    ("{channel}/{title} {date}", os.path.join("SVT1 HD", "Nyheterna 2026-11-14")),
    ("{year}/{month}/{channel} - {title}", os.path.join("2026", "11", "SVT1 HD - Nyheterna")),
    ("../../etc/{title}", os.path.join("etc", "Nyheterna")),          # never outside
    ("/abs/{title}", os.path.join("abs", "Nyheterna")),
    ("{nothing}", "Nyheterna 2026-11-14 21.05"),                          # empty: the default
    ("", "Nyheterna 2026-11-14 21.05"),
])
def test_a_template_names_the_recording(template, want):
    assert rec_extras.render_name(template, "Nyheterna", "SVT1 HD", WHEN) == want


def test_a_title_cannot_make_folders_or_escape():
    """Only the template's own "/" makes a folder: "AC/DC Live" stays one
    file, and nothing in a title gets outside the recording folder."""
    assert rec_extras.render_name("{title}", "AC/DC Live", "", WHEN) == "AC-DC Live"
    name = rec_extras.render_name("{channel}/{title}", 'a/b\\..\\c: "d" <e>|?*', "TV/4", WHEN)
    folder, file = name.split(os.sep)
    assert folder == "TV-4" and "/" not in file and "\\" not in file
    assert ".." not in name.split(os.sep)                      # never a step up
    assert ":" not in file and '"' not in file and "<" not in file


@pytest.mark.parametrize("title", ["A" * 400, "日本語のとても長い番組名" * 30, "😀" * 300])
@pytest.mark.parametrize("template", ["{title} {date} {time}", "{channel}/{title}",
                                      "{title}/{channel} {title} {weekday}"])
def test_no_part_of_a_templated_name_outgrows_a_file_system(template, title):
    """255 bytes a name (ext4, NTFS, APFS): every part stays under it with
    room for " (12).ts"; a title is cut at 120 characters as the plain name
    always cut it, and gives way first, so the date and time stay."""
    name = rec_extras.render_name(template, title, "Kanal " * 60, WHEN)
    parts = name.split(os.sep)
    assert parts and all(0 < len((p + " (12).ts").encode("utf-8")) <= 255 for p in parts), \
        [len(p.encode("utf-8")) for p in parts]
    if template.endswith("{date} {time}"):
        assert name.endswith(" 2026-11-14 21.05") and name.startswith(title[:20])
        assert len(name) <= 120 + len(" 2026-11-14 21.05")
    # Cut on a whole character, never half of one.
    name.encode("utf-8").decode("utf-8")


def test_a_plain_name_stays_under_255_bytes_too():
    from dopeiptv.core.recording import safe_filename
    for title in ("ニュース" * 60, "A" * 400):
        name = safe_filename(title) + " 2026-11-14 21.05 (12).ts"
        assert len(name.encode("utf-8")) <= 255 and len(safe_filename(title)) <= 120


def test_a_windows_command_loses_its_quotes_as_windows_reads_them():
    """On Windows a quoted program path or argument came through with its
    quotes ("C:\\Program Files\\x.exe" was looked for, quotes and all, and
    never found): double quotes only group words there."""
    path = r"C:\Recordings\Nyheterna 2026-11-14.ts"
    argv = rec_extras.post_argv('comskip "{path}"', path, "Nyheterna", windows=True)
    assert argv == ["comskip", path]
    argv = rec_extras.post_argv(r'"C:\Program Files\Comskip\comskip.exe" --ini="C:\My ini\c.ini" "{path}"',
                                path, "Nyheterna", windows=True)
    assert argv == [r"C:\Program Files\Comskip\comskip.exe", r"--ini=C:\My ini\c.ini", path]
    # A title's own quotes and an apostrophe are only ever text.
    assert rec_extras.post_argv("notify {title} it's done", path, 'say "hi"', windows=True) == \
        ["notify", 'say "hi"', "it's", "done"]
    with pytest.raises(ValueError):
        rec_extras.post_argv('comskip "{path}', path, "t", windows=True)
    # Elsewhere as a POSIX shell splits it, as before.
    assert rec_extras.post_argv('comskip "{path}"', "/r/a b.ts", "t", windows=False) == ["comskip", "/r/a b.ts"]


def test_unknown_placeholders_are_named():
    assert rec_extras.unknown_fields("{title} {chanel} {date} {foo}") == ["chanel", "foo"]
    c = rec_extras.check_template("{channel}/{titel}")
    assert (c.state, c.key, c.params["names"]) == (FAIL, "nerd_ck_tpl_unknown", "{titel}")
    c = rec_extras.check_template("{channel}/{title}")
    assert c.state == OK and c.params["example"] == os.path.join("SVT1 HD", "Nyheterna") + ".ts"
    assert rec_extras.check_template("").state == INFO


def test_the_recording_manager_names_by_the_template(settings, tmp_path):
    from dopeiptv.core.recording import RecordingManager
    rm = RecordingManager(settings)
    settings.setValue("nerd_rec_template", "{channel}/{title}")
    nerd.install(settings)
    p1 = rm.build_path("Nyheterna", channel="SVT1 HD")
    assert p1 == str(tmp_path / "rec" / "SVT1 HD" / "Nyheterna.ts")
    open(p1, "wb").close()
    assert rm.build_path("Nyheterna", channel="SVT1 HD").endswith("Nyheterna (1).ts")
    # Nerd off: the name as it always was.
    settings.setValue("nerd_enabled", "false")
    nerd.install(settings)
    p = rm.build_path("Nyheterna", channel="SVT1 HD")
    assert os.path.dirname(p) == str(tmp_path / "rec")
    assert os.path.basename(p).startswith("Nyheterna 20")


# -- the command after -----------------------------------------------------------

def _marker_cmd() -> str:
    code = "import sys,pathlib; pathlib.Path(sys.argv[1]+'.done').write_text(sys.argv[2]+'|'+sys.argv[3])"
    return f'"{PY}" -c "{code}" "{{path}}" "{{title}}" "{{channel}}"'


def test_placeholders_are_filled_per_argument_never_through_a_shell(tmp_path):
    argv = rec_extras.post_argv('echo "{title}" {file}', "/r/a b.ts", 'x"; rm -rf ~; "', "C")
    assert argv == ["echo", 'x"; rm -rf ~; "', "a b.ts"]
    with pytest.raises(ValueError):
        rec_extras.post_argv('echo "unclosed', "/r/a.ts", "t")


def test_a_title_filled_in_is_never_an_option_of_the_program():
    """A guide's title that looks like an option (--script=..., /s on
    Windows), filled into an argument the person wrote as none, starts
    with a space; a file name made of one with ./ so it still names the
    file beside {folder}. An option the person wrote stays theirs."""
    post = rec_extras.post_argv
    assert post("mpv {title}", "/rec/a.ts", "--script=/tmp/x.lua", windows=False) == \
        ["mpv", " --script=/tmp/x.lua"]
    assert post("notify-send {channel}{title}", "/rec/a.ts", "-u critical", "", windows=False) == \
        ["notify-send", " -u critical"]
    assert post("tool {folder} {file}", "/rec/--hint=x 2026.ts", "t", windows=False) == \
        ["tool", "/rec", "./--hint=x 2026.ts"]
    assert post("tool --name={title} -v {path}", "/rec/-a.ts", "-x", windows=False) == \
        ["tool", "--name=-x", "-v", "/rec/-a.ts"]
    assert post("tool {title}", "/rec/a.ts", "/s", windows=False) == ["tool", "/s"]
    assert post(r"C:\tool.exe {title}", r"C:\rec\a.ts", "/s", windows=True) == [r"C:\tool.exe", " /s"]
    assert post(r"C:\tool.exe {title}", r"C:\rec\a.ts", "Nyheterna", windows=True) == \
        [r"C:\tool.exe", "Nyheterna"]
    assert rec_extras.post_command(r"C:\x.bat {title}", r"C:\rec\a.ts", "-s", windows=True, env={}) == \
        r'C:\x.bat " -s"'


def test_the_command_runs_for_a_finished_recording(tmp_path):
    rec = tmp_path / "Nyheterna.ts"
    rec.write_bytes(b"\x47" * 188)
    proc = rec_extras.run_post(_marker_cmd(), str(rec), "Nyheterna", "SVT1 HD")
    assert proc is not None and proc.wait(20) == 0
    assert (tmp_path / "Nyheterna.ts.done").read_text(encoding="utf-8") == "Nyheterna|SVT1 HD"
    assert rec_extras.run_post("", str(rec), "t") is None
    assert rec_extras.run_post("/no/such/program {path}", str(rec), "t") is None


def test_the_command_check_says_what_happened(tmp_path):
    c = rec_extras.check_post(_marker_cmd())
    assert (c.state, c.key) == (OK, "nerd_ck_post_ok") and "Exit code: 0" in c.detail
    c = rec_extras.check_post(f'"{PY}" -c "import sys; print(\'nope\', file=sys.stderr); sys.exit(3)"')
    assert (c.state, c.key, c.params["code"]) == (FAIL, "nerd_ck_post_code", 3)
    assert "nope" in c.detail
    c = rec_extras.check_post("/no/such/program {path}")
    assert (c.state, c.key) == (FAIL, "nerd_ck_post_missing")
    c = rec_extras.check_post(f'"{PY}" -c "import time; time.sleep(5)"', timeout=0.5)
    assert (c.state, c.key) == (WARN, "nerd_ck_post_slow")


def test_the_command_check_leaves_no_folder_behind(tmp_path, monkeypatch):
    """One that could not be read left its test recording in the computer's
    temporary folder, once for each try."""
    monkeypatch.setattr(rec_extras.tempfile, "tempdir", str(tmp_path))
    c = rec_extras.check_post('notify-send "{title}')
    assert (c.state, c.key) == (FAIL, "nerd_ck_post_bad") and os.listdir(tmp_path) == []
    assert rec_extras.check_post(_marker_cmd()).state == OK and os.listdir(tmp_path) == []


def test_the_folder_check(tmp_path):
    c = rec_extras.check_folder(str(tmp_path))
    assert c.state in (OK, WARN) and "Writing a test file: ok" in c.detail
    assert not [n for n in os.listdir(tmp_path) if n.startswith(".dopeiptv-write-test-")]
    assert rec_extras.check_folder(str(tmp_path / "nope")).key == "nerd_ck_folder_missing"
    if os.name != "nt" and os.geteuid() != 0:
        ro = tmp_path / "ro"
        ro.mkdir()
        ro.chmod(0o500)
        try:
            assert rec_extras.check_folder(str(ro)).key == "nerd_ck_rec_readonly"
        finally:
            ro.chmod(0o700)


# -- a real recording -------------------------------------------------------------

class Channel:
    """A live channel that sends the test clip over and over."""

    def __init__(self):
        from tests.test_nerd import TS

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "video/mp2t")
                self.end_headers()
                try:
                    for _ in range(40):
                        self.wfile.write(TS)
                        time.sleep(0.1)
                except OSError:
                    pass
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/live/1.ts"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def test_a_real_recording_lands_by_the_template_and_runs_the_command(settings, tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QApplication

    from dopeiptv.core.recording import RecordingManager
    app = QApplication.instance() or QApplication([])
    kind, _exe = RecordingManager.recorder()
    if kind is None:
        pytest.skip("no ffmpeg or mpv to record with")
    for var in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(var, raising=False)
    settings.setValue("nerd_rec_template", "{channel}/{title}")
    settings.setValue("nerd_rec_post", _marker_cmd())
    nerd.install(settings)
    ch = Channel()
    try:
        rm = RecordingManager(settings)
        job = rm.add_job(ch.url, "Nyheterna", time.time(), time.time() + 3, channel="SVT1 HD")
        end = time.time() + 30
        while job["status"] in ("scheduled", "recording") and time.time() < end:
            app.processEvents()
            rm.tick()
            time.sleep(0.2)
        assert job["status"] == "done", job
        path = job["path"]
        assert path == str(tmp_path / "rec" / "SVT1 HD" / "Nyheterna.ts")
        assert os.path.getsize(path) > 0
        marker = path + ".done"
        end = time.time() + 20
        while not os.path.exists(marker) and time.time() < end:
            time.sleep(0.1)
        assert open(marker).read() == "Nyheterna|SVT1 HD"
    finally:
        ch.close()


def test_recordings_the_closing_ends_get_their_command_too(settings, tmp_path):
    """Closing the app ended its recordings, but the command after one ran
    only from a check 1.5 s later that a closed app never reaches: now once
    each, after the player has let go of its file - in the player, from the
    rewind buffer, from ffmpeg; never for one with nothing in it."""
    import subprocess

    from PyQt6.QtWidgets import QApplication

    from dopeiptv.core.recording import RecordingManager
    app = QApplication.instance() or QApplication([])
    settings.setValue("nerd_rec_post", _marker_cmd())
    nerd.install(settings)

    class Buffer:
        """A rewind buffer's recording: told to stop, it writes its last
        bytes, then ends."""
        alive, error = True, ""

        def stop(self, wait=0.0):
            self.stopped = True

        def join(self, timeout=None):
            self.alive = False

    files = {}
    for name in ("player", "buffer", "ffmpeg", "empty"):
        files[name] = tmp_path / f"{name}.ts"
        files[name].write_bytes(b"" if name == "empty" else b"\x47" * 188)
    rm = RecordingManager(settings)
    let_go: list[str] = []
    rm.stop_inplayer_cb = lambda: let_go.append("player")
    proc = subprocess.Popen([PY, "-c", "import time; time.sleep(60)"])
    base = {"status": "recording", "url": "http://h/1.ts", "start": 0, "stop": None, "channel": "SVT1 HD"}
    rm.jobs = [dict(base, id="a", title="player", inplayer=True, path=str(files["player"])),
               dict(base, id="b", title="buffer", recorder=Buffer(), path=str(files["buffer"])),
               dict(base, id="c", title="ffmpeg", proc=proc, path=str(files["ffmpeg"])),
               dict(base, id="d", title="empty", proc=None, path=str(files["empty"]))]
    t0 = time.monotonic()
    rm.shutdown()
    assert let_go == ["player"] and proc.poll() is not None
    assert all(j["status"] == "done" for j in rm.jobs)
    assert not any(os.path.exists(str(f) + ".done") for f in files.values()), "not before the player let go"
    rm.after_shutdown()
    assert time.monotonic() - t0 < 6
    end = time.time() + 20
    while time.time() < end and not all(os.path.exists(str(files[n]) + ".done") for n in ("player", "buffer", "ffmpeg")):
        time.sleep(0.1)
    for name in ("player", "buffer", "ffmpeg"):
        assert open(str(files[name]) + ".done").read() == f"{name}|SVT1 HD"
    assert not os.path.exists(str(files["empty"]) + ".done")
    # Once: neither again nor from the 1.5 s check, should it come after all.
    for name in ("player", "buffer", "ffmpeg"):
        os.remove(str(files[name]) + ".done")
    rm.after_shutdown()
    end = time.monotonic() + 2
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.05)
    assert not any(os.path.exists(str(f) + ".done") for f in files.values())


def test_the_apps_own_folder_not_made_yet_is_no_fault(tmp_path, monkeypatch):
    """Before the first recording ~/Videos/dopeIPTV is not there: it is made
    with it, so the check looks where it will be. A chosen one that is gone
    - a share away - is still said."""
    from dopeiptv.core import app_folders, recording
    own = tmp_path / "Videos" / "dopeIPTV"
    monkeypatch.setattr(app_folders, "recordings", lambda: str(own))
    monkeypatch.setattr(recording, "env_folder", lambda: "")
    assert rec_extras.check_folder(str(own)).key in ("nerd_ck_rec_ok", "nerd_ck_rec_low")
    assert not own.exists() and not own.parent.exists()
    assert rec_extras.check_folder(str(tmp_path / "nas" / "rec")).key == "nerd_ck_folder_missing"
