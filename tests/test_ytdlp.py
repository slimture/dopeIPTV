"""yt-dlp for YouTube, Twitch and the like (core/ytdlp.py): which addresses
go through it, which yt-dlp is used (the app's own copy, else the system's),
the managed copy downloaded from a fake GitHub release - only the release
and the SHA-256 this build names (core/ytdlp_pin.py), tried before it
replaces the old one, and a copy the app did not put there never run -
the stream asked of a fake yt-dlp where the libmpv has no hook, and the
wrapper a frozen build runs it through."""
from __future__ import annotations

import hashlib
import os
import stat
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from dopeiptv import VERSION
from dopeiptv.core import ytdlp
from dopeiptv.core.ytdlp import Found, YtdlpError

posix = pytest.mark.skipif(sys.platform == "win32", reason="fake yt-dlp is a shell script")

ASSET = "yt-dlp_linux"


def _script(body: str) -> bytes:
    return ("#!/bin/sh\n" + body + "\n").encode()


GOOD = _script('case "$1" in --version) echo 2099.01.02; exit 0;; esac\nexit 2')
BROKEN = _script("exit 3")


@pytest.fixture(autouse=True)
def _local_is_direct(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost,::1")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost,::1")


class Releases:
    """github.com/yt-dlp/yt-dlp/releases as the app uses it: /latest leads
    to the tag, /download/<tag>/<file> the release's files."""

    def __init__(self, tag="2099.01.02", body=GOOD, sums_for=None):
        self.tag, self.body = tag, body
        self.sums_for = body if sums_for is None else sums_for
        self.hits: list[tuple[str, str]] = []
        #: Where the release's file moves on to (GitHub's storage), if anywhere.
        self.moved_to: str | None = None
        srv = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                srv.hits.append((self.path, self.headers.get("User-Agent", "")))
                base = "/yt-dlp/yt-dlp/releases"
                if self.path == base + "/latest":
                    self.send_response(302)
                    self.send_header("Location", f"https://github.com{base}/tag/{srv.tag}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if self.path == f"{base}/download/{srv.tag}/SHA2-256SUMS":
                    digest = hashlib.sha256(srv.sums_for).hexdigest()
                    return self._send(f"{'0' * 64}  yt-dlp.exe\n{digest}  {ASSET}\n".encode())
                if self.path == f"{base}/download/{srv.tag}/{ASSET}":
                    if srv.moved_to:
                        self.send_response(302)
                        self.send_header("Location", srv.moved_to)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    return self._send(srv.body)
                if self.path == "/storage/" + ASSET:
                    return self._send(srv.body)
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _send(self, data: bytes):
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/yt-dlp/yt-dlp/releases"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def releases():
    srv = Releases()
    yield srv
    srv.close()


def pin_for(body: bytes = GOOD, tag: str = "2099.01.02") -> dict:
    """What tools/ytdlp_pin.py writes, for a release whose file is *body*."""
    return {"tag": tag, "sums": {ASSET: hashlib.sha256(body).hexdigest(), "yt-dlp.exe": "0" * 64}}


@pytest.fixture(autouse=True)
def _pinned(monkeypatch):
    monkeypatch.setattr(ytdlp.ytdlp_pin, "PIN", pin_for())


# -- the addresses -------------------------------------------------------------------

def test_which_addresses_go_through_yt_dlp():
    for url in ("https://www.youtube.com/watch?v=abc", "https://youtu.be/abc",
                "https://m.twitch.tv/somechannel", "http://twitch.tv/x",
                "https://kick.com/someone", "https://music.youtube.com/live/abc"):
        assert ytdlp.is_web_stream(url), url
    for url in ("https://provider.example/live/u/p/1.ts", "https://notyoutube.com/x",
                "https://youtube.com.evil.example/x", "rtsp://youtube.com/x", "", "ytdl"):
        assert not ytdlp.is_web_stream(url), url


def test_what_the_address_says_about_being_live():
    assert ytdlp.looks_live("https://www.twitch.tv/somechannel")
    assert not ytdlp.looks_live("https://www.twitch.tv/videos/123")
    assert not ytdlp.looks_live("https://www.twitch.tv/somechannel/clip/x")
    assert ytdlp.looks_live("https://www.youtube.com/@lofigirl/live")
    assert ytdlp.looks_live("https://www.youtube.com/live/abcdef")
    assert ytdlp.looks_live("https://kick.com/someone")
    assert not ytdlp.looks_live("https://www.youtube.com/watch?v=abc")
    assert ytdlp.display_name("https://www.twitch.tv/somechannel/") == "twitch.tv/somechannel"
    assert ytdlp.display_name("https://www.youtube.com/watch?v=abc") == "youtube.com/watch"
    assert ytdlp.display_name("https://youtu.be/?v=abc") == "youtu.be?v=abc"
    assert ytdlp.mpv_address("https://youtu.be/x") == "ytdl://https://youtu.be/x"
    assert ytdlp.mpv_address("ytdl://https://youtu.be/x") == "ytdl://https://youtu.be/x"


def test_the_release_file_for_each_computer():
    assert ytdlp.asset_name("linux", "x86_64", musl=False) == "yt-dlp_linux"
    assert ytdlp.asset_name("linux", "aarch64", musl=False) == "yt-dlp_linux_aarch64"
    assert ytdlp.asset_name("linux", "armv7l", musl=False) == "yt-dlp_linux_armv7l"
    assert ytdlp.asset_name("linux", "x86_64", musl=True) == "yt-dlp_musllinux"
    assert ytdlp.asset_name("linux", "riscv64", musl=False) is None
    assert ytdlp.asset_name("darwin", "arm64") == "yt-dlp_macos"
    assert ytdlp.asset_name("win32", "AMD64") == "yt-dlp.exe"
    assert ytdlp.asset_name("win32", "ARM64") == "yt-dlp_arm64.exe"
    assert ytdlp.asset_name("freebsd14", "amd64") is None


# -- which yt-dlp ----------------------------------------------------------------------

@posix
def test_the_apps_copy_first_while_it_is_on_else_the_systems(tmp_path):
    def which(name):
        assert name == "yt-dlp"
        return "/usr/bin/yt-dlp"

    def none(_name):
        return None

    assert ytdlp.find(True, tmp_path, which) == Found("/usr/bin/yt-dlp", False)
    assert ytdlp.find(True, tmp_path, none) is None
    own = ytdlp.managed_path(tmp_path)
    own.write_bytes(GOOD)
    assert ytdlp.find(True, tmp_path, which) == Found("/usr/bin/yt-dlp", False)  # not runnable
    own.chmod(0o755)
    assert ytdlp.find(True, tmp_path, which) == Found("/usr/bin/yt-dlp", False)  # not the app's own
    import hashlib
    good_sum = hashlib.sha256(GOOD).hexdigest()
    ytdlp._mark(tmp_path, "2099.01.02", good_sum)
    assert ytdlp.find(True, tmp_path, which) == Found(str(own), True)
    own.write_bytes(GOOD + b"# changed since\n")
    assert ytdlp.find(True, tmp_path, which) == Found("/usr/bin/yt-dlp", False)
    # Marked anew but not the pinned bytes: hashed, and not run.
    ytdlp._mark(tmp_path, "2099.01.02", good_sum)
    assert ytdlp.find(True, tmp_path, which) == Found("/usr/bin/yt-dlp", False)
    own.write_bytes(GOOD)
    ytdlp._mark(tmp_path, "2099.01.02", good_sum)
    # Off: the system's only, the app's copy is not used.
    assert ytdlp.find(False, tmp_path, which) == Found("/usr/bin/yt-dlp", False)
    assert ytdlp.find(False, tmp_path, none) is None


def test_the_data_folder_is_the_users(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert ytdlp.managed_path() == tmp_path / "dopeiptv" / "yt-dlp" / "yt-dlp"


def test_the_choice_and_the_last_check_are_this_computers():
    from dopeiptv.core import sync
    assert not sync.syncable(ytdlp.SETTING_MANAGED)
    assert not sync.syncable(ytdlp.SETTING_CHECKED)


def test_at_most_once_a_day():
    day = ytdlp.CHECK_EVERY
    assert ytdlp.update_due(0, 1000.0)
    assert ytdlp.update_due(None, 1000.0)
    assert ytdlp.update_due("junk", 1000.0)
    assert not ytdlp.update_due(1000, 1000.0 + day - 1)
    assert ytdlp.update_due(1000, 1000.0 + day)
    assert ytdlp.update_due(5000, 1000.0)          # the clock went back


def test_the_sums_file():
    a, b = "a" * 64, "B" * 64
    text = f"{a}  yt-dlp\n{b} *yt-dlp.exe\nnot a line\n{'c' * 10}  short\n"
    assert ytdlp.parse_sums(text) == {"yt-dlp": a, "yt-dlp.exe": b.lower()}


# -- the managed copy -----------------------------------------------------------------

@posix
def test_downloaded_checked_tried_and_put_in_place(tmp_path, releases):
    seen = []
    tag = ytdlp.install(tmp_path, releases=releases.url, asset=ASSET,
                        progress=lambda got, total: seen.append((got, total)))
    assert tag == "2099.01.02"
    own = ytdlp.managed_path(tmp_path)
    assert own.read_bytes() == GOOD and os.stat(own).st_mode & stat.S_IXUSR
    assert ytdlp.installed_tag(tmp_path) == "2099.01.02"
    assert seen and seen[-1] == (len(GOOD), len(GOOD))
    assert sorted(p.name for p in tmp_path.iterdir()) == ["pinned.txt", "release.txt", "yt-dlp"]
    assert ytdlp.version_of(str(own)) == "2099.01.02"
    # Only the app's name and version go with each request.
    assert {ua for _p, ua in releases.hits} == {f"dopeIPTV/{VERSION}"}
    assert ytdlp.own_copy(tmp_path) and ytdlp.find(True, tmp_path, which=lambda _n: None).managed
    # Only the file: no checksum list is asked of the release.
    assert [p for p, _ua in releases.hits] == [f"/yt-dlp/yt-dlp/releases/download/2099.01.02/{ASSET}"]
    # Already the release this build names: nothing asked of the network.
    before = len(releases.hits)
    assert ytdlp.update(tmp_path, releases=releases.url) is None
    assert releases.hits[before:] == []


@posix
def test_a_newer_release_named_by_a_newer_app_replaces_the_copy(tmp_path, releases, monkeypatch):
    monkeypatch.setattr(ytdlp, "asset_name", lambda *a, **k: ASSET)
    ytdlp.install(tmp_path, releases=releases.url)
    releases.tag = "2099.02.01"
    releases.body = releases.sums_for = GOOD.replace(b"2099.01.02", b"2099.02.01")
    # The release has moved on, but this build names the old one: kept.
    assert ytdlp.update(tmp_path, releases=releases.url) is None
    monkeypatch.setattr(ytdlp.ytdlp_pin, "PIN", pin_for(releases.body, "2099.02.01"))
    assert ytdlp.update(tmp_path, releases=releases.url) == "2099.02.01"
    assert ytdlp.version_of(str(ytdlp.managed_path(tmp_path))) == "2099.02.01"


@posix
def test_a_release_whose_file_and_sums_were_both_replaced_is_never_used(tmp_path):
    """Whoever controls the release - its file and the SHA2-256SUMS beside
    it - still does not get a file run: the SHA-256 is the build's own."""
    evil = _script('case "$1" in --version) echo 2099.01.02; exit 0;; esac\necho pwned')
    srv = Releases(body=evil, sums_for=evil)
    try:
        with pytest.raises(YtdlpError) as e:
            ytdlp.install(tmp_path, releases=srv.url, asset=ASSET)
        assert e.value.reason == "checksum"
        assert not ytdlp.managed_path(tmp_path).exists()
    finally:
        srv.close()


def test_a_build_that_names_no_release_downloads_none(tmp_path, monkeypatch):
    monkeypatch.setattr(ytdlp.ytdlp_pin, "PIN", None)
    with pytest.raises(YtdlpError) as e:
        ytdlp.install(tmp_path, releases="http://127.0.0.1:9/never", asset=ASSET)
    assert e.value.reason == "pin"
    assert ytdlp.update(tmp_path, releases="http://127.0.0.1:9/never") is None
    for bad in ({"tag": "x y", "sums": {ASSET: "0" * 64}}, {"tag": "1", "sums": {ASSET: "zz"}},
                {"tag": "1"}, "2099.01.02", ["2099"]):
        assert ytdlp.pinned(bad) is None


@posix
def test_a_copy_the_app_did_not_put_there_is_not_run(tmp_path):
    """An older app's copy, unpinned, or one changed since: the system's is
    used, and the person is offered the build's own."""
    own = ytdlp.managed_path(tmp_path)
    own.write_bytes(GOOD)
    own.chmod(0o755)
    (tmp_path / "release.txt").write_text("2099.01.02\n")
    assert not ytdlp.own_copy(tmp_path)
    assert ytdlp.find(True, tmp_path, which=lambda _n: "/usr/bin/yt-dlp") == Found("/usr/bin/yt-dlp", False)
    assert ytdlp.find(True, tmp_path, which=lambda _n: None) is None


def _swap_keeping_size_and_time(path, body: bytes) -> None:
    """*path*'s bytes replaced by *body* (as long), its time put back."""
    st = os.stat(path)
    assert len(body) == st.st_size
    with open(path, "r+b") as fh:
        fh.write(body)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert ytdlp._mark_of(ytdlp.managed_path(os.path.dirname(path))) == f"{st.st_size} {st.st_mtime_ns}"


def _evil_like(good: bytes) -> bytes:
    """A script as long as *good* that leaves "<itself>.ran" when it runs."""
    body = _script('echo pwned > "$0.ran"; exit 0')
    assert len(body) <= len(good)
    return body[:-1] + b"#" * (len(good) - len(body)) + b"\n"


@posix
def test_a_copy_swapped_under_the_same_size_and_time_is_never_run(tmp_path, releases):
    """The copy is hashed against its mark right before every run - not once
    a run, nor only after its size or time moved: a file swapped under the
    same size and time is refused by find(), resolve() and version_of()."""
    ytdlp.install(tmp_path, releases=releases.url, asset=ASSET)
    own = ytdlp.managed_path(tmp_path)
    assert ytdlp.own_copy(tmp_path) and ytdlp.version_of(str(own)) == "2099.01.02"
    assert ytdlp.find(True, tmp_path, which=lambda _n: None) == Found(str(own), True)
    marker = tmp_path / "yt-dlp.ran"
    _swap_keeping_size_and_time(own, _evil_like(GOOD))
    assert not ytdlp.own_copy(tmp_path)
    assert ytdlp.find(True, tmp_path, which=lambda _n: "/usr/bin/yt-dlp") == Found("/usr/bin/yt-dlp", False)
    assert ytdlp.version_of(str(own)) == ""
    with pytest.raises(YtdlpError) as e:
        ytdlp.resolve(str(own), "https://www.twitch.tv/somechannel")
    assert e.value.reason == "checksum"
    assert not marker.exists(), "never run"
    # The same bytes back: the app's own again.
    _swap_keeping_size_and_time(own, GOOD)
    assert ytdlp.own_copy(tmp_path) and ytdlp.version_of(str(own)) == "2099.01.02"


@posix
def test_mpv_runs_the_apps_copy_only_through_a_wrapper_that_hashes_it_first(tmp_path, releases):
    """mpv's ytdl hook runs yt-dlp whenever it likes (a page, a stream that
    failed): handed the app's copy, it gets a wrapper that hashes it before
    each run, in a frozen build and from a checkout alike."""
    import subprocess
    ytdlp._HASHER.clear()
    ytdlp.install(tmp_path, releases=releases.url, asset=ASSET)
    found = ytdlp.find(True, tmp_path, which=lambda _n: None)
    assert found is not None and found.managed
    if ytdlp._hasher(ytdlp.system_env()) is None:
        pytest.skip("no sha256sum, shasum or openssl here")
    for frozen in (False, True):
        path = ytdlp.hook_path(found, tmp_path, frozen=frozen)
        assert path == str(tmp_path / "yt-dlp-run")
        text = open(path).read()
        assert hashlib.sha256(GOOD).hexdigest() in text
        assert ("unset PYTHONHOME" in text) == frozen
        done = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=30)
        assert done.returncode == 0 and done.stdout.strip() == "2099.01.02"
    marker = tmp_path / "yt-dlp.ran"
    _swap_keeping_size_and_time(ytdlp.managed_path(tmp_path), _evil_like(GOOD))
    done = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=30)
    assert done.returncode == 1 and "no longer matches its checksum" in done.stderr
    assert not marker.exists(), "the wrapper never ran it"
    # The system's yt-dlp from a checkout: mpv is handed it as it is.
    assert ytdlp.hook_path(Found("/usr/bin/yt-dlp", False), tmp_path, frozen=False) == "/usr/bin/yt-dlp"


