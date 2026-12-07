"""The throwaway demo server: ``dopeiptv --server --demo`` serves the app's
demo channels with no account (providers/demo.py) from a folder of its own
(core/demo_folder.py) - a fresh one removed when it stops, or one the
person points at, kept - and never reads or changes this computer's own
settings; it says where in its first log line, and pairing works on it as
on any server (dopeiptvctl ``--demo-folder``)."""
from __future__ import annotations

import os
import signal
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from dopeiptv import headless
from dopeiptv.core import demo_folder
from dopeiptv.providers import demo

ROOT = Path(__file__).resolve().parent.parent


# -- the folder -------------------------------------------------------------------------------

def test_a_fresh_folder_is_its_own_and_goes_when_it_stops(tmp_path, monkeypatch):
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    f = demo_folder.make()
    assert f.own and os.path.basename(f.path).startswith(demo_folder.PREFIX)
    assert os.path.dirname(f.path) == str(tmp_path)
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(f.path).st_mode) == 0o700
    assert os.path.isfile(os.path.join(f.path, demo_folder.MARK))
    Path(f.path, "config").mkdir()
    Path(f.path, "config", "x.ini").write_text("a=1")
    assert demo_folder.remove(f) and not os.path.lexists(f.path)


def test_a_folder_the_person_points_at_is_kept_and_must_be_the_demo_s(tmp_path):
    given = tmp_path / "mine"
    f = demo_folder.make(str(given))
    assert not f.own and given.is_dir() and (given / demo_folder.MARK).is_file()
    assert not demo_folder.remove(f) and given.exists(), "never a folder the person chose"
    again = demo_folder.make(str(given))
    assert again.path == str(given), "an earlier demo's own folder again"
    empty = tmp_path / "empty"
    empty.mkdir()
    assert demo_folder.make(str(empty)).path == str(empty)
    theirs = tmp_path / "theirs"
    theirs.mkdir()
    (theirs / "notes.txt").write_text("mine")
    with pytest.raises(demo_folder.DemoError, match="holds other files"):
        demo_folder.make(str(theirs))
    assert (theirs / "notes.txt").read_text() == "mine"
    if hasattr(os, "symlink"):
        link = tmp_path / "link"
        link.symlink_to(empty)
        with pytest.raises(demo_folder.DemoError, match="not a folder"):
            demo_folder.make(str(link))
    with pytest.raises(demo_folder.DemoError):
        demo_folder.make(str(tmp_path / 'a"b'))
    # A folder made by hand to look like a temporary one is still not removed.
    fake = demo_folder.DemoFolder(str(given), own=True)
    assert not demo_folder.remove(fake)
    assert given.exists()


def test_dopeiptvctl_finds_only_a_demo_s_folder(tmp_path, monkeypatch):
    with pytest.raises(demo_folder.DemoError):
        demo_folder.find(str(tmp_path))
    f = demo_folder.make(str(tmp_path / "d"))
    assert demo_folder.find(f.path).path == f.path
    # Not on Windows, as the server is not.
    import io

    from dopeiptv import ctl
    monkeypatch.setattr(sys, "platform", "win32")
    err = io.StringIO()
    assert ctl.main(["--demo-folder", f.path, "status"], out=io.StringIO(), err=err) == 2
    assert "not on Windows" in err.getvalue()


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="links")
def test_a_planted_link_never_leads_the_demo_to_this_computer_s_settings(tmp_path):
    """--demo-folder: a folder's mark is a file of this user's, no link, and
    nothing in the folder is a link - a planted config link would have led
    the demo's settings to the real ones."""
    real = tmp_path / "home" / ".config" / "dopeiptv"
    real.mkdir(parents=True)
    (real / "dopeiptv.conf").write_text("[General]\nplaylists=mine\n")
    d = demo_folder.make(str(tmp_path / "d"))
    (Path(d.path) / "config").symlink_to(real.parent)
    for check in (demo_folder.make, demo_folder.find):
        with pytest.raises(demo_folder.DemoError, match="is a link"):
            check(d.path)
    deep = demo_folder.make(str(tmp_path / "deep"))
    (Path(deep.path) / "config" / "x").mkdir(parents=True)
    (Path(deep.path) / "config" / "x" / "dopeiptv").symlink_to(real)
    with pytest.raises(demo_folder.DemoError, match="is a link"):
        demo_folder.make(deep.path)
    # A mark that is a link, or no file, is no mark.
    for bad_mark in ("link", "folder"):
        p = tmp_path / f"m-{bad_mark}"
        p.mkdir()
        if bad_mark == "link":
            (p / demo_folder.MARK).symlink_to(real / "dopeiptv.conf")
        else:
            (p / demo_folder.MARK).mkdir()
        with pytest.raises(demo_folder.DemoError):
            demo_folder.make(str(p))
        with pytest.raises(demo_folder.DemoError):
            demo_folder.find(str(p))
    # A part turned into a link after the folder was taken: never used.
    late = demo_folder.make(str(tmp_path / "late"))
    (Path(late.path) / "state").symlink_to(real)
    with pytest.raises(demo_folder.DemoError, match="not a folder"):
        demo_folder.point(late, {})
    assert (real / "dopeiptv.conf").read_text() == "[General]\nplaylists=mine\n"


