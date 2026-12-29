"""A ClearKey stream that is a finished file, and one with a key that does
not fit.

A file - a static DASH manifest, an HLS playlist that ends - is played
straight from its server with its keys, never through the rewind buffer,
which takes a stream to go on and opened a 60-second clip again from its
start as it ended, the picture standing still (core/stream_extras.py's
``look_on_demand``, core/decrypt_here.ready, ui/mw_stream_extras.py).

A key that does not fit - its key id right, the key not - would decode into
a mess of blocks: the player says so itself, and is stopped and that said
(core/key_check.py, media/key_watch.py). The real tests play an encrypted DASH
clip made here in the player with the right key and with a wrong one, and read
it into the rewind buffer with a wrong one."""
from __future__ import annotations

import shutil
import subprocess
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from dopeiptv.core import decrypt_here, key_check, stream_extras
from dopeiptv.core.playlist_extras import Extras
from tests.own_player import playing_core, until

KID = "0123456789abcdef0123456789abcdef"
KEY = "00112233445566778899aabbccddeeff"
WRONG = "ffeeddccbbaa99887766554433221100"

STATIC = (b'<?xml version="1.0"?><MPD xmlns="urn:mpeg:dash:schema:mpd:2011" '
          b'type="static" mediaPresentationDuration="PT60S"><Period/></MPD>')
DYNAMIC = (b'<?xml version="1.0"?><MPD xmlns="urn:mpeg:dash:schema:mpd:2011" '
           b'type="dynamic" availabilityStartTime="2026-01-01T00:00:00Z"><Period/></MPD>')
NO_TYPE = b'<MPD xmlns="urn:mpeg:dash:schema:mpd:2011"><Period/></MPD>'
MASTER = b'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=800000\nv0/index.m3u8\n'
MEDIA_VOD = b"#EXTM3U\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXTINF:4,\nseg0.m4s\n#EXT-X-ENDLIST\n"
MEDIA_LIVE = b"#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:120\n#EXTINF:4,\nseg120.m4s\n"


@pytest.fixture
def qapp():
    pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _clean():
    stream_extras.clear()
    yield
    stream_extras.clear()


class Resp:
    def __init__(self, body: bytes, code: int = 200):
        self.body, self.status_code = body, code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)

    def iter_content(self, n):
        for i in range(0, len(self.body), n):
            yield self.body[i:i + n]


class Http:
    def __init__(self, answers: dict[str, bytes]):
        self.answers, self.asked = answers, []

    def get(self, url, headers=None, **_k):
        self.asked.append((url, dict(headers or {})))
        if url not in self.answers:
            raise ConnectionError("no answer")
        return Resp(self.answers[url])


# -- what a manifest says -------------------------------------------------------------

def test_a_dash_manifest_is_a_file_unless_it_says_dynamic():
    assert stream_extras.dash_on_demand(STATIC) is True
    assert stream_extras.dash_on_demand(NO_TYPE) is True          # the standard's default
    assert stream_extras.dash_on_demand(DYNAMIC) is False
    assert stream_extras.dash_on_demand(b"<html>no</html>") is None
    assert stream_extras.dash_on_demand(b"not xml") is None
    assert stream_extras.dash_on_demand(b"<!DOCTYPE x [<!ENTITY e 'x'>]><MPD/>") is None


def test_an_hls_playlist_is_a_file_once_it_ends():
    assert stream_extras.hls_on_demand(MEDIA_VOD.decode()) is True
    assert stream_extras.hls_on_demand("#EXTM3U\n#EXTINF:4,\na.ts\n#EXT-X-ENDLIST\n") is True
    assert stream_extras.hls_on_demand(MEDIA_LIVE.decode()) is False
    assert stream_extras.hls_on_demand("<html>") is None
    base = "https://cdn.example/x/chan.m3u8?t=1"
    assert stream_extras.hls_variant(MASTER.decode(), base) == "https://cdn.example/x/v0/index.m3u8"
    assert stream_extras.hls_variant(MEDIA_VOD.decode(), base) == ""
    # A version at any other kind of address is not asked.
    odd = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nfile:///etc/passwd\n"
    assert stream_extras.hls_variant(odd, base) == ""


