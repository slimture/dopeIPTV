"""AirPlay to an Apple TV: the plan and the HLS bridge (providers/
airplay_bridge.py), run here with a stand-in for the app's player and a real
HTTP server, and the macOS side (services/airplay_macos.py) driven through
stand-ins for PyObjC's AVFoundation and AVKit, which the suite never has.
"""
import importlib.machinery
import os
import sys
import threading
import time
import types
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from dopeiptv.i18n import LocalizedError
from dopeiptv.providers import airplay_bridge as ab
from tests.stand_in_player import fails, hls, stand_in

player = pytest.fixture(stand_in)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_REPO = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def qapp():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _pump(qapp, seconds=0.05):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.005)


# -- the plan -----------------------------------------------------------------

def test_hls_and_mp4_the_apple_tv_decodes_go_as_they_are():
    p = ab.plan("http://p/live/u/pw/1.m3u8", "http://p/live/u/pw/1.ts",
                ["h264", "aac"], live=True)
    assert p.direct and p.url.endswith("1.m3u8") and p.live
    assert ab.plan("http://p/movie/u/pw/7.mp4", "", []).direct  # unknown: try
    # A running transport stream or Matroska needs the bridge.
    for url in ("http://p/live/u/pw/1.ts", "http://p/movie/u/pw/7.mkv",
                "/home/me/Recordings/news.ts"):
        p = ab.plan(url, url, ["h264", "aac"])
        assert not p.direct and p.video == "copy" and p.audio == "copy"


def test_what_the_apple_tv_refuses_is_converted_and_only_that():
    p = ab.plan("http://p/1.m3u8", "http://p/1.ts", ["h264", "mp2"])
    assert not p.direct and p.url == "http://p/1.ts"
    assert (p.video, p.audio) == ("copy", "aac") and p.picture is None
    p = ab.plan("http://p/1.m3u8", "http://p/1.ts", ["mpeg2video", "ac3"])
    assert (p.video, p.audio) == ("h264", "copy") and p.picture is not None
    assert p.picture.codec == "mpeg2video"
    p = ab.plan("", "http://p/1.ts", ["hevc", "eac3"])
    assert p.picture is None and p.video == "copy"
    # HEVC in a provider's HLS is MPEG-TS, which an Apple TV plays with a
    # black picture: copied into fMP4 tagged hvc1 instead, nothing converted.
    for url in ("http://p/live/u/pw/1.m3u8", "http://p/movie/u/pw/7.mp4"):
        p = ab.plan(url, url, ["hevc", "aac"], live=True)
        assert not p.direct and (p.video, p.audio) == ("copy", "copy")
        assert p.picture is None and "fMP4" in p.why
    # Other players' names and aliases; a name that is neither is assumed fine.
    assert ab.split_codecs(["H264", "ac-3", "e-ac-3", "something"]) == (
        ["h264"], ["ac3", "eac3"])


def test_a_sound_track_or_the_source_s_own_network_needs_the_bridge():
    url = "http://p/live/u/pw/1.m3u8"
    assert not ab.plan(url, url, ["h264", "aac"], audio_track=1).direct
    p = ab.plan(url, url, ["h264", "aac"], own_network=True)
    assert not p.direct and "user agent" in p.why


def test_the_rewind_buffer_s_address_never_goes_to_the_tv():
    for url in ("http://127.0.0.1:41234/tok/live.m3u8",
                "http://localhost:8080/x.mp4", "http://[::1]:9/x.m3u8"):
        assert ab.is_loopback(url) and not ab.direct_ok(url)
        assert not ab.plan(url, url, ["h264", "aac"]).direct


def test_what_the_player_finds_refines_the_plan(player):
    from types import SimpleNamespace as Row

    def row(kind, codec):
        return Row(kind=kind, codec=codec, language=b"", name=b"", text_number=-1, is_default=0, described=0,
                   channels=2, width=0, height=576, rate=25.0)
    player.rows = [row(0, b"Mpeg2Video"), row(1, b"MPEG"), row(1, b"AC-3")]
    found = ab.probe("http://p/live/u/pw/1.ts", "TiviMate/5")
    assert [t["codec"] for t in found.pop("tracks")["audio"]] == ["mp2", "ac3"]
    assert found == {"video": "mpeg2video", "audio": ["mp2", "ac3"], "channels": [2, 2], "duration": 0.0}
    address, options = player.looked[0]
    assert "u/pw" not in address and options["user-agent"] == "TiviMate/5"
    p = ab.plan("", "http://p/1.ts", [])
    assert (p.video, p.audio) == ("copy", "copy")
    p = ab.refine(p, found)
    assert (p.video, p.audio, p.codec) == ("h264", "aac", "mpeg2video")
    p = ab.refine(ab.plan("", "http://p/1.ts", [], audio_track=1), found)
    assert p.audio == "copy"                     # the second track is AC-3
    p = ab.refine(ab.plan("", "http://p/1.mkv", []), {"video": "h264", "audio": ["dts"], "channels": [6]})
    assert p.audio == "eac3"                     # all its channels kept


# -- what the player is asked for ------------------------------------------------

def test_a_channel_rolls_a_film_keeps_and_a_seek_is_quick(player):
    """A moment gone back to (cast_feed's pieces) comes in 2 s segments: the
    Apple TV takes a stream once LEAD of them are there. A film keeps every
    segment, starts where asked and says so to the TV."""
    from dopeiptv.providers import cast_feed
    player.make = [hls()]
    b = ab.AirPlayBridge()
    try:
        b.start(ab.plan("", "http://p/live/u/pw/1.ts", ["h264", "aac"], live=True), agent="X")
        o = player.runs[-1].options
        assert (o["record-format"], o["record-audio"], o["user-agent"]) == ("hls", "fit", "X")
        assert (o["record-segment"], o["record-window"]) == (ab.LIVE_SEGMENT_S, ab.LIVE_WINDOW_S // ab.LIVE_SEGMENT_S)
        assert int(o["record-segment-most"] + 0.5) == ab.LIVE_SEGMENT_S, "called two seconds, as HLS rounds"
        b.start(ab.plan("", "/films/Ocean's Eleven.mkv", ["hevc", "dts"]))
        whole = player.runs[-1].options
        assert whole["record-segment"] == ab.SEGMENT_S and "record-segment-most" not in whole
        b.start(ab.plan("", "/films/Ocean's Eleven.mkv", ["hevc", "dts"]), start=1830.5)
        run = player.runs[-1]
        assert run.source == "/films/Ocean's Eleven.mkv" and run.start == 1830.5
        assert (run.options["record-audio"], run.options["record-window"]) == ("aac", 0)
        assert (run.options["record-segment"], run.options["record-segment-most"]) == (2, ab.SEGMENT_MOST_S)
        assert b.wait_ready(5)
        assert b"#EXT-X-START:TIME-OFFSET=0" in Path(b.folder, "main.m3u8").read_bytes()
        feed = cast_feed.Feed(lambda m: ("http://127.0.0.1:9/t/1.ts", 0.0, m), 100.0, clock=lambda: 0.0)
        b.start(ab.plan("", "http://p/1.ts", live=True), feed=feed)
        run = next(r for r in player.runs[3:] if r.options["record-format"] == "hls")
        assert (run.options["record-segment"], run.options["record-window"]) == (ab.LIVE_SEGMENT_S, 0) == (2, 0)
        assert callable(run.source)
    finally:
        b.stop()


def test_a_player_without_an_encoder_refuses_before_anything_stops(player):
    player.make, player.coder = [hls()], False
    b = ab.AirPlayBridge()
    try:
        url = b.start(ab.plan("", "http://p/1.ts", ["h264"], live=True))
        with pytest.raises(LocalizedError) as e:
            b.start(ab.plan("", "http://p/2.ts", ["mpeg2video", "mp2"], live=True))
        assert e.value.key == "cast_err_picture_codec" and b.url == url and len(player.runs) == 1
    finally:
        b.stop()


def test_the_firewall_s_answers():
    on, off = "Firewall is enabled. (State = 1)", "Firewall is disabled. (State = 0)"
    allowed = "The application /Applications/dopeIPTV.app is permitted"
    blocked = "The application /Applications/dopeIPTV.app is blocked"
    assert not ab.parse_firewall(off, "", blocked)
    assert not ab.parse_firewall(on, "Firewall has block all state set to disabled.",
                                 allowed)
    assert ab.parse_firewall(on, "Firewall has block all state set to enabled.",
                             allowed)
    assert ab.parse_firewall(on, "", blocked)
    assert ab.parse_firewall("Firewall is enabled. (State = 2)", "", allowed)
    assert not ab.parse_firewall(on, "", "")        # not asked yet: macOS asks
    assert not ab.parse_firewall("", "", blocked)   # no answer: not refused
    assert not ab.firewall_blocks() or sys.platform == "darwin"


# -- the bridge, for real ----------------------------------------------------------

@pytest.fixture
def stream(player):
    def use(segments=4, how="live"):
        player.make = [hls(segments, end=how == "end", then=60 if how == "live" else 0)]
        return player
    return use


def _get(url, method="GET"):
    req = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.status, r.headers, r.read()


def test_the_bridge_serves_the_playlist_under_its_token(stream):
    stream(4, "live")
    b = ab.AirPlayBridge()
    p = ab.plan("", "http://p/live/u/pw/1.ts", ["h264", "mp2"], live=True)
    url = b.start(p)
    folder = b.folder
    try:
        assert url.startswith("http://") and url.endswith("/master.m3u8")
        assert len(b.prefix) > 20                     # unguessable
        assert b.wait_ready(10) and b.hls
        code, headers, body = _get(url)
        assert code == 200 and body.startswith(b"#EXTM3U")
        assert headers["Content-Type"] == "application/vnd.apple.mpegurl"
        assert headers["Cache-Control"] == "no-cache"
        base = url.rsplit("/", 1)[0]
        code, headers, body = _get(base + "/main-00001.m4s")
        assert body.startswith(b"moof") and headers["Content-Type"] == "video/iso.segment"
        assert _get(base + "/main-init.mp4", "HEAD")[0] == 200
        # Only this computer asked: not the Apple TV, not yet.
        assert not b.remote_seen
        root = url.split(b.prefix)[0]
        for bad in ("/master.m3u8", "/wrongtoken/master.m3u8",
                    b.prefix + "../master.m3u8", b.prefix + "..%2Fx",
                    b.prefix + ".hidden", b.prefix + "nothere.m4s"):
            with pytest.raises(urllib.error.HTTPError) as e:
                _get(root + bad)
            assert e.value.code == 404, bad
        b.saw("192.168.1.50")
        assert b.remote_seen
    finally:
        b.stop()
    assert not os.path.exists(folder) and not b.hls and b.url == ""
    with pytest.raises(urllib.error.URLError):
        _get(url)
    b.stop()                                          # twice is fine


def test_a_nearly_full_disk_stops_the_conversion_not_the_serving(stream, monkeypatch):
    stream(4, "live")
    free = [10 << 40]
    monkeypatch.setattr(ab.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=free[0]))
    monkeypatch.setattr(ab, "WATCH_EVERY", 0.05)
    b = ab.AirPlayBridge()
    url = b.start(ab.plan("", "http://p/movie/u/pw/1.mkv", ["h264"], live=False))
    try:
        assert b.wait_ready(10)
        proc = b._proc
        assert proc.poll() is None
        free[0] = 1 << 20
        proc.wait(timeout=20)
        assert _get(url)[0] == 200          # what there is still plays
    finally:
        b.stop()


