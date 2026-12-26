"""An encrypted (ClearKey) channel decrypted by the app's own player into the
rewind buffer (core/decrypt_here.py): when it is, one picture quality
fetched, no program started and nothing of the address or the keys said, the
buffer's opener, the player's and server mode's ways in, and an HLS stream's
keys for its segments (core/stream_extras.lavf_keys).

The end-to-end test makes a DASH channel with two picture qualities with
the real ffmpeg, encrypts it as CENC (tests/cenc_util.py), serves it as a
real server does - a Range answered with a part -, and has the app decrypt
it through its bridge."""
from __future__ import annotations

import shutil
import subprocess
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest

from dopeiptv.core import decrypt_here, dest_guard, own_convert, stream_extras
from dopeiptv.core.playlist_extras import Extras
from tests.own_player import needs_player, no_program

KID = "0123456789abcdef0123456789abcdef"
KEY = "00112233445566778899aabbccddeeff"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY",
              "no_proxy", "NO_PROXY"):
        monkeypatch.delenv(k, raising=False)
    stream_extras.clear()
    dest_guard.forget_names()
    yield
    stream_extras.clear()
    dest_guard.forget_names()


# -- when ---------------------------------------------------------------------------

def test_ready_only_for_clearkey_with_its_keys_and_a_player_that_can(monkeypatch):
    monkeypatch.setattr(own_convert, "available", lambda: True)
    url = "http://p.example/live/chan.mpd"
    assert not decrypt_here.ready(url)                              # nothing known of it
    stream_extras.note(url, Extras(clearkey=True))
    assert not decrypt_here.ready(url)                              # no key at hand
    stream_extras.note(url, Extras(clearkey=True, keys=((KID, KEY),)))
    assert decrypt_here.ready(url) and not stream_extras.skips_buffer(url)
    stream_extras.note(url, Extras(keys=((KID, KEY),), protected="Widevine"))
    assert not decrypt_here.ready(url) and stream_extras.skips_buffer(url)   # a DRM: never
    stream_extras.note(url, Extras(clearkey=True, keys=((KID, KEY),)))
    monkeypatch.setattr(own_convert, "available", lambda: False)
    assert not decrypt_here.ready(url) and stream_extras.skips_buffer(url)   # no player to do it
    # Not encrypted: a DASH stream still plays without the buffer, as before.
    assert stream_extras.skips_buffer("http://p.example/other.mpd")
    assert not stream_extras.skips_buffer("http://p.example/live/1.ts")


def test_an_hls_streams_keys_go_to_its_segments_reader_too():
    two = ((KID, KEY), ("fedcba9876543210fedcba9876543210", "ffeeddccbbaa99887766554433221100"))
    got = stream_extras.lavf_keys(two, True, hls=True)
    joined = f"{KID}={KEY}:fedcba9876543210fedcba9876543210=ffeeddccbbaa99887766554433221100"
    assert got["decryption_keys"] == joined
    # A dictionary of its own: the keys by id quoted, so their ":" and "="
    # are not taken for its own.
    assert got["seg_format_options"] == f"decryption_keys='{joined}'"
    one = stream_extras.lavf_keys((("", KEY),), False, hls=True)
    assert one["seg_format_options"] == f"decryption_key={KEY}"
    assert "seg_format_options" not in stream_extras.lavf_keys(((KID, KEY),), True)
    # What is no key in hex never reaches the dictionary.
    bad = stream_extras.lavf_keys(((KID, "x':decryption_key=1"),), True, hls=True)
    assert "seg_format_options" not in bad and "decryption_keys" not in bad


def test_the_player_hands_an_hls_streams_keys_to_its_segments():
    class Mpv(dict):
        def __getitem__(self, k):
            return {"ffmpeg-version": "8.1", "demuxer-lavf-o": self.get("demuxer-lavf-o", {})}[k]
    m = Mpv()
    assert stream_extras.apply_keys(m, ((KID, KEY),), "http://p.example/live/1.m3u8")
    assert m["demuxer-lavf-o"]["seg_format_options"] == f"decryption_keys='{KID}={KEY}':decryption_key={KEY}"
    assert stream_extras.apply_keys(m, (), "http://p.example/live/2.ts") is False
    assert "seg_format_options" not in m["demuxer-lavf-o"]          # the last one's taken out
    stream_extras.apply_keys(m, ((KID, KEY),), "http://p.example/live/1.mpd")
    assert "seg_format_options" not in m["demuxer-lavf-o"]          # DASH: its own option


# -- the openers ----------------------------------------------------------------------