def test_the_look_notes_what_came_and_asks_a_masters_version():
    url = "https://s.example/a/chan.m3u8"
    stream_extras.note(url, Extras(clearkey=True, keys=((KID, KEY),),
                                   headers=(("X-Token", "t"),)))
    http = Http({url: MASTER, "https://s.example/a/v0/index.m3u8": MEDIA_VOD})
    assert not stream_extras.kind_known(url)
    assert stream_extras.look_on_demand(url, http=http, person={"User-Agent": "Mine"}) is True
    assert stream_extras.on_demand(url) and stream_extras.kind_known(url)
    assert [a[0] for a in http.asked] == [url, "https://s.example/a/v0/index.m3u8"]
    # The channel's own headers and the person's own with every ask.
    for _u, hdrs in http.asked:
        low = {k.lower(): v for k, v in hdrs.items()}
        assert low["x-token"] == "t" and low["user-agent"] == "Mine"
    live = "https://s.example/b/chan.mpd"
    assert stream_extras.look_on_demand(live, http=Http({live: DYNAMIC})) is False
    assert stream_extras.kind_known(live) and not stream_extras.on_demand(live)


def test_a_manifest_that_could_not_be_read_is_not_asked_again_soon(monkeypatch):
    url = "https://s.example/c/chan.mpd"
    assert stream_extras.look_on_demand(url, http=Http({})) is None
    assert stream_extras.kind_known(url) and not stream_extras.on_demand(url)
    now = time.monotonic()
    monkeypatch.setattr(stream_extras.time, "monotonic", lambda: now + stream_extras.KIND_RETRY_S + 1)
    assert not stream_extras.kind_known(url)                    # asked again later


def test_the_key_servers_ask_notes_the_kind_with_no_ask_of_its_own():
    import base64
    import json

    def b64(h):
        return base64.urlsafe_b64encode(bytes.fromhex(h)).decode().rstrip("=")
    url = "https://s.example/d/chan.mpd"
    stream_extras.note(url, Extras(clearkey=True, license_url="https://lic.example/ck"))
    mpd = STATIC.replace(b"<Period/>", b'<Period><AdaptationSet><ContentProtection '
                         b'xmlns:cenc="urn:mpeg:cenc:2013" cenc:default_KID="' +
                         f"{KID[:8]}-{KID[8:12]}-{KID[12:16]}-{KID[16:20]}-{KID[20:]}".encode() +
                         b'"/></AdaptationSet></Period>')
    answer = json.dumps({"keys": [{"kty": "oct", "kid": b64(KID), "k": b64(KEY)}]}).encode()

    class LicHttp(Http):
        def post(self, *_a, **_k):
            return Resp(answer)
    http = LicHttp({url: mpd})
    assert stream_extras.fetch_license(url, http=http) == ((KID, KEY),)
    assert stream_extras.on_demand(url) and len(http.asked) == 1


def test_forgotten_with_the_list():
    url = "https://s.example/e/chan.mpd"
    stream_extras.note_kind(url, True)
    stream_extras.forget([url])
    assert not stream_extras.kind_known(url)
    for i in range(stream_extras.KINDS_MAX + 10):
        stream_extras.note_kind(f"https://s.example/{i}.mpd", True)
    assert len(stream_extras._kinds) <= stream_extras.KINDS_MAX


# -- a file is played straight from its server --------------------------------------

def _player_ready(monkeypatch):
    from dopeiptv.core import own_convert
    monkeypatch.setattr(own_convert, "available", lambda: True)