def test_everything_is_pointed_into_the_folder(tmp_path):
    f = demo_folder.make(str(tmp_path / "d"))
    env: dict[str, str] = {"XDG_CONFIG_HOME": "/home/me/.config"}
    demo_folder.point(f, env)
    for var, name in demo_folder.PARTS.items():
        assert env[var] == os.path.join(f.path, name) and os.path.isdir(env[var])
        if os.name == "posix":
            assert stat.S_IMODE(os.lstat(env[var]).st_mode) == 0o700
    assert env["XDG_RUNTIME_DIR"] == os.path.join(f.path, "runtime"), \
        "a program's private files in the demo's folder too"
    assert env[demo_folder.RECORDINGS_ENV] == f.recordings
    assert not demo_folder.available("win32"), "never tried on Windows"
    assert demo_folder.available("linux") and demo_folder.available("darwin")


# -- the source -------------------------------------------------------------------------------

def test_the_demo_is_a_demo_server_s_one_source(monkeypatch):
    from dopeiptv.providers import client
    made = []
    monkeypatch.setattr(client, "make_client", lambda pl: made.append(pl) or "real")
    src = demo.server_source()
    assert src["kind"] == demo.SOURCE_KIND and src["id"] == demo.SOURCE_ID
    assert not src["server"], "no address of its own: judged by where each stream is"
    c = demo.make_client(src)
    assert isinstance(c, demo.DemoClient) and len(c.live_streams()) == len(demo.CHANNELS)
    assert demo.make_client({"id": "x", "kind": "xtream"}) == "real" and made


# -- the server's start -----------------------------------------------------------------------

def test_the_demo_refuses_what_does_not_go_with_it(monkeypatch, caplog):
    assert headless.demo_start(["--server"]) is None
    assert headless.demo_start(["--demo-folder", "/tmp/x"]) is False
    assert headless.demo_start(["--demo", "--pair"]) is False
    assert headless.demo_start(["--demo", "--standby"]) is False
    assert headless.demo_start(["--demo", "--demo-folder"]) is False
    monkeypatch.setattr(sys, "platform", "win32")
    assert headless.demo_start(["--demo"]) is False


def test_the_commands_it_shows_name_its_folder(monkeypatch, tmp_path):
    from dopeiptv.services import home_server as hs
    f = demo_folder.DemoFolder(str(tmp_path / "d"), own=True)
    monkeypatch.setattr(demo_folder, "ACTIVE", f)
    monkeypatch.setattr(hs, "in_container", lambda: True)
    assert hs.ctl_command("pair new") == \
        f'docker exec dopeiptv dopeiptvctl --demo-folder "{f.path}" pair new'
    assert hs.ctl_command("page").startswith("docker exec -it dopeiptv")
    assert f.path not in hs.without_folders(hs.ctl_command("page")), \
        "a browser not allowed yet is told no folder"
    monkeypatch.setattr(demo_folder, "ACTIVE", None)
    assert hs.ctl_command("pair new") == "docker exec dopeiptv dopeiptvctl pair new"


def test_the_docker_image_runs_the_demo_with_one_word():
    """`docker run ... ghcr.io/slimture/dopeiptv:nightly --demo`: the image's
    entry point is `dopeiptv --server`, so what follows the image is its
    arguments."""
    text = (ROOT / "packaging" / "docker" / "Dockerfile").read_text(encoding="utf-8")
    assert '"/opt/dopeiptv/dopeiptv", "--server"]' in text
    assert "--demo" in (ROOT / "docs" / "DOCKER.md").read_text(encoding="utf-8")


