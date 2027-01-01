"""A web page yt-dlp opens in the app itself, where the libmpv has no ytdl
hook (core/ytdlp.resolve; ui/mw_webstreams._play_web): YouTube mostly
offers a picture and its sound apart now, so the format asked for takes
them apart when there is no one stream; the answer's picture and sound
addresses read as from outside, the sound played as a track of that file
alone with the headers yt-dlp named (media/embedded.web_file_options; the
player's own record in tests/test_play_ops.py), offline mode's door
judging the sound with the picture, neither address ever in the log, and
yt-dlp's warnings - once thrown away - in the log scrubbed when a page
fails, never in what the person is told, with one plain sentence more when
yt-dlp said it has no JavaScript runtime."""
from __future__ import annotations

import json
import logging
import re
import subprocess
from types import SimpleNamespace

import pytest

from dopeiptv.core import log as log_mod
from dopeiptv.core import offline, privacy, ytdlp
from dopeiptv.core.ytdlp import YtdlpError

PAGE = "https://www.youtube.com/watch?v=LW6dpj1uCK8"
PICTURE = "https://rr3---sn-a.googlevideo.example/videoplayback?expire=1&itag=137&sig=AbC,d=e"
SOUND = "https://rr3---sn-a.googlevideo.example/videoplayback?expire=1&itag=140&sig=FgH"
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Gecko/20100101 Firefox/140.0",
           "Accept": "text/html", "Accept-Language": "en-us,en;q=0.5",
           "Sec-Fetch-Mode": "navigate"}
SPLIT = {"id": "LW6dpj1uCK8", "title": "A clip", "uploader": "Someone", "is_live": False,
         "format_id": "137+140", "vcodec": "avc1.640028", "acodec": "mp4a.40.2",
         "requested_formats": [
             {"format_id": "137", "url": PICTURE, "vcodec": "avc1.640028", "acodec": "none",
              "height": 1080, "http_headers": HEADERS},
             {"format_id": "140", "url": SOUND, "vcodec": "none", "acodec": "mp4a.40.2",
              "http_headers": {"User-Agent": "the sound's"}}]}
RUNTIME = ("WARNING: [youtube] No supported JavaScript runtime could be found. YouTube extraction"
           " without a JS runtime has been deprecated, and some formats may be missing.")
SKIPPED = f"WARNING: [youtube] LW6dpj1uCK8: Some web client https formats have been skipped: {PICTURE}"
FAILED = ("ERROR: [youtube] LW6dpj1uCK8: Requested format is not available. Use --list-formats"
          " for a list of available formats")


@pytest.fixture(autouse=True)
def _clean():
    offline.reset()
    privacy.set_private(False)
    log_mod.forget_web()
    yield
    offline.reset()
    privacy.set_private(False)
    log_mod.forget_web()


def answering(stdout="", stderr="", code=0, asked=None):
    """A yt-dlp run that answers as told (capped_run's place in resolve)."""
    def run(cmd, timeout, **kw):
        if asked is not None:
            asked.append(cmd)
        return subprocess.CompletedProcess(cmd, code, stdout, stderr)
    return run


def resolve(answer, **kw):
    text = answer if isinstance(answer, str) else json.dumps(answer)
    return ytdlp.resolve("/usr/bin/yt-dlp", PAGE, run=answering(text, **kw))


# -- the format asked for --------------------------------------------------------------

def test_the_format_takes_a_picture_and_its_sound_apart_when_there_is_no_one_stream():
    """Quality first: one stream from 720p up to 1080p (a live stream's
    HLS at those sizes), then the best picture up to 1080p with the best
    sound - what YouTube mostly offers now: its one stream with both
    (format 18) is 360p and must not win over a 1080p pair -, then one
    stream up to 1080p, then any picture with any sound, then the best
    there is: never only one stream with both, which a page without one
    could not open ("Requested format is not available")."""
    whole = "[protocol!=http_dash_segments]"
    assert ytdlp.FORMAT == ("best[vcodec!=none][acodec!=none][height>=720][height<=1080]"
                            f"/bestvideo[height<=1080]{whole}+bestaudio{whole}"
                            "/best[vcodec!=none][acodec!=none][height<=1080]"
                            f"/bestvideo{whole}+bestaudio{whole}"
                            "/best")
    first, pair, small, any_pair, last = ytdlp.FORMAT.split("/")
    assert "[height>=720]" in first and "+bestaudio" in pair and "[height>=720]" not in small
    assert ytdlp.FORMAT.index("+bestaudio") < ytdlp.FORMAT.index(small)
    assert (any_pair, last) == (f"bestvideo{whole}+bestaudio{whole}", "best")
    asked: list = []
    ytdlp.resolve("/usr/bin/yt-dlp", PAGE, run=answering(json.dumps(SPLIT), asked=asked))
    cmd = asked[0]
    assert cmd[cmd.index("-f") + 1] == ytdlp.format_for(ytdlp.HEIGHT)
    assert "--no-warnings" not in cmd and cmd[-2:] == ["--", PAGE] and "-J" in cmd