def test_a_file_never_goes_through_the_buffer(monkeypatch):
    _player_ready(monkeypatch)
    url = "https://s.example/f/chan.mpd"
    stream_extras.note(url, Extras(clearkey=True, keys=((KID, KEY),)))
    assert decrypt_here.wants_look(url) and decrypt_here.ready(url)
    stream_extras.note_kind(url, False)                     # it goes on: the buffer, as before
    assert not decrypt_here.wants_look(url) and decrypt_here.ready(url)
    assert not stream_extras.skips_buffer(url)
    stream_extras.note_kind(url, True)                      # a file: straight from its server
    assert not decrypt_here.ready(url) and stream_extras.skips_buffer(url)
    assert not decrypt_here.wants_look(url)
    # Its keys still go to the player itself.
    assert stream_extras.keys_for(url) == ((KID, KEY),)


def test_the_window_reads_the_manifest_first_then_opens_it(monkeypatch):
    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.ui import mw_stream_extras as mse
    _player_ready(monkeypatch)
    url = "https://s.example/g/chan.mpd"
    stream_extras.note(url, Extras(clearkey=True, keys=((KID, KEY),)))

    class Gate(mse._StreamExtrasMixin):
        pool = None

        @staticmethod
        def _extras_person():
            return {}
    gate = Gate()

    def run_now(_pool, fn, ok, err):
        try:
            got = fn()
        except Exception as e:                  # noqa: BLE001
            err(e)
        else:
            ok(got)
    monkeypatch.setattr(mse, "run_async", run_now)
    monkeypatch.setattr(stream_extras, "look_on_demand",
                        lambda u, e=None, http=None, person=None: stream_extras.note_kind(u, True))
    again = []
    assert gate._extras_gate(url, "Angel One", lambda: again.append(1)) is True
    assert again == [1] and stream_extras.on_demand(url)
    # Asked again (again()): known now - opened at once, never read twice.
    assert gate._extras_gate(url, "Angel One", lambda: again.append(2)) is False
    # A multiview cell has no buffer: nothing read for it.
    other = "https://s.example/h/chan.mpd"
    stream_extras.note(other, Extras(clearkey=True, keys=((KID, KEY),)))
    assert gate._extras_gate(other, "x", lambda: again.append(3), look=False) is False
    # A look that failed still opens it - and never loops.
    monkeypatch.setattr(stream_extras, "look_on_demand",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    assert gate._extras_gate(other, "x", lambda: again.append(4)) is True
    assert again[-1] == 4 and stream_extras.kind_known(other)
    assert gate._extras_gate(other, "x", lambda: again.append(5)) is False


# -- a key that does not fit ---------------------------------------------------------

class _Core:
    """A core: its callbacks and the log level asked."""

    def __init__(self):
        self.callbacks, self.levels = [], []

    def event_callback(self, *names):
        assert names == ("log-message",)

        def register(fn):
            self.callbacks.append(fn)
            return fn
        return register

    def set_loglevel(self, level):
        self.levels.append(level)

    def send(self, prefix, text):
        ev = SimpleNamespace(event_id=SimpleNamespace(value=2),
                             data=SimpleNamespace(level="error", prefix=prefix, text=text))
        for fn in self.callbacks:
            fn(ev)


def _listener():
    """The player's ear for a key that does not fit, alone."""
    from PyQt6.QtCore import QObject, pyqtSignal

    from dopeiptv.media import key_watch

    class Player(key_watch.KeyWatchMixin, QObject):
        _kw_wrong = pyqtSignal(int)
        keys_wrong = pyqtSignal()

        def __init__(self):
            super().__init__()
            self._play_gen = 0
            self.current_url = None
            self._kw_init()
    return Player()


def test_the_player_listens_only_to_a_clearkey_stream_and_says_it(monkeypatch, qapp):
    from dopeiptv.media import key_watch
    monkeypatch.setattr(key_watch.QTimer, "singleShot", staticmethod(lambda *_a: None))
    p, core, told = _listener(), _Core(), []
    p.keys_wrong.connect(lambda: told.append(1))
    plain, ck = "https://s.example/plain.ts", "https://s.example/ck.mpd"
    stream_extras.note(ck, Extras(clearkey=True, keys=((KID, WRONG),)))
    p._play_gen = 1
    p._kw_arm(core, plain)
    assert core.levels == [] and core.callbacks == []       # nothing asked of the core
    p._play_gen = 2
    p._kw_arm(core, ck)
    assert core.levels == ["error"] and len(core.callbacks) == 1
    core.send("dopeplayer", "404 Not Found")                 # another trouble: not the key's
    qapp.processEvents()
    assert told == []
    core.send(key_check.OWN, key_check.OWN_WORDS + "\n")
    core.send(key_check.OWN, key_check.OWN_WORDS + "\n")
    qapp.processEvents()
    assert told == [1] and core.levels[-1] == "no"
    # The next stream that is not ClearKey: nothing listened to; the same
    # core is not hooked twice.
    p._play_gen = 3
    p._kw_arm(core, ck)
    p._play_gen = 4
    p._kw_arm(core, plain)
    assert core.levels[-1] == "no" and len(core.callbacks) == 1
    # Stop: quiet.
    p._play_gen = 5
    p._kw_arm(core, ck)
    p._kw_stop()
    assert core.levels[-1] == "no"
    # A verdict for an older stream is nothing.
    p._kw_on_wrong(2)
    assert told == [1]


def test_the_window_stops_a_stream_whose_key_does_not_fit():
    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.i18n import tr
    from dopeiptv.ui.mw_stream_extras import _StreamExtrasMixin
    stopped, said = [], []

    class W(_StreamExtrasMixin):
        def __init__(self):
            self.player = SimpleNamespace(stop=lambda: stopped.append(1), current_url=None)

        def _extras_refuse(self, text):
            said.append(text)
    W()._extras_keys_wrong()
    assert stopped == [1] and said == [tr("diag_key_mismatch")]


# -- for real: a wrong key in the player ------------------------------------------------

_REAL = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("openssl")),
                           reason="needs ffmpeg and openssl")