# -- end to end -------------------------------------------------------------------------------

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _env(tmp_path: Path) -> dict[str, str]:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("XDG_", "DOPEIPTV_"))}
    import site
    # The packages of this user's own site stay found with another HOME.
    env["PYTHONUSERBASE"] = site.getuserbase()
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"),
               XDG_CACHE_HOME=str(home / ".cache"), XDG_DATA_HOME=str(home / ".local"),
               QT_QPA_PLATFORM="offscreen", TMPDIR=str(tmp_path / "tmp"), PYTHONPATH=str(ROOT))
    (tmp_path / "tmp").mkdir(exist_ok=True)
    return env


def _demo_line(out: str) -> str:
    """The demo's line - the first the app logged (its lines start
    "[dopeIPTV]"; anything else a library printed is not one)."""
    logged = [ln for ln in out.splitlines() if ln.startswith("[dopeIPTV]")]
    found = [ln for ln in logged if "demo: a throwaway demo server" in ln]
    assert found, out
    assert logged[0] == found[0], f"the first line it logged: {logged[:3]}"
    return found[0]


def _stop(proc: subprocess.Popen) -> tuple[int, str]:
    proc.send_signal(signal.SIGTERM)
    try:
        out, _e = proc.communicate(timeout=60)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, _e = proc.communicate()
    return proc.returncode, out


def _wait(path: Path, proc: subprocess.Popen, seconds: float = 60) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end and proc.poll() is None:
        if path.exists():
            return True
        time.sleep(0.2)
    return path.exists()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the demo runs on Linux")
def test_a_demo_server_pairs_and_keeps_away_from_this_computer_s_settings(tmp_path):
    pytest.importorskip("cryptography")
    env = _env(tmp_path)
    d = tmp_path / "demo"
    conf = d / "config" / "dopeiptv"
    conf.mkdir(parents=True)
    (d / demo_folder.MARK).write_text("demo")
    api = _free_port()
    (conf / "dopeiptv.ini").write_text(f"[General]\nnerd_server_api_port={api}\n")
    proc = subprocess.Popen([sys.executable, str(ROOT / "dopeiptv.py"), "--server", "--demo",
                             "--demo-folder", str(d), "--port", "0", "--no-discovery"],
                            cwd=str(tmp_path), env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    try:
        assert _wait(conf / "server-tls" / "local.json", proc), "its API never came up"
        ctl = [sys.executable, str(ROOT / "dopeiptv.py"), "--ctl", "--demo-folder", str(d)]
        st = subprocess.run(ctl + ["status"], env=env, capture_output=True, text=True,
                            timeout=60)
        assert st.returncode == 0, st.stderr
        assert "Tuners: 0 of 6 in use" in st.stdout and "demo: 0 of 6" in st.stdout
        pair = subprocess.run(ctl + ["--json", "pair", "new"], env=env, capture_output=True,
                              text=True, timeout=120)
        assert pair.returncode == 0, pair.stderr
        import json
        assert len(json.loads(pair.stdout)["code"]) == 11, "pairing works as on any server"
        # Without --demo-folder dopeiptvctl finds no server: none of this
        # computer's own.
        own = subprocess.run(ctl[:3] + ["status"], env=env, capture_output=True, text=True,
                             timeout=60)
        assert own.returncode == 2
    finally:
        code, out = _stop(proc)
    line = _demo_line(out)
    assert str(d) in line and "kept when it stops" in line
    assert code == 0, out
    assert d.exists() and (conf / "dopeiptv.ini").exists(), "a folder pointed at is kept"
    assert "demo" in (conf / "dopeiptv.ini").read_text()
    home = Path(env["HOME"])
    assert not any(home.rglob("*")), f"this computer's own folders untouched: {list(home.rglob('*'))}"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the demo runs on Linux")
def test_a_fresh_demo_folder_is_removed_when_it_stops(tmp_path):
    env = _env(tmp_path)
    proc = subprocess.Popen([sys.executable, str(ROOT / "dopeiptv.py"), "--server", "--demo",
                             "--port", "0", "--no-discovery", "--no-api"],
                            cwd=str(tmp_path), env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    tmp = tmp_path / "tmp"
    try:
        end = time.monotonic() + 60
        made: list[Path] = []
        while time.monotonic() < end and proc.poll() is None:
            made = [p for p in tmp.glob(demo_folder.PREFIX + "*")
                    if (p / "config" / "dopeiptv" / "dopeiptv.ini").exists()]
            if made:
                break
            time.sleep(0.2)
        assert made, "its folder under the temporary folder"
        time.sleep(1.0)
    finally:
        code, out = _stop(proc)
    assert code == 0, out
    assert "removed when it stops" in _demo_line(out)
    assert not list(tmp.glob(demo_folder.PREFIX + "*")), "gone with it"
    assert not any(Path(env["HOME"]).rglob("*"))