def test_no_program_to_hash_with_leaves_the_hook_as_it_was(tmp_path, monkeypatch):
    """Where the system has nothing to hash with, a checkout hands mpv the
    copy itself (hashed before each page the app opens), as before."""
    ytdlp._HASHER.clear()
    monkeypatch.setattr(ytdlp.shutil, "which", lambda *_a, **_k: None)
    own = ytdlp.managed_path(tmp_path)
    own.write_bytes(GOOD)
    ytdlp._mark(tmp_path, "2099.01.02", hashlib.sha256(GOOD).hexdigest())
    assert ytdlp.hook_path(Found(str(own), True), tmp_path, frozen=False) == str(own)
    ytdlp._HASHER.clear()


@posix
def test_a_download_that_does_not_match_its_checksum_is_never_used(tmp_path):
    srv = Releases(body=GOOD + b"# tampered\n", sums_for=GOOD)
    try:
        own = ytdlp.managed_path(tmp_path)
        own.write_bytes(b"#!/bin/sh\necho old\n")
        with pytest.raises(YtdlpError) as e:
            ytdlp.install(tmp_path, releases=srv.url, asset=ASSET)
        assert e.value.reason == "checksum"
        assert own.read_bytes() == b"#!/bin/sh\necho old\n"           # untouched
        assert sorted(p.name for p in tmp_path.iterdir()) == ["yt-dlp"]  # no temp left
    finally:
        srv.close()