def _serve(folder):
    class H(SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=str(folder), **kw)

        def log_message(self, *_a):
            pass
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def _plays_with(url: str, key: str) -> tuple[bool, bool]:
    """(whether the player says outright that the key does not fit, whether
    a picture showed) for the clip at *url* played with *key*."""
    core = playing_core()
    ended, shown, wrong = threading.Event(), threading.Event(), threading.Event()

    def on_event(event):
        eid = event.event_id.value
        if eid == 2 and key_check.said_outright(event.data.prefix, event.data.text):
            wrong.set()
        elif eid == 21:                                     # a picture shown
            shown.set()
        elif eid == 7:                                      # end-file
            ended.set()
    core.event_callback("log-message", "end-file", "playback-restart")(on_event)
    core.set_loglevel("error")
    try:
        core["demuxer-lavf-o"] = stream_extras.lavf_keys((("", key),))
        core.play(url)
        until(lambda: ended.is_set() or wrong.is_set(), 15)
    finally:
        core.terminate()
    return wrong.is_set(), shown.is_set()


def _locked_dash(tmp_path, sound: bool = False):
    """A server with a DASH clip locked with KEY, its first picture too."""
    from tests import cenc_util
    try:
        subprocess.run([
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=640x360:rate=25",
            *(("-f", "lavfi", "-i", "sine", "-c:a", "aac") if sound else ()), "-t", "4",
            "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", "-g", "25",
            "-f", "dash", "-seg_duration", "1", "-use_template", "1", "-use_timeline", "0",
            str(tmp_path / "chan.mpd")], check=True, timeout=60, capture_output=True)
        cenc_util.protect(str(tmp_path), KID, KEY)
    except (subprocess.CalledProcessError, OSError) as e:
        pytest.skip(f"this ffmpeg cannot make an encrypted DASH clip ({e})")
    return _serve(tmp_path)


