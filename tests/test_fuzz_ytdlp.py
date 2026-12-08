"""Fuzzing what yt-dlp hands the app where the libmpv has no ytdl hook
(core/ytdlp.resolve, tests/fuzz_util.py): its ``-J`` answer - one stream, a
picture and its sound picked apart (``requested_formats``), a live HLS -
read as from outside (``read_answer``), what it says on stderr as the log
and the person get it (``_warnings``, ``_last_error``), and a value as the
player's per-file options take it whole (media/embedded._option_value).
read_answer raises YtdlpError alone; the rest nothing."""
from __future__ import annotations

import random

import pytest

from dopeiptv.core import ytdlp
from dopeiptv.core.playlist_extras import HEADERS_MAX
from tests import fuzz_util as fz

PICTURE = "https://rr3---sn-a.googlevideo.example/videoplayback?expire=1&itag=137&sig=AbC,d=e"
SOUND = "https://rr3---sn-a.googlevideo.example/videoplayback?expire=1&itag=140&sig=FgH"
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Gecko/20100101 Firefox/140.0",
           "Accept": "text/html,application/xhtml+xml", "Accept-Language": "en-us,en;q=0.5",
           "Sec-Fetch-Mode": "navigate"}
SPLIT = {"id": "LW6dpj1uCK8", "title": "A clip", "uploader": "Someone", "is_live": False,
         "format_id": "137+140", "vcodec": "avc1.640028", "acodec": "mp4a.40.2",
         "requested_formats": [
             {"format_id": "137", "url": PICTURE, "vcodec": "avc1.640028", "acodec": "none",
              "height": 1080, "protocol": "https", "http_headers": HEADERS},
             {"format_id": "140", "url": SOUND, "vcodec": "none", "acodec": "mp4a.40.2",
              "protocol": "https", "http_headers": HEADERS}]}
COMBINED = {"id": "x", "title": "Old clip", "channel": "Channel", "format_id": "18",
            "url": PICTURE, "vcodec": "avc1.42001E", "acodec": "mp4a.40.2", "height": 360,
            "http_headers": HEADERS}
LIVE = {"id": "y", "title": "Live now", "is_live": True, "format_id": "301",
        "url": "https://manifest.googlevideo.example/api/manifest/hls_playlist/id/y/index.m3u8",
        "protocol": "m3u8_native", "http_headers": {"User-Agent": "UA"}}
SAMPLES = (SPLIT, COMBINED, LIVE)

STDERR = (
    "WARNING: [youtube] No supported JavaScript runtime could be found. YouTube extraction without"
    " a JS runtime has been deprecated, and some formats may be missing.\n"
    f"WARNING: [youtube] LW6dpj1uCK8: Some web client https formats have been skipped: {PICTURE}\n"
    "ERROR: [youtube] LW6dpj1uCK8: Requested format is not available. Use --list-formats for a"
    " list of available formats\n")
TOKENS = ("WARNING:", "ERROR:", "\n", "\r", "https://", "http://", "://", "?", "&", "sig=", "@",
          "JavaScript runtime", "JS runtime", "googlevideo.example", " ", ":")


def _held(info: dict) -> None:
    assert set(info) == {"url", "audio", "title", "live", "headers"}
    for key in ("url", "audio"):
        value = info[key]
        assert isinstance(value, str) and len(value) <= ytdlp.ADDRESS_MAX
        if value or key == "url":
            assert value.split("://", 1)[0].lower() in ("http", "https"), value[:80]
            assert value.isascii() and value.isprintable() and " " not in value
    assert info["audio"] != info["url"] or not info["audio"]
    assert isinstance(info["title"], str) and len(info["title"]) <= 200
    assert isinstance(info["live"], bool)
    headers = info["headers"]
    assert isinstance(headers, dict) and len(headers) <= HEADERS_MAX
    for name, value in headers.items():
        assert isinstance(name, str) and isinstance(value, str)
        assert "\r" not in value and "\n" not in value and "\r" not in name and "\n" not in name


def test_fuzz_the_answer():
    def make(rng: random.Random) -> bytes:
        return fz.json_body(rng, rng.choice(SAMPLES))

    def target(data: bytes) -> dict:
        info = ytdlp.read_answer(data)
        _held(info)
        return info
    fz.fuzz("ytdlp_answer", target, make, allowed=(ytdlp.YtdlpError,), check=fz.bounded(),
            seeds=[fz.to_json(s).encode() for s in SAMPLES])


def test_fuzz_what_it_says():
    def make(rng: random.Random) -> str:
        return fz.mutate_text(rng, STDERR, tokens=TOKENS)

    def target(text: str) -> tuple:
        warned = ytdlp._warnings(text)
        why = ytdlp._last_error(text)
        assert len(warned) <= ytdlp.WARNINGS_KEPT and all(len(w) <= 300 for w in warned)
        assert isinstance(why, str) and len(why) <= 300
        # The address in the seed's warning, where it is still one, never
        # comes through past its host.
        if text.count("sig=AbC") == text.count(PICTURE):
            assert all("sig=AbC" not in w for w in warned) and "sig=AbC" not in why
        return warned, why
    fz.fuzz("ytdlp_said", target, make, check=fz.bounded(), seeds=[STDERR, "", "WARNING:", "ERROR:"])


def test_reading_it_grows_with_it_alone():
    def answer(n: int) -> str:
        info = dict(SPLIT, title="word " * n,
                    http_headers={f"X-{i}": "v" * 20 for i in range(n)})
        return fz.to_json(info)
    fz.linear(ytdlp.read_answer, answer, 2000)

    def said(n: int) -> str:
        return "".join(f"WARNING: number {i} at {PICTURE}\n" for i in range(n)) + "ERROR: no\n"
    fz.linear(ytdlp._warnings, said, 2000)
    fz.linear(ytdlp._last_error, said, 2000)


def test_fuzz_a_value_as_the_players_options_take_it():
    """What goes into loadfile's list of options is the value whole: as it
    is when nothing in it is the list's own, else quoted by its length in
    bytes - read back exactly as mpv reads it."""
    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.media.embedded import _option_value

    def make(rng: random.Random) -> str:
        return fz.mutate_text(rng, rng.choice((SOUND, HEADERS["User-Agent"], "", "0", "inf")),
                              tokens=(",", "=", "%", ":", " ", "\n", '"', "'", "[", "]", "é"))

    def target(text: str) -> str:
        got = _option_value(text)
        if got == text:
            assert not any(c in text for c in ',=%"\'[] \n\\')
            return got
        head, _, rest = got[1:].partition("%")
        assert got[0] == "%" and head.isdigit()
        raw = rest.encode("utf-8", "surrogatepass")
        assert raw[:int(head)].decode("utf-8", "surrogatepass") == text == rest
        return got
    fz.fuzz("mpv_option_value", target, make, check=fz.bounded())