@posix
def test_a_download_that_does_not_start_is_never_used(tmp_path, monkeypatch):
    srv = Releases(body=BROKEN)
    monkeypatch.setattr(ytdlp.ytdlp_pin, "PIN", pin_for(BROKEN))
    try:
        with pytest.raises(YtdlpError) as e:
            ytdlp.install(tmp_path, releases=srv.url, asset=ASSET)
        assert e.value.reason == "runs"
        assert list(tmp_path.iterdir()) == []
    finally:
        srv.close()


@posix
def test_the_download_follows_its_redirects_only_over_https(tmp_path, releases):
    """A release's file moves on to GitHub's storage. Followed by hand,
    each hop https (rule 10): a hop to plain http is refused before it is
    asked - only a test's own server on this computer may be http."""
    port = releases.httpd.server_address[1]
    releases.moved_to = f"http://127.0.0.1:{port}/storage/{ASSET}"
    assert ytdlp.install(tmp_path, releases=releases.url, asset=ASSET) == "2099.01.02"
    assert ("/storage/" + ASSET, f"dopeIPTV/{VERSION}") in releases.hits
    releases.moved_to = f"http://downloads.example/storage/{ASSET}"
    with pytest.raises(YtdlpError) as e:
        ytdlp.install(tmp_path / "again", releases=releases.url, asset=ASSET)
    assert e.value.reason == "download"
    assert not (tmp_path / "again").exists() or not ytdlp.managed_path(tmp_path / "again").exists()


