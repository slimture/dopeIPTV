"""Fuzzing what the bridge picks one picture quality from (core/manifest_pick.py,
tests/fuzz_util.py): a DASH manifest and an HLS master playlist as a
provider sends them, mutated as a tree, as text and as bytes - never an
exception, never more than it came with, an MPD that stays a document, a
chunked answer read whole or refused (core/net_bridge.dechunk), a
request's length a number or refused (net_bridge.body_length), a playlist's
absolute addresses rewritten line for line or not at all (hls_rewrite), an
MPD's rewritten into a document still or not at all (dash_rewrite)."""
from __future__ import annotations

import warnings
import xml.parsers.expat as expat

from dopeiptv.core import dash_rewrite, hls_rewrite, manifest_pick, net_bridge
from dopeiptv.core.hls_cap import Cap
from tests import fuzz_util as fz
from tests.test_manifest_pick import MASTER, MPD

VOCAB = ("MPD", "Period", "AdaptationSet", "Representation", "BaseURL", "SegmentTemplate",
         "contentType", "mimeType", "codecs", "bandwidth", "width", "height", "video", "audio",
         "text", "image", "video/mp4", "audio/mp4", "text/vtt", "stpp")
CAPS = (None, Cap(), Cap(height=720), Cap(bits=3_000_000), Cap(lowest=True), Cap(height=1, bits=1))


def _parses(data: bytes) -> bool:
    p = expat.ParserCreate()
    with warnings.catch_warnings():         # a codec's own words on what it reads
        warnings.simplefilter("ignore")
        try:
            p.Parse(data, True)
        except (expat.ExpatError, ValueError, UnicodeError):
            return False
    return True


def test_fuzz_mpd():
    def target(value):
        data, cap = value
        out = manifest_pick.pick(data, cap)
        assert out is None or isinstance(out, bytes)
        if out is not None:
            assert len(out) < len(data)                 # only ever cut
            if b"\x00" not in data[:1024] and _parses(data):
                assert _parses(out), "an MPD that was a document is no longer one"
        return out

    def make(rng):
        data = fz.mutate_xml(rng, MPD, VOCAB) if rng.random() < 0.7 else fz.mutate_bytes(rng, MPD)
        return data, rng.choice(CAPS)

    fz.fuzz("manifest-mpd", target, make, seeds=[(MPD, c) for c in CAPS])


def test_fuzz_master_playlist():
    tokens = ("#EXT-X-STREAM-INF:", "#EXT-X-MEDIA:", "TYPE=AUDIO", "GROUP-ID=", "AUDIO=",
              "BANDWIDTH=", "RESOLUTION=", "1920x1080", '"', ",", "\n", "\r\n", "#EXTM3U")

    def target(value):
        data, cap = value
        out = manifest_pick.pick(data, cap)
        assert out is None or isinstance(out, bytes)
        if out is not None:
            assert out.startswith(b"#EXTM3U") or out.lstrip(b"\xef\xbb\xbf").startswith(b"#EXTM3U")
            variants = [line for line in out.split(b"\n")
                        if line.startswith(b"#EXT-X-STREAM-INF:")]
            assert len(variants) == 1
            assert len(out) <= len(data) + 1
        return out

    text = MASTER.decode()

    def make(rng):
        made = fz.mutate_text(rng, text, tokens=tokens)
        return made.encode("utf-8", "surrogatepass"), rng.choice(CAPS)

    fz.fuzz("manifest-m3u8", target, make, seeds=[(MASTER, c) for c in CAPS])


def test_fuzz_chunked_answers():
    whole = b"3\r\nabc\r\n10\r\n" + b"x" * 16 + b"\r\n0\r\n\r\n"

    def target(data):
        try:
            got = net_bridge.dechunk(data)
        except ValueError:
            return None
        assert got is None or (isinstance(got, bytes) and len(got) <= len(data))
        return got

    fz.fuzz("dechunk", target, lambda rng: fz.mutate_bytes(rng, whole, tokens=(
        "\r\n", "0", "f", ";", "ffffffffffffffff", "\r\n\r\n")), seeds=(whole,))


def test_fuzz_a_requests_length():
    """What a client's request says of its body's length, as the bridge
    reads it to tell the next request from it (net_bridge.body_length): a
    whole number, or refused - never another exception."""
    head = b"Host: x\r\nContent-Length: 12\r\nAccept: */*"

    def target(data):
        try:
            got = net_bridge.body_length(data)
        except net_bridge.Refused:
            return None
        assert isinstance(got, int) and 0 <= got < 10 ** 15
        return got

    fz.fuzz("request-length", target, lambda rng: fz.mutate_bytes(rng, head, tokens=(
        "\r\n", "Content-Length:", "Transfer-Encoding: chunked", "content-length: 1", ":",
        "99999999999999999", "-1", " ")), seeds=(head,))


def test_picking_takes_linear_time():
    def big_mpd(n):
        reps = b"".join(b'<Representation id="v%d" bandwidth="%d" height="720"/>' % (i, i)
                        for i in range(n))
        return (b'<MPD><Period><AdaptationSet mimeType="video/mp4">' + reps
                + b"</AdaptationSet></Period></MPD>")

    def big_master(n):
        return b"#EXTM3U\n" + b"".join(b"#EXT-X-STREAM-INF:BANDWIDTH=%d\nv%d.m3u8\n" % (i, i)
                                       for i in range(n))

    fz.linear(manifest_pick.pick, big_mpd, 500)
    fz.linear(manifest_pick.pick, big_master, 500)


