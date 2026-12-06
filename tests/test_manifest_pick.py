"""One picture quality out of a stream's manifest (core/manifest_pick.py), and
the bridge handing ffmpeg that manifest at an alias that asks for it
(core/net_bridge.py, ``Bridge.alias``'s *pick*): FFmpeg's concat reader -
the way an encrypted stream's keys reach ffmpeg without its arguments -
fetched every quality of a DASH stream at once."""

from __future__ import annotations

import base64
import gzip
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest

from dopeiptv.core import dest_guard, manifest_pick, net_bridge
from dopeiptv.core.hls_cap import Cap
from dopeiptv.core.net_route import Route

MPD = b"""<?xml version="1.0" encoding="UTF-8"?>
<!-- a live channel -->
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" xmlns:cenc="urn:mpeg:cenc:2013" type="dynamic">
 <Period id="1">
  <AdaptationSet contentType="video" mimeType="video/mp4">
   <ContentProtection schemeIdUri="urn:mpeg:dash:mp4protection:2011" cenc:default_KID="0123"/>
   <SegmentTemplate media="v_$RepresentationID$_$Number$.m4s" initialization="v_$RepresentationID$.mp4"/>
   <Representation id="v360" bandwidth="800000" width="640" height="360"/>
   <Representation id="v1080" bandwidth="5000000" width="1920" height="1080"></Representation>
   <Representation id="v720" bandwidth="2500000" width="1280" height="720"><BaseURL>hd/</BaseURL></Representation>
  </AdaptationSet>
  <AdaptationSet mimeType="video/mp4" codecs="hvc1.2.4.L153"><Representation id="hevc" bandwidth="4000000" height="2160"/></AdaptationSet>
  <AdaptationSet contentType="audio" lang="sv" mimeType="audio/mp4">
   <Representation id="sv64" bandwidth="64000"/><Representation id="sv128" bandwidth="128000"/>
  </AdaptationSet>
  <AdaptationSet contentType="audio" lang="en" mimeType="audio/mp4"><Representation id="en96" bandwidth="96000"/></AdaptationSet>
  <AdaptationSet contentType="text" mimeType="text/vtt" lang="sv"><Representation id="sub" bandwidth="1000"/></AdaptationSet>
  <AdaptationSet mimeType="application/mp4" codecs="stpp"><Representation id="ttml" bandwidth="1000"/></AdaptationSet>
 </Period>
</MPD>
"""

MASTER = b"""#EXTM3U
#EXT-X-INDEPENDENT-SEGMENTS
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="hi",LANGUAGE="sv",NAME="Svenska",URI="a/hi_sv.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="hi",LANGUAGE="en",NAME="English",URI="a/hi_en.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="lo",LANGUAGE="sv",NAME="Svenska",URI="a/lo_sv.m3u8"
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",LANGUAGE="sv",NAME="Svenska",URI="s/sv.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=900000,RESOLUTION=640x360,AUDIO="lo",SUBTITLES="subs"
v/360.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=6000000,RESOLUTION=1920x1080,AUDIO="hi",SUBTITLES="subs"
v/1080.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=3000000,RESOLUTION=1280x720,AUDIO="hi",SUBTITLES="subs"
v/720.m3u8
#EXT-X-I-FRAME-STREAM-INF:BANDWIDTH=200000,URI="v/iframes.m3u8"
"""


def _ids(body: bytes) -> list[str]:
    import re
    return re.findall(r'Representation id="([^"]+)"', body.decode())


# -- DASH -------------------------------------------------------------------------

def test_an_mpd_keeps_one_picture_each_languages_best_sound_and_no_text():
    out = manifest_pick.pick(MPD)
    assert out is not None
    assert _ids(out) == ["v1080", "sv128", "en96"]
    # Everything else is its server's own bytes: the comment, the namespaces,
    # the key id, the template - nothing written anew.
    for kept in (b"<!-- a live channel -->", b'xmlns:cenc="urn:mpeg:cenc:2013"',
                 b'cenc:default_KID="0123"', b'media="v_$RepresentationID$_$Number$.m4s"',
                 b'<?xml version="1.0" encoding="UTF-8"?>'):
        assert kept in out
    assert b"hevc" not in out and b"text/vtt" not in out and b"stpp" not in out
    from dopeiptv.core import safe_xml
    safe_xml.fromstring(out)                    # still a document