def test_a_higher_picture_is_asked_for_only_when_chosen_and_falls_back_to_the_usual():
    assert ytdlp.format_for(1080, hdr=True) == ytdlp.FORMAT == ytdlp.format_for(99999, hdr=True)
    assert [ytdlp.height_of(v) for v in (None, "", "2160", 1440, "x", float("inf"), 5000, "720")] == [
        1080, 1080, 2160, 1440, 1080, 1080, 1080, 720]
    small = ytdlp.format_for(720, hdr=True)
    assert "1080" not in small and small.count("[height<=720]") == 3
    sound = {"format_id": "a", "vcodec": "none", "acodec": "opus", "protocol": "https"}
    pictures = [{"format_id": str(h), "vcodec": "vp9", "acodec": "none", "height": h, "protocol": "https"}
                for h in (360, 720, 1080, 1440, 2160)]
    for height, want in ((720, "720"), (1080, "1080"), (1440, "1440"), (2160, "2160")):
        assert _chosen(ytdlp.format_for(height), [sound, *pictures]) == [want, "a"]
    # None that large: as at 1080.
    assert _chosen(ytdlp.format_for(2160), [sound, *pictures[:3]]) == ["1080", "a"]
    asked: list = []
    ytdlp.resolve("/usr/bin/yt-dlp", PAGE, run=answering(json.dumps(SPLIT), asked=asked), height=2160)
    assert asked[0][asked[0].index("-f") + 1] == ytdlp.format_for(2160)


def test_hdr_is_asked_for_only_when_the_screen_is_given_it():
    """#89: YouTube's largest is HDR, ten bits decoded for a picture shown in
    SDR. Its SDR one of the same size instead - HDR where there is nothing else."""
    sound = {"format_id": "a", "vcodec": "none", "acodec": "opus", "protocol": "https"}

    def picture(name, height, light):
        return {"format_id": name, "vcodec": "vp9", "acodec": "none", "height": height,
                "protocol": "https", "dynamic_range": light}
    both = [sound, picture("s1080", 1080, "SDR"), picture("h1080", 1080, "HDR10"),
            picture("s1440", 1440, "SDR"), picture("h1440", 1440, "HLG")]
    for height, want in ((1080, "1080"), (1440, "1440"), (2160, "1440")):
        assert _chosen(ytdlp.format_for(height), both) == ["s" + want, "a"]
        assert _chosen(ytdlp.format_for(height, hdr=True), both) == ["h" + want, "a"]
    assert _chosen(ytdlp.format_for(1440), [sound, both[4]]) == ["h1440", "a"]


def _chosen(selector: str, formats: list) -> list | None:
    """The formats *selector* takes, as yt-dlp's documentation says it
    picks (formats listed worst first, as yt-dlp sorts them): the first of
    its alternatives that every part of finds a format; ``best`` a format
    whose codecs are not "none" - unknown ones count -, ``bestvideo`` one
    without sound, ``bestaudio`` one without picture; a filter on a field
    the format lacks leaves it out."""
    for alternative in selector.split("/"):
        parts = [_one_format(part, formats) for part in alternative.split("+")]
        if all(parts):
            return [part["format_id"] for part in parts]
    return None


def _one_format(spec: str, formats: list):
    name = spec.split("[", 1)[0]
    filters = re.findall(r"\[(\w+)(!=|>=|<=|=)(\w+)\]", spec)

    def of_kind(f):
        picture, sound = f.get("vcodec"), f.get("acodec")
        return {"best": picture != "none" and sound != "none",
                "bestvideo": picture != "none" and sound == "none",
                "bestaudio": picture == "none" and sound != "none"}[name]

    def passes(f):
        for key, op, want in filters:
            have = f.get(key)
            if have is None or (op == "!=" and have == want) or (op == "=" and have != want):
                return False
            if (op == ">=" and have < int(want)) or (op == "<=" and have > int(want)):
                return False
        return True

    found = [f for f in formats if of_kind(f) and passes(f)]
    return found[-1] if found else None


#: YouTube's formats now: its one stream with both is 360p (18), the
#: pictures up to 4K and the sound apart.
YOUTUBE = [{"format_id": "140", "vcodec": "none", "acodec": "mp4a.40.2", "protocol": "https"},
           {"format_id": "18", "vcodec": "avc1.42001E", "acodec": "mp4a.40.2", "height": 360,
            "protocol": "https"},
           {"format_id": "136", "vcodec": "avc1.4d401f", "acodec": "none", "height": 720,
            "protocol": "https"},
           {"format_id": "137", "vcodec": "avc1.640028", "acodec": "none", "height": 1080,
            "protocol": "https"},
           {"format_id": "313", "vcodec": "vp9", "acodec": "none", "height": 2160,
            "protocol": "https"}]
#: A live stream's: HLS, picture and sound together at every size.
LIVE = [{"format_id": str(91 + i), "vcodec": "avc1", "acodec": "mp4a", "height": h,
         "protocol": "m3u8_native"} for i, h in enumerate((144, 240, 360, 480, 720, 1080))]
