"""Fuzzing XMLTV guides (tests/fuzz_util.py): the parse (plain and
gzipped), the index written beside it and read back, the capped download
and unpacking, several guides in one, the time stamps; the prolog check
every XML from outside takes (core/safe_xml.py) and the HTML taken out of
guide text (core/tagless.py). Guides made as a provider writes them, then
mutated as a tree and as bytes."""
from __future__ import annotations

import gzip
import random
import struct
import unicodedata
import xml.etree.ElementTree as ET
import zlib
from array import array

import pytest

from dopeiptv.core import safe_xml, tagless
from dopeiptv.providers import epg, epg_meta
from tests import fuzz_util as fz

VOCAB = ("tv", "channel", "programme", "display-name", "title", "sub-title", "desc", "icon", "url",
         "category", "episode-num", "date", "rating", "value", "credits", "actor", "new",
         "previously-shown", "premiere", "system", "xmltv_ns", "onscreen")
EPISODES = ('<sub-title>&lt;b&gt;Thin&lt;/b&gt;\nIce</sub-title>',
            '<episode-num system="xmltv_ns">1.4.0/1</episode-num>',
            '<episode-num system="xmltv_ns"> . 11 . </episode-num>',
            '<episode-num system="onscreen">S02E05</episode-num>',
            '<episode-num system="onscreen">2x05</episode-num>',
            '<episode-num system="xmltv_ns">99999.x.-1/0</episode-num>', "<new/>",
            "<previously-shown start=\"20250101\"/>", "<premiere>Yes</premiere>",
            "<category>Movie / Drama</category><category>Film</category>", "")
STAMPS = ("20260101120000 +0100", "20260101120000+0200", "20260101120000", "20260101120000 Z",
          "20260101120000 UTC", "2026010112", "", "99999999999999 +0000", "20261341256199 +9999",
          "20260101120000 +2400", "00000101000000 -1200", "20260101120000 +01:00", "abc", "1" * 40)
TEXTS = ("Rapport", "Nyheter &amp; väder", "<b>Matchen</b> börjar 15:00", "&lt;p&gt;x&lt;/p&gt;",
         "Line\nbreak", "", "  ", "&#xE9;t&#233;", "Ünïcödé 日本")


def guide(rng: random.Random) -> bytes:
    """An XMLTV guide of a few channels and programmes, its stamps and
    words of every kind a provider writes."""
    out = ['<?xml version="1.0" encoding="UTF-8"?>\n<tv generator-info-name="x">']
    ids = [rng.choice(("svt1.se", "SVT1.se ", "", "a" * 50, "x&amp;y", "ch1")) for _ in range(rng.randint(1, 4))]
    for cid in ids:
        out.append(f'<channel id="{cid}"><display-name>{rng.choice(TEXTS)}</display-name>'
                   f'<display-name lang="en">{rng.choice(TEXTS)}</display-name><icon src="http://l/x.png"/></channel>')
    base = 1_780_000_000
    for _ in range(rng.randint(0, 12)):
        start = base + rng.randrange(-86400 * 30, 86400 * 30)
        a = epg_stamp(rng, start)
        b = epg_stamp(rng, start + rng.choice((1800, 3600, -60, 0)))
        out.append(f'<programme start="{a}" stop="{b}" channel="{rng.choice(ids)}">'
                   f'<title lang="sv">{rng.choice(TEXTS)}</title><desc>{rng.choice(TEXTS)}</desc>'
                   f'<category>News</category>{rng.choice(EPISODES)}{rng.choice(EPISODES)}</programme>')
    out.append("</tv>")
    return "\n".join(out).encode("utf-8")


def epg_stamp(rng: random.Random, t: int) -> str:
    if rng.random() < 0.2:
        return rng.choice(STAMPS)
    import time as _t
    return _t.strftime("%Y%m%d%H%M%S", _t.gmtime(t)) + rng.choice((" +0000", "+0100", "", " Z"))


def make_guide(rng: random.Random) -> bytes:
    data = guide(rng)
    k = rng.random()
    if k < 0.75:
        data = fz.mutate_xml(rng, data, VOCAB)
    elif k < 0.9:
        data = fz.mutate_bytes(rng, data, tokens=("<", ">", "</programme>", "<programme ", "&", '"',
                                                  "<!DOCTYPE tv [", "<!ENTITY", "]>", "]]>"))
    if rng.random() < 0.15:
        data = gzip.compress(data, mtime=0)
        if rng.random() < 0.3:
            data = fz.mutate_bytes(rng, data, 2)
    return data