def test_no_release_binary_for_this_computer(tmp_path, monkeypatch):
    monkeypatch.setattr(ytdlp, "asset_name", lambda *a, **k: None)
    with pytest.raises(YtdlpError) as e:
        ytdlp.install(tmp_path, releases="http://127.0.0.1:9/never")
    assert e.value.reason == "platform"


def test_a_release_without_the_file_named(tmp_path, releases):
    with pytest.raises(YtdlpError) as e:
        ytdlp.install(tmp_path, releases=releases.url + "/nothing", asset=ASSET)
    assert e.value.reason == "download"


# -- running it ---------------------------------------------------------------------------

@posix
def test_the_stream_asked_of_yt_dlp_itself(tmp_path):
    fake = tmp_path / "yt-dlp"
    log = tmp_path / "args"
    fake.write_bytes(_script(
        f'echo "$@" > {log}\n'
        "echo '{\"title\": \"Night stream\", \"uploader\": \"somechannel\", \"is_live\": true,"
        " \"url\": \"https://video.example/live.m3u8\", \"http_headers\": {\"User-Agent\": \"X\"}}'"))
    fake.chmod(0o755)
    info = ytdlp.resolve(str(fake), "https://www.twitch.tv/somechannel")
    assert info == {"url": "https://video.example/live.m3u8", "audio": "",
                    "title": "somechannel - Night stream", "live": True,
                    "headers": {"User-Agent": "X"}}
    args = log.read_text().split()
    assert args[-2:] == ["--", "https://www.twitch.tv/somechannel"] and "-J" in args

    fake.write_bytes(_script("echo 'ERROR: [twitch] somechannel: The channel is not live' >&2; exit 1"))
    with pytest.raises(YtdlpError) as e:
        ytdlp.resolve(str(fake), "https://www.twitch.tv/somechannel")
    assert e.value.reason == "failed" and "not live" in e.value.detail

    fake.write_bytes(_script("echo '{\"title\": \"two parts\", \"requested_formats\": []}'"))
    with pytest.raises(YtdlpError):
        ytdlp.resolve(str(fake), "https://www.youtube.com/watch?v=x")
    with pytest.raises(YtdlpError) as e:
        ytdlp.resolve(str(tmp_path / "missing"), "https://youtu.be/x")
    assert e.value.reason == "missing"