#: DASH's fragments, picture and sound apart: each part's address is the
#: manifest's (Vimeo's way).
DASH = [{"format_id": "dv", "vcodec": "avc1", "acodec": "none", "height": 1080,
         "protocol": "http_dash_segments", "fragments": [{"path": "s1"}]},
        {"format_id": "da", "vcodec": "none", "acodec": "mp4a", "protocol": "http_dash_segments",
         "fragments": [{"path": "s1"}]}]


@pytest.mark.parametrize("formats,picked", [
    (YOUTUBE, ["137", "140"]),                      # never the 360p stream over a 1080p pair
    (LIVE, ["96"]),                                 # a live stream's 1080p HLS first
    (LIVE[:5], ["95"]),                             # its 720p
    (YOUTUBE[:2], ["18"]),                          # one stream at 360p, when that is all
    (LIVE[:3] + YOUTUBE[2:4] + YOUTUBE[:1], ["137", "140"]),   # a pair before a small stream
    ([{"format_id": "1440", "vcodec": "vp9", "acodec": "opus", "height": 1440}], ["1440"]),
    ([{"format_id": "source"}], ["source"]),        # nothing known of it: the best there is
    (DASH, None),                                   # never DASH's fragments as a pair
    (DASH + YOUTUBE[1:2], ["18"]),                  # a stream of its own instead
])
def test_the_format_puts_quality_first(formats, picked):
    assert _chosen(ytdlp.FORMAT, formats) == picked


# -- what yt-dlp answers ---------------------------------------------------------------

def test_one_stream_with_picture_and_sound():
    info = resolve({"title": "Old clip", "channel": "Channel", "url": PICTURE,
                    "vcodec": "avc1", "acodec": "mp4a", "http_headers": HEADERS})
    assert info == {"url": PICTURE, "audio": "", "title": "Channel - Old clip", "live": False,
                    "headers": HEADERS}


def test_a_picture_and_its_sound_apart():
    """A merge's answer has no address of its own: each part its own, with
    its own headers - the picture's go with both (the top level's where it
    has them)."""
    info = resolve(SPLIT)
    assert info == {"url": PICTURE, "audio": SOUND, "title": "Someone - A clip", "live": False,
                    "headers": HEADERS}
    # The sound named first: the picture is still the stream.
    turned = dict(SPLIT, requested_formats=SPLIT["requested_formats"][::-1],
                  http_headers={"User-Agent": "the page's"})
    info = resolve(turned)
    assert (info["url"], info["audio"]) == (PICTURE, SOUND)
    assert info["headers"] == {"User-Agent": "the page's"}


def test_a_live_streams_hls_is_one_stream():
    info = resolve({"title": "Live now", "is_live": True, "protocol": "m3u8_native",
                    "url": "https://manifest.googlevideo.example/api/manifest/hls_playlist/index.m3u8",
                    "http_headers": {"User-Agent": "UA"}})
    assert info["url"].endswith("/index.m3u8") and info["audio"] == "" and info["live"] is True


def test_a_lone_picture_or_a_lone_sound_is_the_stream():
    picture, sound = SPLIT["requested_formats"]
    assert (resolve(dict(SPLIT, requested_formats=[picture]))["url"],
            resolve(dict(SPLIT, requested_formats=[picture]))["audio"]) == (PICTURE, "")
    assert (resolve(dict(SPLIT, requested_formats=[sound]))["url"],
            resolve(dict(SPLIT, requested_formats=[sound]))["audio"]) == (SOUND, "")


