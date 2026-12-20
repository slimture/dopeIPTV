"""What mpv opens by itself after the file the app handed it
(media/open_guard.py): a channel's address that answers with a playlist had
mpv open its entries over rtsp, rtmp, mmsh, gopher... - past the bridge, and
past every look the app takes at a source's addresses (an outside review of
1.7.3). Each such entry is judged where its playlist is, before mpv opens it;
the app's own file, a playlist file of the person's and a web page through
yt-dlp as before. The real tests run the player's own core
(video_surface._create_core) against servers on this computer."""
from __future__ import annotations

import http.server
import locale
import os
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest

from dopeiptv.media import open_guard
from dopeiptv.media.open_guard import Opened, judge

INTERNET_SRC = {"_kind": "xtream", "_server": "http://provider.example:8080"}
HOME_SRC = {"_kind": "m3u", "_server": "http://192.168.1.20/list.m3u"}
CHANNEL = "http://provider.example:8080/live/u/p/1.ts"


@pytest.mark.parametrize("entry", [
    "mmsh://127.0.0.1:8080/cgi-bin/reboot?now=1", "rtsp://127.0.0.1:554/x",
    "gopher://127.0.0.1:70/9/x", "mmst://169.254.169.254/latest/meta-data",
    "rtmp://[::1]/live", "http://127.0.0.1:631/admin", "ytdl://https://example.com/page",
    "smb://files.example/share/x.ts", "tcp://192.168.1.1:23", "file:///etc/passwd",
    "/home/someone/private.ts", "rtsp://192.168.1.10/stream", "av://lavfi:anullsrc",
    "edl://x", "-–script=x"])
def test_an_internet_sources_playlist_names_nothing_it_may_not(entry):
    opened = Opened(CHANNEL, INTERNET_SRC)
    assert judge(entry, CHANNEL, opened), entry
    # With nothing said, the playlist's own address decides: the same.
    assert judge(entry, CHANNEL, None), entry


@pytest.mark.parametrize("entry", [
    "http://cdn.example/live/1.ts", "https://cdn.example/hls/1.m3u8", "rtsp://media.example/x",
    "rtmp://media.example/live/x", "mmsh://radio.example/stream", "udp://@239.0.0.1:1234",
    "http://192.168.1.1:4022/udp/239.0.0.1:1234"])
def test_its_streams_elsewhere_on_the_internet_play(entry):
    assert judge(entry, CHANNEL, Opened(CHANNEL, INTERNET_SRC)) == ""


def test_the_home_network_by_the_sources_own_word():
    entry = "rtsp://192.168.1.10/stream"
    home = {**INTERNET_SRC, "home_addresses": True}
    assert judge(entry, CHANNEL, Opened(CHANNEL, home)) == ""
    box = "http://192.168.1.20/c/1.m3u"
    assert judge(entry, box, Opened(box, HOME_SRC)) == ""
    # A source at home names what core/stream_address.py lets its own
    # addresses name: the network's protocols, no file of this computer.
    assert judge("smb://nas/share/x.ts", box, Opened(box, HOME_SRC)) == ""
    assert judge("ytdl://https://example.com/page", box, Opened(box, HOME_SRC))
    assert judge("/etc/passwd", box, Opened(box, HOME_SRC))                   # no file from a box


def test_a_playlist_file_of_the_persons_own_names_what_it_likes():
    """Local files, a recording: the app opened a file on this computer -
    the source in use says nothing about a list on the person's own disk."""
    lst = "/home/someone/Videos/list.m3u"
    for entry in ("/home/someone/Videos/a.ts", "file:///media/disc/b.mkv",
                  "http://192.168.1.5/x.ts", "rtsp://127.0.0.1:8554/cam"):
        assert judge(entry, lst, Opened(lst, INTERNET_SRC)) == "", entry
    assert judge("av://lavfi:anullsrc", lst, Opened(lst, INTERNET_SRC))
    # A network list it names is judged where that list is.
    remote = "http://lists.example/more.m3u"
    assert judge("mmsh://127.0.0.1/x", remote, Opened(lst, INTERNET_SRC))