def test_only_the_receiver_that_asked_first_is_served(monkeypatch):
    # The playlist's address is the run's token; a device that learnt it
    # (another TV, a phone on the network) is refused all the same.
    b = ab.AirPlayBridge()
    b._own = {"127.0.0.1", "::1", "192.168.1.10"}
    warned = []
    monkeypatch.setattr(ab.log, "warning", lambda *a: warned.append(a))
    assert b.admits("127.0.0.1") and b.admits("192.168.1.10"), "this computer's own player"
    assert b._peer is None
    assert b.admits("192.168.1.50"), "the Apple TV asks first"
    assert b.admits("192.168.1.50")
    assert not b.admits("192.168.1.77"), "anyone else is refused"
    b.refused_peer()
    b.refused_peer()
    assert len(warned) == 1, "said once a run"
    src = __import__("inspect").getsource(ab._Handler._answer)
    assert src.index("bridge.admits(who)") < src.index("send_error(403)") < src.index("bridge.saw(who)")
    assert src.index("bridge.admits(who)") < src.index("_hls_file(bridge.folder")
    start = __import__("inspect").getsource(ab.AirPlayBridge._start)
    assert "self._peer, self._refused_told" in start, "a new run asks again who its receiver is"


def test_a_live_playlist_waits_for_three_segments(stream):
    stream(2, "live")
    b = ab.AirPlayBridge()
    b.start(ab.plan("", "http://p/live/1.ts", [], live=True))
    try:
        assert not b.wait_ready(1.5)
        assert "no stream" in b.error
    finally:
        b.stop()
    stream(1, "end")                             # a short film
    b.start(ab.plan("", "/films/short.mkv", []))
    try:
        assert b.wait_ready(10)
        assert b"PLAYLIST-TYPE:VOD" in _get(b.url.replace("master", "main"))[2]
    finally:
        b.stop()


def test_a_picture_the_apple_tv_does_not_take_is_made_h264(player):
    player.make = [hls()]
    b = ab.AirPlayBridge()
    try:
        b.start(ab.plan("", "http://p/2.ts", ["mpeg2video", "mp2"], live=True), audio={"index": 1, "lang": "swe"})
        options = player.runs[0].options
        assert options["record-video"] == "h264" and options["record-video-height"] == 1080
        assert options["record-audio-track"] == 1 and options["record-audio"] == "aac"
        b.start(ab.plan("", "http://p/3.ts", ["h264"], live=True, own_network=True))
        assert player.runs[1].options["record-video"] == "copy"
    finally:
        b.stop()


def test_a_picture_nobody_had_looked_into_is_begun_again_as_h264(player, monkeypatch):
    monkeypatch.setattr(ab, "ANEW_S", 0.0)
    player.make = [fails("Mpeg2Video kan inte sparas i HLS", reason=10), hls()]
    b = ab.AirPlayBridge()
    b.start(ab.plan("", "http://p/1.ts", [], live=True))
    try:
        assert b.wait_ready(10) and not b.error and not b.unfit
        assert [r.options["record-video"] for r in player.runs] == ["copy", "h264"]
        assert b.plan.video == "h264" and player.runs[0].closed, "a seek asks for the same"
    finally:
        b.stop()


def test_a_reason_is_said_in_the_app_s_words(player):
    player.make = [fails("kontot är fel", reason=2)]
    b = ab.AirPlayBridge()
    b.start(ab.plan("", "http://p/1.ts", [], live=True))
    try:
        assert not b.wait_ready(10) and b.why() == "own_why_login"
    finally:
        b.stop()


def test_the_player_s_own_words_say_why_it_failed(player):
    player.make, player.coder = [fails("Mpeg2Video kan inte sparas i HLS")], False
    b = ab.AirPlayBridge()
    b.start(ab.plan("", "http://p/1.ts", [], live=True))
    try:
        assert not b.wait_ready(10)
        assert "Mpeg2Video" in b.error and b.unfit == "mpeg2video"
    finally:
        b.stop()


def test_a_stopping_cast_does_not_wait_for_the_bridge(stream):
    stream(0, "live")
    b = ab.AirPlayBridge()
    b.start(ab.plan("", "http://p/1.ts", [], live=True))
    began = time.monotonic()
    try:
        assert not b.wait_ready(20, stopping=lambda: True)
        assert time.monotonic() - began < 2
    finally:
        b.stop()


# -- the macOS side, with stand-ins for PyObjC ----------------------------------------

def _module(name, **attrs):
    mod = types.ModuleType(name)
    mod.__spec__ = importlib.machinery.ModuleSpec(name, None)
    for k, v in attrs.items():
        setattr(mod, k, v)
    return mod


class _Time:
    def __init__(self, s):
        self.value, self.timescale, self.flags = int(s * 600), 600, 1


class _Observable:
    """Key-value observing as AVFoundation offers it: one observer a key."""

    def addObserver_forKeyPath_options_context_(self, obs, key, _opts, _ctx):
        self.kvo[key] = obs

    def removeObserver_forKeyPath_(self, obs, key):
        assert self.kvo.pop(key) is obs

    def changed(self, key):
        obs = self.kvo.get(key)
        if obs is not None:
            obs.observeValueForKeyPath_ofObject_change_context_(key, self, {}, None)


class _Item(_Observable):
    def __init__(self, url):
        self.url, self._status, self._dur, self.kvo = url, 1, _Time(0), {}
        self._dur.flags = 17                       # indefinite: live
        self.events = []

    def status(self):
        return self._status

    def duration(self):
        return self._dur

    def error(self):
        return None

    def errorLog(self):
        return types.SimpleNamespace(events=lambda: self.events)


class _Player(_Observable):
    made = []

    def __init__(self, item):
        self.item, self.calls, self.kvo = item, [], {}
        self.external, self._rate, self.t, self.allows = False, 0.0, 0.0, None
        self.muted = False
        _Player.made.append(self)

    @classmethod
    def playerWithPlayerItem_(cls, item):
        return cls(item)

    def setAllowsExternalPlayback_(self, on):
        self.allows = on

    def allowsExternalPlayback(self):
        return self.allows

    def isExternalPlaybackActive(self):
        return self.external

    def route(self, on):
        """The Apple TV picked (or gone): AVFoundation tells by KVO."""
        self.external = on
        self.changed("externalPlaybackActive")

    def play(self):
        self.calls.append(("play", threading.get_ident()))
        self._rate = 1.0

    def pause(self):
        self.calls.append(("pause", threading.get_ident()))
        self._rate = 0.0

    def rate(self):
        return self._rate

    def timeControlStatus(self):
        return 2 if self._rate else 0

    def reasonForWaitingToPlay(self):
        return None

    def currentTime(self):
        return _Time(self.t)

    def currentItem(self):
        return self.item

    def replaceCurrentItemWithPlayerItem_(self, item):
        self.item = item

    def seekToTime_(self, t):
        self.calls.append(("seek", t))

    def setVolume_(self, v):
        self.calls.append(("volume", v, threading.get_ident()))

    def setMuted_(self, m):
        self.muted = m


def _plays(p):
    return [c[0] for c in p.calls if c[0] in ("play", "pause")]


class _NSObject:
    @classmethod
    def alloc(cls):
        return cls()

    def init(self):
        return self


class _View:
    def __init__(self):
        self.subviews, self.layer, self.wants = [], None, False

    @classmethod
    def alloc(cls):
        return cls()

    def initWithFrame_(self, frame):
        self.frame = frame
        return self

    def setLayer_(self, layer):
        self.layer = layer

    def setWantsLayer_(self, on):
        self.wants = on

    def addSubview_(self, v):
        self.subviews.append(v)


class _Layer:
    def __init__(self, player):
        self.player = player

    @classmethod
    def playerLayerWithPlayer_(cls, player):
        return cls(player)

    def setPlayer_(self, p):
        self.player = p

    def setBackgroundColor_(self, c):
        self.background = c


class _Picker:
    """Apple's button. Nothing here can be clicked from outside: it has no
    subviews to reach into."""
    made = []

    def __init__(self):
        self.player = self.delegate = None
        _Picker.made.append(self)

    @classmethod
    def alloc(cls):
        return cls()

    def initWithFrame_(self, frame):
        self.frame = frame
        return self

    def setPlayer_(self, p):
        self.player = p

    def setDelegate_(self, d):
        self.delegate = d

    def isAccessibilityElement(self):
        return False

    def accessibilityChildren(self):
        return list(getattr(self, "parts", ()))

    def setRoutePickerButtonBordered_(self, on):
        self.bordered = on

    def setToolTip_(self, text):
        self.tip = text


class _Label:
    @classmethod
    def wrappingLabelWithString_(cls, text):
        label = cls()
        label.text = text
        return label

    def setFrame_(self, f):
        self.frame = f

    def setStringValue_(self, text):
        self.text = text