def test_the_persons_cap_chooses_the_picture():
    assert _ids(manifest_pick.pick(MPD, Cap(height=720)))[0] == "v720"
    assert b"<BaseURL>hd/</BaseURL>" in manifest_pick.pick(MPD, Cap(height=720))
    assert _ids(manifest_pick.pick(MPD, Cap(bits=3_000_000)))[0] == "v720"
    assert _ids(manifest_pick.pick(MPD, Cap(lowest=True))) == ["v360", "sv64", "en96"]
    # Nothing within the cap: the lowest there is, never nothing.
    assert _ids(manifest_pick.pick(MPD, Cap(bits=1000)))[0] == "v360"
    # The tallest picture by bits alone (the cap allows 4K): the 1080p one,
    # it announces more.
    assert _ids(manifest_pick.pick(MPD, Cap()))[0] == "v1080"


def test_an_mpd_with_nothing_to_leave_out_is_handed_on_as_it_came():
    one = (b'<MPD xmlns="urn:mpeg:dash:schema:mpd:2011"><Period><AdaptationSet mimeType="video/mp4">'
           b'<Representation id="v" bandwidth="1"/></AdaptationSet></Period></MPD>')
    assert manifest_pick.pick(one) is None


@pytest.mark.parametrize("body", [
    b"",
    b"not xml at all",
    b"<MPD><Period>",                                       # cut short
    b'<?xml version="1.0"?><!DOCTYPE MPD [<!ENTITY a "b">]><MPD/>',   # a DTD of its own
    MPD.decode().encode("utf-16"),                          # its bytes are not cut here
    b'<?xml version="1.0" encoding="ISO-8859-1"?>' + MPD.split(b"?>", 1)[-1],  # nor these
    b'<?xml version="1.0" encoding="no-such-thing"?>' + MPD.split(b"?>", 1)[-1],
    b"<NotMPD><Period/></NotMPD>",
    b"<MPD>" + b"<a>" * 200 + b"</a>" * 200 + b"</MPD>",    # nested past MAX_DEPTH
    b"<MPD>" + b" " * (manifest_pick.MAX_BYTES + 1) + b"</MPD>",
])
def test_a_manifest_it_cannot_read_is_handed_on_as_it_came(body):
    assert manifest_pick.pick(body) is None


def test_one_sound_set_per_language_the_programmes_own_and_the_widest_carried():
    doc = (b'<MPD><Period>'
           b'<AdaptationSet contentType="video"><Representation id="v" bandwidth="9"/>'
           b'<Representation id="w" bandwidth="1"/></AdaptationSet>'
           b'<AdaptationSet contentType="audio" lang="en" codecs="opus">'
           b'<Representation id="en-opus" bandwidth="256000"/></AdaptationSet>'
           b'<AdaptationSet contentType="audio" lang="en">'
           b'<Representation id="en-aac2" bandwidth="128000" codecs="mp4a.40.2"/>'
           b'<Representation id="en-aac6" bandwidth="384000" codecs="mp4a.40.2"/></AdaptationSet>'
           b'<AdaptationSet contentType="audio" lang="sv" codecs="mp4a.40.2"><Role value="description"/>'
           b'<Representation id="sv-ad" bandwidth="999000"/></AdaptationSet>'
           b'<AdaptationSet contentType="audio" lang="SV" codecs="ec-3">'
           b'<Representation id="sv-main" bandwidth="192000"/></AdaptationSet>'
           b'<AdaptationSet contentType="audio" codecs="opus">'
           b'<Representation id="none" bandwidth="64000"/></AdaptationSet>'
           b'</Period></MPD>')
    assert _ids(manifest_pick.pick(doc)) == ["v", "en-aac6", "sv-main", "none"]


def test_empty_and_written_out_elements_are_cut_whole():
    doc = (b'<MPD><Period><AdaptationSet mimeType="video/mp4"><Representation id="a" bandwidth="1"/>'
           b'<Representation id="b" bandwidth="9"/></AdaptationSet><AdaptationSet mimeType="audio/mp4">'
           b'<Representation id="x" bandwidth="1"></Representation><Representation id="y" bandwidth="2">'
           b'</Representation></AdaptationSet></Period></MPD>')
    assert manifest_pick.pick(doc) == (
        b'<MPD><Period><AdaptationSet mimeType="video/mp4"><Representation id="b" bandwidth="9"/>'
        b'</AdaptationSet><AdaptationSet mimeType="audio/mp4"><Representation id="y" bandwidth="2">'
        b'</Representation></AdaptationSet></Period></MPD>')