def _plain_and_sorted(by_id: dict) -> bool:
    for starts, stops, titles, descs in by_id.values():
        if not (len(starts) == len(stops) == len(titles) == len(descs)):
            return False
        if list(starts) != sorted(starts):
            return False
    return True


def test_fuzz_parse_xmltv():
    def target(data: bytes) -> tuple:
        by_id, by_name, meta = epg.parse_xmltv_full(data, 7)
        assert _plain_and_sorted(by_id)
        assert all(isinstance(k, str) and k == k.strip().lower() for k in by_id)
        assert all(k and k == epg.normalize_name(k) for k in by_name)
        # Each channel's facts line up with its programmes, and read back
        # within their bounds.
        for cid, facts in meta.items():
            assert len(facts) == len(by_id[cid][0])
            for f in facts:
                m = epg_meta.unpack(f)
                assert len(m.subtitle) <= epg_meta.SUBTITLE_MAX
                assert len(m.categories) <= epg_meta.CATEGORIES_MAX
                assert all(0 < len(c) <= epg_meta.CATEGORY_MAX for c in m.categories)
                assert m.episode is None or 1 <= m.episode <= epg_meta.NUMBER_MAX + 1
        # The index of what was read reads back as the same guide.
        assert epg.read_index_full(epg.index_blob(by_id, by_name, meta)) == (by_id, by_name, meta)
        return by_id, by_name
    def unpacked(data: bytes, out: tuple) -> str | None:
        # A gzipped guide is held to what it unpacks to (which is capped).
        if data[:2] == b"\x1f\x8b":
            try:
                data = epg.gunzip_gently(data, 1 << 24)
            except (zlib.error, epg.GuideTooLarge):
                pass
        return fz.bounded(4, 5000)(data, out)
    named = (b'<tv><programme channel="c" start="20990101000000 +0000" stop="20990101010000 +0000">'
             b'<title>Show</title><sub-title>&lt;b&gt;Thin&lt;/b&gt; Ice</sub-title></programme></tv>')
    fz.fuzz("xmltv", target, make_guide, allowed=(ValueError, ET.ParseError),
            seeds=[named, *(guide(random.Random(i)) for i in range(5))], check=unpacked)


def test_fuzz_index_blob():
    """A damaged index is None - parse the guide again - whatever its bytes
    say, quickly: never an exception, never memory its header asks for."""
    by_id, by_name, meta = epg.parse_xmltv_full(guide(random.Random(7)), 400)
    blobs = [epg.index_blob(by_id, by_name, meta), epg.index_blob({}, {}),
             zlib.decompress(epg.index_blob(by_id, by_name, meta), 31)]

    def make(rng: random.Random) -> bytes:
        data = rng.choice(blobs)
        if rng.random() < 0.5 and data[:2] == b"\x1f\x8b":
            data = gzip.compress(fz.mutate_bytes(rng, zlib.decompress(data, 31)), mtime=0)
        else:
            data = fz.mutate_bytes(rng, data)
        return data

    def target(data: bytes) -> object:
        got = epg.read_index_full(data)
        assert got is None or (isinstance(got, tuple) and len(got) == 3)
        if got is not None:
            for cid, facts in got[2].items():
                assert len(facts) == len(got[0][cid][0])
                for f in facts:
                    assert isinstance(epg_meta.unpack(f), epg_meta.Meta)
        return got
    fz.fuzz("xmltv-index", target, make, seeds=blobs)


