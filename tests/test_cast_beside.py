"""A film on a Chromecast as one plain MP4 with its subtitles beside it
(providers/cast_beside.py), and which subtitle a cast begins with
(providers/cast_choice.py)."""
import struct
import threading
import types
import urllib.error
import urllib.request

import pytest

from dopeiptv.providers import cast_beside as side
from dopeiptv.providers import cast_choice, cast_player
from dopeiptv.providers.cast_bridge import CastBridge, slot_name
from dopeiptv.providers.chromecast import ChromecastManager
from tests.stand_in_player import stand_in

player = pytest.fixture(stand_in)

SWE = {"index": 0, "number": 0, "lang": "swe", "codec": "subrip"}
ENG = {"index": 1, "number": 1, "lang": "eng", "codec": "subrip"}
MASTER = ('#EXTM3U\n#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="text",NAME="Svenska",LANGUAGE="swe",URI="text1.m3u8"\n'
          '#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="text",NAME="English",LANGUAGE="eng",URI="text2.m3u8"\n'
          '#EXT-X-STREAM-INF:BANDWIDTH=1,CODECS="hvc1.2.4.L150.90,mp4a.40.2"\nmain.m3u8\n')


def _track(number, scale):
    tkhd = side._box(b"tkhd", struct.pack(">IIII", 0, 0, 0, number), bytes(64))
    mdhd = side._box(b"mdhd", struct.pack(">IIII", 0, 0, 0, scale), bytes(8))
    return side._box(b"trak", tkhd, side._box(b"mdia", mdhd))


INIT = side._box(b"ftyp", b"iso6") + side._box(b"moov", _track(1, 1000), _track(2, 48000))