@pytest.mark.parametrize("why, answer", [
    ("a sound that is no web address", dict(SPLIT, requested_formats=[
        SPLIT["requested_formats"][0], dict(SPLIT["requested_formats"][1], url="file:///etc/passwd")])),
    ("a sound with no address", dict(SPLIT, requested_formats=[
        SPLIT["requested_formats"][0], {"vcodec": "none", "acodec": "opus"}])),
    ("a picture with no address", dict(SPLIT, requested_formats=[
        {"vcodec": "vp9", "acodec": "none"}, SPLIT["requested_formats"][1]])),
    ("an address that is a number", dict(SPLIT, requested_formats=[
        dict(SPLIT["requested_formats"][0], url=12345), SPLIT["requested_formats"][1]])),
    ("an address too long", dict(SPLIT, requested_formats=[
        dict(SPLIT["requested_formats"][0], url=PICTURE + "a" * ytdlp.ADDRESS_MAX),
        SPLIT["requested_formats"][1]])),
    ("an address with a line in it", {"url": PICTURE + "\nhttps://elsewhere.example/"}),
    ("an address that leads nowhere", {"url": "https://"}),
    ("an option for an address", {"url": "-o/etc/x"}),
    ("mpv's own words", {"url": "edl://" + PICTURE}),
    ("three parts", dict(SPLIT, requested_formats=SPLIT["requested_formats"]
                         + [SPLIT["requested_formats"][1]])),
    ("two pictures", dict(SPLIT, requested_formats=[SPLIT["requested_formats"][0]] * 2)),
    ("two sounds", dict(SPLIT, requested_formats=[SPLIT["requested_formats"][1]] * 2)),
    ("parts that are no formats", dict(SPLIT, requested_formats=[PICTURE, SOUND])),
    ("a sound on this computer", dict(SPLIT, requested_formats=[
        SPLIT["requested_formats"][0], dict(SPLIT["requested_formats"][1],
                                            url="http://127.0.0.1:8080/a")])),
    ("a sound at a cloud's metadata service", dict(SPLIT, requested_formats=[
        SPLIT["requested_formats"][0], dict(SPLIT["requested_formats"][1],
                                            url="http://169.254.169.254/latest/meta-data")])),
    ("a picture on the home network", dict(SPLIT, requested_formats=[
        dict(SPLIT["requested_formats"][0], url="http://192.168.1.1/cgi?reboot=1"),
        SPLIT["requested_formats"][1]])),
    ("a sound on this computer behind a login", dict(SPLIT, requested_formats=[
        SPLIT["requested_formats"][0], dict(SPLIT["requested_formats"][1],
                                            url="https://h@127.0.0.1/a")])),
    ("a stream on this computer", {"url": "http://[::1]:80/a"}),
    ("a stream at home by its name", {"url": "http://nas.local/v.mp4"}),
    ("DASH's fragments, their address the manifest's", dict(SPLIT, requested_formats=[
        SPLIT["requested_formats"][0],
        dict(SPLIT["requested_formats"][1], protocol="http_dash_segments",
             fragments=[{"path": "s1"}])])),
    ("parts that are no list, nothing else", {"requested_formats": {"0": PICTURE}}),
    ("no answer", "not json"),
    ("an answer that is a list", "[1, 2]"),
    ("an answer nested past what is read", "[" * 5000 + "]" * 5000),
])
def test_an_answer_with_nothing_fit_to_play_is_refused(why, answer):
    with pytest.raises(YtdlpError) as e:
        resolve(answer)
    assert e.value.reason == "failed", why


def test_the_rest_of_an_answer_read_as_from_outside():
    """A wrong type is nothing, a long title cut, a header that is no header
    left out - and no more of them than a stream may have."""
    many = {f"X-H{i}": "v" for i in range(200)}
    info = resolve(dict(SPLIT, title=["a list"], uploader="x" * 10_000, is_live="yes",
                        requested_formats=[
                            dict(SPLIT["requested_formats"][0],
                                 http_headers={"User-Agent": "ok", "Bad\r\nName": "x",
                                               "Evil": "a\r\nInjected: 1", "N": 5, **many}),
                            SPLIT["requested_formats"][1]]))
    assert info["live"] is False and len(info["title"]) <= 200 and set(info["title"]) == {"x"}
    from dopeiptv.core.playlist_extras import HEADERS_MAX
    assert info["headers"]["User-Agent"] == "ok" and len(info["headers"]) <= HEADERS_MAX
    assert not any("\n" in k or "\n" in v or k in ("Evil", "N") for k, v in info["headers"].items())
    info = resolve(dict(SPLIT, http_headers=["not", "headers"], requested_formats=[
        dict(SPLIT["requested_formats"][0], http_headers="no"), SPLIT["requested_formats"][1]]))
    assert info["headers"] == {"User-Agent": "the sound's"}     # the first that are headers
    info = resolve(dict(SPLIT, requested_formats=[
        dict(part, http_headers=None) for part in SPLIT["requested_formats"]]))
    assert info["headers"] == {}


# -- what it says ----------------------------------------------------------------------

def test_its_warnings_go_to_the_log_scrubbed_when_a_page_fails(caplog):
    """yt-dlp's warnings were thrown away (--no-warnings): a page that fails
    leaves its last ones in the log at info - each address its scheme and
    host alone -, never in what the person is told; one that opens leaves
    them out."""
    caplog.set_level(logging.DEBUG, logger="dopeiptv")
    said = "\n".join(["WARNING: oldest", "WARNING: older", "WARNING: old", RUNTIME, SKIPPED,
                      FAILED]) + "\n"
    with pytest.raises(YtdlpError) as e:
        resolve("", stderr=said, code=1)
    err = e.value
    assert err.reason == "failed" and err.detail.startswith("[youtube] LW6dpj1uCK8: Requested format")
    assert "WARNING" not in str(err) and "JavaScript" not in str(err) and "googlevideo" not in str(err)
    assert err.no_runtime is True
    logged = [r for r in caplog.records if "warned" in r.getMessage()]
    assert len(logged) == 1 and logged[0].levelno == logging.INFO
    text = logged[0].getMessage()
    assert "JavaScript runtime" in text and "https://rr3---sn-a.googlevideo.example" in text
    assert "oldest" not in text and "older" in text               # the last few alone
    assert text.count(" | ") == ytdlp.WARNINGS_KEPT - 1
    assert "sig=" not in text and "videoplayback" not in text and "itag" not in text

    caplog.clear()
    with pytest.raises(YtdlpError) as e:
        resolve("", stderr="WARNING: something else\n" + FAILED, code=1)
    assert e.value.no_runtime is False

    caplog.clear()
    info = resolve(SPLIT, stderr=RUNTIME + "\n" + SKIPPED + "\n")
    assert info["url"] == PICTURE
    assert not [r for r in caplog.records if "warned" in r.getMessage()]