def test_fuzz_on_demand_manifests():
    """Whether a ClearKey stream is a finished file (core/stream_extras.py):
    a DASH manifest and an HLS playlist mutated - an answer of its own kind
    or None, never an exception; a version only at an http(s) address."""
    from dopeiptv.core import stream_extras as se
    from tests.test_clearkey_on_demand import MASTER as CK_MASTER
    from tests.test_clearkey_on_demand import MEDIA_LIVE, MEDIA_VOD, STATIC

    def mpd_target(data: bytes):
        got = se.dash_on_demand(data)
        assert got in (True, False, None)
        return got

    fz.fuzz("on-demand-mpd", mpd_target,
            lambda rng: (fz.mutate_xml(rng, STATIC, ("MPD", "type", "static", "dynamic", "Period"))
                         if rng.random() < 0.7 else fz.mutate_bytes(rng, STATIC)),
            seeds=(STATIC,))
    tokens = ("#EXTM3U", "#EXT-X-ENDLIST", "#EXT-X-PLAYLIST-TYPE:VOD", "#EXT-X-STREAM-INF:",
              "file:///x", "http://h/", "//h/", "\n", "\r\n", " ", "﻿")

    def hls_target(data: bytes):
        text = data.decode("utf-8", "replace")
        got = se.hls_on_demand(text)
        assert got in (True, False, None)
        variant = se.hls_variant(text, "https://cdn.example/a/chan.m3u8")
        # The scheme alone: "http:" without a host is refused by the request.
        assert variant == "" or variant.lower().startswith(("http:", "https:"))
        return got, variant

    seeds = (CK_MASTER, MEDIA_VOD, MEDIA_LIVE)

    def make(rng):
        return fz.mutate_text(rng, rng.choice(seeds).decode(), tokens=tokens).encode(
            "utf-8", "surrogatepass")

    fz.fuzz("on-demand-m3u8", hls_target, make, seeds=seeds)


def test_on_demand_takes_linear_time():
    from dopeiptv.core import stream_extras as se

    def run(text: str) -> None:
        se.hls_on_demand(text)
        se.hls_variant(text, "https://cdn.example/a/chan.m3u8")
    fz.linear(run, lambda n: "#EXTM3U\n" + "#EXTINF:4,\nseg.ts\n" * n, 500)
    fz.linear(run, lambda n: "#EXTM3U\n" + "#EXT-X-STREAM-INF:BANDWIDTH=1\n" * n, 500)


def test_fuzz_hls_rewrite():
    """The bridge's rewrite of a playlist's absolute addresses: bytes or
    None, a line for each line, never out of proportion, never another
    exception (net_bridge.Bridge._hand_on hands on what it cannot read)."""
    seed = (b"#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-KEY:METHOD=AES-128,URI=\"https://k.example/k\"\n"
            b"#EXTINF:2,\nhttps://cdn.example/a/1.ts?t=1\n#EXTINF:2,\nseg2.ts\n#EXT-X-ENDLIST\n")

    def alias(url):
        return "http://" + "t" * 48 + ".stream.invalid/x" if len(url) < 4096 else None

    def target(data):
        out = hls_rewrite.rewrite(data, alias, "https")
        if out is not None:
            assert isinstance(out, bytes) and out.count(b"\n") == data.count(b"\n")
            assert len(out) <= hls_rewrite.OUT_MAX
        return out

    fz.fuzz("hls-rewrite", target, lambda rng: fz.mutate_bytes(rng, seed, tokens=(
        "URI=\"", "https://", "http://", "#EXTM3U", "\r\n", "\"", ",", ":", "\xef\xbb\xbf",
        "HTTPS://", "#EXT-X-MAP:URI=\"", "//", "\r", "\x00", ", URI=")), seeds=(seed,))


def test_fuzz_dash_rewrite():
    """The bridge's rewrite of an MPD's absolute addresses: bytes or None,
    never another exception (net_bridge.Bridge._hand_on hands on what it
    cannot read), never out of proportion; what was a document stays one,
    each address it took a value it was handed."""
    from tests.test_dash_rewrite import MPD as ADDRESSED
    alias = "http://" + "t" * 48 + ".stream.invalid/x?a=1&b='2\"<>"

    def alias_of(url):
        return alias if len(url) < 4096 else None

    def target(data):
        out = dash_rewrite.rewrite(data, alias_of, "https")
        if out is not None:
            assert isinstance(out, bytes) and len(out) <= hls_rewrite.OUT_MAX
            assert _parses(out), "an MPD rewritten is no longer a document"
        return out

    seeds = (ADDRESSED, MPD)

    def make(rng):
        seed = rng.choice(seeds)
        if rng.random() < 0.6:
            return fz.mutate_xml(rng, seed, (*VOCAB, "Location", "SegmentURL", "Initialization",
                                             "media", "sourceURL", "initialization", "index",
                                             "https://cdn.example/", "//cdn.example/x"))
        return fz.mutate_bytes(rng, seed, tokens=(
            "https://", "//", "&amp;", "&#x68;", "<![CDATA[", "]]>", "<!--", "-->", "'", '"',
            "<BaseURL>", "</BaseURL>", " media=\"", "<!DOCTYPE MPD [", "\xef\xbb\xbf"))

    fz.fuzz("dash-rewrite", target, make, seeds=seeds)
