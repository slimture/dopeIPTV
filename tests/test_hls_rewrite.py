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
         b"#EXTINF:4.0,Caf\xc3\xa9\r\nhttps://cdn.example/a/seg1.ts?x=1  \r\n"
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
    assert b"\nhttp://T.stream.invalid/a/seg1.ts?x=1  \r" in out     # its blanks kept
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
    many = b"#EXTM3U\n" + b"https://x.example/a\n" * 200_000
    grow = hls_rewrite.rewrite(many, lambda u: "http://" + "y" * 60 + ".stream.invalid/a")
    assert grow is None                                               # past OUT_MAX
    n = 100_000
    body = b"#EXTM3U\n#EXT-X-KEY:" + b'URI="' * n + b"\n"
    t = time.monotonic()
    hls_rewrite.rewrite(body, _alias)
    assert time.monotonic() - t < 2.0
    body = b"#EXTM3U\n" + b"\r" * 300_000 + b"\x00" * 300_000 + b"https://x.example/a\n"
    t = time.monotonic()
    assert hls_rewrite.rewrite(body, _alias) is not None
    assert time.monotonic() - t < 2.0


def test_read_as_ffmpeg_reads_it():
    """Each form FFmpeg's HLS reader takes for an address is rewritten: an
    outside review of 1.7.3 found the recorder's ffmpeg reaching these
    itself, through a tunnel, its certificate unchecked."""
    cases = {
        "a bare CR as a line's end": b"#EXTM3U\n#EXTINF:4,\rhttps://cdn.example/a/s.ts\n",
        "a NUL as a line's end": b"#EXTM3U\n#EXTINF:4,\x00https://cdn.example/a/s.ts\n",
        "a key's URI after a comma and a blank":
            b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128, URI="https://cdn.example/a/k"\n',
        "an unquoted URI": b"#EXTM3U\n#EXT-X-MAP:URI=https://cdn.example/a/init.mp4\n",
        "a quoted URI with escapes": b'#EXTM3U\n#EXT-X-KEY:URI="https:\\/\\/cdn.example/a/k"\n',
        "a line FFmpeg cuts at 4095 bytes":
            b"#EXTM3U\n#EXTINF:4,\nhttps://cdn.example/a/s.ts?" + b"a" * 17_000 + b"\n",
    }
    for name, body in cases.items():
        out = hls_rewrite.rewrite(body, _alias)
        assert out is not None and b"cdn.example" not in out, (name, out)
        assert b"http://T.stream.invalid/a/" in out, name
    # Each line keeps its own end; the cut line is what FFmpeg keeps of it.
    out = hls_rewrite.rewrite(cases["a bare CR as a line's end"], _alias)
    assert out == b"#EXTM3U\n#EXTINF:4,\rhttp://T.stream.invalid/a/s.ts\n"
    out = hls_rewrite.rewrite(cases["a line FFmpeg cuts at 4095 bytes"], _alias)
    line = out.split(b"\n")[2]
    assert len(line) <= hls_rewrite.FFMPEG_LINE + 64
    assert hls_rewrite.lines(b"a\r\nb\rc\x00d\ne") == [
        (b"a", b"\r\n"), (b"b", b"\r"), (b"c", b"\x00"), (b"d", b"\n"), (b"e", b"")]
    # What FFmpeg takes for no address stays: X-URI, a key spelt otherwise.
    for body in (b'#EXTM3U\n#EXT-X-KEY:X-URI="https://cdn.example/k"\n',
                 b'#EXTM3U\n#EXT-X-KEY:uri="https://cdn.example/k"\n',
                 b"#EXTM3U\n https://cdn.example/s.ts\n"):
        assert hls_rewrite.rewrite(body, _alias) is None, body


def test_a_scheme_relative_address_on_the_real_addresss_scheme():
    got: list[str] = []

    def alias_of(url):
        got.append(url)
        return "http://T.stream.invalid/x"
    body = b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="//keys.example/k"\n#EXTINF:4,\n//cdn.example/s.ts\n'
    out = hls_rewrite.rewrite(body, alias_of, "https")
    assert got == ["https://keys.example/k", "https://cdn.example/s.ts"]
    assert out is not None and b"example" not in out
    got.clear()
    assert hls_rewrite.rewrite(body, alias_of, "http") is not None
    assert got == ["http://keys.example/k", "http://cdn.example/s.ts"]
    # Without the real address's scheme, or a path that is no host's: as it came.
    assert hls_rewrite.rewrite(body, alias_of) is None
    assert hls_rewrite.absolute("//cdn.example/s.ts", "ftp") is None
    assert hls_rewrite.absolute("/cdn.example/s.ts", "https") is None
