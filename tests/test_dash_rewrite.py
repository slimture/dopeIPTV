"""A DASH manifest's absolute addresses put in the forms the bridge reads
(core/dash_rewrite.py): every BaseURL's and Location's text and the address
attributes of a segment's elements, where FFmpeg's DASH reader takes them -
read by expat with no DTD, each value put back escaped where it was, every
other byte the server's own; what it cannot do safely, nothing made."""
from __future__ import annotations

import xml.etree.ElementTree as ET

from dopeiptv.core import dash_rewrite

MPD = b"""<?xml version="1.0" encoding="UTF-8"?>
<!-- a live channel -->
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" xmlns:x="urn:x" type="static">
 <BaseURL>https://cdn.example/a/</BaseURL>
 <Period id="1"><BaseURL> https://spaced.example/</BaseURL><BaseURL>rel/</BaseURL>
  <AdaptationSet mimeType="video/mp4"><x:BaseURL>//cdn2.example/b/</x:BaseURL>
   <SegmentTemplate media="https://cdn3.example/v/$Number%05d$.m4s?t=1&amp;u=2"
     initialization='init.mp4' index="HTTPS://cdn4.example/i" timescale="1"/>
   <Representation id="v1" bandwidth="1"><BASEURL><![CDATA[https://cdn5.example/]]><!--x--></BASEURL>
    <SegmentList><Initialization sourceURL="http://cdn6.example/init.mp4"/>
     <SegmentURL media="https://cdn7.example/s1.m4s" x:media="https://cdn8.example/s"/>
    </SegmentList>
    <RepresentationIndex sourceURL="https://cdn10.example/idx"/>
   </Representation>
   <ContentProtection value="https://not-an-address.example/" media="https://nor.example/"/>
  </AdaptationSet></Period>
 <Location>https://cdn9.example/live.mpd</Location>
</MPD>"""


def _taker():
    got: list[str] = []

    def alias_of(url: str) -> str:
        got.append(url)
        host = url.split("://", 1)[1].split("/", 1)[0]
        return f"http://T-{host}.stream.invalid/p?a=1&b='2\"" if "cdn3" in url \
            else f"http://T-{host}.stream.invalid/x"
    return got, alias_of


def test_what_is_rewritten_where_ffmpeg_takes_an_address():
    got, alias_of = _taker()
    out = dash_rewrite.rewrite(MPD, alias_of, "https")
    assert out is not None
    assert got == ["https://cdn.example/a/", "https://cdn2.example/b/",
                   "https://cdn3.example/v/$Number%05d$.m4s?t=1&u=2", "HTTPS://cdn4.example/i",
                   "https://cdn5.example/", "http://cdn6.example/init.mp4",
                   "https://cdn7.example/s1.m4s", "https://cdn8.example/s",
                   "https://cdn10.example/idx", "https://cdn9.example/live.mpd"]
    text = out.decode()
    # Left as FFmpeg reads them - not an absolute address to it -, and what
    # is no address of a segment's.
    for kept in ("<BaseURL> https://spaced.example/</BaseURL>", "<BaseURL>rel/</BaseURL>",
                 "initialization='init.mp4'", 'value="https://not-an-address.example/"',
                 'media="https://nor.example/"', "<!-- a live channel -->"):
        assert kept in text, kept
    # Read back as libxml2 would: each value the alias, quotes and all.
    root = ET.fromstring(out)
    ns = {"d": "urn:mpeg:dash:schema:mpd:2011", "x": "urn:x"}
    assert root.find("d:BaseURL", ns).text == "http://T-cdn.example.stream.invalid/x"
    tpl = root.find(".//d:SegmentTemplate", ns)
    assert tpl.get("media") == "http://T-cdn3.example.stream.invalid/p?a=1&b='2\""
    assert tpl.get("initialization") == "init.mp4"
    assert root.find(".//d:BASEURL", ns).text == "http://T-cdn5.example.stream.invalid/x"
    assert root.find(".//d:SegmentURL", ns).get("{urn:x}media") == \
        "http://T-cdn8.example.stream.invalid/x"
    assert root.find("d:Location", ns).text == "http://T-cdn9.example.stream.invalid/x"
    # Every byte outside what was rewritten is the server's own.
    assert out.startswith(MPD[:MPD.index(b"<BaseURL>")])
    assert out.endswith(b"</Location>\n</MPD>")


