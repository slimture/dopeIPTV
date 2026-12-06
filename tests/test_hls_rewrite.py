"""An HLS playlist's absolute addresses put in the forms the bridge reads
(core/hls_rewrite.py): URI lines and tags' URI="..." attributes, an http(s)
address in ASCII alone, every other byte as it came; no playlist, a line
too long, a result too large - nothing made."""
from __future__ import annotations

import time

from dopeiptv.core import hls_rewrite


def _alias(url: str) -> str | None:
    return "http://T.stream.invalid/" + url.split("://", 1)[1].split("/", 1)[1]


MEDIA = (b"#EXTM3U\r\n#EXT-X-VERSION:6\r\n"
         b'#EXT-X-KEY:METHOD=AES-128,URI="https://keys.example/k?id=1",IV=0x1\r\n'
         b'#EXT-X-MAP:URI="init.mp4"\r\n'
         b"#EXTINF:4.0,Caf\xc3\xa9\r\n  https://cdn.example/a/seg1.ts?x=1  \r\n"
         b"#EXTINF:4.0,\r\nseg2.ts\r\n"
         b"#EXTINF:4.0,\r\nHTTP://CDN.example/a/seg3.ts\r\n"
         b'#EXT-X-SESSION-DATA:DATA-ID="x",X-URI="https://other.example/no"\r\n'
         b'#EXT-X-KEY:METHOD=SAMPLE-AES,URI="skd://fairplay"\r\n'
         b"#EXT-X-ENDLIST\r\n")


def test_what_is_rewritten_and_what_goes_on_as_it_came():
    out = hls_rewrite.rewrite(MEDIA, _alias)
    assert out is not None
    lines = out.split(b"\n")
    assert len(lines) == len(MEDIA.split(b"\n")) and all(ln.endswith(b"\r") for ln in lines[:-1])
    assert b'URI="http://T.stream.invalid/k?id=1",IV=0x1' in out
    assert b"  http://T.stream.invalid/a/seg1.ts?x=1  \r" in out     # its spaces kept
    assert b"http://T.stream.invalid/a/seg3.ts" in out                # any case of scheme
    assert b'#EXT-X-MAP:URI="init.mp4"' in out and b"\nseg2.ts\r" in out
    assert b'X-URI="https://other.example/no"' in out                # not a URI attribute
    assert b'URI="skd://fairplay"' in out
    assert b"Caf\xc3\xa9" in out                                      # every other byte as it was


def test_nothing_made_where_nothing_changes_or_it_is_no_playlist():
    assert hls_rewrite.rewrite(b"#EXTM3U\n#EXTINF:1,\nseg.ts\n", _alias) is None
    assert hls_rewrite.rewrite(b"<MPD/>", _alias) is None
    assert hls_rewrite.rewrite(b"https://x.example/a.ts\n", _alias) is None   # no #EXTM3U
    assert hls_rewrite.rewrite(b"\xef\xbb\xbf  #EXTM3U\nhttps://x.example/a.ts\n", _alias)
    # The bridge says no (too many hosts, no host): left as it is.
    assert hls_rewrite.rewrite(b"#EXTM3U\nhttps://x.example/a.ts\n", lambda u: None) is None
    # Non-ASCII in the address, or a reply that is not one: as it came.
    assert hls_rewrite.rewrite("#EXTM3U\nhttps://x.example/é.ts\n".encode(), _alias) is None
    assert hls_rewrite.rewrite(b"#EXTM3U\nhttps://x.example/a.ts\n", lambda u: "h\xe9") is None


def test_bounded():
    long = b"#EXTM3U\nhttps://x.example/" + b"a" * (hls_rewrite.LINE_MAX + 1) + b"\n"
    assert hls_rewrite.rewrite(long, _alias) is None
    many = b"#EXTM3U\n" + b"https://x.example/a\n" * 200_000
    grow = hls_rewrite.rewrite(many, lambda u: "http://" + "y" * 60 + ".stream.invalid/a")
    assert grow is None                                               # past OUT_MAX
    n = 100_000
    body = b"#EXTM3U\n" + b'#EXT-X-KEY:URI="' * n + b"\n"
    t = time.monotonic()
    assert hls_rewrite.rewrite(body, _alias) is None
    assert time.monotonic() - t < 2.0