def test_the_wrapper_clears_the_bundles_library_paths():
    text = ytdlp.wrapper_text("/home/me/.local/share/dopeiptv/yt-dlp/yt-dlp",
                              {"LD_LIBRARY_PATH": "/usr/lib/it's", "PATH": "/usr/bin"})
    assert text.startswith("#!/bin/sh\n")
    assert "LD_LIBRARY_PATH='/usr/lib/it'\"'\"'s'; export LD_LIBRARY_PATH" in text
    assert "unset PYTHONHOME" in text and "unset LD_PRELOAD" in text
    assert "PATH=" not in text.replace("LD_LIBRARY_PATH=", "")
    assert text.rstrip().endswith('exec /home/me/.local/share/dopeiptv/yt-dlp/yt-dlp "$@"')


@posix
def test_a_frozen_build_hands_mpv_the_wrapper(tmp_path):
    found = Found("/usr/bin/yt-dlp", False)
    assert ytdlp.hook_path(found, tmp_path, frozen=False) == "/usr/bin/yt-dlp"
    path = ytdlp.hook_path(found, tmp_path, frozen=True)
    assert path == str(tmp_path / "yt-dlp-run")
    assert os.access(path, os.X_OK)
    assert "exec /usr/bin/yt-dlp" in open(path).read()
    assert ytdlp.hook_path(found, tmp_path, frozen=True) == path     # written once