def test_nothing_made_where_nothing_changes_or_it_cannot_be_done_safely():
    _got, alias_of = _taker()
    assert dash_rewrite.rewrite(b"<MPD><BaseURL>rel/</BaseURL></MPD>", alias_of) is None
    assert dash_rewrite.rewrite(MPD, lambda _u: None, "https") is None       # no alias
    assert dash_rewrite.rewrite(b"#EXTM3U\nhttps://cdn.example/1.ts\n", alias_of) is None
    assert dash_rewrite.rewrite(b"<html><BaseURL>https://a.example/</BaseURL></html>"
                                b"<!-- MPD -->", alias_of) is None             # no MPD root
    dtd = (b'<?xml version="1.0"?><!DOCTYPE MPD [<!ENTITY u "https://evil.example/">]>'
           b"<MPD><BaseURL>&u;</BaseURL></MPD>")
    assert dash_rewrite.rewrite(dtd, alias_of) is None                     # a DTD: refused
    latin = b'<?xml version="1.0" encoding="ISO-8859-1"?><MPD><BaseURL>https://a.example/</BaseURL></MPD>'
    assert dash_rewrite.rewrite(latin, alias_of) is None                   # its places are not expat's
    utf16 = "<MPD><BaseURL>https://a.example/</BaseURL></MPD>".encode("utf-16")
    assert dash_rewrite.rewrite(utf16, alias_of) is None
    assert dash_rewrite.rewrite(b"<MPD><BaseURL>https://a.example/</BaseURL>", alias_of) is None
    nested = b"<MPD><BaseURL>https://a.example/<Location>https://b.example/</Location></BaseURL></MPD>"
    assert dash_rewrite.rewrite(nested, alias_of) is None                  # one over another
    deep = b"<MPD>" + b"<a>" * 40 + b"<BaseURL>https://a.example/</BaseURL>" + b"</a>" * 40 + b"</MPD>"
    assert dash_rewrite.rewrite(deep, alias_of) is None
    many = (b"<MPD>" + b"<a/>" * (dash_rewrite.MAX_ELEMENTS + 1)
            + b"<BaseURL>https://a.example/</BaseURL></MPD>")
    assert dash_rewrite.rewrite(many, alias_of) is None
    long_text = b"<MPD><BaseURL>https://a.example/" + b"a" * dash_rewrite.TEXT_MAX + b"</BaseURL></MPD>"
    assert dash_rewrite.rewrite(long_text, alias_of) is None
    assert dash_rewrite.rewrite(b"<MPD>" + b" " * dash_rewrite.MAX_BYTES + b"</MPD>", alias_of) is None
    # A namespace declaration is no address, whatever its name.
    ns = b'<MPD><SegmentTemplate xmlns:media="https://ns.example/" media="seg.m4s"/></MPD>'
    assert dash_rewrite.rewrite(ns, alias_of) is None


def test_a_scheme_relative_address_on_the_real_addresss_scheme():
    got, alias_of = _taker()
    body = b'<MPD><BaseURL>//cdn.example/a/</BaseURL><SegmentURL media="//cdn2.example/s"/></MPD>'
    assert dash_rewrite.rewrite(body, alias_of, "http") is not None
    assert got == ["http://cdn.example/a/", "http://cdn2.example/s"]
    assert dash_rewrite.rewrite(body, alias_of) is None                    # no scheme known


def test_bounded_and_linear():
    import time
    _got, alias_of = _taker()
    reps = "".join(f'<SegmentURL media="https://cdn.example/s{i}.m4s"/>' for i in range(20000))
    body = f"<MPD><Period><AdaptationSet><Representation><SegmentList>{reps}" \
           "</SegmentList></Representation></AdaptationSet></Period></MPD>".encode()
    t = time.monotonic()
    out = dash_rewrite.rewrite(body, alias_of, "https")
    assert out is not None and out.count(b"stream.invalid") == 20000
    assert time.monotonic() - t < 5
    big = dash_rewrite.rewrite(body, lambda _u: "http://" + "t" * 600 + ".stream.invalid/x", "https")
    assert big is None                                                     # past OUT_MAX