class _NSPanel:
    made = []

    def __init__(self):
        self.content, self.visible, self.closed, self.settings = _View(), False, 0, {}
        _NSPanel.made.append(self)

    @classmethod
    def alloc(cls):
        return cls()

    def initWithContentRect_styleMask_backing_defer_(self, rect, style, _b, _d):
        self.rect, self.style = rect, style
        return self

    def __getattr__(self, name):            # setTitle_, setWorksWhenModal_, ...
        if name.startswith("set") and name.endswith("_"):
            return lambda v: self.settings.__setitem__(name, v)
        raise AttributeError(name)

    def contentView(self):
        return self.content

    def orderFront_(self, _s):
        self.visible = True

    def orderOut_(self, _s):
        self.visible = False

    def close(self):
        self.visible = False
        self.closed += 1

    def center(self):
        self.settings["center"] = True

    def label(self):
        return next(v for v in self.content.subviews if isinstance(v, _Label))

    def video(self):
        return next(v for v in self.content.subviews if isinstance(v, _View))


class _Detector:
    found = True

    def __init__(self):
        self.enabled = None

    @classmethod
    def alloc(cls):
        return cls()

    def init(self):
        return self

    def setRouteDetectionEnabled_(self, on):
        self.enabled = on

    def multipleRoutesDetected(self):
        return _Detector.found


class _Center:
    def __init__(self):
        self.blocks = {}

    def addObserverForName_object_queue_usingBlock_(self, name, _obj, queue, block):
        assert queue == "main"
        self.blocks[name] = block
        return name

    def removeObserver_(self, token):
        self.blocks.pop(token, None)

    def post(self, name, note=None):
        self.blocks[name](note)


_ROUTES = "AVRouteDetectorMultipleRoutesDetectedDidChangeNotification"
_CLOSE = "NSWindowWillCloseNotification"


@pytest.fixture
def macos(monkeypatch):
    from dopeiptv.services import airplay_macos as am
    center = _Center()
    av = _module("AVFoundation", AVPlayer=_Player, AVPlayerItem=types.SimpleNamespace(
        playerItemWithURL_=_Item), AVPlayerLayer=_Layer, AVRouteDetector=_Detector)
    kit = _module("AVKit", AVRoutePickerView=_Picker)
    fd = _module("Foundation", NSObject=_NSObject,
                 NSURL=types.SimpleNamespace(URLWithString_=lambda u: u or None),
                 NSNotificationCenter=types.SimpleNamespace(defaultCenter=lambda: center),
                 NSOperationQueue=types.SimpleNamespace(mainQueue=lambda: "main"))
    ak = _module("AppKit", NSPanel=_NSPanel, NSView=_View, NSTextField=_Label,
                 NSColor=types.SimpleNamespace(blackColor=lambda: types.SimpleNamespace(
                     CGColor=lambda: "black")))
    objc = _module("objc", typedSelector=lambda _sig: (lambda f: f))
    for mod in (av, kit, fd, ak, objc):
        monkeypatch.setitem(sys.modules, mod.__name__, mod)
    monkeypatch.setitem(sys.modules, "CoreMedia", None)
    monkeypatch.setattr(am, "supported", lambda: True)
    monkeypatch.setattr(am, "_OBSERVER_CLASS", [])
    monkeypatch.setattr(am.ab, "firewall_blocks", lambda: False)
    from dopeiptv.services import media_session
    monkeypatch.setattr(media_session, "_said", set())
    for cls in (_Player, _Picker, _NSPanel):
        cls.made.clear()
    _Detector.found = True
    return am, center


def _settle(am, rx):
    """ROUTE_SETTLE_S goes by with the route as it is."""
    rx._raw_at -= am.ROUTE_SETTLE_S + 0.1
    rx._sync()


def test_nothing_plays_on_the_mac_until_the_apple_tv_has_it(qapp, macos):
    am, center = macos
    rx = am.AirPlayReceiver()
    rx.context = lambda: {"kind": "live"}
    ended = []
    rx.ended.connect(ended.append)
    assert rx.entries() == [am.NAME] and rx.knows(am.NAME)
    assert am.bundle_problem() is None
    url = "http://p/live/u/pw/1.m3u8"
    assert rx.cast(am.NAME, url, "SVT1", ["h264", "aac"]) == am.NAME
    p = _Player.made[-1]
    assert p.item.url == url and p.allows is True
    assert rx.active == am.NAME and not rx.bridged() and rx.duration == 0.0
    assert _plays(p) == ["pause"] and p.muted        # silent and still here
    assert set(p.kvo) == {"externalPlaybackActive", "timeControlStatus"}
    assert set(p.item.kvo) == {"status"}
    rx._sync()
    assert rx.state == "WAITING/ROUTE" and p.rate() == 0.0
    # Picked in Apple's menu: KVO says so from AVFoundation's own thread,
    # and the route is believed once it has held.
    t = threading.Thread(target=p.route, args=(True,))
    t.start()
    t.join()
    _pump(qapp)
    assert p.rate() == 0.0 and p.muted and rx.state == "WAITING/ROUTE"
    _settle(am, rx)
    assert p.rate() == 1.0 and not p.muted and rx.state == "PLAYING/NONE"
    assert all(c[1] == threading.get_ident() for c in p.calls if c[0] == "play")
    p.t = 12.5
    rx._sync()
    assert rx.position() == 12.5
    rx.pause()
    rx._sync()
    assert p.rate() == 0.0 and rx.state == "PAUSED/NONE"   # held, not resumed
    rx.resume()
    assert p.rate() == 1.0
    # The Apple TV goes away: silent at once, paused once that holds, over
    # after the grace.
    p.route(False)
    _pump(qapp)
    assert p.muted and rx.active == am.NAME
    _settle(am, rx)
    assert p.rate() == 0.0 and rx.active == am.NAME and not ended
    rx._lost_at -= am.ROUTE_GRACE_S + 1
    rx._sync()
    assert ended == ["airplay_route_lost"] and rx.active is None
    panel, picker = _NSPanel.made[-1], _Picker.made[-1]
    assert p.item is None and not p.kvo and not center.blocks
    assert panel.closed and picker.player is None and panel.video().layer.player is None


def test_a_route_that_blinks_neither_starts_nor_stops_the_player(qapp, macos):
    am, _ = macos
    rx = am.AirPlayReceiver()
    rx.context = lambda: {"kind": "live"}
    rx.cast(am.NAME, "http://p/live/u/pw/1.m3u8", "SVT1", ["h264", "aac"])
    p = _Player.made[-1]
    before = len(_plays(p))
    for on in (True, False, True, False, True):
        p.route(on)
        _pump(qapp)
    assert _plays(p)[before:] == [] and p.muted
    _settle(am, rx)
    assert _plays(p)[before:] == ["play"] and not p.muted
    for on in (False, True, False, True):          # moving between TVs
        p.route(on)
        _pump(qapp)
    _settle(am, rx)
    assert _plays(p)[before:] == ["play"] and not p.muted and rx.active
    rx.stop()


def test_nothing_picked_ends_the_cast_and_an_ending_is_noticed(qapp, macos):
    am, center = macos
    rx = am.AirPlayReceiver()
    rx.context = lambda: {"kind": "movie"}
    ended = []
    rx.ended.connect(ended.append)
    rx.cast(am.NAME, "http://p/movie/u/pw/7.mp4", "Film", [], start=600.0,
            duration=5400.0)
    p = _Player.made[-1]
    assert ("seek", (360000, 600, 1, 0)) in p.calls      # resumed there
    assert rx.duration == 5400.0
    p.route(True)
    _pump(qapp)
    _settle(am, rx)
    center.post("AVPlayerItemDidPlayToEndTimeNotification")
    _pump(qapp)
    assert rx.state == "IDLE/FINISHED"
    rx.stop()
    assert rx.active is None and p.item is None
    rx.cast(am.NAME, "http://p/movie/u/pw/7.mp4", "Film", [])
    rx._opened_at -= am.ROUTE_WAIT_S + 1
    rx._sync()
    assert ended == ["airplay_no_route"]


def test_the_strip_s_calls_from_other_threads_run_on_the_gui_thread(qapp, macos):
    am, _ = macos
    rx = am.AirPlayReceiver()
    rx.cast(am.NAME, "http://p/live/u/pw/1.m3u8", "SVT1", ["h264", "aac"])
    p = _Player.made[-1]
    t = threading.Thread(target=rx.set_volume, args=(0.4,))
    t.start()
    t.join()
    assert not any(c[0] == "volume" and c[1] == 0.4 for c in p.calls)
    _pump(qapp)
    vol = [c for c in p.calls if c[0] == "volume" and c[1] == 0.4]
    assert vol and vol[0][2] == threading.get_ident()
    assert rx.volume() == (0.4, False)
    rx.stop()


def test_a_transport_stream_goes_through_the_bridge(qapp, macos, stream,
                                                    monkeypatch):
    am, _ = macos
    stream(4, "live")
    monkeypatch.setattr(am.ab, "probe", lambda *a, **k: {
        "video": "h264", "audio": ["mp2"], "duration": 0.0})
    rx = am.AirPlayReceiver()
    rx.context = lambda: {"kind": "live"}
    out = {}

    def cast():
        try:
            out["name"] = rx.cast(am.NAME, "http://p/live/u/pw/1.ts", "SVT1")
        except Exception as e:                     # pragma: no cover
            out["error"] = e

    t = threading.Thread(target=cast)
    t.start()
    while t.is_alive():
        _pump(qapp, 0.02)
    assert out.get("name") == am.NAME, out
    assert rx.bridged() and rx.plan.video == "copy" and rx.plan.audio == "aac"
    p = _Player.made[-1]
    assert p.item.url == rx.bridge.url and rx.bridge.prefix in p.item.url
    assert "127.0.0.1" not in p.item.url or ab.lan_address() == "127.0.0.1"
    assert rx.bridge.prefix.strip("/") not in rx._where(p.item.url)
    folder = rx.bridge.folder
    rx.stop()
    assert not rx.bridge.hls and not os.path.exists(folder)