# -- HLS --------------------------------------------------------------------------

def test_a_master_playlist_keeps_one_variant_and_its_sound():
    out = manifest_pick.pick(MASTER).decode()
    assert "v/1080.m3u8" in out and "v/720.m3u8" not in out and "v/360.m3u8" not in out
    assert 'GROUP-ID="hi",LANGUAGE="sv"' in out and 'GROUP-ID="hi",LANGUAGE="en"' in out
    assert '"lo"' not in out.split("#EXT-X-STREAM-INF")[0]
    assert "SUBTITLES" not in out.split("#EXT-X-STREAM-INF")[0]
    assert "I-FRAME" not in out and "#EXT-X-INDEPENDENT-SEGMENTS" in out
    low = manifest_pick.pick(MASTER, Cap(lowest=True)).decode()
    assert "v/360.m3u8" in low and 'URI="a/lo_sv.m3u8"' in low and "a/hi_sv" not in low
    assert "v/720.m3u8" in manifest_pick.pick(MASTER, Cap(height=720)).decode()


def test_a_media_playlist_or_one_variant_is_handed_on_as_it_came():
    assert manifest_pick.pick(b"#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\nseg1.ts\n") is None
    one = b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nv.m3u8\n"
    assert manifest_pick.pick(one) is None
    assert manifest_pick.pick(b"#EXTM3U\n" + b"\xff\xfe" * 8) is None


# -- the bridge -------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY",
              "no_proxy", "NO_PROXY"):
        monkeypatch.delenv(k, raising=False)
    dest_guard.forget_names()
    yield
    dest_guard.forget_names()


class Server:
    """Answers each path as *routes* says: (status, headers, body, how) -
    how "plain", "chunked" or "gzip" -, a Range as a real server does (206
    from that byte on), and notes each request's path and Accept-Encoding
    (``ranges`` its Range)."""

    def __init__(self, routes: dict):
        self.routes = routes
        self.seen: list[tuple[str, str]] = []
        self.ranges: list[str] = []
        me = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_a):
                pass

            def do_GET(self):  # noqa: N802
                me.seen.append((self.path, self.headers.get("Accept-Encoding") or ""))
                asked = self.headers.get("Range") or ""
                me.ranges.append(asked)
                code, headers, body, how = me.routes.get(self.path.split("?", 1)[0],
                                                         (404, {}, b"no", "plain"))
                if code == 200 and asked.startswith("bytes=") and asked.endswith("-"):
                    start = int(asked[6:-1])
                    headers = {**headers,
                               "Content-Range": f"bytes {start}-{len(body) - 1}/{len(body)}"}
                    code, body = 206, body[start:]
                self.send_response(code)
                for k, v in headers.items():
                    self.send_header(k, v)
                if how == "gzip":
                    body = gzip.compress(body)
                    self.send_header("Content-Encoding", "gzip")
                if how == "chunked":
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    for i in range(0, len(body), 100):
                        part = body[i:i + 100]
                        self.wfile.write(f"{len(part):x}\r\n".encode() + part + b"\r\n")
                    self.wfile.write(b"0\r\n\r\n")
                    return
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server():
    made: list[Server] = []

    def make(routes):
        s = Server(routes)
        made.append(s)
        return s
    yield make
    for s in made:
        s.close()


@pytest.fixture
def bridge():
    b = net_bridge.Bridge(Route())
    yield b
    b.close()


def _get(b, url: str, rng: str = "bytes=0-") -> tuple[bytes, bytes]:
    # As FFmpeg asks: from the first byte on, as a Range, unless *rng* is "".
    word = base64.b64encode(f"{net_bridge.USER}:{b.secret}".encode()).decode()
    host = urlsplit(url).netloc
    asked = f"Range: {rng}\r\n" if rng else ""
    req = (f"GET {url} HTTP/1.1\r\nHost: {host}\r\nProxy-Authorization: Basic {word}\r\n"
           f"Accept-Encoding: gzip, deflate\r\n{asked}User-Agent: Lavf\r\n\r\n")
    got = b""
    with socket.create_connection(("127.0.0.1", b.port), timeout=15) as s:
        s.sendall(req.encode())
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            got += chunk
    head, _sep, body = got.partition(b"\r\n\r\n")
    return head, body


