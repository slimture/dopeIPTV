"""One bad control byte in a description does not discard the entire guide."""
from __future__ import annotations

import gzip
import xml.etree.ElementTree as ET
from xml.parsers.expat import ExpatError

import pytest

from dopeiptv.providers import epg

_OLD = (b'<programme channel="c" start="20000101000000 +0000" stop="20000101010000 +0000">'
        b'<title>Old</title><desc>Bad\x08description</desc></programme>')
_CURRENT = (b'<programme channel="c" start="20990101000000 +0000" stop="20990101010000 +0000">'
            b'<title>News</title><desc>Fresh</desc><category>News</category></programme>')
_CHANNEL = b'<channel id="c"><display-name>News</display-name></channel>'
_GUIDE = b"<tv>" + _CHANNEL + _OLD + _CURRENT + b"</tv>"


@pytest.mark.parametrize("pack", [bytes, gzip.compress])
def test_one_control_in_an_expired_description_does_not_hide_later_programmes(pack):
    actual = epg.parse_xmltv_full(pack(_GUIDE), 1)
    assert actual == epg.parse_xmltv_full(_GUIDE.replace(_OLD, b""), 1)
    by_id, by_name, facts = actual
    assert by_id["c"][2:] == (("News",), ("Fresh",))
    assert by_name == {"news": "c"} and facts["c"]


def test_xml_whitespace_and_unicode_survive_every_forbidden_single_byte():
    bad = bytes(i for i in range(32) if i not in (9, 10, 13))
    desc = "Å\tЖ\r\n日\n🎥".encode() + bad + b"End"
    raw = _GUIDE.replace(b"Fresh", b"<![CDATA[" + desc + b"]]>")
    schedules, _ = epg.parse_xmltv(raw, 1)
    assert schedules["c"][3] == ("Å\tЖ\n日\n🎥" + " " * len(bad) + "End",)


def test_less_than_and_controls_in_cdata_are_only_text_across_reads():
    text = b"1 < 2\x08 today" + b"x" * 65536 + b"<tag\x08> <![CDATA[ \x08"
    raw = _GUIDE.replace(b"Fresh", b"<![CDATA[" + text + b"]]>")
    schedules, _ = epg.parse_xmltv(raw, 1)
    assert schedules["c"][3][0].startswith("1 < 2  today")
    assert schedules == epg.parse_xmltv(raw.replace(b"\x08", b" "), 1)[0]


@pytest.mark.parametrize("fragment", [
    b"<![CDATA[1 < 2\x08]]><name\x08/>", b"<!-- <![CDATA[ --><name\x08/>",
    b"<?note <![CDATA[ ?><name\x08/>", b"<?note x > y\x08 ?>",
])
def test_literal_regions_cannot_hide_a_control_in_markup(fragment):
    with pytest.raises(ET.ParseError):
        epg.parse_xmltv(_GUIDE.replace(b"Fresh", fragment + b"<![CDATA[end]]>"), 1)


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-16-be"])
@pytest.mark.parametrize("pack", [bytes, gzip.compress])
def test_local_utf16_guide_keeps_the_original_bytes_and_encoding(tmp_path, encoding, pack):
    text = _GUIDE.replace(_OLD, b"").decode().replace("Fresh", "Ĉ Ā Å 🎥")
    data = text.encode(encoding)
    path = tmp_path / "guide.xml"
    path.write_bytes(pack(data))
    guide = epg.XmltvGuide(None, local_file=str(path))
    assert guide._download_own() == data
    assert guide.ensure_loaded() and guide._by_id["c"][3] == ("Ĉ Ā Å 🎥",)
    combined = epg.XmltvGuide(None, local_file=str(path), extra=lambda _: b"<tv></tv>")
    assert combined.ensure_loaded() and combined._by_id["c"][3] == ("Ĉ Ā Å 🎥",)
    path.write_bytes(pack(text.removesuffix("</tv>").encode(encoding)))
    with pytest.raises(ValueError, match="complete XMLTV"):
        guide._download_own()
    path.write_bytes(pack(('<!DOCTYPE tv [<!ENTITY x "no">]>' + text).encode(encoding)))
    with pytest.raises(ValueError, match="DTD"):
        epg.parse_xmltv(guide._download_own(), 1)
    with pytest.raises(ValueError, match="DTD"):
        combined._download()


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-be", "utf-16-le", "utf-32", "utf-32-be", "utf-32-le"])
def test_wide_xml_code_units_are_untouched(encoding):
    text = _GUIDE.replace(_OLD, b"").decode().replace("Fresh", "Ĉ Ā Å 🎥")
    data = text.encode(encoding)
    assert epg._GuideInput(data).read() == data
    # Expat does not always support UTF-32. Do not mask an encoding error.
    try:
        ET.fromstring(data)
    except ET.ParseError:
        with pytest.raises(ET.ParseError):
            epg.parse_xmltv(data, 1)
    else:
        assert epg.parse_xmltv(data, 1) == epg.parse_xmltv(text.encode(), 1)


@pytest.mark.parametrize("bad", [
    b"\xff", b"\xc3\x08\xa5", b"</title>", b"<broken>", b"&broken;", b"&#8;",
])
def test_other_xml_or_encoding_errors_still_fail(bad):
    with pytest.raises(ET.ParseError):
        epg.parse_xmltv(_GUIDE.replace(b"Fresh", bad), 1)