def test_its_warnings_say_nothing_while_viewing_privately(caplog):
    caplog.set_level(logging.INFO, logger="dopeiptv")
    privacy.set_private(True)
    with pytest.raises(YtdlpError):
        resolve("", stderr=RUNTIME + "\n" + FAILED, code=1)
    logged = [r.getMessage() for r in caplog.records if "warned" in r.getMessage()]
    assert logged and all("JavaScript" not in m and "<private>" in m for m in logged)


def test_an_address_in_its_error_is_its_host_alone():
    with pytest.raises(YtdlpError) as e:
        resolve("", stderr=f"ERROR: unable to download {PICTURE}\n", code=1)
    assert "googlevideo.example" in e.value.detail and "sig=" not in e.value.detail


def test_neither_address_is_logged_as_it_is_read(caplog):
    caplog.set_level(logging.DEBUG, logger="dopeiptv")
    resolve(SPLIT, stderr=RUNTIME)
    with pytest.raises(YtdlpError):
        resolve(dict(SPLIT, requested_formats=[SPLIT["requested_formats"][0],
                                               dict(SPLIT["requested_formats"][1], url="ftp://x/")]),
                stderr=SKIPPED)
    words = " ".join(r.getMessage() for r in caplog.records)
    assert "videoplayback" not in words and "sig=" not in words


def test_offline_runs_nothing():
    offline.set_mode(offline.HAND, offline.WHY_HAND)
    ran: list = []
    with pytest.raises(YtdlpError) as e:
        ytdlp.resolve("/usr/bin/yt-dlp", PAGE, run=answering(json.dumps(SPLIT), asked=ran))
    assert e.value.reason == "offline" and ran == []


# -- the window ------------------------------------------------------------------------

def _window():
    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.ui import mw_webstreams

    class Host(mw_webstreams._WebStreamsMixin):
        def __init__(self):
            self.errors: list = []
            self.played: list = []
            self.armed: list = []
            self.refused: list = []
            self.player = SimpleNamespace(set_web_file=lambda a, h: self.armed.append((a, h)))
            self.settings = SimpleNamespace(value=lambda key, default=None: default)

        def _hide_busy(self):
            pass

        def _show_stream_error(self, text):
            self.errors.append(text)

        def _offline_refused(self, kind=""):
            self.refused.append(kind)

        def _start_playback(self, url, title, icon, key, kind, **kw):
            self.played.append((url, title, key, kind))

        def _web_started(self, *a, **k):
            pass

    return Host()


FOUND = ytdlp.Found("/usr/bin/yt-dlp", False)


def test_the_window_plays_the_picture_and_arms_its_sound_for_that_file(caplog):
    """The picture's address goes down the playback path; its sound and
    headers are armed right before the player opens it (main_window
    ._play_open) - for that address of a web page alone: any other play
    lets them go."""
    caplog.set_level(logging.DEBUG, logger="dopeiptv")
    w = _window()
    info = resolve(SPLIT)
    w._web_resolved(w._web_gen, PAGE, "name", {"url": PAGE}, FOUND, info)
    assert w.played == [(PICTURE, "Someone - A clip", PAGE, "web")]
    assert w._web_audio_for(PICTURE) == SOUND and w._web_audio_for(SOUND) == ""
    w._web_arm(PICTURE, "web")
    assert w.armed == [(SOUND, HEADERS)]
    w._web_arm(PICTURE, "web")                         # a reconnect of it: again
    assert len(w.armed) == 2
    w._web_arm("http://192.0.2.1/live/u/p/1.ts", "live")     # armed with nothing
    assert w.armed[-1] == ("", {}) and w._web_pick is None
    w._web_arm(PICTURE, "web")                         # gone with the channel played
    assert w.armed[-1] == ("", {}) and w._web_audio_for(PICTURE) == ""
    w._web_pick = {"url": PICTURE, "audio": SOUND, "headers": HEADERS}
    w._web_arm("ytdl://" + PAGE, "web")                # mpv's hook: nothing of it
    assert w.armed[-1] == ("", {}) and w._web_pick is None
    one = resolve({"url": PICTURE, "title": "t"})
    w._web_resolved(w._web_gen, PAGE, "name", {"url": PAGE}, FOUND, one)
    w._web_arm(PICTURE, "web")
    assert w.armed[-1] == ("", {})                     # one stream: no sound apart
    words = " ".join(r.getMessage() for r in caplog.records)
    assert "videoplayback" not in words and "sig=" not in words