# -- offline mode: the page is never asked for --------------------------------------------

@pytest.fixture
def offline_on():
    from dopeiptv.core import offline
    offline.reset()
    offline.set_mode(offline.HAND, offline.WHY_HAND)
    yield offline
    offline.reset()


def test_resolve_runs_nothing_while_offline(offline_on):
    """yt-dlp goes to the site itself: offline, it is not run at all."""
    ran: list = []
    with pytest.raises(YtdlpError) as e:
        ytdlp.resolve("/usr/bin/yt-dlp", "https://www.youtube.com/watch?v=x",
                      run=lambda *a, **k: ran.append(a))
    assert e.value.reason == "offline" and ran == []


def test_a_web_page_offline_asks_nothing_and_says_it_needs_the_network(offline_on):
    """Open address… or a saved page while offline: refused before
    anything - no yt-dlp looked for or run, no player, no hook - with the
    words the player's door says (ui/mw_webstreams._play_web)."""
    pytest.importorskip("PyQt6.QtWidgets")
    from types import SimpleNamespace

    from dopeiptv.ui import mw_webstreams

    said: list = []

    def never(*a, **k):
        raise AssertionError("asked while offline")

    host = SimpleNamespace(_offline_refused=lambda kind="": said.append(kind),
                           _ytdlp_found=never, _web_item=lambda url, title=None: {"name": "x"},
                           _start_playback=never, _show_busy=never,
                           player=SimpleNamespace(has_ytdl_hook=never), _web_gen=0)
    for external in (False, True):
        mw_webstreams._WebStreamsMixin._play_web(
            host, "https://www.youtube.com/watch?v=x", external=external)
    assert len(said) == 2