@pytest.mark.parametrize("bad", [
    b"<tv\x08>", b'<tv id="a>b"\x00name="c">', b'<tv id="a\x0cb">',
    b'<?xml version="1.0"\x08encoding="UTF-8"?><tv>', b"<tv " + b" " * 65536 + b"\x08>",
])
def test_a_control_cannot_fix_markup_or_change_an_identifier(bad):
    with pytest.raises(ET.ParseError):
        epg.parse_xmltv(_GUIDE.replace(b"<tv>", bad), 1)


def test_control_in_a_long_prolog_cannot_hide_a_dtd():
    prolog = (b"<!--" + b"x" * 80000 + b"\x08-->"
              b'<!DOCTYPE tv [<!ENTITY x "no">]>')
    with pytest.raises(ValueError, match="DTD"):
        epg.parse_xmltv(gzip.compress(prolog + _GUIDE.replace(b"Fresh", b"&x;")), 1)


@pytest.mark.parametrize("worker", [False, True])
def test_control_survives_raw_cache_roundtrip_and_rebuilding_index(tmp_path, monkeypatch, worker):
    path = tmp_path / "guide.xml"
    guide = epg.XmltvGuide(None, cache_path=str(path))
    guide.PARSE_ELSEWHERE = worker
    guide.PARSE_HERE_MAX = 0
    if worker:
        monkeypatch.setattr(guide, "_parse", lambda *_: pytest.fail("worker fell back to in-process parse"))
    guide._parse_and_index(gzip.compress(_GUIDE), keep=True)
    assert gzip.decompress(path.read_bytes()) == _GUIDE
    assert guide._by_id["c"][2] == ("News",)
    cached = epg.XmltvGuide(None, cache_path=str(path))
    assert cached._load_index()
    assert cached._by_id == guide._by_id and cached._meta == guide._meta
    cached._index_path().unlink()
    rebuilt = epg.XmltvGuide(None, cache_path=str(path))
    assert rebuilt.load_cached()
    assert rebuilt._by_id == guide._by_id and rebuilt._meta == guide._meta


def _one(channel: str, title: str, head: str = '<?xml version="1.0" encoding="UTF-8"?>') -> str:
    return (f'{head}<tv><channel id="{channel}"><display-name>{channel}</display-name></channel>'
            f'<programme start="20990101100000 +0000" stop="20990101110000 +0000" channel="{channel}">'
            f'<title>{title}</title></programme></tv>')


@pytest.mark.parametrize("encoding", ["iso-8859-1", "windows-1252", "utf-8", "utf-16"])
def test_guides_in_other_encodings_are_joined(encoding):
    other = _one("b", "Kväll", f'<?xml version="1.0" encoding="{encoding}"?>').encode(encoding)
    guides = {"http://g/a": _one("a", "Å").encode(), "http://g/b": other}
    guide = epg.XmltvGuide(None, "http://g/a, http://g/b")
    guide._get = lambda url, **kw: _Answer(guides[url])
    by_id, _names = epg.parse_xmltv(guide._download(), 1)
    assert {c: s[2] for c, s in by_id.items()} == {"a": ("Å",), "b": ("Kväll",)}
    # Beside an added guide (Schedules Direct's) the same.
    added = epg.XmltvGuide(None, "http://g/b", extra=lambda _p: guides["http://g/a"])
    added._get = guide._get
    by_id, _names = epg.parse_xmltv(added._download(), 1)
    assert {c: s[2] for c, s in by_id.items()} == {"a": ("Å",), "b": ("Kväll",)}


@pytest.mark.parametrize("bad", [
    _one("b", "x")[:-30].encode(), _one("b", "a < b & c").encode(), b"<html>busy</html>",
    ('<!DOCTYPE tv [<!ENTITY x "no">]>' + _one("b", "x", "")).encode(),
    _one("b", "x", '<?xml version="1.0" encoding="punycode"?>').encode()])
def test_a_guide_no_parser_reads_does_not_take_the_others_with_it(bad, tmp_path):
    guides = {"http://g/a": _one("a", "Good").encode(), "http://g/b": bad}
    guide = epg.XmltvGuide(None, "http://g/a, http://g/b")
    guide._get = lambda url, **kw: _Answer(guides[url])
    assert list(epg.parse_xmltv(guide._download(), 1)[0]) == ["a"]
    good, broken = guides["http://g/a"], guides["http://g/b"]
    # The added one broken: the source's own. The source's own broken: the
    # added alone - never over a copy that is kept.
    own = epg.XmltvGuide(None, "http://g/a", extra=lambda _p: broken)
    own._get = guide._get
    assert own._download() == good
    copy = tmp_path / "g.xml"
    added = epg.XmltvGuide(None, "http://g/b", extra=lambda _p: good, cache_path=str(copy))
    added._get = guide._get
    assert added._download() == good
    copy.write_bytes(b"kept")
    with pytest.raises((ValueError, SyntaxError, ExpatError)):
        added._download()


class _Answer:
    status_code = 200

    def __init__(self, body: bytes) -> None:
        self.body, self.headers = body, {"content-length": str(len(body))}

    def raise_for_status(self) -> None:
        pass

    def iter_content(self, size: int):
        yield self.body