def test_the_window_says_why_a_page_did_not_open():
    w = _window()
    gen = w._web_gen
    w._web_resolved(gen, PAGE, "n", {}, FOUND, YtdlpError("failed", "Requested format is not "
                                                          "available", no_runtime=True))
    from dopeiptv.i18n import tr
    assert w.errors[-1] == (f"{tr('web_play_failed')} {tr('web_play_no_runtime')} "
                            "(Requested format is not available)")
    w._web_resolved(gen, PAGE, "n", {}, FOUND, YtdlpError("failed", "private video"))
    assert w.errors[-1] == f"{tr('web_play_failed')} (private video)"
    w._web_resolve_failed(gen, "failed: as words")      # a worker's failure as its words
    assert w.errors[-1] == f"{tr('web_play_failed')} (as words)"
    w._web_resolved(gen, PAGE, "n", {}, FOUND, YtdlpError("offline", "offline mode"))
    assert w.refused == ["a web page"] and len(w.errors) == 3 and w.played == []


def test_the_line_of_a_page_that_did_not_open_says_nothing_while_private(caplog):
    """What yt-dlp said of a page that failed - a video's id at most - is
    logged, but not while private viewing is on (core/privacy.for_log)."""
    caplog.set_level(logging.DEBUG, logger="dopeiptv")
    w = _window()
    said = YtdlpError("failed", "ERROR: [youtube] LW6dpj1uCK8: Private video")
    w._web_resolve_failed(w._web_gen, said)
    assert any("LW6dpj1uCK8" in r.getMessage() for r in caplog.records)
    caplog.clear()
    privacy.set_private(True)
    w._web_resolve_failed(w._web_gen, said)
    lines = [r.getMessage() for r in caplog.records if "could not open it" in r.getMessage()]
    assert lines == ["web stream: yt-dlp could not open it: <private>"]

def test_the_worker_hands_back_the_error_whole(monkeypatch):
    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.ui import mw_webstreams

    def boom(path, url, **_how):
        raise YtdlpError("failed", "why", no_runtime=True)
    monkeypatch.setattr(ytdlp, "resolve", boom)
    got = mw_webstreams._resolve_page("/usr/bin/yt-dlp", PAGE)
    assert isinstance(got, YtdlpError) and got.no_runtime is True


def test_offline_modes_door_judges_the_sound_with_the_picture():
    """A web page's picture at home and its sound on the internet: while
    offline mode is on neither opens - the door judged the picture alone."""
    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.ui import mw_offline

    w = _window()
    home = "http://192.168.1.20:8080/videoplayback.mp4"
    w._web_pick = {"url": home, "audio": SOUND, "headers": {}}
    offline.set_mode(offline.HAND, offline.WHY_HAND)
    assert not offline.stream_refusal(home) and offline.stream_refusal(SOUND)
    may = mw_offline._OfflineMixin._offline_may_play
    assert may(w, home, "web") is False and w.refused == ["web"]
    w._web_pick = {"url": home, "audio": "http://192.168.1.20:8080/sound.m4a", "headers": {}}
    assert may(w, home, "web") is True
    w._web_pick = {"url": home, "audio": SOUND, "headers": {}}
    assert may(w, home, "live") is True                # a channel has no sound apart
    offline.set_mode(offline.OFF, "")
    assert may(w, home, "web") is True


def test_a_window_of_its_own_is_handed_the_picture_its_sound_and_headers(monkeypatch):
    """The picture's address alone would play without its sound."""
    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.media import players
    from dopeiptv.ui.mw_webstreams import _WebStreamsMixin
    opened: list = []
    monkeypatch.setattr(players, "launch_window", lambda *a, **k: opened.append((a, k)))
    host = SimpleNamespace(_web_gen=3, _hide_busy=lambda: None, _kids_may_play=lambda *a: True)
    info = {"url": PICTURE, "audio": SOUND, "headers": HEADERS, "title": "A clip"}
    _WebStreamsMixin._web_resolved(host, 2, PAGE, "x", {}, FOUND, info,
                                   external=True)
    assert opened == []                             # another play came between
    _WebStreamsMixin._web_resolved(host, 3, PAGE, "x", {}, FOUND, info,
                                   external=True)
    [(args, how)] = opened
    assert args == (PICTURE, "A clip", host) and how.pop("kind") == "web"
    assert {k: how[k] for k in ("live", "web", "sound", "headers")} == {
        "live": False, "web": True, "sound": SOUND, "headers": HEADERS}


# -- the player's options for that file ------------------------------------------------

def test_a_web_page_on_the_air_gets_a_channels_rewind_row():
    """yt-dlp's word for the page that plays decides: on the air, the rewind
    row; a broadcast that ended, a film's bar; another play lets go of it."""
    from dopeiptv.ui.main_window import MainWindow
    w = _window()
    modes: list = []
    w.player.set_seek_mode = modes.append
    w.player.set_live_badge = lambda badge: None
    w._timeshift_days = lambda item: 0
    item = {"url": PAGE}
    assert not w._web_on_air(item)
    for live, mode in ((True, "live"), (False, "vod")):
        w._web_resolved(w._web_gen, PAGE, "name", item, FOUND, dict(resolve(SPLIT), live=live))
        assert w._web_on_air(item) is live
        MainWindow._apply_seek_mode(w, item, "web")
        assert modes[-1] == mode
    w._web_pick["live"] = True
    w._web_arm("http://192.0.2.1/live/u/p/1.ts", "live")
    assert not w._web_on_air(item)