def test_a_direct_stream_the_tv_refuses_is_tried_once_through_the_bridge(
        qapp, macos, stream, monkeypatch, caplog):
    import logging
    caplog.set_level(logging.DEBUG, logger="dopeiptv")
    am, center = macos
    stream(4, "live")
    monkeypatch.setattr(am.ab, "probe", lambda *a, **k: {
        "video": "h264", "audio": ["aac"], "duration": 0.0})
    rx = am.AirPlayReceiver()
    rx.context = lambda: {"kind": "live"}
    rx.cast(am.NAME, "http://p/live/u/pw/1.m3u8", "SVT1", ["h264", "aac"])
    p = _Player.made[-1]
    p.route(True)
    _pump(qapp)
    _settle(am, rx)
    # The TV said no, and why: the error, with its domain and code, logged.
    err = _nserror("CoreMediaErrorDomain", -12642, "Cannot play http://p/live/u/pw/1.m3u8")
    p.item._status = 2
    center.post("AVPlayerItemFailedToPlayToEndTimeNotification", types.SimpleNamespace(
        userInfo=lambda: {"AVPlayerItemFailedToPlayToEndTimeErrorKey": err}))
    _pump(qapp)
    end = time.monotonic() + 10
    while time.monotonic() < end and p.item.url != rx.bridge.url:
        _pump(qapp, 0.05)
    assert rx.bridged() and p.item.url == rx.bridge.url
    # The same window and button: a new stream is not a new cast.
    assert len(_NSPanel.made) == 1 and len(_Picker.made) == 1
    assert _Picker.made[0].player is p and _plays(p)[-1] == "play"
    said = "\n".join(r.getMessage() for r in caplog.records)
    assert "CoreMediaErrorDomain -12642" in said and "/u/pw/" not in said
    rx.stop()


# -- zapping while casting: another channel in the same player --------------------

def test_a_zap_swaps_the_item_and_keeps_the_player_route_and_window(qapp, macos):
    am, _ = macos
    rx = am.AirPlayReceiver()
    rx.context = lambda: {"kind": "live"}
    ended = []
    rx.ended.connect(ended.append)
    rx.cast(am.NAME, "http://p/live/u/pw/1.m3u8", "SVT1")
    p = _Player.made[-1]
    p.route(True)
    _pump(qapp)
    _settle(am, rx)
    assert rx.state == "PLAYING/NONE" and not p.muted
    # Another channel: direct HLS goes direct, into the same AVPlayer - no
    # new player, no new window, no new button, the Apple TV stays picked.
    assert rx.cast(am.NAME, "http://p/live/u/pw/2.m3u8", "SVT2") == am.NAME
    assert len(_Player.made) == 1 and len(_NSPanel.made) == 1
    assert len(_Picker.made) == 1 and _Picker.made[0].player is p
    assert not _NSPanel.made[0].closed and _NSPanel.made[0].visible
    assert p.item.url == "http://p/live/u/pw/2.m3u8" and not rx.bridged()
    assert _plays(p)[-1] == "play" and not p.muted   # on the TV at once
    # The route goes while the TV loads the new item: not the end of the
    # cast, however long the ordinary grace would have been.
    p.item._status = 0
    p.route(False)
    _pump(qapp)
    _settle(am, rx)
    rx._lost_at -= am.ROUTE_GRACE_S + 5
    rx._sync()
    assert rx.active == am.NAME and not ended
    p.item._status = 1                              # loaded; the route is back
    rx._sync()
    assert rx.active == am.NAME and not ended       # a grace from now
    p.route(True)
    _pump(qapp)
    _settle(am, rx)
    assert rx.state == "PLAYING/NONE" and _plays(p)[-1] == "play" and not ended
    # A route that really went still ends it - after the swap's grace.
    rx.cast(am.NAME, "http://p/live/u/pw/3.m3u8", "SVT3")
    p.item._status = 0
    p.route(False)
    _pump(qapp)
    _settle(am, rx)
    rx._swapped_at -= am.SWAP_GRACE_S + 1
    rx._lost_at -= am.ROUTE_GRACE_S + 1
    rx._sync()
    assert ended == ["airplay_route_lost"] and rx.active is None


def test_a_new_stream_gives_the_apple_tv_its_own_time_to_reach_it(qapp, macos):
    """A seek in the archive is a new stream in the same player: the time
    the Apple TV has to reach it starts then, not when the route came up -
    or "has not reached this Mac" came at once, a false alarm."""
    am, _ = macos
    rx = am.AirPlayReceiver()
    rx.context = lambda: {"kind": "live"}
    rx.cast(am.NAME, "http://p/live/u/pw/1.m3u8", "SVT1")
    p = _Player.made[-1]
    p.route(True)
    _pump(qapp)
    _settle(am, rx)
    assert rx._external
    rx._external_since = time.monotonic() - 10 * am.UNREACHED_S
    rx.cast(am.NAME, "http://p/live/u/pw/2.m3u8", "SVT1")
    assert time.monotonic() - rx._external_since < 5
    assert not rx._said_unreached
    rx.stop()


def test_a_bridge_still_being_readied_is_not_unreached(qapp, macos):
    """A seek starts a new bridge while the Apple TV still plays the old
    stream: until the player is handed the new playlist, the TV cannot have
    asked it - "has not reached this Mac" came during every slow seek."""
    am, _ = macos
    rx = am.AirPlayReceiver()
    rx.context = lambda: {"kind": "live"}
    told = []
    rx.problem.connect(told.append)
    rx.cast(am.NAME, "http://p/live/u/pw/1.m3u8", "SVT1")
    p = _Player.made[-1]
    p.route(True)
    _pump(qapp)
    _settle(am, rx)
    rx.bridged = lambda: True                        # a new bridge, readied meanwhile
    rx.bridge.remote_seen = False
    rx.bridge.url = "http://192.168.1.2:9/tok/index.m3u8"
    rx._external_since = time.monotonic() - 10 * am.UNREACHED_S
    rx._sync_player(p)
    assert told == [] and not rx._said_unreached
    rx._opened_url = rx.bridge.url                   # handed over, and never asked
    rx._sync_player(p)
    assert told == ["airplay_unreachable"]
    rx.stop()


def test_a_seek_in_the_same_channel_does_not_ask_the_archive_twice(qapp, macos, monkeypatch):
    """The channel on the TV went through the bridge: a seek's pieces are
    that channel, so its stream is planned as before - no look into the
    archive, one more opening of it seconds before the stream."""
    am, _ = macos
    rx = am.AirPlayReceiver()
    rx.active = am.NAME
    rx.plan = ab.Plan(direct=False, url="http://p/live/1.ts", live=True, video="copy",
                      audio="aac")

    def no_probe(*_a, **_k):
        raise AssertionError("the archive was probed")
    monkeypatch.setattr(am.ab, "probe", no_probe)
    monkeypatch.setattr(am.ab, "firewall_blocks", lambda: False)
    started = []
    monkeypatch.setattr(rx.bridge, "available", lambda: True)
    monkeypatch.setattr(rx.bridge, "start", lambda plan, *a, **k: started.append(plan) or "x")
    monkeypatch.setattr(rx.bridge, "wait_ready", lambda **k: True)
    rx.bridge.url = "http://lan/tok/index.m3u8"
    monkeypatch.setattr(rx, "_open_blocking", lambda *a: None)

    class Feed:
        first_url = "http://p/timeshift/u/pw/60/2026-11-18:06-19/1.ts"
    rx._ready({"url": "http://p/live/1.ts", "source": "http://p/live/1.ts", "codecs": [],
               "live": True, "track": 0, "start": 0.0, "duration": 0.0, "settle": False,
               "generation": rx._generation, "feed": Feed()}, False)
    assert started and started[0].audio == "aac" and started[0].video == "copy"


def test_the_airplay_window_floats_over_the_app_only_while_it_is_in_front(qapp, macos):
    am, _ = macos
    rx = am.AirPlayReceiver()
    rx.context = lambda: {"kind": "live"}
    rx.cast(am.NAME, "http://p/live/u/pw/1.m3u8", "SVT1")
    assert _NSPanel.made[-1].settings.get("setHidesOnDeactivate_") is True
    rx.stop()


def test_a_zap_to_an_unknown_stream_looks_into_it_once_the_tv_let_go(
        qapp, macos, stream, monkeypatch):
    """A zap knows nothing of the next channel. HEVC in a provider's HLS
    plays on an Apple TV with a black picture, so the stream is looked
    into first - after the TV has paused the last one and the provider had
    its moment, so the account sees one connection at a time - and HEVC
    goes through the bridge. A channel cast before is not looked into
    again; one watched privately is not remembered."""
    from dopeiptv.core import privacy
    am, _ = macos
    stream(4, "live")
    monkeypatch.setattr(am, "SETTLE_S", 0.002)
    monkeypatch.setattr(am, "ZAP_SETTLE_S", 0.001)
    order, probed = [], []
    real_sleep = time.sleep

    def sleep(s):
        if s == am.ZAP_SETTLE_S:
            order.append(("wait",))
        real_sleep(s)

    monkeypatch.setattr(am, "time", types.SimpleNamespace(
        monotonic=time.monotonic, time=time.time, sleep=sleep))
    what = {"http://p/live/u/pw/1.m3u8": "h264", "http://p/live/u/pw/2.m3u8": "hevc",
            "http://p/live/u/pw/3.m3u8": "h264"}

    def probe(url, *a, **k):
        assert k.get("timeout", 99) <= 8                 # a zap waits for it
        probed.append(url)
        order.append(("probe", _plays(_Player.made[-1])[-1:] if _Player.made else []))
        return {"video": what[url], "audio": ["aac"], "duration": 0.0}

    monkeypatch.setattr(am.ab, "probe", probe)
    rx = am.AirPlayReceiver()
    rx.context = lambda: {"kind": "live"}
    out = {}

    def cast(url, settle=False):
        def run():
            try:
                out["name"] = rx.cast(am.NAME, url, "TV", settle=settle)
            except Exception as e:                 # pragma: no cover
                out["error"] = e
        out.clear()
        t = threading.Thread(target=run)
        t.start()
        while t.is_alive():
            _pump(qapp, 0.02)
        assert out.get("name") == am.NAME, out

    cast("http://p/live/u/pw/1.m3u8")
    p = _Player.made[-1]
    assert probed == ["http://p/live/u/pw/1.m3u8"] and not rx.bridged()
    assert p.item.url == "http://p/live/u/pw/1.m3u8"     # H.264: the TV fetches it
    p.route(True)
    _pump(qapp)
    _settle(am, rx)
    assert _plays(p)[-1] == "play"
    order.clear()
    cast("http://p/live/u/pw/2.m3u8", settle=True)       # a zap to HEVC
    # The TV let go first - paused, no wait: as quick as its own swap.
    assert order[0] == ("probe", ["pause"]), order
    assert rx.bridged() and rx.plan.video == "copy"
    assert p.item.url == rx.bridge.url
    assert len(_Player.made) == 1 and len(_NSPanel.made) == 1
    cast("http://p/live/u/pw/1.m3u8", settle=True)       # back: known, not looked into
    assert probed == ["http://p/live/u/pw/1.m3u8", "http://p/live/u/pw/2.m3u8"]
    assert not rx.bridged() and p.item.url == "http://p/live/u/pw/1.m3u8"
    cast("http://p/live/u/pw/2.m3u8", settle=True)       # HEVC known: the bridge
    assert len(probed) == 2 and rx.bridged()
    # Watched privately: looked into, never remembered. From the bridge,
    # the converter goes first and the provider has its moment before the look.
    monkeypatch.setattr(privacy, "playing_private", lambda: True)
    order.clear()
    cast("http://p/live/u/pw/3.m3u8", settle=True)
    assert order[0] == ("wait",) and order[1][0] == "probe", order
    cast("http://p/live/u/pw/3.m3u8", settle=True)
    assert probed[2:] == ["http://p/live/u/pw/3.m3u8"] * 2
    assert all(len(k) == 64 and "u/pw" not in k for k in rx._seen)
    rx.stop()