def test_fuzz_programme_facts():
    """A programme's facts from any text: an episode-num of any shape, a
    category of any length, a packed text of any bytes - each read within
    its bounds or as nothing, never an exception."""
    nums = ("1.4.0/1", " . 11 . ", "2/5.10/22.", "S02E05", "Season 2 Episode 5", "2x05", "E12",
            "Ep. 3", "1.2.3.4", "")

    def episode(text: str) -> tuple:
        got = epg_meta.episode_ns(text), epg_meta.episode_onscreen(text)
        for n in (*got[0], *got[1]):
            assert n is None or 0 <= n <= epg_meta.NUMBER_MAX + 1
        return got
    fz.fuzz("episode-num", episode, lambda rng: fz.mutate_text(rng, rng.choice(nums), tokens=(
        ".", "/", "S", "E", "x", " ", "0", "9" * 5, "Season", "Episode")), seeds=nums)

    def category(text: str) -> str:
        out = epg_meta.clean_category(text)
        assert len(out) <= epg_meta.CATEGORY_MAX and "\n" not in out
        return out
    fz.fuzz("xmltv-category", category, lambda rng: fz.mutate_text(rng, rng.choice(TEXTS)))
    def subtitle(text: str) -> str:
        out = epg_meta.clean_subtitle(text, "Programme")
        assert len(out) <= epg_meta.SUBTITLE_MAX
        assert all(not unicodedata.category(c).startswith("C") for c in out)
        assert out == " ".join(out.split())
        return out
    names = (*TEXTS, "Thin Ice", "PRO Gramme", "\x1f\x1e\u202e" * 80)
    fz.fuzz("xmltv-subtitle", subtitle, lambda rng: fz.mutate_text(rng, rng.choice(names)), seeds=names)
    packed = (epg_meta.pack(("Sport", "News"), 2, 5, 1, 2, True, False, True), epg_meta.pack(("Film",)),
              epg_meta.pack((), None, 7, subtitle="Thin Ice"), "")

    def unpack(text: str) -> object:
        epg_meta.unpack.cache_clear()
        got = epg_meta.unpack(text)
        assert isinstance(got, epg_meta.Meta)
        assert isinstance(epg_meta.entry_fields(text), dict)
        return got
    fz.fuzz("xmltv-facts", unpack, lambda rng: fz.mutate_text(rng, rng.choice(packed), tokens=(
        "\x1e", "\x1f", ":", "n", "r", "p", "9" * 6)), seeds=packed)


@pytest.mark.parametrize("piece", ["S" * 3, "Season ", "1x", "E ", " . ", "/"])
def test_an_episode_num_takes_linear_time(piece):
    fz.linear(lambda t: (epg_meta.episode_ns(t), epg_meta.episode_onscreen(t)),
              lambda n: piece * n, 3000)


class _Tables:
    def __init__(self, by_id: dict, by_name: dict) -> None:
        self._t = (by_id, by_name)

    def tables(self) -> tuple:
        return self._t


def test_fuzz_guide_texts(tmp_path):
    """A guide's texts on disk (providers/epg_texts.py) whatever their bytes:
    no texts (None), or a table whose every channel's block is read as its
    programmes or refused (ValueError) - never another exception, never the
    memory a header or a block asks for."""
    from dopeiptv.providers import epg_texts
    path = str(tmp_path / "g.texts")
    seeds = []
    for k in (7, 8):
        by_id, by_name = epg.parse_xmltv(guide(random.Random(k)), 400)
        epg_texts.write(_Tables(by_id, by_name), path, (1, 2), 1_700_000_000, 1_900_000_000,
                        24, 1000)
        seeds.append(open(path, "rb").read())
    epg_texts.write(_Tables({}, {}), path, (1, 2), 0, 1, 24, 1000)
    seeds.append(open(path, "rb").read())

    def target(data: bytes) -> object:
        with open(path, "wb") as f:
            f.write(data)
        got = epg_texts.read(path, (1, 2))
        if got is None:
            return None
        # Every name is of a channel of the table; each channel's block read once.
        assert all(c in got._ids for c in got._names.values())
        out = []
        for cid in got._ids:
            try:
                sched = got.schedule({"epg_channel_id": cid})
            except ValueError:
                continue
            assert sched is None or len(sched[0]) == len(sched[1]) == len(sched[2]) == len(sched[3])
            out.append(sched)
        return out

    def make(rng: random.Random) -> bytes:
        data = rng.choice(seeds)
        if rng.random() < 0.3:
            return fz.mutate_bytes(rng, data, others=seeds)
        # Past zlib: a block's or the table's own bytes changed, packed again
        # and laid out as the file is - or the header's numbers.
        head = list(epg_texts._HEAD.unpack(data[:epg_texts._HEAD.size]))
        at, length, channels = head[-2], head[-1], head[7]
        table = zlib.decompress(data[at:at + length])
        offsets = array("Q", table[:8 * channels])
        lengths = array("I", table[8 * channels:12 * channels])
        blocks = [data[o:o + n] for o, n in zip(offsets, lengths, strict=True)]
        k = rng.random()
        if k < 0.45 and any(blocks):
            i = rng.choice([i for i, b in enumerate(blocks) if b])
            blocks[i] = zlib.compress(fz.mutate_bytes(rng, zlib.decompress(blocks[i])))
        elif k < 0.85:
            table = fz.mutate_bytes(rng, table)
        else:
            j = rng.choice((6, 7, 8))
            head[j] = rng.choice((0, 1, head[j] + 1, max(0, head[j] - 1), 2 ** 31, 2 ** 32 - 1))
        pos, out = epg_texts._HEAD.size, []
        for i, b in enumerate(blocks):
            if i < len(offsets) and k < 0.45:
                offsets[i], lengths[i] = (pos if b else 0), len(b)
            out.append(b)
            pos += len(b)
        if k < 0.45:
            table = offsets.tobytes() + lengths.tobytes() + table[12 * channels:]
        packed = zlib.compress(table)
        head[-2], head[-1] = pos, len(packed)
        try:
            front = epg_texts._HEAD.pack(*head)
        except struct.error:
            front = data[:epg_texts._HEAD.size]
        return front + b"".join(out) + packed
    # No more than zlib itself unpacks from so many bytes (about 1032 to 1).
    fz.fuzz("guide-texts", target, make, seeds=seeds, check=fz.bounded(1100, 100_000))