def test_the_players_options_for_that_file():
    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.media import embedded

    assert embedded.web_file_options(None) == embedded.web_file_options(("", {})) == {}
    opts = embedded.web_file_options((SOUND, {
        "user-agent": "UA, with a comma", "Referer": "https://www.youtube.com/",
        "X-Forwarded-For": "203.0.113.5", "Cookie": "SID=secret", "Authorization": "Bearer x",
        "Origin": "https://evil.example", "User-Agent ": "x", "Referer\r\nX": "y",
        "x-forwarded-for": "198.51.100.1"}))
    assert opts == {"audio-files-append": SOUND, "user-agent": "UA, with a comma",
                    "referrer": "https://www.youtube.com/",
                    "http-header-fields-append": "X-Forwarded-For: 203.0.113.5"}
    # Whole, as loadfile's list reads it: quoted by its length where needed.
    assert embedded._option_value("0") == "0" and embedded._option_value("") == ""
    assert embedded._option_value("a,b=c") == "%5%a,b=c"
    assert embedded._option_value("é,") == "%3%é,"


def test_the_playback_path_arms_the_player_right_before_it_opens_the_stream():
    """main_window._play_open: the page's sound and headers armed for the
    picture's address right before player.play() - and every other play
    arms it with nothing, so nothing of a page reaches another stream."""
    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.ui import mw_webstreams
    from dopeiptv.ui.main_window import MainWindow

    calls: list = []

    class Player:
        refusal = ""

        def set_web_file(self, audio, headers):
            calls.append(("armed", audio, headers))

        def play(self, url, title, **kw):
            calls.append(("play", url, kw.get("web")))
            return True

    class Host:
        _web_arm = mw_webstreams._WebStreamsMixin._web_arm

        def __init__(self):
            self.player = Player()
            self.wake = SimpleNamespace(acquire=lambda *a: None)
            self._web_pick = {"url": PICTURE, "audio": SOUND, "headers": HEADERS}

        def _from_outside(self, url):
            return False

        def __getattr__(self, name):
            return lambda *a, **k: None

    host = Host()
    MainWindow._play_open(host, PICTURE, "t", None, PAGE, "web", {}, False, False, 0.0, False)
    assert calls == [("armed", SOUND, HEADERS), ("play", PICTURE, True)]
    calls.clear()
    MainWindow._play_open(host, "http://192.0.2.1/live/u/p/1.ts", "One", None, "1", "live", {},
                          False, True, 0.0, False)
    assert calls == [("armed", "", {}), ("play", "http://192.0.2.1/live/u/p/1.ts", False)]


# -- a web page's address in the log ---------------------------------------------------

#: googlevideo's addresses carry the person's own IP address and a token -
#: in the query, or for a live stream's manifest in the path.
TOKENED = "https://rr3---sn-a.googlevideo.example/videoplayback?expire=1&ip=203.0.113.9&id=o-x&sig=AbC"
TOKENED_SOUND = "https://rr4---sn-a.googlevideo.example/videoplayback?ip=203.0.113.9&itag=140&sig=D"
MANIFEST = ("https://manifest.googlevideo.example/api/manifest/hls_playlist/expire/1/ip/203.0.113.9"
            "/sig/AbC/index.m3u8")
LEAKS = ("ip=", "sig=", "203.0.113.9", "videoplayback", "/api/manifest")


def _leaked(words: str) -> list[str]:
    return [w for w in LEAKS if w in words]


def test_a_resolved_address_is_its_scheme_and_host_alone_in_the_log():
    """Every address yt-dlp resolved a page to - and the page, and mpv's
    ytdl:// word for it - is named by its scheme and host alone wherever a
    log line asks core/privacy.url_for_log for it, and by the log's filter
    wherever one names it raw (any address on that host: a segment too).
    Any other address as before; nothing at all while viewing privately."""
    assert _leaked(privacy.url_for_log(TOKENED))           # not yet a web page's
    resolve(dict(SPLIT, requested_formats=[
        dict(SPLIT["requested_formats"][0], url=TOKENED),
        dict(SPLIT["requested_formats"][1], url=TOKENED_SOUND)]))
    resolve({"title": "Live", "is_live": True, "url": MANIFEST})
    assert privacy.url_for_log(TOKENED) == "https://rr3---sn-a.googlevideo.example"
    assert privacy.url_for_log(TOKENED_SOUND) == "https://rr4---sn-a.googlevideo.example"
    assert privacy.url_for_log(MANIFEST) == "https://manifest.googlevideo.example"
    assert privacy.url_for_log(PAGE) == "https://www.youtube.com"
    assert privacy.url_for_log("ytdl://" + PAGE) == "ytdl://https://www.youtube.com"
    assert log_mod.redact_text(f"ffmpeg: {MANIFEST[:-10]}seg/1.ts: HTTP error 403.") == \
        "ffmpeg: https://manifest.googlevideo.example: HTTP error 403."
    assert not _leaked(log_mod.redact_text(f"said {TOKENED} and {TOKENED_SOUND}"))
    other = "http://192.0.2.1:8080/live/user1/pass1/1.ts"
    assert privacy.url_for_log(other) == log_mod.redact_url(other) != other
    privacy.set_private(True)
    assert privacy.url_for_log(TOKENED) == "<private>"