def test_a_zap_through_the_bridge_stops_the_old_converter_first(
        qapp, macos, stream, monkeypatch):
    am, _ = macos
    stream(4, "live")
    monkeypatch.setattr(am, "SETTLE_S", 0.0)
    monkeypatch.setattr(am.ab, "probe", lambda *a, **k: {
        "video": "h264", "audio": ["mp2"], "duration": 0.0})
    rx = am.AirPlayReceiver()
    rx.context = lambda: {"kind": "live"}
    out = {}

    def cast(url, settle=False):
        def run():
            try:
                out["name"] = rx.cast(am.NAME, url, "TV", settle=settle)
            except Exception as e:                 # pragma: no cover
                out["error"] = e
        out.clear()
        t = threading.Thread(target=run)
        t.start()
        while t.is_alive():
            _pump(qapp, 0.02)
        assert out.get("name") == am.NAME, out

    cast("http://p/live/u/pw/1.ts")
    p = _Player.made[-1]
    p.route(True)
    _pump(qapp)
    _settle(am, rx)
    first, old_proc = rx.bridge.folder, rx.bridge._proc
    stopped = []
    real_stop = rx.bridge.stop
    monkeypatch.setattr(rx.bridge, "stop", lambda: (stopped.append(
        rx.bridge._proc is old_proc), real_stop()))
    cast("http://p/live/u/pw/2.ts", settle=True)
    # The old converter went before the new one asked the provider; the new
    # one serves under a new token, in the same player and window.
    assert stopped and stopped[0] is True and old_proc.poll() is not None
    assert not os.path.exists(first) and rx.bridge.running()
    assert p.item.url == rx.bridge.url and rx.bridged()
    assert len(_Player.made) == 1 and len(_NSPanel.made) == 1
    assert rx.active == am.NAME
    rx.stop()


def _until(qapp, done, secs=5.0):
    end = time.monotonic() + secs
    while not done():
        assert time.monotonic() < end, "it never came"
        _pump(qapp, 0.02)


def _nserror(domain, code, text, under=None):
    return types.SimpleNamespace(
        domain=lambda: domain, code=lambda: code, localizedDescription=lambda: text,
        userInfo=lambda: {"NSUnderlyingError": under} if under else {})


def test_apple_s_button_is_in_a_window_of_its_own(qapp, macos):
    am, center = macos
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QDialog, QWidget
    dialog = QDialog()
    rx = am.AirPlayReceiver()
    row = rx.dialog_row(dialog)
    label, button = rx._row
    assert label.text() == am.tr("airplay_note") and button.isHidden()
    # Plain Qt in the dialog: no native view of Apple's inside a Qt widget.
    for w in [row, *row.findChildren(QWidget)]:
        assert not w.testAttribute(Qt.WidgetAttribute.WA_NativeWindow)
    rx.cast(am.NAME, "http://p/live/u/pw/1.m3u8", "SVT1", ["h264", "aac"])
    p = _Player.made[-1]
    assert len(_NSPanel.made) == 1 and len(_Picker.made) == 1
    panel, picker = _NSPanel.made[0], _Picker.made[0]
    assert picker.player is p and picker.delegate is rx._obs
    video = panel.video()
    assert video.layer.player is p and video.wants        # the video output
    assert panel.visible and panel.settings["setWorksWhenModal_"] is True
    assert panel.settings["setFloatingPanel_"] is True
    assert panel.settings["setReleasedWhenClosed_"] is False
    # Apple's HUD style, small, and nothing but the button and the video
    # output: what the cast does is said in the cast strip.
    assert panel.style & am_hud(am)
    (_x, _y), (w, h) = panel.rect
    assert w <= 200 and h <= 160, panel.rect
    assert (video.frame[1][0], video.frame[1][1]) == (160.0, 90.0)
    assert [type(v) for v in panel.content.subviews] == [_View, _Picker]
    assert rx.waiting_for_route()
    assert not button.isHidden() and label.text() == am.tr("airplay_pick_window")
    # The dialog's list refreshed, the row redrawn, another stream: the same
    # window and button, never made again.
    rx._show_row()
    rx._open("http://p/live/u/pw/2.m3u8", 0.0, 0.0)
    assert len(_NSPanel.made) == 1 and len(_Picker.made) == 1 and picker.player is p
    # Apple's menu tells the delegate; the app clicks nothing itself.
    rx._obs.routePickerViewWillBeginPresentingRoutes_(picker)
    rx._obs.routePickerViewDidEndPresentingRoutes_(picker)
    _pump(qapp)
    assert rx._menu_timer.isActive()
    p.route(True)
    _pump(qapp)
    _settle(am, rx)
    assert label.text() == am.tr("airplay_on_tv_window")
    assert not rx.waiting_for_route()
    # Closed once on the TV: the cast goes on, and the dialog brings it back.
    center.post(_CLOSE)
    panel.visible = False
    _pump(qapp)
    assert rx.active == am.NAME
    button.click()
    assert panel.visible
    rx.stop()
    assert panel.closed and picker.player is None and picker.delegate is None
    assert video.layer.player is None
    assert button.isHidden() and label.text() == am.tr("airplay_note")
    dialog.deleteLater()
    _pump(qapp)


def am_hud(am):
    return 1 << 13          # NSWindowStyleMaskHUDWindow


def test_apple_s_button_opens_under_the_pointer_and_takes_the_keyboard(qapp, macos,
                                                                       monkeypatch):
    """Fewer steps: the window opens with Apple's button where the click
    that cast to AirPlay was, as the key window with the button focused,
    Apple TVs first in Apple's menu - each step only where AppKit offers it
    (nothing reached into: the menu is still Apple's to open)."""
    am, _center = macos
    calls = []
    monkeypatch.setattr(_NSPanel, "makeKeyAndOrderFront_",
                        lambda self, _s: (calls.append("key"), setattr(self, "visible", True)),
                        raising=False)
    monkeypatch.setattr(_NSPanel, "makeFirstResponder_",
                        lambda self, v: (calls.append(("first", v)), True)[1], raising=False)
    monkeypatch.setattr(_Picker, "setPrioritizesVideoDevices_",
                        lambda self, on: setattr(self, "videos_first", on), raising=False)
    monkeypatch.setattr(am, "_at_pointer", lambda w, h, b: (400.0, 700.0))
    rx = am.AirPlayReceiver()
    rx.context = lambda: {"kind": "live"}
    rx.cast(am.NAME, "http://p/live/u/pw/1.m3u8", "SVT1", ["h264", "aac"])
    panel, picker = _NSPanel.made[-1], _Picker.made[-1]
    assert panel.visible and calls == ["key", ("first", picker)]
    assert panel.settings["setFrameTopLeftPoint_"] == (400.0, 700.0)
    assert picker.videos_first is True
    # Asked for again: there with the keyboard, for Apple's list to open from.
    calls.clear()
    panel.visible = False
    rx.show_window()
    _pump(qapp)
    assert panel.visible and calls[0] == "key"
    rx.stop()


def test_where_the_pointer_is_decides_where_apple_s_button_opens(monkeypatch):
    from dopeiptv.services import airplay_macos as am
    # Qt counts down from the primary screen's top, AppKit up from its foot.
    assert am.place_at_pointer((500, 300), (0, 0, 1440, 900), 900, 180, 160,
                               (90, 120)) == (410.0, 720.0)
    # Near an edge it stays on the screen, the button as near as it can be.
    assert am.place_at_pointer((10, 890), (0, 25, 1440, 875), 900, 180, 160,
                               (90, 120)) == (0.0, 160.0)
    assert am.place_at_pointer((1435, 30), (0, 25, 1440, 875), 900, 180, 160,
                               (90, 120)) == (1260.0, 875.0)
    # The cast card first: its top right, 16 points in from its corner.
    assert am.place_in((300, 100, 700, 400), (0, 25, 1440, 875), 900,
                       180, 160) == (804.0, 784.0)
    assert am.place_in((1300, 100, 700, 400), (0, 25, 1440, 875), 900,
                       180, 160) == (1260.0, 784.0)       # kept on the screen
    assert am._in_anchor(None, 180, 160) is None
    assert am._in_anchor((0, 0, 100, 400), 180, 160) is None   # too narrow
    monkeypatch.setattr(am, "_in_anchor", lambda a, w, h: ("card", a) if a else None)
    monkeypatch.setattr(am, "_at_pointer", lambda *_a: "pointer")
    assert am._Panel.place((1, 2, 700, 400)) == ("card", (1, 2, 700, 400))
    assert am._Panel.place(None) == "pointer"
    # Nothing known of the pointer: the cast card, or beside the window in front.
    monkeypatch.setattr(am, "_at_pointer", lambda *_a: None)
    assert am._Panel.place((1, 2, 700, 400)) == ("card", (1, 2, 700, 400))
    monkeypatch.setattr(am, "_beside_front_window", lambda w: ("beside", w))
    assert am._Panel.place() == ("beside", am._Panel.W)