def test_a_web_page_through_yt_dlp_as_before():
    page = "ytdl://https://www.youtube.com/playlist?list=x"
    assert judge("ytdl://abc", "memory://#EXTM3U", Opened(page, None, web=True)) == ""
    assert judge("edl://x", page, Opened(page, None, web=True)) == ""


def test_what_the_player_says_it_opens():
    class Core:
        pass
    c = Core()
    open_guard.expect(c, CHANNEL, INTERNET_SRC)
    assert open_guard.expected(c) == Opened(CHANNEL, INTERNET_SRC, False)
    open_guard.expect(c, "ytdl://x", None, web=True)
    assert open_guard.expected(c) == Opened("ytdl://x", None, True)
    key = id(c)
    del c
    assert key not in open_guard._expected


class _OldCore:
    """A libmpv older than 0.36: no playlist-path to tell the app's own file
    from a playlist's entry."""

    stream_open_filename = ""

    @property
    def playlist_path(self):
        raise AttributeError("playlist-path")

    def __init__(self):
        self.played: list[str] = []

    def play(self, url):
        self.played.append(url)
        self.stream_open_filename = url


def test_the_apps_own_reopen_of_the_rewind_buffer_is_known_to_an_old_libmpv():
    """The rewind buffer's next run on its server here, loaded by the app
    for an internet source's channel: the guard knows it as the app's own
    file (open_guard.again, from DvrPlayerMixin._dvr_open) - an old libmpv
    had it judged as a playlist's entry naming this computer, and refused."""
    from types import SimpleNamespace

    from dopeiptv.media.dvr_player import DvrPlayerMixin
    first = "http://127.0.0.1:41000/dvr/TOKEN/live.ts?seg=1"
    later = "http://127.0.0.1:41000/dvr/TOKEN/live.ts?seg=7"
    core = _OldCore()
    open_guard.expect(core, first, INTERNET_SRC)
    core.stream_open_filename = later
    open_guard._check(core)
    assert core.stream_open_filename == open_guard.NOTHING        # an entry naming here: refused
    seg = SimpleNamespace(t0=100.0, seq=7)
    session = SimpleNamespace(url_for=lambda s: later if s is seg else first)
    me = SimpleNamespace(_dvr=session, video=SimpleNamespace(mpv=core), _user_paused=True)
    DvrPlayerMixin._dvr_open(me, seg)
    assert core.played == [later]
    open_guard._check(core)
    assert core.stream_open_filename == later                      # the app's own: opened
    assert open_guard.expected(core) == Opened(later, INTERNET_SRC, False)
    # What a playlist there names is still judged.
    core.stream_open_filename = "mmsh://127.0.0.1:8080/x"
    open_guard._check(core)
    assert core.stream_open_filename == open_guard.NOTHING


def test_event_client_handles_non_utf8_names_like_the_main_client(monkeypatch):
    import sys

    def decode(value):
        return value

    class Core:
        def _get_property(self, key, decoder):
            assert decoder is decode
            return decoder(b"local-\xfe.mp4") if key == "stream-open-filename" else ""

    monkeypatch.setattr(sys.modules[__name__], "lazy_decoder", decode, raising=False)
    view = open_guard._HookProperties(Core(), object())
    assert view.stream_open_filename == b"local-\xfe.mp4"
    assert view.playlist_path == view.file_local["secondary-sid"] == ""
    open_guard._check(view)


def test_collecting_an_old_player_during_expect_does_not_deadlock():
    import sys

    # A blocked finalizer would hang the entire test worker.
    subprocess.run([sys.executable, "-c", """
import gc
from dopeiptv.media import open_guard
class Core:
    pass

gc.disable()
old = Core()
old.loop = old
key = id(old)
open_guard.expect(old, "old")
del old
init = open_guard.Opened
def collect(*args):
    gc.collect()
    return init(*args)

open_guard.Opened = collect
new = Core()
open_guard.expect(new, "new")
assert key not in open_guard._expected
assert open_guard.expected(new).address == "new"
"""], timeout=15, check=True)