def test_fuzz_gunzip_gently():
    parts = [gzip.compress(b"<tv>" + b"x" * 5000 + b"</tv>", mtime=0), gzip.compress(b"a", mtime=0) * 3,
             gzip.compress(b"\x00" * 300_000, mtime=0), gzip.compress(b"", mtime=0) * 200 + b"\0" * 9]

    def target(data: bytes) -> bytes:
        out = epg.gunzip_gently(data, limit=200_000)
        assert len(out) <= 200_000
        return out
    fz.fuzz("gunzip", target, lambda rng: fz.mutate_bytes(rng, rng.choice(parts), others=parts),
            allowed=(zlib.error, epg.GuideTooLarge), seeds=parts)


@pytest.mark.parametrize("held", [b"", b"x"])
def test_a_guide_of_many_gzip_members_takes_linear_time(tmp_path, held):
    """What zlib hands back at a member's end was joined with the whole rest
    of the file: a few MB of small members held the guide for minutes."""
    from dopeiptv.services import share
    member = gzip.compress(held, mtime=0)
    path = tmp_path / "g.gz"

    def shared(data: bytes) -> None:
        path.write_bytes(data)
        assert b"".join(share.plain_chunks(str(path))) == held * (len(data) // len(member))
    for run in (epg.gunzip_gently, epg.whole_guide, shared):
        fz.linear(run, lambda n: member * n, 4000)


class _Answer:
    def __init__(self, headers: dict, chunks: list[bytes]) -> None:
        self.headers, self._chunks, self.closed = headers, chunks, False

    def iter_content(self, size: int):
        yield from self._chunks

    def close(self) -> None:
        self.closed = True


def test_fuzz_read_capped():
    def make(rng: random.Random) -> _Answer:
        said = rng.choice(fz.ODD_TEXT + (None, 0, -1, 10, 2 ** 70, "1000", " 99 ", 99.5))
        chunks = [b"x" * rng.choice((0, 1, 100, 5000)) for _ in range(rng.randint(0, 30))]
        return _Answer({"content-length": said} if rng.random() < 0.8 else {}, chunks)

    def target(r: _Answer) -> bytes:
        got = epg.read_capped(r, None, limit=20_000)
        assert len(got) <= 20_000
        return got
    fz.fuzz("read-capped", target, make, allowed=(epg.GuideTooLarge,))


def test_fuzz_guide_bodies_and_addresses():
    def make(rng: random.Random) -> str:
        base = rng.choice(("http://a/g.xml, http://b/g.xml.gz", "http://a/x?y=1,2 https://b/", "",
                           "http://a\nhttp://b|https://c;https://d"))
        return fz.mutate_text(rng, base, tokens=(",", " ", ";", "|", "\n", "http://", "https://"))

    def target(text: str) -> list:
        got = epg.split_guide_urls(text)
        assert all(u and u == u.strip() for u in got)
        return got
    fz.fuzz("guide-urls", target, make)

    def body(data: bytes) -> bytes:
        out = epg._tv_body(data)
        assert len(out) <= len(data)
        return out
    fz.fuzz("tv-body", body, make_guide, allowed=(ValueError,))

    def stamp(s: str) -> object:
        got = epg.parse_xmltv_time(s)
        assert got is None or got.tzinfo is not None
        return got
    fz.fuzz("xmltv-time", stamp, lambda rng: fz.mutate_text(rng, rng.choice(STAMPS), 2), seeds=STAMPS)
    fz.fuzz("normalize-name", epg.normalize_name, lambda rng: fz.mutate_text(rng, rng.choice(TEXTS)))


# -- core/safe_xml.py -----------------------------------------------------------------

PROLOGS = ('<?xml version="1.0"?><!DOCTYPE tv SYSTEM "xmltv.dtd"><tv/>',
           '<!DOCTYPE a [<!ENTITY e "x">]><a>&e;</a>',
           '<!DOCTYPE a [<!ATTLIST a b CDATA "]>">]><a/>',
           '<!-- c --><?pi x?><a b="1">t</a>',
           '<?xml version="1.0" encoding="UTF-16"?><a/>')


def make_document(rng: random.Random) -> bytes:
    text = fz.mutate_text(rng, rng.choice(PROLOGS), tokens=("<!DOCTYPE", "<!ENTITY", "[", "]", ">", "<!--",
                                                             "-->", "<?", "?>", '"', "'", "%", "SYSTEM"))
    return fz.odd_encoding(rng, text) if rng.random() < 0.4 else fz.decoded(text).encode("utf-8")


def test_fuzz_refuse_dtd_in_slices():
    """The prolog check fed a document in slices says what it says of the
    whole - a DTD split over two slices is still a DTD - and raises
    nothing but ValueError."""
    def verdict(data: bytes, step: int) -> bool:
        p = safe_xml.Prolog("x")
        try:
            for i in range(0, len(data), step):
                p.feed(data[i:i + step])
            p.feed(b"", True)
        except ValueError:
            return False
        return True

    def target(arg: tuple[bytes, int]) -> bool:
        data, step = arg
        whole = verdict(data, max(1, len(data)))
        assert verdict(data, step) == whole, "sliced and whole disagree"
        return whole
    def make(rng: random.Random) -> tuple[bytes, int]:
        data = make_document(rng)
        # A slice a byte long for a short document; a long one in slices
        # as long as a network's (the time is the fuzzer's, not the check's).
        return data, max(rng.choice((1, 2, 3, 7, 64)), len(data) // 1024)
    fz.fuzz("prolog", target, make)


def test_fuzz_safe_fromstring_and_drop_dtd():
    def parse(data: bytes) -> object:
        return safe_xml.fromstring(data)
    fz.fuzz("safe-fromstring", parse, make_document, allowed=(ValueError, ET.ParseError))

    def drop(text: str) -> str:
        out = safe_xml.drop_dtd(text)
        assert len(out) <= len(text)
        return out
    fz.fuzz("drop-dtd", drop, lambda rng: fz.decoded(make_document(rng).decode("utf-8", "replace")))


@pytest.mark.parametrize("piece", ['<!DOCTYPE a [<!-- ', "<!DOCTYPE a [ '", '<!DOCTYPE a [ <?',
                                   "<!DOCTYPE a [" + "]" * 3, "<!DOCTYPE a " + '"x" ' * 3])
def test_drop_dtd_takes_linear_time(piece):
    fz.linear(safe_xml.drop_dtd, lambda n: piece * n + "<a/>", 2000)


# -- core/tagless.py ------------------------------------------------------------------

HTML = ("Matchen börjar: <span class=\"t\">15:00</span>.<br/>Sen <b>nyheter</b>",
        "&lt;p&gt;dubbel&lt;/p&gt; &amp;amp; &#65;&#x42; &#0; &#x7f; &not &notin;",
        "<Untitled> a < b > c <!-- kommentar --> <script>x</script>", "plain")


def test_fuzz_tagless_plain():
    def target(text: str) -> str:
        out = tagless.plain(text)
        assert isinstance(out, str)
        made = {c for c in out if (ord(c) < 32 and c not in "\t\n") or 0x7F <= ord(c) < 0xA0} - set(text)
        assert not made, f"a control character made from an entity: {made!r}"
        return out
    # A description of 200 KB at most: longer is the fuzzer's time (the
    # time a text takes grows with it - test_tagless_takes_linear_time).
    fz.fuzz("tagless", target, lambda rng: fz.mutate_text(rng, rng.choice(HTML), tokens=(
        "<", ">", "</", "&", ";", "#", "#x", "<br>", "<p ", "<!--", "-->", "div", "span", "&lt;", "&gt;"))[:200_000],
        check=fz.bounded(2, 100))


@pytest.mark.parametrize("piece", ["<a ", "<span", "</p", "<!--", "&#", "&lt;b ", "<b>&lt;", "&amp;lt;"])
def test_tagless_takes_linear_time(piece):
    fz.linear(tagless.plain, lambda n: piece * n, 3000)


def test_a_guide_of_many_programmes_takes_linear_time():
    def make(n: int) -> bytes:
        rows = "".join(f'<programme start="2030010{1 + i % 8}120000 +0000" stop="20300109120000 +0000" '
                       f'channel="c{i % 50}"><title>T{i % 7}</title><desc>&lt;b&gt;d{i}&lt;/b&gt;</desc></programme>'
                       for i in range(n))
        return f"<tv>{rows}</tv>".encode()
    fz.linear(lambda d: epg.parse_xmltv(d, 7), make, 400)