@pytest.fixture
def locked_clip(tmp_path):
    httpd = _locked_dash(tmp_path)
    yield f"http://127.0.0.1:{httpd.server_address[1]}/chan.mpd"
    httpd.shutdown()
    httpd.server_close()


@_REAL
def test_the_player_plays_with_the_right_key_and_says_nothing_of_it(locked_clip):
    assert _plays_with(locked_clip, KEY) == (False, True)


@_REAL
def test_the_player_says_a_wrong_key_does_not_fit(locked_clip):
    """Not one picture comes through, and the clip is at its end at once:
    said as the key's fault, not as a film played out."""
    said, shown = _plays_with(locked_clip, WRONG)
    assert said and not shown


@_REAL
@pytest.mark.parametrize("key, wrong", [(KEY, 0), (WRONG, 1)])
def test_a_wrong_key_reaches_the_window(locked_clip, qapp, key, wrong):
    """The window hears of it once (keys_wrong), as play() listens: after the
    load, in the stream the keys were kept for."""
    stream_extras.note(locked_clip, Extras(clearkey=True, keys=((KID, key),)))
    p, core, told, over = _listener(), playing_core(), [], []
    p.keys_wrong.connect(lambda: told.append(1))
    core.event_callback("end-file")(lambda _e: over.append(1))
    try:
        core["demuxer-lavf-o"] = stream_extras.lavf_keys((("", key),))
        core.play(locked_clip)
        p._play_gen = 1
        p._kw_arm(core, locked_clip)

        def ended():
            qapp.processEvents()
            return bool(over)
        until(ended, 15)
        qapp.processEvents()
    finally:
        core.terminate()
    assert len(told) == wrong


@_REAL
@pytest.mark.parametrize("key, wrong", [(KEY, 0), (WRONG, 1)])
def test_a_wrong_key_reaches_the_window_through_the_rewind_buffer(tmp_path, qapp, monkeypatch, key, wrong):
    """A live channel's copy is made with the key before the player sees it:
    its sound goes on, no picture comes, and the player has no key to doubt."""
    from dopeiptv.media import dope_core
    monkeypatch.setattr(dope_core, "NO_PICTURE_S", 2.0)
    httpd = _locked_dash(tmp_path, sound=True)
    channel = f"http://127.0.0.1:{httpd.server_address[1]}/chan.mpd"
    stream_extras.note(channel, Extras(clearkey=True, keys=((KID, key),)))
    copy = decrypt_here.open_stream(None, channel)
    (tmp_path / "copy.ts").write_bytes(b"".join(copy.iter_content(65536)))
    copy.close()
    p, core, told, over = _listener(), playing_core(), [], []
    p.keys_wrong.connect(lambda: told.append(1))
    core.event_callback("end-file")(lambda _e: over.append(1))
    try:
        core.play(str(tmp_path / "copy.ts"))
        p._play_gen = 1
        p._kw_arm(core, channel)

        def ended():
            qapp.processEvents()
            return bool(over)
        until(ended, 15)
        qapp.processEvents()
    finally:
        core.terminate()
        httpd.shutdown()
        httpd.server_close()
    assert len(told) == wrong


@_REAL
@pytest.mark.parametrize("picture", [True, False])
def test_a_radio_station_with_keys_is_not_missing_a_picture(picture):
    """Ten seconds of sound alone doubt the key only where there is a picture to show."""
    core = playing_core()
    try:
        core._unlocked, core._sound_from = True, 0.0
        core._media = SimpleNamespace(has_video=picture)
        core._mistrust(SimpleNamespace(shown=0, damaged=0, first_frame_ms=-1, position=60.0))
        assert core._misfit is picture
    finally:
        core.terminate()