def test_the_buffers_opener_decrypts_only_what_is_ready(monkeypatch):
    from dopeiptv.core import dvr_ingest
    calls = []
    monkeypatch.setattr(decrypt_here, "open_stream", lambda src, url: calls.append(url) or "decrypted")
    monkeypatch.setattr(dvr_ingest, "open_for", lambda src, url, **kw: "provider")
    monkeypatch.setattr(decrypt_here, "ready", lambda url: url.endswith(".mpd"))
    opener = dvr_ingest.opener_for({"_kind": "m3u"})
    assert opener("http://p.example/a.mpd") == "decrypted"
    assert opener("http://p.example/b.ts") == "provider"
    assert dvr_ingest.Ingest._default_open("http://p.example/c.mpd") == "decrypted"
    assert calls == ["http://p.example/a.mpd", "http://p.example/c.mpd"]


def test_server_mode_restreams_an_encrypted_channel_only_decrypted(monkeypatch):
    from dopeiptv.core import restream
    monkeypatch.setattr(decrypt_here, "ready", lambda url: True)
    monkeypatch.setattr(decrypt_here, "open_stream", lambda src, url: ("decrypted", src))
    src = {"_kind": "m3u"}
    assert restream.own_opener(src)("http://p.example/a.m3u8") == ("decrypted", src)


def test_the_player_takes_an_encrypted_hls_channel_into_the_buffer(monkeypatch):
    from dopeiptv.media.dvr_player import DvrPlayerMixin
    p = DvrPlayerMixin.__new__(DvrPlayerMixin)
    p._settings = None
    monkeypatch.setattr("dopeiptv.media.dvr_player.own_buffer", lambda _s: True)
    monkeypatch.setattr(decrypt_here, "ready", lambda url: "secret" in url)
    assert p._dvr_wanted("http://p.example/secret/1.m3u8")
    assert not p._dvr_wanted("http://p.example/open/1.m3u8")
    assert p._dvr_wanted("http://p.example/live/1.ts")


def test_a_tv_gets_an_encrypted_channel_only_from_the_decrypted_buffer(monkeypatch):
    from dopeiptv.i18n import LocalizedError
    from dopeiptv.providers import casting
    from dopeiptv.providers.cast_turn import CastTurn
    url = "http://p.example/live/chan.mpd"
    stream_extras.note(url, Extras(clearkey=True, keys=((KID, KEY),)))
    hub = casting.CastHub.__new__(casting.CastHub)

    class Mgr:
        TAKES_FEED = False
        sent: list = []

        def cast(self, *a, **kw):
            self.sent.append((a, kw))
    mgr = Mgr()
    hub._current = None
    hub.turn = CastTurn()
    monkeypatch.setattr(hub, "_for", lambda _n: mgr, raising=False)
    monkeypatch.setattr(hub, "is_airplay", lambda _n: False, raising=False)
    monkeypatch.setattr(hub, "stop", lambda *a, **k: None, raising=False)
    try:
        hub.cast("Living room", url, "Kanal", source=url)
    except LocalizedError as e:
        assert e.key == "cast_err_clearkey"
    else:
        raise AssertionError("an encrypted channel's address went to a TV")
    assert mgr.sent == []


# -- for real -------------------------------------------------------------------------

def _make_dash(folder) -> None:
    subprocess.run([
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc=size=640x360:rate=25",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "4",
        "-map", "0:v", "-map", "0:v", "-map", "1:a", "-pix_fmt", "yuv420p",
        "-c:v", "libx264", "-preset", "ultrafast", "-g", "25",
        "-b:v:0", "150k", "-s:v:0", "320x180", "-b:v:1", "600k",
        "-c:a", "aac", "-b:a", "64k", "-f", "dash", "-seg_duration", "1", "-use_template", "1",
        "-use_timeline", "0", "-adaptation_sets", "id=0,streams=v id=1,streams=a",
        str(folder / "chan.mpd")], check=True, timeout=60)
    from tests import cenc_util
    cenc_util.protect(str(folder), KID, KEY)


def _make_hls(folder) -> None:
    subprocess.run([
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc=size=640x360:rate=25",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "4",
        "-map", "0:v", "-map", "1:a", "-map", "0:v", "-map", "1:a", "-pix_fmt", "yuv420p",
        "-c:v", "libx264", "-preset", "ultrafast", "-g", "25",
        "-b:v:0", "150k", "-s:v:0", "320x180", "-b:v:1", "600k", "-c:a", "aac", "-b:a", "64k",
        "-f", "hls", "-hls_time", "1", "-hls_playlist_type", "vod", "-hls_segment_type", "fmp4",
        "-hls_fmp4_init_filename", "init.mp4", "-hls_segment_filename", str(folder / "v%v/seg%03d.m4s"),
        "-master_pl_name", "chan.m3u8", "-var_stream_map", "v:0,a:0 v:1,a:1",
        str(folder / "v%v/index.m3u8")], check=True, timeout=60)
    from tests import cenc_util
    cenc_util.protect(str(folder), KID, KEY)