def _segment(begins, seconds=2):
    """A segment as the player writes one: 25 pictures a second of 40 units
    and sounds of 1024, each sample told apart by its bytes."""
    runs = []
    for track, scale, long in ((1, 1000, 40), (2, 48000, 1024)):
        rows = [(long, 5 + n % 3, 0) for n in range(seconds * scale // long)]
        body = b"".join(bytes([track * 100 + n % 50]) * row[1] for n, row in enumerate(rows))
        runs.append((track, begins * scale, rows, body))

    def moof(first):
        at, trafs = first, []
        for track, time, rows, body in runs:
            trafs.append(side._box(
                b"traf", side._box(b"tfhd", struct.pack(">II", 0x20000, track)),
                side._box(b"tfdt", struct.pack(">IQ", 1 << 24, time)),
                side._box(b"trun", struct.pack(">IIi", 0x701, len(rows), at),
                          b"".join(struct.pack(">III", *r) for r in rows))))
            at += len(body)
        return side._box(b"moof", side._box(b"mfhd", bytes(8)), *trafs)
    return moof(len(moof(0)) + 8) + side._box(b"mdat", *(r[3] for r in runs))


def _samples(data):
    """track -> [(its time, its bytes)] of everything in *data*."""
    out, at = {}, 0
    for run in side._runs(data):
        time, at = run.begins, run.at
        for row in run.rows:
            out.setdefault(run.track, []).append((time, data[at:at + row[run.size]]))
            time, at = time + row[run.long], at + row[run.size]
    return out


# -- one MP4 of the segments -------------------------------------------------------------

def test_every_sample_of_the_segments_is_in_the_film_and_it_begins_at_its_start():
    assert side.scales(INIT) == {1: 1000, 2: 48000}
    join, parts = side.Joiner(INIT), [_segment(600), _segment(602)]
    pieces = [p for part in parts for p in join.fragments(part)]
    assert len(pieces) == 8 and join.zero == 600.0         # half a second each
    # Each piece stands on its own: its offsets are its own bytes.
    got = {1: [], 2: []}
    for piece in pieces:
        for track, rows in _samples(piece).items():
            got[track] += rows
    raw = {t: _samples(parts[0])[t] + _samples(parts[1])[t] for t in (1, 2)}
    for track, scale in ((1, 1000), (2, 48000)):
        assert got[track] == [(time - 600 * scale, body) for time, body in raw[track]]
    # A reader that comes back is told the same time for the same picture.
    again = list(side.Joiner(INIT, 600.0).fragments(parts[1]))
    assert _samples(again[0])[1][0][0] == 2000


@pytest.mark.parametrize("data", [
    b"", b"\0\0\0\x08moof", b"\0\0\0\xffmoof", _segment(0)[:-9], _segment(0).replace(b"\0\2\0\0\0\0\0\1", b"\0\2\0\0\0\0\0\7", 1),
])
def test_a_segment_not_as_the_player_writes_one_is_a_valueerror(data):
    with pytest.raises(ValueError):
        list(side.Joiner(INIT).fragments(data))


# -- the text -------------------------------------------------------------------------------

def _vtt(*cues):
    return ("WEBVTT\n\n" + "".join(f"{side._stamp(a)} --> {side._stamp(b)}\n{t}\n\n" for a, b, t in cues)).encode()


def _texts(chosen=SWE):
    t = side.Texts(chosen)
    t.listed(MASTER)
    t.take("text1-00000.vtt", _vtt((1, 3, "hej"), (9, 11, "över gränsen")))
    t.take("text1-00001.vtt", _vtt((9, 11, "över gränsen"), (12, 14, "två\nrader")))
    t.take("text2-00000.vtt", _vtt((1, 3, "hello")))
    t.take("main-00000.m4s", b"no text")
    return t


def test_a_slot_answers_with_all_the_text_there_is_of_the_one_chosen():
    t = _texts()
    body = t.document(1).decode()
    assert body.count("över gränsen") == 1 and "två\nrader" in body and "hello" not in body
    assert body.startswith("WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nhej\n")
    t.choose(ENG)
    assert "hello" in t.document(2).decode() and "hej" not in t.document(2).decode()
    t.choose(None)
    assert t.document(3) == b"WEBVTT\n\n"


def test_the_next_slot_is_turned_on_before_the_text_ends_and_where_nobody_speaks():
    t = _texts()
    assert t.due(0)                                 # the first one
    t.known = 60.0
    assert t.turned() == 1 and not t.due(0)         # told, not read yet
    t.document(1)
    assert t.covered == 60.0 and not t.due(55)      # nothing newer to give
    t.known = 200.0
    assert not t.due(0.0) or t.covered - 0.0 <= 90
    t.take("text1-00002.vtt", _vtt((40, 44, "mitt i"), (58, 60, "sist")))
    assert not t.due(42) and t.due(46)              # between two of them
    assert t.due(58.5)                              # at the end of what it has, also then
    t.choose(ENG)
    assert t.due(42)                                # another language, at once
    t.choose(None)
    assert not t.due(42)
    t.choose(SWE)
    t.slot = side.SLOTS
    assert not t.due(58)


def test_a_tv_that_reads_every_slot_at_once_is_noticed():
    t = _texts()
    t.turned()
    t.document(1)
    assert not t.eager
    t.document(2)
    t.document(3)
    assert t.eager


def test_the_text_never_reaches_the_disk_and_old_segments_go(tmp_path):
    t, stopping = side.Texts(SWE), threading.Event()
    f = side.Joined(str(tmp_path), t)
    assert f.put(cast_player.MASTER, MASTER.encode(), stopping)
    assert f.put("text1-00000.vtt", _vtt((1, 2, "hej")), stopping)
    for n in range(12):
        f.put(f"main-{n:05d}.m4s", b"x", stopping)
    assert not list(tmp_path.glob("text*")) and b"hej" in t.document(1)
    assert [f.segment(n) for n in range(13)] == [b"x"] * 12 + [None]
    assert f.oldest == 11 - side.BEHIND and f.segment(0) is None


# -- the bridge ------------------------------------------------------------------------------

def _get(url):
    with urllib.request.urlopen(url, timeout=20) as r:
        return r.headers, r.read()


def _run(texts=True):
    def make(run):
        run.give("main-init.mp4", INIT)
        run.give(cast_player.MASTER, MASTER.encode())
        rows = ""
        for n in range(3):
            run.give(f"main-{n:05d}.m4s", _segment(2 * n))
            if texts:
                run.give(f"text1-{n:05d}.vtt", _vtt((2 * n, 2 * n + 1, f"rad {n}")))
            rows += f"#EXTINF:2.0,\nmain-{n:05d}.m4s\n"
            run.give("main.m3u8", ("#EXTM3U\n" + rows + ("#EXT-X-ENDLIST\n" if n == 2 else "")).encode())
    return make


def test_the_film_is_served_as_one_mp4_with_its_text_beside_it(player):
    player.make = [_run()]
    b = CastBridge()
    try:
        url = b.start("http://p/movie/u/pw/5.mkv", ["hevc"], newer=True, subs=SWE, beside=True)
        assert url.endswith("/stream.mp4") and not b.hls and b.picture is None
        headers, body = _get(url)
        run, = player.runs
        assert run.options["record-format"] == "hls"
        assert headers["Content-Type"] == "video/mp4" and body.startswith(INIT)
        pieces = _samples(body)
        assert len(pieces[1]) == 150 and pieces[1][0][0] == 0
        headers, text = _get(b.slot_url(1))
        assert headers["Content-Type"].startswith("text/vtt") and headers["Access-Control-Allow-Origin"] == "*"
        assert headers["Cache-Control"] == "no-store" and text.count(b"rad ") == 3
        base = url.rsplit("/", 1)[0]
        for bad in ("s0.vtt", slot_name(side.SLOTS + 1), "s01.vtt", "../s1.vtt", "main-init.mp4", "master.m3u8"):
            with pytest.raises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(f"{base}/{bad}", timeout=5)
            assert e.value.code == 404, bad
    finally:
        b.stop()
    assert b.texts is None


def test_a_channel_and_the_rewind_buffer_go_as_they_did(player):
    b = CastBridge()
    try:
        b.start("http://p/live/u/pw/5.ts", ["h264"], beside=True)
        assert b.texts is None
    finally:
        b.stop()


# -- the TV ----------------------------------------------------------------------------------

class _Media:
    def __init__(self):
        self.shown = []

    def show_tracks(self, ids):
        self.shown.append(ids)


def _manager(chosen=SWE):
    m, mc = ChromecastManager(), _Media()
    m.TEXT_WAIT = 0.0
    m.state, m.position_offset = "PLAYING/NONE", 0.0
    m.position = lambda: 0.0
    m.active = types.SimpleNamespace(media_controller=mc)
    texts = _texts(chosen)
    m.bridge = types.SimpleNamespace(texts=texts, picture=None, subs=chosen, source="http://p/film.mkv", slot_url=lambda n: f"http://x/s{n}.vtt")
    return m, mc, texts


def test_the_film_is_handed_over_with_its_first_subtitle_on():
    m, _mc, texts = _manager()
    more = m._beside()
    tracks = more["media_info"]["tracks"]
    assert more["active"] == [1] and texts.slot == 1 and len(tracks) == side.SLOTS
    assert tracks[4] == {"trackId": 5, "type": "TEXT", "subtype": "SUBTITLES", "trackContentId": "http://x/s5.vtt",
                         "trackContentType": "text/vtt", "language": "swe"}
    # The whole message to the TV is 64 KB at most, with a real address in it.
    import json
    assert len(json.dumps(tracks)) + side.SLOTS * 60 < 60_000
    assert _manager(None)[0]._beside()["active"] == []
    m.bridge.texts = None
    assert m._beside() == {}


def test_the_window_sends_the_film_again_when_its_subtitle_was_lost():
    import inspect
    from dopeiptv.ui.mw_cast import _CastMixin
    assert 'self._recast_with(ctx.get("audio"), ctx.get("subs"))' in inspect.getsource(_CastMixin._show_cast_position)


def test_another_subtitle_or_none_leaves_the_picture_playing():
    m, mc, texts = _manager()
    assert m.show_subtitle(ENG) and texts.chosen.lang == "eng" and texts.stale and m.bridge.subs is ENG
    assert m.show_subtitle(None) and mc.shown == [[]] and texts.chosen is None
    assert not m.show_subtitle({"index": 2, "codec": "hdmv_pgs_subtitle"})      # drawn in: another stream
    m.bridge.texts = None
    assert not m.show_subtitle(SWE)


@pytest.mark.parametrize("asked", [set(), {1, 2, 3, 4}], ids=["never read", "all at once"])
def test_a_tv_that_does_not_take_them_gets_them_another_way(asked):
    m, mc, texts = _manager()
    texts.turned()
    texts.asked = set(asked)
    m._keep_texts(mc, "TV", texts)
    assert m._not_beside == {"TV"} and m.lost_subtitle() and not m.lost_subtitle()


def test_a_film_whose_text_took_every_slot_goes_on_another_way():
    """Its last slot told all it knew, and there is more to say: the subtitle
    comes back with the film sent again - and the next film as ever."""
    m, mc, texts = _manager()
    texts.slot, texts.known = side.SLOTS, 60.0
    texts.document(side.SLOTS)
    assert not texts.spent(59.0)                    # nothing newer to show
    texts.known = 70.0
    assert not texts.spent(40.0) and texts.spent(58.0) and not texts.due(58.0)
    m.position = lambda: 58.0
    m._keep_texts(mc, "TV", texts)
    assert m._not_beside == {("TV", "http://p/film.mkv")} and m.lost_subtitle()
    texts.choose(None)
    assert not texts.spent(58.0)


def _slots_used(lead, hours=2.0, step=0.4):
    """A film whose provider keeps *lead* seconds ahead, a line of 2.5 s in
    every segment of 4: (slots, the minute the last was turned on or None),
    and that no line was due that the slot shown did not know."""
    t = side.Texts(SWE)
    t.listed(MASTER)
    at, made, out = 0.0, 0, None
    while at < hours * 3600 and out is None:
        while (made + 1) * 4 <= at + lead:
            t.take(f"text1-{made:05d}.vtt", _vtt((made * 4 + 0.5, made * 4 + 3, f"r{made}")))
            made += 1
            t.known = made * 4.0
        if t.due(at):
            t.document(t.turned())
        assert t.covered > at + 1.5, "turned on too late to be read"
        if t.slot >= side.SLOTS:
            out = at / 60
        at += step
    return t.slot, out


@pytest.mark.parametrize("lead, least", [(15, 30), (20, 45), (30, 65), (40, 85), (60, None), (120, None), (600, None)])
def test_the_slots_last_the_film_where_the_provider_is_ahead(lead, least):
    slots, out = _slots_used(lead)
    assert (out is None) if least is None else out is None or out >= least, (slots, out)


# -- which one a cast begins with -----------------------------------------------------------

class _Settings(dict):
    def value(self, key, default=None):
        return self.get(key, default)

    def setValue(self, key, value):
        self[key] = value


def _sub(lang, title="", codec="subrip", **more):
    return {"lang": lang, "title": title, "codec": codec, **more}


def test_a_cast_begins_with_the_persons_own_language():
    pick = cast_choice.subtitle
    tracks = [_sub("eng"), _sub("swe", "Forced"), _sub("swe", codec="hdmv_pgs_subtitle"), _sub("swe", "SDH"), _sub("sv", "Svenska")]
    assert pick(_Settings(), tracks) is None
    assert pick(_Settings(sub_lang="swe"), tracks) is tracks[4]
    assert pick(_Settings(sub_lang="swe"), tracks[:4]) is tracks[3]     # better than none
    assert pick(_Settings(sub_lang="fin", sub_lang2="eng"), tracks) is tracks[0]
    assert pick(_Settings(sub_lang="swe", sub_mode="off"), tracks) is None
    assert pick(_Settings(sub_lang="swe"), [_sub("swe", forced=True)]) is None


def test_the_language_picked_on_the_tv_is_the_next_casts():
    s, tracks = _Settings(sub_mode="off"), [_sub("eng"), _sub("swe")]
    cast_choice.remember(s, tracks[1])
    assert cast_choice.subtitle(s, tracks) is tracks[1]
    cast_choice.remember(s, _sub("und"))            # says nothing: what was known stands
    assert cast_choice.subtitle(s, tracks) is tracks[1]
    cast_choice.remember(s, None)
    assert cast_choice.subtitle(s, tracks) is None


def test_the_sound_is_changed_only_for_the_persons_own():
    tracks = [_sub("eng"), _sub("swe", described=True), _sub("swe")]
    assert cast_choice.sound(_Settings(), tracks) is None
    assert cast_choice.sound(_Settings(audio_lang="swe"), tracks) is tracks[2]
    assert cast_choice.sound(_Settings(audio_lang="eng"), tracks) is None