@pytest.mark.parametrize("how", ["plain", "chunked"])
def test_the_bridge_hands_the_manifest_with_one_picture_at_an_alias_that_asks(server, bridge, how):
    srv = server({"/live/u/p/chan.mpd": (200, {"Content-Type": "application/dash+xml"}, MPD, how),
                  "/live/u/p/v_v1080_1.m4s": (200, {}, b"SEGMENT", "plain")})
    url = f"http://127.0.0.1:{srv.port}/live/u/p/chan.mpd?token=t"
    alias = bridge.alias(url, pick=manifest_pick.pick)
    head, body = _get(bridge, alias)
    assert head.startswith(b"HTTP/1.1 200 ") and b"application/dash+xml" in head
    assert _ids(body) == ["v1080", "sv128", "en96"]
    assert f"Content-Length: {len(body)}".encode() in head
    # Asked for uncompressed and whole, whatever the reader asked for.
    assert srv.seen[-1] == ("/live/u/p/chan.mpd?token=t", "identity")
    assert srv.ranges[-1] == ""
    # A segment beside it comes as it came - and compressed if it was asked so.
    seg = alias.rsplit("/", 1)[0] + "/v_v1080_1.m4s"
    head, body = _get(bridge, seg)
    assert body == b"SEGMENT" and srv.seen[-1][1] == "gzip, deflate"


def test_a_manifest_asked_from_a_later_byte_goes_on_as_it_came(server, bridge):
    srv = server({"/chan.mpd": (200, {}, MPD, "plain")})
    alias = bridge.alias(f"http://127.0.0.1:{srv.port}/chan.mpd", pick=manifest_pick.pick)
    head, body = _get(bridge, alias, "bytes=100-")
    assert b" 206 " in head.split(b"\r\n", 1)[0] and body == MPD[100:]
    assert srv.ranges[-1] == "bytes=100-"
    _head, body = _get(bridge, alias, "")                    # no Range: picked too
    assert _ids(body) == ["v1080", "sv128", "en96"]


def test_an_alias_without_a_pick_hands_on_every_quality(server, bridge):
    srv = server({"/chan.mpd": (200, {}, MPD, "plain")})
    _head, body = _get(bridge, bridge.alias(f"http://127.0.0.1:{srv.port}/chan.mpd"))
    assert body == MPD and srv.seen[-1][1] == "gzip, deflate"


def test_what_cannot_be_picked_from_goes_on_as_it_came(server, bridge):
    srv = server({"/gone.mpd": (404, {}, b"gone", "plain"),
                  "/packed.mpd": (200, {}, MPD, "gzip")})
    base = f"http://127.0.0.1:{srv.port}"
    head, body = _get(bridge, bridge.alias(base + "/gone.mpd", pick=manifest_pick.pick))
    assert b" 404 " in head.split(b"\r\n", 1)[0] and body == b"gone"
    # A server that compresses it though asked not to: handed on compressed.
    head, body = _get(bridge, bridge.alias(base + "/packed.mpd", pick=manifest_pick.pick))
    assert b" 200 " in head.split(b"\r\n", 1)[0] and gzip.decompress(body) == MPD


def test_a_manifest_over_the_limit_goes_on_as_it_came(server, bridge, monkeypatch):
    monkeypatch.setattr(net_bridge, "PICK_MAX", 100)
    srv = server({"/chan.mpd": (200, {}, MPD, "plain")})
    _head, body = _get(bridge, bridge.alias(f"http://127.0.0.1:{srv.port}/chan.mpd",
                                            pick=manifest_pick.pick))
    assert body == MPD


def test_a_pick_that_fails_never_stands_in_the_streams_way(server, bridge):
    srv = server({"/chan.mpd": (200, {}, MPD, "plain")})

    def broken(_body):
        raise RuntimeError("no")
    _head, body = _get(bridge, bridge.alias(f"http://127.0.0.1:{srv.port}/chan.mpd", pick=broken))
    assert body == MPD