def test_apple_s_menu_opens_by_itself_and_never_once_the_tv_has_it(qapp, macos):
    am, _center = macos
    rx = am.AirPlayReceiver()
    rx.cast(am.NAME, "http://p/live/u/pw/1.m3u8", "SVT1", ["h264", "aac"])
    panel = _NSPanel.made[-1]
    seen = lambda: (panel.settings["setAlphaValue_"] == 1.0, not panel.settings["setIgnoresMouseEvents_"])  # noqa: E731
    assert rx._open_timer.isActive() and panel.visible and seen() == (False, False)
    rx._open_menu()                     # a button that takes no press: shown, by hand
    assert seen() == (True, True) and not rx._unveil_timer.isActive()
    rx._panel.veil(True)
    pressed = []
    _Picker.made[-1].parts = [types.SimpleNamespace(
        isAccessibilityElement=lambda: True, accessibilityChildren=lambda: None,
        accessibilityPerformPress=lambda: pressed.append(1) or True)]
    rx._open_menu()
    assert pressed == [1] and rx._unveil_timer.isActive()
    rx._on_kick("menu_open")            # Apple's list is there: nothing else is shown
    assert not rx._unveil_timer.isActive() and seen() == (False, False)
    rx._ask_menu()
    rx._unveil()                        # pressed, and it never came
    assert pressed == [1, 1] and seen() == (True, True)
    pressed.pop()
    _Player.made[-1].route(True)
    _pump(qapp)
    _settle(am, rx)
    rx._open_menu()
    assert pressed == [1]
    rx.stop()
    assert not rx._open_timer.isActive()


def test_a_pause_as_the_apple_tv_takes_it_is_undone_a_person_s_is_not(qapp, macos):
    """AVPlayer paused by itself half a second after the picture moved to the
    TV, and the film stood still there. The person's own pause stands, and
    one later is the TV's remote."""
    am, _center = macos
    rx = am.AirPlayReceiver()
    rx.cast(am.NAME, "http://p/live/u/pw/1.m3u8", "SVT1", ["h264", "aac"])
    p = _Player.made[-1]
    p.route(True)
    _pump(qapp)
    _settle(am, rx)
    assert rx._external and p.rate() == 1.0
    p._rate = 0.0
    p.changed("timeControlStatus")
    _pump(qapp)
    assert p.rate() == 1.0
    rx.pause()
    _pump(qapp)
    p.changed("timeControlStatus")
    _pump(qapp)
    assert p.rate() == 0.0
    rx.resume()
    _pump(qapp)
    rx._external_since -= 2 * am.BEGINS_S
    p._rate = 0.0
    p.changed("timeControlStatus")
    _pump(qapp)
    assert p.rate() == 0.0
    rx.stop()


def test_a_film_is_handed_over_with_more_than_its_first_segment(tmp_path, monkeypatch):
    """The Apple TV reads a film's playlist again only after a segment's
    length: with one segment in it the picture stood still a while later."""
    from dopeiptv.providers import airplay_bridge as ab
    from dopeiptv.providers import cast_player
    b, plan = ab.AirPlayBridge(), types.SimpleNamespace(live=False)
    b.plan, b.made = plan, cast_player.Folder(str(tmp_path))
    b._proc = types.SimpleNamespace(poll=lambda: None)
    b.made._lists = {"main.m3u8"}
    (tmp_path / cast_player.MASTER).write_text("#EXTM3U\n")
    assert not b.ready()
    b.made._read(b"#EXTM3U\n#EXTINF:10.0,\na.m4s\n")
    assert not b.ready()
    b.made._read(b"#EXTM3U\n" + b"#EXTINF:10.0,\na.m4s\n" * 4)
    assert b.ready()
    # A slow server, a run that ended, a film shorter than that: what there is.
    b.made._read(b"#EXTM3U\n#EXTINF:10.0,\na.m4s\n")
    assert not b.ready()
    b._first_at -= ab.FILM_LEAD_WAIT_S
    assert not b.ready()        # one alone: the Apple TV stood still on it
    b.made._read(b"#EXTM3U\n" + b"#EXTINF:10.0,\na.m4s\n" * 2)
    assert b.ready()
    b.made._read(b"#EXTM3U\n#EXTINF:10.0,\na.m4s\n")
    b._first_at -= ab.FILM_ONE_WAIT_S - ab.FILM_LEAD_WAIT_S
    assert b.ready()
    b._first_at, b._proc = 0.0, types.SimpleNamespace(poll=lambda: 0)
    assert b.ready()
    b.made = None


def test_a_stream_that_never_gets_ready_on_the_tv_is_handed_over_anew(qapp, macos):
    """The Apple TV took the stream and stood at 0:00, with no error: it is
    given it again, and then the person is told."""
    am, _center = macos
    rx, ended = am.AirPlayReceiver(), []
    rx.ended.connect(ended.append)
    rx.cast(am.NAME, "http://p/live/u/pw/1.m3u8", "SVT1", ["h264", "aac"])
    p = _Player.made[-1]
    p.route(True)
    _pump(qapp)
    _settle(am, rx)
    rx.bridged = lambda: True
    rx.bridge.url, rx.bridge.before = rx._opened_url, 100.0
    plain = []
    rx.bridge.plain = lambda: plain.append(rx._loaded_again) or False
    for again in range(1, am.LOADS_AGAIN + 1):
        item = p.item
        item._status = 0
        rx._sync()
        assert p.item is item                       # it has its time first
        rx._loading_since = rx._external_since = rx._loading_since - 2 * am.LOADS_S
        rx._sync()
        assert p.item is not item and p.item.url == f"{rx.bridge.url}?{again}" and rx._loaded_again == again
    assert rx.bridge.before == 0.0 and plain == [1]     # the subtitle is the last to go
    rx._sync()                                      # ready: it plays
    assert not ended
    p.item._status = 0
    rx._loading_since = rx._external_since = rx._loading_since - 2 * am.LOADS_S
    rx.bridge.asked_at = time.monotonic()
    rx._sync()                                      # slow, but reading: left alone
    assert not ended
    rx.bridge.asked_at = 0.0
    rx._sync()
    assert ended == ["airplay_failed_play"]
    rx.stop()


def test_a_channel_with_long_pieces_begins_at_once(tmp_path):
    """SVT2 hung: pieces of 3.2 s in a list that promised 4 had the Apple TV
    wait for twelve seconds of it. The promise is what the pieces are, and
    a channel is handed over only with three times that in the list."""
    import threading
    from dopeiptv.providers import airplay_bridge as ab
    folder, stop = ab._Folder(str(tmp_path)), threading.Event()
    folder.live, folder._lists = True, {"main.m3u8"}
    (tmp_path / ab.PLAYLIST).write_text("#EXTM3U\n")

    def made(target, *long):
        folder.put("main.m3u8", (f"#EXTM3U\n#EXT-X-TARGETDURATION:{target}\n" + "".join(
            f"#EXTINF:{x:.5f},\nmain-0.m4s\n" for x in long)).encode(), stop)
        text = (tmp_path / "main.m3u8").read_text()
        return int(text.split("TARGETDURATION:")[1].split()[0]), folder.begins()

    assert made(4, 3.2, 3.2) == (3, False)
    assert made(4, 3.2, 3.2, 3.2) == (3, True)
    assert made(4, 3.2, 3.2, 3.2, 3.84) == (4, True)
    assert made(4, 3.2, 3.2, 3.2) == (4, False)         # never less than was said before
    folder.target = ab.LIVE_SEGMENT_S
    assert made(2, 1.92, 1.92, 1.92) == (2, False) and made(2, *[1.92] * 4) == (2, True)
    assert made(2, 2.0, 2.0, 2.0) == (2, True)
    folder.live = False                                 # a film's list is left as it is
    assert made(10, 6.0)[0] == 10


def test_a_film_begun_part_way_is_told_to_the_tv_as_the_whole_film(player):
    """After a long jump the Apple TV said 0:00 and the app 26:12."""
    player.make = [hls()]
    b = ab.AirPlayBridge()
    try:
        b.start(ab.plan("", "/films/A.mkv", ["hevc", "dts"]), start=1572.0)
        assert b.wait_ready(5)
        base = b.url.rsplit("/", 1)[0]
        text = urllib.request.urlopen(f"{base}/main.m3u8").read().decode()
        rows = text.splitlines()
        first = next(n for n, r in enumerate(rows) if r.startswith("main") and r.endswith(".m4s"))
        long = [float(r[8:].rstrip(",")) for r in rows[:first - 1] if r.startswith("#EXTINF:")]
        target = int(text.split("TARGETDURATION:")[1].split()[0])
        assert abs(sum(long) - 1572.0) < 0.1 and max(long) <= target and len(long) == text.count("#EXT-X-GAP")
        assert "TIME-OFFSET=1572.000," in text and "VERSION:8" in text
        assert "GAP" not in urllib.request.urlopen(b.url).read().decode()
        b.before = 0.0                      # a TV that will not have it: as it was made
        assert "GAP" not in urllib.request.urlopen(f"{base}/main.m3u8").read().decode()
        b.start(ab.plan("", "/films/A.mkv", ["hevc", "dts"]), start=12.0)
        assert b.before == 0.0
    finally:
        b.stop()


def test_the_time_is_the_film_s_whichever_way_the_tv_counts(qapp, macos):
    am, _center = macos
    for tv_says, clock in ((1580.0, 0.0), (3.0, 1572.0)):
        rx = am.AirPlayReceiver()
        rx.cast(am.NAME, "http://p/movie/u/pw/1.mp4", "Film", ["h264", "aac"])
        p = _Player.made[-1]
        rx.bridge.url, rx.bridge.before = "http://192.0.2.1:5/t/index.m3u8", 1572.0
        rx._open(rx.bridge.url, 1572.0, 0.0)
        assert rx.position() == 1572.0
        p.t = 0.0                           # not there yet: never 0:00 in the app
        rx._sync()
        assert rx.position() == 1572.0
        p.t = tv_says
        rx._loading_since -= am.CLOCK_S + 1
        rx._sync()
        assert rx._clock == clock and rx.position() == clock + tv_says
        p.calls.clear()
        rx.seek(1600.0)
        _pump(qapp)
        assert p.calls[-1][1][:2] == ((1600.0 - clock) * 600, 600)
        rx.bridge.url = ""
        rx.stop()