def _decrypted_from(tmp_path, monkeypatch, name: str) -> tuple[bytes, list[str]]:
    """The app's own MPEG-TS of the encrypted channel *name* served
    from *tmp_path* (decrypt_here.open_stream) and the paths it asked for."""
    asked: list[str] = []

    class H(SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=str(tmp_path), **kw)

        def log_message(self, *_a):
            pass

        def do_GET(self):  # noqa: N802
            asked.append(self.path)
            # A Range as a real server answers it - FFmpeg asks "bytes=0-".
            rng = self.headers.get("Range") or ""
            path = tmp_path / self.path.split("?", 1)[0].lstrip("/")
            if rng.startswith("bytes=") and rng.endswith("-") and path.is_file():
                data = path.read_bytes()
                start = int(rng[6:-1])
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
                self.send_header("Content-Length", str(len(data) - start))
                self.end_headers()
                self.wfile.write(data[start:])
                return
            super().do_GET()

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    url = f"http://127.0.0.1:{port}/{name}?token=s3cret"
    stream_extras.note(url, Extras(clearkey=True, keys=((KID, KEY),)))
    started = no_program(monkeypatch)
    try:
        assert decrypt_here.ready(url)
        resp = decrypt_here.open_stream(None, url)
        data = b"".join(resp.iter_content(65536))
        resp.close()
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert started == []                    # no program, so no arguments to read a key in
    return data, asked


def _plays_as_made(tmp_path, data: bytes) -> None:
    """MPEG-TS that decodes as the 640x360 H.264 and AAC it was made of."""
    assert len(data) > 50_000 and data[0] == 0x47 and data[188] == 0x47
    out = tmp_path / "out.ts"
    out.write_bytes(data)
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,width",
                            "-of", "csv=p=0", str(out)], capture_output=True, text=True, timeout=30)
    assert "h264,640" in probe.stdout and "aac" in probe.stdout
    assert "h264,320" not in probe.stdout
    frames = subprocess.run(["ffmpeg", "-v", "error", "-i", str(out), "-f", "null", "-"],
                            capture_output=True, text=True, timeout=60)
    assert frames.returncode == 0 and "error while decoding" not in frames.stderr.lower()


_REAL = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")
                                and shutil.which("openssl")),
                           reason="needs ffmpeg, ffprobe and openssl")


@_REAL
@needs_player
def test_a_clearkey_dash_channel_decrypted_for_real(tmp_path, monkeypatch):
    try:
        _make_dash(tmp_path)
    except (subprocess.CalledProcessError, OSError) as e:
        pytest.skip(f"this ffmpeg cannot make a DASH stream ({e})")
    data, asked = _decrypted_from(tmp_path, monkeypatch, "chan.mpd")
    _plays_as_made(tmp_path, data)
    # One picture quality fetched: the better one, its segments alone.
    assert any("chunk-stream1-" in p for p in asked)
    assert not any("stream0" in p for p in asked), asked
    assert any("chunk-stream2-" in p for p in asked)                    # the sound


@_REAL
@needs_player
def test_a_clearkey_hls_channel_with_its_keys_apart_decrypted_for_real(tmp_path, monkeypatch):
    # fMP4 segments encrypted as CENC, the keys given beside the playlist
    # (no EXT-X-KEY): each segment's reader takes them (seg_format_options).
    try:
        _make_hls(tmp_path)
    except (subprocess.CalledProcessError, OSError) as e:
        pytest.skip(f"this ffmpeg cannot make an HLS stream ({e})")
    data, asked = _decrypted_from(tmp_path, monkeypatch, "chan.m3u8")
    _plays_as_made(tmp_path, data)
    assert any(p.startswith("/v1/seg") for p in asked)
    assert not any(p.startswith("/v0/") for p in asked), asked


@needs_player
def test_what_cannot_be_read_is_given_up_and_played_as_before(tmp_path, caplog):
    import logging
    from dopeiptv.core.dvr_ingest import NotAStream

    class H(SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=str(tmp_path), **kw)

        def log_message(self, *_a):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_address[1]}/gone.mpd"
    stream_extras.note(url, Extras(clearkey=True, keys=((KID, KEY),)))
    try:
        with caplog.at_level(logging.INFO, logger="dopeiptv"):
            resp = decrypt_here.open_stream(None, url)
            with pytest.raises(NotAStream) as e:
                b"".join(resp.iter_content(65536))
            resp.close()
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert str(e.value) == decrypt_here.NOT_DECRYPTED
    # Said in the log - never the bridge's alias for the stream, its key or name.
    said = [r.getMessage() for r in caplog.records]
    assert any("nothing came of it" in s for s in said), said
    assert not any(w in s for s in said for w in (".stream.invalid", KEY, "gone.mpd")), said