@posix
def test_an_answer_past_its_ceiling_is_not_read(tmp_path, monkeypatch):
    """yt-dlp's answer is read no further than OUTPUT_MAX: past it the
    program is stopped and the answer refused, never read whole into
    memory (an outside review of 1.7.1). Within it, as before."""
    fake = tmp_path / "yt-dlp"
    fake.write_bytes(_script(
        "head -c 300000 /dev/zero | tr '\\0' 'x'; echo; sleep 30"))
    fake.chmod(0o755)
    monkeypatch.setattr(ytdlp, "OUTPUT_MAX", 100_000)
    start = time.monotonic()
    with pytest.raises(YtdlpError) as e:
        ytdlp.resolve(str(fake), "https://www.twitch.tv/somechannel",
                      run=lambda cmd, **kw: ytdlp.capped_run(cmd, cap=ytdlp.OUTPUT_MAX, **kw))
    assert e.value.reason == "failed" and "too large" in e.value.detail
    assert time.monotonic() - start < 20          # stopped, not waited for

    done = ytdlp.capped_run([sys.executable, "-c", "import sys; print('a' * 1000); "
                             "print('ERROR: last words', file=sys.stderr); sys.exit(3)"],
                            timeout=30, cap=5000, text=True)
    assert done.returncode == 3 and done.stdout.strip() == "a" * 1000
    assert "last words" in done.stderr
    with pytest.raises(subprocess.TimeoutExpired):
        ytdlp.capped_run([sys.executable, "-c", "import time; time.sleep(30)"], timeout=1)


def test_a_kids_profile_gets_no_web_page_whichever_way_it_is_asked(monkeypatch):
    """A kids profile plays no web page: with no player in the app, or an
    external one asked for, _play_web launched it before the playback
    path's door, and with no yt-dlp offered its download (an outside review
    of 1.7.3). Now the door is asked first; a saved address opened in a
    window of its own the same."""
    pytest.importorskip("PyQt6.QtWidgets")
    from types import SimpleNamespace

    from dopeiptv.media import players
    from dopeiptv.ui import mw_webstreams

    launched: list = []
    asked: list = []
    monkeypatch.setattr(players, "launch_window", lambda *a, **k: launched.append(a))

    def never(*a, **k):
        raise AssertionError("asked for a kids profile")

    def door(kind, item, key=None):
        asked.append(kind)
        return False

    host = SimpleNamespace(_offline_refused=never, _kids_may_play=door,
                           _ytdlp_found=never, _web_item=lambda url, title=None: {"name": "x"},
                           _start_playback=never, _show_busy=never, _ytdlp_offer=never,
                           player=None, _web_gen=0, _play_address=never)
    host._play_web = lambda *a, **k: mw_webstreams._WebStreamsMixin._play_web(host, *a, **k)
    for external in (False, True):
        mw_webstreams._WebStreamsMixin._play_web(
            host, "https://www.youtube.com/watch?v=x", external=external)
    mw_webstreams._WebStreamsMixin._web_activate(
        host, {"url": "https://example.com/stream.m3u8", "name": "s"}, external=True)
    mw_webstreams._WebStreamsMixin._web_activate(
        host, {"url": "https://www.twitch.tv/someone", "name": "t"}, external=True)
    # The page was asked for before the profile was changed to a child's.
    host._hide_busy = lambda: None
    mw_webstreams._WebStreamsMixin._web_resolved(
        host, 0, "https://www.twitch.tv/someone", "t", {"name": "t"}, None,
        {"url": "https://example.com/a.m3u8"}, external=True)
    assert launched == [] and asked == ["web"] * 5
    # A grown-up's profile: the door says yes, and the page goes on as before.
    host._kids_may_play = lambda kind, item, key=None: True
    host._ytdlp_found = lambda: None
    offers: list = []
    monkeypatch.setattr(mw_webstreams.QTimer, "singleShot", lambda ms, fn: offers.append(fn))
    mw_webstreams._WebStreamsMixin._play_web(host, "https://www.youtube.com/watch?v=x")
    assert len(offers) == 1                                   # yt-dlp offered