@pytest.mark.parametrize("how", ["plain", "chunked"])
def test_a_body_handed_on_whole_keeps_the_servers_own_headers(server, bridge, how):
    # A playlist rewritten (core/hls_rewrite.py) and a manifest picked from
    # go on with the server's answer as it was - a cookie it sets, its type,
    # its caching - but for what no longer matches the body: a 206 that
    # held all of it a 200, its length, framing and range anew.
    playlist = b"#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\nhttp://cdn.example/seg1.ts\n"
    own = {"Content-Type": "application/vnd.apple.mpegurl", "Set-Cookie": "sess=abc; Path=/",
           "Cache-Control": "max-age=1", "X-Served-By": "edge-7"}
    srv = server({"/chan.m3u8": (200, own, playlist, how),
                  "/chan.mpd": (200, {**own, "Content-Type": "application/dash+xml"}, MPD, how)})
    base = f"http://127.0.0.1:{srv.port}"
    head, body = _get(bridge, bridge.alias(base + "/chan.m3u8"))
    assert srv.ranges[-1] == "bytes=0-" and b"cdn.example" not in body
    lines = head.split(b"\r\n")
    assert lines[0] == b"HTTP/1.1 200 OK"
    for want in (b"Set-Cookie: sess=abc; Path=/", b"Cache-Control: max-age=1",
                 b"X-Served-By: edge-7", b"Content-Type: application/vnd.apple.mpegurl",
                 f"Content-Length: {len(body)}".encode(), b"Connection: close"):
        assert want in lines, want
    names = [line.split(b":", 1)[0].lower() for line in lines[1:]]
    assert b"content-range" not in names and b"transfer-encoding" not in names
    assert names.count(b"content-length") == 1 and names.count(b"connection") == 1
    head, body = _get(bridge, bridge.alias(base + "/chan.mpd", pick=manifest_pick.pick))
    assert _ids(body) == ["v1080", "sv128", "en96"]
    assert b"Set-Cookie: sess=abc; Path=/" in head.split(b"\r\n")
    assert f"Content-Length: {len(body)}".encode() in head.split(b"\r\n")


def test_a_part_in_chunks_that_says_it_is_whole_goes_on_as_it_came(bridge):
    playlist = b"#EXTM3U\n#EXTINF:4,\nhttp://cdn.example/seg1.ts\n"
    answer = (b"HTTP/1.1 206 Partial Content\r\nContent-Range: bytes 0-199/200\r\n"
              b"Transfer-Encoding: chunked\r\n\r\n"
              + f"{len(playlist):x}\r\n".encode() + playlist + b"\r\n0\r\n\r\n")
    srv = socket.create_server(("127.0.0.1", 0))

    def serve():
        c, _ = srv.accept()
        with c:
            c.recv(65536)
            c.sendall(answer)
    threading.Thread(target=serve, daemon=True).start()
    try:
        head, body = _get(bridge, bridge.alias(f"http://127.0.0.1:{srv.getsockname()[1]}/p.m3u8"))
    finally:
        srv.close()
    assert b" 206 " in head.split(b"\r\n", 1)[0] and b"http://cdn.example/seg1.ts" in body


def test_which_answers_hold_their_whole_body():
    def whole(code, rng, length):
        return net_bridge._whole_answer(code, {b"content-range": rng} if rng else {}, length)
    assert whole(200, b"", None) and whole(206, b"bytes 0-99/100", 100)
    assert whole(206, b"bytes 0-99/100", None)               # in chunks: measured once read
    assert not whole(206, b"bytes 0-99/100", 99) and not whole(206, b"bytes 1-99/100", 99)
    assert not whole(206, b"bytes 0-49/100", None) and not whole(206, b"", None)
    assert not whole(206, b"bytes 0-9999999999999999/10000000000000000", None)
    assert not whole(404, b"", None)


def test_dechunk_reads_http_chunks_and_refuses_others():
    assert net_bridge.dechunk(b"3\r\nabc\r\n2;x=y\r\nde\r\n0\r\n\r\n") == b"abcde"
    assert net_bridge.dechunk(b"3\r\nabc\r\n") is None                 # not ended yet
    assert net_bridge.dechunk(b"3\r\nabc\r\n0\r\nX-Trailer: 1\r\n\r\n") == b"abc"
    for bad in (b"zz\r\nab\r\n0\r\n\r\n", b"3\r\nabcd\r\n0\r\n\r\n", b"1" * 20 + b"\r\n"):
        with pytest.raises(ValueError):
            net_bridge.dechunk(bad)