def test_hooks_use_the_living_event_client_and_always_continue(monkeypatch):
    """terminate() may have already cleared the main handle. The security
    and subtitle callbacks each receive only their own event."""
    import sys
    from types import SimpleNamespace
    from unittest.mock import Mock

    client = object()
    add, cont = Mock(return_value=0), Mock(return_value=0)
    callbacks = []
    values = {"stream-open-filename": "mmsh://127.0.0.1/stream", "playlist-path": CHANNEL}

    class Core:
        _event_handle = client
        handle = None

        def register_event_callback(self, callback):
            callbacks.append(callback)

        def _get_property(self, key):
            assert self.handle is client
            return values[key]

        def _set_property(self, key, value):
            assert self.handle is client
            values[key] = value

    def failing_preload(props):
        props.file_local["secondary-sub-visibility"] = False
        raise RuntimeError("no second track")

    module = sys.modules[__name__]
    monkeypatch.setattr(module, "MpvHandle", object, raising=False)
    monkeypatch.setattr(module, "backend", SimpleNamespace(mpv_hook_add=add, mpv_hook_continue=cont),
                        raising=False)
    core = Core()
    open_guard.expect(core, CHANNEL, INTERNET_SRC)
    assert open_guard.install(core) and open_guard.on_preloaded(core, failing_preload)
    assert [call.args[2] for call in add.call_args_list] == [b"on_load", b"on_preloaded"]
    for i, call in enumerate(add.call_args_list):
        event = SimpleNamespace(event_id=SimpleNamespace(value=25), reply_userdata=call.args[1],
                                data=SimpleNamespace(id=i))
        for callback in callbacks:
            callback(event)
        assert cont.call_count == i + 1 and cont.call_args.args == (client, i)
        if i == 0:
            assert values["stream-open-filename"] == open_guard.NOTHING
            assert "file-local-options/secondary-sub-visibility" not in values
            values["stream-open-filename"] = CHANNEL
    assert values["file-local-options/secondary-sub-visibility"] is False
    assert values["stream-open-filename"] == CHANNEL


# -- the real core ------------------------------------------------------------------

def _core(ytdl: bool = False):
    pytest.importorskip("PyQt6.QtWidgets")
    try:
        locale.setlocale(locale.LC_NUMERIC, "C")
        from dopeiptv.media import video_surface
        if video_surface._libmpv is None:
            pytest.skip("libmpv not available")
        core = video_surface._create_core()
    except Exception as e:     # no libmpv here: CI installs it, a dev box may not
        pytest.skip(f"libmpv not available: {e}")
    core["ao"] = "null"
    if not ytdl:
        core["ytdl"] = False
    return core


class _Victim:
    """A service on this computer nobody was to reach through the player."""

    def __init__(self) -> None:
        self.got: list[bytes] = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            c.settimeout(2)
            try:
                self.got.append(c.recv(300) or b"(connected)")
            except OSError:
                self.got.append(b"(connected)")
            c.close()

    def close(self) -> None:
        self.sock.close()


def _answers_with(body: bytes, kind: str = "audio/x-mpegurl"):
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _ends(core) -> list[int]:
    ends: list[int] = []

    def note(event):
        if event.event_id.value == 7:          # end-file
            ends.append(event.data.reason)
    core.register_event_callback(note)
    return ends


@pytest.mark.parametrize("entry", ["mmsh://127.0.0.1:PORT/cgi-bin/reboot?now=1",
                                   "rtsp://127.0.0.1:PORT/x", "gopher://127.0.0.1:PORT/9/x%20y",
                                   "mmst://127.0.0.1:PORT/x", "rtmp://127.0.0.1:PORT/live/x"])
def test_the_player_never_opens_what_a_channels_playlist_names_on_this_computer(entry):
    """The review's own case: an internet source's channel answers with a
    one-entry playlist that names a port on this computer."""
    victim = _Victim()
    srv = _answers_with(f"#EXTM3U\n#EXTINF:-1,x\n{entry.replace('PORT', str(victim.port))}\n"
                        .encode())
    core = _core()
    try:
        ends = _ends(core)
        channel = f"http://127.0.0.1:{srv.server_port}/live/u/p/1.ts"
        open_guard.expect(core, channel, {"_kind": "xtream",
                                          "_server": "http://provider.example:8080"})
        # The source is on the internet: its own address passed the app's look;
        # here it stands on this computer only so that nothing leaves it.
        core.loadfile(channel)
        end = time.monotonic() + 8
        while time.monotonic() < end and len(ends) < 2:
            time.sleep(0.05)
        time.sleep(0.5)
        assert victim.got == [], victim.got
        assert len(ends) >= 2 and ends[-1] == 4, ends         # its load failed: error
    finally:
        core.terminate()
        srv.shutdown()
        victim.close()