def test_the_log_names_what_the_receiver_asked_for():
    from dopeiptv.providers import airplay_bridge as ab
    b = ab.AirPlayBridge()
    assert b.asked_for() == "nothing"
    b._own = {"127.0.0.1"}
    b.gave("127.0.0.1", "main.m3u8", True)
    assert b.asked_for() == "nothing"
    b.gave("192.0.2.7", "main.m3u8", True)
    b.gave("192.0.2.7", "main-00001.m4s", True)
    assert b.asked_for() == "2 file(s), the last main-00001.m4s"


def test_the_playlist_says_a_peak_the_film_stays_under():
    from dopeiptv.providers import airplay_bridge as ab
    line = b'#EXT-X-STREAM-INF:BANDWIDTH=90000000,AVERAGE-BANDWIDTH=8000000,CODECS="hvc1"\n'
    assert ab.roomy(line) == line
    assert ab.roomy(line.replace(b"=90000000", b"=100")) == line.replace(b"=90000000", b"=20000000")


def test_an_apple_tv_is_never_told_of_hevc_s_high_tier():
    """A 4K film of it stood at 0:00 for ever; the same film without the
    word played."""
    from dopeiptv.providers import airplay_bridge as ab
    line = b'#EXT-X-STREAM-INF:BANDWIDTH=5,CODECS="hvc1.2.4.H150.B0,ec-3",FRAME-RATE=23.976\n'
    assert ab.main_tier(line) == line.replace(b"H150", b"L150")
    for other in (b'CODECS="hvc1.2.4.L150.90,ec-3"', b'CODECS="avc1.640028,mp4a.40.2"', b'NAME="H150"'):
        assert ab.main_tier(other) == other


def test_an_hdr_film_s_playlist_promises_nothing_of_its_picture():
    """A 4K HDR film with a subtitle: the Apple TV read the playlists and
    asked for no picture; the picture's own playlist, which says nothing,
    played."""
    from dopeiptv.providers import airplay_bridge as ab
    row = (b'#EXT-X-STREAM-INF:BANDWIDTH=28,AVERAGE-BANDWIDTH=27,CODECS="hvc1.2.4.L150.B0,ec-3",RESOLUTION=3840x2024,'
           b'FRAME-RATE=23.810,VIDEO-RANGE=PQ,AUDIO="audio",SUBTITLES="text"\nmain.m3u8\n')
    head = b'#EXTM3U\n#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="text",NAME="CODECS=x"\n'
    assert ab.unpromised(head + row) == head + (
        b'#EXT-X-STREAM-INF:BANDWIDTH=28,AVERAGE-BANDWIDTH=27,AUDIO="audio",SUBTITLES="text"\nmain.m3u8\n')
    sdr = row.replace(b"PQ", b"SDR")
    assert ab.unpromised(sdr) == sdr                        # what works is left as it is
    assert b"CODECS" not in ab.unpromised(sdr.replace(b"L150", b"H150"))


def test_the_picture_s_own_playlist_is_the_way_round_the_one_above_it(tmp_path):
    from dopeiptv.providers import airplay_bridge as ab
    b = ab.AirPlayBridge()
    b.folder, b.url = str(tmp_path), "http://192.0.2.1:5/t0ken/" + ab.PLAYLIST
    assert not b.plain() and b.shape()
    (tmp_path / "main.m3u8").write_text("#EXTM3U\n#EXT-X-TARGETDURATION:10\n#EXTINF:9.50000,\nmain-00000.m4s\n")
    (tmp_path / ab.PLAYLIST).write_text('#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,NAME="x"\n#EXT-X-STREAM-INF:BANDWIDTH=5\nmain.m3u8\n')
    assert not b.plain()                # the sound is beside it: the picture alone is silent
    (tmp_path / ab.PLAYLIST).write_text("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=5\nmain.m3u8\n")
    assert b.shape() == "BANDWIDTH=5; EXT-X-TARGETDURATION:10; pieces of 9.50000 s"
    assert b.plain() and b.url == "http://192.0.2.1:5/t0ken/main.m3u8" and not b.plain()
    b.folder = None

def test_the_window_steps_aside_once_the_apple_tv_holds_the_stream(qapp, macos):
    """A few seconds on the Apple TV and the AirPlay window is ordered out -
    not closed: the player keeps its layer, so the TV keeps the picture.
    The strip's AirPlay button brings it back; a route that went before the
    time was up leaves it where Apple's button can be reached."""
    am, center = macos
    rx = am.AirPlayReceiver()
    rx.cast(am.NAME, "http://p/live/u/pw/1.m3u8", "SVT1", ["h264", "aac"])
    p, panel = _Player.made[-1], _NSPanel.made[-1]
    video = panel.video()
    assert panel.visible and not rx._hide_timer.isActive()
    p.route(True)
    _pump(qapp)
    _settle(am, rx)
    assert rx._hide_timer.isActive() and panel.visible
    assert rx._hide_timer.interval() == int(am.PANEL_HIDE_S * 1000)
    rx._hide_timer.stop()
    rx._hide_panel()
    assert not panel.visible and not panel.closed
    assert video.layer.player is p and rx.active == am.NAME
    rx.show_window()
    assert panel.visible and not rx._hide_timer.isActive()
    # The route gone before the time is up: it stays.
    p.route(False)
    _pump(qapp)
    _settle(am, rx)
    rx._hide_panel()
    assert panel.visible
    rx.stop()


def test_closing_the_window_before_a_tv_is_picked_ends_the_cast(qapp, macos):
    am, center = macos
    rx = am.AirPlayReceiver()
    ended = []
    rx.ended.connect(ended.append)
    rx.cast(am.NAME, "http://p/live/u/pw/1.m3u8", "SVT1", ["h264", "aac"])
    center.post(_CLOSE)
    _pump(qapp)
    assert ended == ["airplay_no_route"] and rx.active is None
    assert _plays(_Player.made[-1]) == ["pause", "pause"]     # never played


def test_route_detection_decides_the_entry(qapp, macos, monkeypatch):
    am, center = macos
    from PyQt6.QtWidgets import QDialog
    rx = am.AirPlayReceiver()
    assert rx.entries() == [am.NAME]               # not looking: listed
    _Detector.found = False
    dialog = QDialog()
    rx.dialog_row(dialog)
    # The window opens first: Apple's parts load once it is on screen, off
    # the window's thread, and the scan waits for the answer meanwhile.
    assert rx._detector is None and not rx._detected.is_set()
    loaded_on = []
    real = am._frameworks
    monkeypatch.setattr(am, "_frameworks", lambda: (
        loaded_on.append(threading.current_thread()), real())[1])
    _until(qapp, lambda: rx._detector is not None)
    assert loaded_on[0] is not threading.main_thread()
    det = rx._detector
    assert det.enabled is True and rx._routes is None
    assert rx.entries() == [am.NAME]               # no answer yet
    rx._detect_settled()                           # it looked: none
    assert rx.entries() == []
    found = []
    rx.routes_changed.connect(found.append)
    _Detector.found = True
    center.post(_ROUTES)
    _pump(qapp)
    assert found == [True] and rx.entries() == [am.NAME]
    # The scan's worker waits for the first answer, not longer.
    _Detector.found = False
    rx._detect(True)
    out = []
    t = threading.Thread(target=lambda: out.append(rx.entries()))
    began = time.monotonic()
    t.start()
    _pump(qapp, 0.1)
    _Detector.found = True
    center.post(_ROUTES)
    while t.is_alive():
        _pump(qapp, 0.02)
    assert out == [[am.NAME]] and time.monotonic() - began < am.DETECT_SETTLE_S
    # Off with the dialog: Apple says it costs power.
    dialog.finished.emit(0)
    assert det.enabled is False and rx.entries() == [am.NAME] and rx._row is None
    # No detector to be had: still listed.
    monkeypatch.setattr(sys.modules["AVFoundation"], "AVRouteDetector", None)
    other = am.AirPlayReceiver()
    left = QDialog()
    other.dialog_row(left)
    _until(qapp, other._detected.is_set)
    assert other._detector is None and other.entries() == [am.NAME]
    dialog.deleteLater()
    _pump(qapp)


def test_a_dialog_closed_before_detection_began_leaves_it_off(qapp, macos):
    am, _center = macos
    from PyQt6.QtWidgets import QDialog
    rx = am.AirPlayReceiver()
    dialog = QDialog()
    rx.dialog_row(dialog)
    dialog.finished.emit(0)
    assert rx._detected.is_set() and not rx._detect_later.isActive()
    # Closed while Apple's parts were loading: their answer comes too late.
    rx.dialog_row(dialog)
    rx._detect_later.stop()
    dialog.finished.emit(0)
    rx._gui("detect", True)
    assert rx._detector is None and rx._detected.is_set()
    dialog.deleteLater()
    _pump(qapp)


def test_errors_and_error_log_entries_are_logged_without_logins(qapp, macos, caplog):
    import logging
    caplog.set_level(logging.DEBUG, logger="dopeiptv")
    am, center = macos
    under = _nserror("NSURLErrorDomain", -1022, "App Transport Security")
    text = am._error_text(_nserror("AVFoundationErrorDomain", -11800,
                                   "http://h/live/user1/secret1/1.m3u8", under))
    assert "AVFoundationErrorDomain -11800" in text and "NSURLErrorDomain -1022" in text
    assert "secret1" not in text and am._error_text(None) == ""
    rx = am.AirPlayReceiver()
    rx.cast(am.NAME, "http://p/live/user1/secret1/1.m3u8", "SVT1", ["h264", "aac"])
    p = _Player.made[-1]
    p.item.events = [types.SimpleNamespace(
        errorDomain=lambda: "CoreMediaErrorDomain", errorStatusCode=lambda: -12642,
        errorComment=lambda: "Playlist parse error",
        URI=lambda: "http://p/live/user1/secret1/1.m3u8")]
    center.post("AVPlayerItemNewErrorLogEntryNotification")
    _pump(qapp)
    said = "\n".join(r.getMessage() for r in caplog.records)
    assert "CoreMediaErrorDomain -12642: Playlist parse error" in said
    assert "secret1" not in said and "user1" not in said
    rx.stop()