def test_the_web_hosts_kept_are_the_newest_few():
    """At most WEB_KEPT hosts are kept, the newest - one noted again is new
    again; mpv's ytdl:// word for a page notes the page's host, never
    "https"."""
    hosts = [f"h{i}.example" for i in range(log_mod.WEB_KEPT + 1)]
    for h in hosts[:-1]:
        log_mod.note_web(f"https://{h}/x")
    log_mod.note_web("https://h0.example/again")        # h1 is the oldest now
    log_mod.note_web(f"https://{hosts[-1]}/x")
    assert log_mod.web_site("https://h0.example/a?sig=1") == "https://h0.example"
    assert log_mod.web_site("https://h1.example/a?sig=1") is None
    assert log_mod.web_site(f"https://{hosts[-1]}/a") == f"https://{hosts[-1]}"
    assert len(log_mod._web_hosts) == log_mod.WEB_KEPT
    log_mod.forget_web()
    log_mod.note_web("ytdl://" + PAGE)
    assert list(log_mod._web_hosts) == ["www.youtube.com"]
    assert privacy.url_for_log(PAGE + "&t=1") == "https://www.youtube.com"


def test_the_web_hosts_lock_is_taken_again_by_its_own_thread():
    """A log line said while the hosts are being noted - by the same thread
    (a finalizer, a handler of its own) - never waits for itself."""
    with log_mod._web_lock:
        again = log_mod._web_lock.acquire(timeout=2)
        if again:
            log_mod._web_lock.release()
    assert again

def test_the_window_lines_name_a_web_play_by_its_host(caplog, monkeypatch):
    """main_window._play_open's line for what the player would not open and mw_webstreams' line naming the page: a web play by
    its scheme and host alone, resolved or not (kind "web" is enough)."""
    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.ui.main_window import MainWindow

    caplog.set_level(logging.DEBUG, logger="dopeiptv")

    class Host:
        def __init__(self, tv):
            self._tv_on = tv
            self.player = SimpleNamespace(refusal="", play=lambda *a, **k: False,
                                          hide=lambda: None)

        def _from_outside(self, url):
            return False

        def __getattr__(self, name):
            return lambda *a, **k: None

    for tv in (True, False):
        MainWindow._play_open(Host(tv), TOKENED, "t", None, PAGE, "web", {}, False, False, 0.0, False)
    refused = [r.getMessage() for r in caplog.records if "refused" in r.getMessage()]
    assert len(refused) == 2 and all("https://rr3---sn-a.googlevideo.example" in m for m in refused)

    w = _window()
    w.player, w.pool, w._show_busy = SimpleNamespace(), None, lambda *_a: None
    monkeypatch.setattr("dopeiptv.ui.mw_webstreams.run_async", lambda *_a: None)
    w._ytdlp_found = lambda: FOUND
    w._kids_may_play = lambda kind, item: True
    w._play_web(PAGE + "&t=42&pp=token", item={"name": "A clip", "_kind": "web"})
    assert any(r.getMessage().startswith("web stream: https://www.youtube.com with")
               for r in caplog.records)
    words = " ".join(r.getMessage() for r in caplog.records)
    assert not _leaked(words) and "t=42" not in words and "LW6dpj1uCK8" not in words


def test_an_address_the_site_opens_later_is_waited_for():
    """YouTube answered 403 for a video whose address opens some seconds
    after it is given (#86): yt-dlp's available_at says when."""
    import time
    slept: list[float] = []

    def ask(at, of=None):
        slept.clear()
        parts = [{**p, "available_at": at} for p in SPLIT["requested_formats"]]
        answer = {**SPLIT, "requested_formats": parts} if of is None else {**of, "available_at": at}
        info = ytdlp.resolve("/usr/bin/yt-dlp", PAGE, run=answering(json.dumps(answer)), sleep=slept.append)
        assert "opens" not in info
        return info

    assert ask(int(time.time()) + 5)["audio"]
    assert len(slept) == 1 and 3 < slept[0] <= 5
    ask(int(time.time()) - 2)
    assert not slept
    ask(int(time.time()) + 86400)               # never longer than this
    assert slept == [ytdlp.WAIT_MAX_S]
    for odd in (None, "5", True, -1, 1e300, 2 ** 80, [9]):
        ask(odd)
        assert not slept, odd
    ask(int(time.time()) + 5, {"url": "https://media.example/one.mp4"})
    assert len(slept) == 1