def test_its_own_file_and_a_playlist_file_of_the_persons_play(tmp_path):
    """The file the app opens passes whatever it is (here a stream on this
    computer, as the rewind buffer's), and a list on the person's own disk
    opens its own files."""
    ff = shutil.which("ffmpeg")
    if ff is None:
        pytest.skip("needs ffmpeg to make a clip")
    clip = tmp_path / "clip.ts"
    made = subprocess.run([ff, "-y", "-loglevel", "error", "-nostdin", "-f", "lavfi", "-i",
                           "sine=frequency=440:duration=1", "-c:a", "mp2", "-f", "mpegts", str(clip)],
                          capture_output=True, timeout=60, check=False)
    if made.returncode:
        pytest.skip("this ffmpeg makes no clip")
    lst = tmp_path / "list.m3u"
    lst.write_text(f"#EXTM3U\n{clip}\n", encoding="utf-8")
    srv = _answers_with(clip.read_bytes(), "video/mp2t")
    core = _core()
    try:
        loaded: list[str] = []

        def note(event):
            if event.event_id.value == 8:      # file-loaded
                loaded.append(str(core.path))
        core.register_event_callback(note)
        own = f"http://127.0.0.1:{srv.server_port}/live.ts"
        open_guard.expect(core, own, INTERNET_SRC)
        core.loadfile(own)
        end = time.monotonic() + 8
        while time.monotonic() < end and not loaded:
            time.sleep(0.05)
        open_guard.expect(core, str(lst), INTERNET_SRC)
        core.loadfile(str(lst))
        while time.monotonic() < end + 8 and len(loaded) < 2:
            time.sleep(0.05)
        assert loaded[:2] == [own, str(clip)], loaded
    finally:
        core.terminate()
        srv.shutdown()


def test_a_refused_entry_never_reaches_the_ytdl_hook(tmp_path, monkeypatch):
    """The hook runs before every script's: an entry ytdl:// from a
    channel's playlist is refused before mpv's ytdl hook could run yt-dlp
    on a page of the provider's choice."""
    fake = tmp_path / "bin"
    fake.mkdir()
    ran = tmp_path / "ran.txt"
    (fake / "yt-dlp").write_text(f"#!/bin/sh\necho \"$@\" >> {ran}\nexit 1\n", encoding="utf-8")
    os.chmod(fake / "yt-dlp", 0o700)
    monkeypatch.setenv("PATH", f"{fake}{os.pathsep}{os.environ.get('PATH', '')}")
    srv = _answers_with(b"#EXTM3U\n#EXTINF:-1,x\nytdl://https://www.youtube.com/watch?v=x\n")
    core = _core(ytdl=True)              # its hook loaded as the core starts
    try:
        ends = _ends(core)
        channel = f"http://127.0.0.1:{srv.server_port}/live/u/p/1.ts"
        open_guard.expect(core, channel, INTERNET_SRC)
        core.loadfile(channel)
        end = time.monotonic() + 8
        while time.monotonic() < end and len(ends) < 2:
            time.sleep(0.05)
        time.sleep(0.5)
        assert not ran.exists(), ran.read_text() if ran.exists() else ""
    finally:
        core.terminate()
        srv.shutdown()


def test_the_mpv_recorder_never_reads_a_playlist_itself():
    src = Path(__file__).resolve().parent.parent / "dopeiptv" / "core" / "recording.py"
    assert '"--demuxer=lavf"' in src.read_text(encoding="utf-8")


def test_every_core_the_player_makes_is_hooked():
    src = (Path(__file__).resolve().parent.parent / "dopeiptv" / "media" / "video_surface.py"
           ).read_text(encoding="utf-8")
    body = src[src.index("def _create_core"):src.index("def build_core")]
    assert "open_guard.install(core)" in body