def test_no_private_tricks_and_no_view_inside_a_qt_widget():
    src = (_REPO / "dopeiptv" / "services" / "airplay_macos.py").read_text(encoding="utf-8")
    for trick in ("performClick", "subviews()", "winId", "objc_object"):
        assert trick not in src, trick


def test_without_pyobjc_there_is_no_airplay(monkeypatch):
    from dopeiptv.services import airplay_macos as am
    monkeypatch.setitem(sys.modules, "AVKit", None)
    assert am.bundle_problem()                  # says what is missing
    if sys.platform != "darwin":
        assert not am.supported()


# -- the hub, the panel, the window ---------------------------------------------------

class _Mgr:
    def __init__(self, names, kind=""):
        self.names, self.active, self.calls, self.KIND = names, None, [], kind

    def knows(self, name):
        return name in self.names

    def entries(self):
        return list(self.names)

    def scan(self):
        return list(self.names)

    def cast(self, name, *a, **k):
        self.active = name
        return name

    def stop(self):
        self.calls.append("stop")
        self.active = None

    def shutdown(self):
        self.calls.append("shutdown")


def test_the_hub_routes_an_added_receiver_and_keeps_one_cast(monkeypatch):
    from dopeiptv.providers import casting
    cc, tv = _Mgr(["Kitchen"]), _Mgr(["TV (DLNA)"])
    tv.knows = lambda n: n.endswith("(DLNA)")
    hub = casting.CastHub(cc, tv)
    assert not hub.is_airplay("AirPlay (Apple TV)")
    ap = _Mgr(["AirPlay (Apple TV)"], "airplay")
    hub.add_receiver(ap)
    assert hub.scan() == ["AirPlay (Apple TV)", "Kitchen", "TV (DLNA)"]
    assert hub.is_airplay("AirPlay (Apple TV)") and not hub.is_airplay("Kitchen")
    hub.cast("Kitchen", "http://a", "A")
    hub.cast("AirPlay (Apple TV)", "http://a", "A")
    assert "stop" in cc.calls and hub.active == "AirPlay (Apple TV)"
    hub.cast("TV (DLNA)", "http://a", "A")
    assert "stop" in ap.calls
    hub.shutdown()
    assert "shutdown" in ap.calls


def test_the_cast_panel_shows_the_airplay_row(qapp, macos, tmp_path):
    am, _ = macos
    from PyQt6.QtCore import QSettings, QThreadPool
    from PyQt6.QtWidgets import QWidget

    from dopeiptv.providers import casting
    from dopeiptv.ui import cast_dialog
    hub = casting.CastHub(_Mgr(["Living room"]), _Mgr([]))
    rx = am.AirPlayReceiver()
    hub.add_receiver(rx)
    win = QWidget()
    win.settings = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    win.cast, win.pool, win._cast_device = hub, QThreadPool(), None
    tracks = {"audio": [{"index": 0, "codec": "aac"},
                        {"index": 1, "codec": "ac3", "lang": "swe"}],
              "subtitle": [{"index": 0, "codec": "subrip", "lang": "swe"}]}
    d = cast_dialog.CastDialog(win, "http://p/live/u/pw/1.m3u8", "SVT1",
                               tracks=tracks, probe=False)
    win.pool.waitForDone(3000)
    _pump(qapp)
    names = [d.list.item(i).text() for i in range(d.list.count())]
    assert names == [am.NAME, "Living room"]
    d.list.setCurrentRow(0)
    assert not d.airplay_row.isHidden()
    # The tracks are chosen as for a Chromecast, and go along.
    assert not any(r.isHidden() for r in d.track_rows) and d.kind_box.isHidden()
    d.subs_box.setCurrentIndex(1)
    assert not d.track_note.isHidden()
    assert d._tracks_for(am.NAME) == (None, tracks["subtitle"][0])
    shot = os.environ.get("DOPEIPTV_SHOT")
    if shot:
        d.resize(460, 380)
        d.show()
        _pump(qapp, 0.2)
        d.grab().save(shot)
    d.list.setCurrentRow(1)
    assert d.airplay_row.isHidden() and not d.track_rows[0].isHidden()
    d.close()
    win.deleteLater()
    _pump(qapp)


def test_the_cast_panel_lists_airplay_only_where_there_are_routes(
        qapp, macos, tmp_path, monkeypatch):
    am, center = macos
    monkeypatch.setattr(am, "DETECT_SETTLE_S", 0.1)
    from PyQt6.QtCore import QSettings, QThreadPool
    from PyQt6.QtWidgets import QWidget

    from dopeiptv.providers import casting
    from dopeiptv.ui import cast_dialog
    hub = casting.CastHub(_Mgr(["Living room"]), _Mgr([]), _Mgr([]))
    rx = am.AirPlayReceiver()
    hub.add_receiver(rx)
    win = QWidget()
    win.settings = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    win.cast, win.pool, win._cast_device = hub, QThreadPool(), None
    _Detector.found = False
    d = cast_dialog.CastDialog(win, "http://p/live/u/pw/1.m3u8", "SVT1",
                               tracks={}, probe=False)
    d.show()
    end = time.monotonic() + 10
    while time.monotonic() < end and not d.rescan_btn.isEnabled():
        _pump(qapp, 0.02)
    names = [d.list.item(i).text() for i in range(d.list.count())]
    assert names == ["Living room"]                # it looked and found none
    _Detector.found = True                         # an Apple TV woke up
    center.post(_ROUTES)
    _pump(qapp)
    names = [d.list.item(i).text() for i in range(d.list.count())]
    assert names == [am.NAME, "Living room"]
    d.close()
    assert rx._detector.enabled is False
    win.deleteLater()
    _pump(qapp)


def test_linux_and_windows_add_no_airplay(monkeypatch):
    from dopeiptv.ui.mw_airplay import _AirPlayMixin
    for system in ("linux", "win32"):
        monkeypatch.setattr(sys, "platform", system)
        w = types.SimpleNamespace(cast=types.SimpleNamespace(
            add_receiver=lambda _m: pytest.fail("added")))
        _AirPlayMixin._init_airplay(w)


def test_the_mac_build_bundles_and_checks_airplay():
    req = (_REPO / "requirements.txt").read_text(encoding="utf-8")
    for name in ("pyobjc-framework-AVFoundation", "pyobjc-framework-AVKit"):
        line = next(x for x in req.splitlines() if x.startswith(name))
        assert line.endswith('sys_platform == "darwin"'), line
    spec = (_REPO / "dopeiptv-mac.spec").read_text(encoding="utf-8")
    for module in ("AVFoundation", "AVKit", "Quartz"):
        assert f'"{module}"' in spec, module
    for module in ("AVFoundation", "AVKit"):
        assert module not in (_REPO / "dopeiptv.spec").read_text(encoding="utf-8")
    app = (_REPO / "dopeiptv" / "app.py").read_text(encoding="utf-8")
    assert "airplay_macos import bundle_problem" in app


def test_the_mac_app_may_load_http_media_for_airplay():
    spec = open("dopeiptv-mac.spec", encoding="utf-8").read()
    assert "NSAllowsArbitraryLoadsForMedia" in spec


def test_the_mac_app_declares_airplay_s_bonjour_services():
    spec = (_REPO / "dopeiptv-mac.spec").read_text(encoding="utf-8")
    line = next(x for x in spec.splitlines() if "'NSBonjourServices'" in x)
    assert "'_airplay._tcp'" in line and "'_raop._tcp'" in line
    for key in ("NSAllowsLocalNetworking", "NSLocalNetworkUsageDescription"):
        assert key in spec


def test_a_cast_from_the_rewind_buffer_gives_the_apple_tv_the_bridge(
        qapp, macos, stream, monkeypatch):
    """The buffer's pieces come from its loopback server: the player reads them
    here, and the Apple TV is handed the bridge's playlist on the LAN -
    never the loopback address, whatever the plan would say of it."""
    from dopeiptv.providers import cast_feed
    am, _center = macos
    stream(4, "live")
    attached = []
    monkeypatch.setattr(cast_feed.Feed, "attach", lambda self, agent="", headers=None: (
        attached.append((self, agent)), cast_feed.Pipe())[1])
    loop = "http://127.0.0.1:4321/tok/s/7.ts"
    feed = cast_feed.Feed(lambda m: (loop, 0.0, m - 2.0), 1000.0,
                          kind="rewind buffer")
    rx = am.AirPlayReceiver()
    rx.context = lambda: {"kind": "live"}
    rx.cast(am.NAME, "http://p/live/u/pw/1.m3u8", "SVT1", ["h264", "aac"],
            feed=feed)
    p = _Player.made[-1]
    try:
        assert attached and attached[0][0] is feed
        assert rx.bridged() and rx.bridge.feed is feed
        assert p.item.url == rx.bridge.url and not ab.is_loopback(p.item.url)
        assert rx.position() == 0.0 and rx.duration == 0.0
        # Each piece read with the source's own user agent.
        assert attached[0][1]
    finally:
        rx.stop()
    assert feed.closed
    _pump(qapp)


@pytest.mark.parametrize("when", ["looked into", "opened"])
def test_a_cast_stopped_while_it_was_made_ready_opens_nothing(qapp, macos, monkeypatch, when):
    """Stop while the stream was looked into: Apple's list of TVs came up
    after it, and the player held the provider's one connection."""
    am, _ = macos
    asked, go, said = threading.Event(), threading.Event(), []

    def probe(*_a, **_k):
        asked.set()
        go.wait(5)
        return {"video": "h264", "audio": ["aac"], "duration": 60.0, "tracks": {}}
    monkeypatch.setattr(am.ab, "probe", probe)
    rx = am.AirPlayReceiver()
    rx.context = lambda: {"kind": "movie"}

    def cast():
        try:
            rx.cast(am.NAME, "http://p/movie/u/pw/7.mp4", "Film", [])
        except Exception as e:      # noqa: BLE001
            said.append(getattr(e, "key", repr(e)))
    t = threading.Thread(target=cast)
    t.start()
    assert asked.wait(5)
    if when == "looked into":
        rx.stop()
        go.set()
    else:
        go.set()                    # "open" waits for this thread as Stop comes
        time.sleep(0.5)
        rx.stop()
    end = time.monotonic() + 5
    while t.is_alive() and time.monotonic() < end:
        _pump(qapp)
    _pump(qapp)
    assert said == ["cast_stopped"] and rx._player is None and rx.active is None and not _Player.made
