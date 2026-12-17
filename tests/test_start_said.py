"""What the player said while a stream started goes in the log when it never
came to a picture (#78: why four channels stalled was nowhere in the log) -
core/player_said.py keeps and cleans it, media/start_said.py listens. No
login, path, name or query of an address in it; a private start's words
not kept; a start that plays, or one left in a quick zap, says nothing;
one log level for every ear of the core."""
from __future__ import annotations

import logging
import time
from types import SimpleNamespace

import pytest

from dopeiptv.core import player_said as ps
from dopeiptv.core import privacy
from tests import fuzz_util as fz

XTREAM = "http://box.example:8080/live/someuser/s3cretpw/44458381.ts"


# -- the words ---------------------------------------------------------------------


def test_an_address_keeps_its_host_and_file_ending_alone():
    assert ps.address_shown(XTREAM) == "http://box.example:8080/….ts"
    assert ps.address_shown("https://u:p@cdn.example/a/b/seg-00012.PNG?token=abc") == \
        "https://cdn.example/….png?…"
    assert ps.address_shown("http://h.example/hls/segment/123") == "http://h.example/… (no file ending)"
    assert ps.address_shown("http://h.example") == "http://h.example"
    assert ps.address_shown("http://h.example/") == "http://h.example"
    assert ps.address_shown("http://[::1]:6878/ace/x.m3u8") == "http://[::1]:6878/….m3u8"
    assert ps.address_shown("http://h.example/.hidden") == "http://h.example/… (no file ending)"
    assert ps.address_shown("http://h.example/a.verylongending") == "http://h.example/… (no file ending)"
    assert ps.address_shown("http://[bad/x.ts") == "…"
    assert ps.address_shown("lavfi://") == "lavfi://…"


def test_a_message_is_one_line_with_its_addresses_cut():
    said = ps.clean(f"hls: Error when loading first segment '{XTREAM}'")
    assert said == "hls: Error when loading first segment 'http://box.example:8080/….ts'"
    # mpv's own full stop after an address stays a full stop.
    assert ps.clean(f"Failed to open {XTREAM}.") == "Failed to open http://box.example:8080/….ts."
    line = ps.clean("URL http://a.example/x/y.jpg?sig=1 is not in allowed_segment_extensions\n\x1b[31mmore")
    assert line == "URL http://a.example/….jpg?… is not in allowed_segment_extensions [31mmore"
    assert len(ps.clean("x" * 100_000)) == ps.LINE_MAX
    assert ps.clean(b"bytes \xff too") == "bytes \ufffd too"
    assert ps.clean(None) == "" and ps.clean(42) == ""
    for secret in ("someuser", "s3cretpw", "44458381", "token", "sig=1"):
        assert secret not in said + line


def test_who_said_it_is_one_of_mpvs_own_names():
    assert ps.prefix_of("ffmpeg/demuxer") == "ffmpeg/demuxer"
    assert ps.prefix_of(b"stream") == "stream"
    for odd in ("", "a b", "x" * 40, "<b>", None, 3, "ffmpeg\n"):
        assert ps.prefix_of(odd) == "mpv"


# -- a start -----------------------------------------------------------------------


def _fed(heard: ps.Heard, *messages) -> ps.Heard:
    for m in messages:
        heard.feed(*m)
    return heard


def test_only_its_own_files_words_are_kept_alike_ones_once_with_a_count():
    h = ps.Heard(1)
    h.feed("error", "stream", "said by the stream it replaced")
    h.started()
    _fed(h, *[("warn", "ffmpeg/demuxer", f"hls: Failed to open segment {n} of playlist 0")
              for n in range(2, 6)],
         ("error", "ffmpeg/demuxer", f"hls: Error when loading first segment '{XTREAM}'"),
         ("info", "cplayer", "not a level kept"), ("debug", "x", "nor this"), ("v", "x", "nor"))
    said = h.take()
    assert said.lines == [
        "ffmpeg/demuxer (warn): hls: Failed to open segment 2 of playlist 0 (x4)",
        "ffmpeg/demuxer (error): hls: Error when loading first segment "
        "'http://box.example:8080/….ts'"]
    assert h.errors == 1
    # Asked again: only what came since.
    assert not h.take()
    h.feed("fatal", "cplayer", "Something else")
    assert h.take().lines == ["cplayer (fatal): Something else"]


def test_a_start_is_bounded():
    h = ps.Heard(1)
    h.started()
    for i in range(500):
        word = chr(65 + i % 26) + chr(65 + i // 26 % 26)
        h.feed("error", "lavf", f"error {word}")
        h.feed("warn", "lavf", f"warning {word}")
    said = h.take()
    assert len(said.lines) == ps.ERRORS_MAX + ps.WARNINGS_MAX
    assert said.more == 1000 - len(said.lines)


def test_the_first_picture_keeps_nothing():
    h = ps.Heard(1)
    assert not h.picture()                          # not its own file yet
    h.started()
    h.feed("error", "x", "early trouble")
    assert h.picture() and h.pictured
    assert not h.picture()                          # once
    h.feed("error", "x", "after the picture")
    assert not h.take()


def test_a_private_start_keeps_no_words(monkeypatch):
    h = ps.Heard(1, private=True)
    h.started()
    h.feed("error", "stream", f"Failed to open {XTREAM}")
    h.feed("warn", "stream", "Some title here")
    said = h.take()
    assert said.lines == [] and said.withheld == 2
    # Private viewing begun after the start: nothing of its words either.
    h = ps.Heard(2)
    h.started()
    h.feed("error", "stream", "a title")
    h.feed("error", "stream", "a title")
    said = h.take(private=True)
    assert said.lines == [] and said.withheld == 2


def test_withheld_is_what_the_log_names_nothing_for():
    assert privacy.withheld() == (privacy.url_for_log("http://h/x.ts") == "<private>")
    assert privacy.withheld() == (privacy.for_log("x") == "<private>")


def _feeds(rng, parts):
    return [(rng.choice(("error", "warn", "fatal", "info", b"error", None, "")),
             rng.choice(("ffmpeg", "stream", "", None, b"lavf", "x" * 50)),
             "".join(rng.choice(parts) for _ in range(rng.randrange(1, 12))))
            for _ in range(rng.randrange(1, 40))]


def _heard(messages):
    h = ps.Heard(1)
    h.started()
    for m in messages:
        h.feed(*m)
    return h.take()


def test_fuzz_mpvs_words():
    # Addresses whole, with anything around them - and with a space or a
    # control character inside: no login, path or query of one is said.
    spaced = ["http://box.example:8080/live/someuser/s3cretpw/" + sep + "44458381.ts"
              for sep in (" ", "\x00", "\n", "\t", "<", "'", "\u2028")]
    spaced += ["http://box.example:8080" + sep + "/live/someuser/s3cretpw/44458381.ts"
               for sep in (" ", "\x00", "\x1b", ">")]

    def make(rng):
        return _feeds(rng, [rng.choice(fz.ODD_TEXT), XTREAM, "'", "http://[::1", "://", ".",
                            "https://u:p@h/a.ts?x=1", rng.choice(spaced)])

    def check(messages, said):
        if len(said.lines) > ps.ERRORS_MAX + ps.WARNINGS_MAX:
            return "too many lines"
        for line in said.lines:
            if len(line) > ps.LINE_MAX + 60:
                return "a line too long"
            for secret in ("s3cretpw", "someuser", "u:p@", "x=1", "\n"):
                if secret in line:
                    return f"{secret!r} in {line!r}"
        return None

    fz.fuzz("player_said", _heard, make, check=check)


def test_fuzz_mpvs_words_mangled():
    # Text of any shape: nothing raised, every line bounded.
    def make(rng):
        return _feeds(rng, [rng.choice(fz.ODD_TEXT), fz.mutate_text(rng, XTREAM),
                            fz.mutate_text(rng, "hls: Failed to open segment 3 of playlist 0")])

    def check(messages, said):
        if any(len(line) > ps.LINE_MAX + 60 for line in said.lines):
            return "a line too long"
        return None

    fz.fuzz("player_said_mangled", _heard, make, check=check)


def test_cleaning_grows_with_its_input():
    fz.linear(ps.clean, lambda n: ("http://a" + ".b" * n + " ://" * n)[:ps.TEXT_MAX * 2], 200)
    fz.linear(ps.clean, lambda n: "a" * n, 200)


# -- the player's ear --------------------------------------------------------------


@pytest.fixture
def qapp():
    pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


class _Core:
    """A core as python-mpv's: its callbacks and the levels asked."""

    def __init__(self):
        self.callbacks, self.levels = [], []

    def event_callback(self, *names):
        assert set(names) == {"start-file", "playback-restart", "end-file", "log-message"}

        def register(fn):
            self.callbacks.append(fn)
            return fn
        return register

    def set_loglevel(self, level):
        self.levels.append(level)

    def send(self, eid, level="", prefix="", text="", reason=None):
        ev = SimpleNamespace(event_id=SimpleNamespace(value=eid),
                             data=SimpleNamespace(level=level, prefix=prefix, text=text,
                                                  reason=reason))
        for fn in self.callbacks:
            fn(ev)


@pytest.fixture
def player(monkeypatch, qapp):
    from PyQt6.QtCore import QObject, pyqtSignal

    from dopeiptv.media import start_said

    class Player(start_said.StartSaidMixin, QObject):
        _said_event = pyqtSignal(int)

        def __init__(self):
            super().__init__()
            self._said_init()

    monkeypatch.setattr(start_said.QTimer, "singleShot", staticmethod(lambda *_a: None))
    clock = [1000.0]
    monkeypatch.setattr(start_said.time, "monotonic", lambda: clock[0])
    p = Player()
    p.clock = clock
    return p


def _said(caplog):
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("player:")]


def test_a_start_that_fails_says_what_mpv_said(player, qapp, caplog):
    from dopeiptv.media import start_said as ss
    core = _Core()
    with caplog.at_level(logging.INFO, logger="dopeiptv"):
        player._said_arm(core)
        assert core.levels == ["warn"] and len(core.callbacks) == 1
        core.send(ss.START_FILE)
        core.send(ss.LOG_MESSAGE, "error", "ffmpeg/demuxer",
                  f"hls: URL {XTREAM} is not in allowed_segment_extensions")
        core.send(ss.END_FILE, reason=5)              # a playlist's entry: goes on
        qapp.processEvents()
        assert _said(caplog) == []
        core.send(ss.END_FILE, reason=ss.END_ERROR)
        qapp.processEvents()
        said = _said(caplog)
        assert said == ["player: the stream did not start - mpv said:",
                        "player:   ffmpeg/demuxer (error): hls: URL http://box.example:8080/….ts "
                        "is not in allowed_segment_extensions"]
        assert "s3cretpw" not in caplog.text and "someuser" not in caplog.text
        # The next play(): this start over, the same core hooked once.
        player.clock[0] += 20
        player._said_arm(core)
        assert len(core.callbacks) == 1 and core.levels[-1] == "warn"
        player._said_stop()
        assert core.levels[-1] == "no"


def test_a_start_that_plays_or_is_left_quickly_says_nothing(player, qapp, caplog):
    from dopeiptv.media import start_said as ss
    core = _Core()
    with caplog.at_level(logging.INFO, logger="dopeiptv"):
        player._said_arm(core)
        core.send(ss.PLAYBACK_RESTART)                 # the stream before's
        core.send(ss.START_FILE)
        core.send(ss.LOG_MESSAGE, "warn", "ffmpeg/demuxer", "mpegts: Packet corrupt")
        core.send(ss.PLAYBACK_RESTART)                 # its picture
        qapp.processEvents()
        assert player._said is None and core.levels[-1] == "no"
        player.clock[0] += 60
        player._said_stop()
        # A quick zap: left within QUIET_S, nothing said.
        player._said_arm(core)
        core.send(ss.START_FILE)
        core.send(ss.LOG_MESSAGE, "error", "stream", "Failed to open http://h/x.ts")
        player.clock[0] += ss.QUIET_S - 1
        player._said_arm(core)
        # Its deadline (LISTEN_MS) is the timer's: a later start's is not ended by it.
        gen = player._said.gen
        player._said_end(gen - 1)
        assert player._said is not None
        core.send(ss.START_FILE)
        core.send(ss.LOG_MESSAGE, "error", "stream", "Failed to open http://h/y.ts")
        player._said_end(gen)
        assert player._said is None
    assert _said(caplog) == ["player: the stream did not start - mpv said:",
                             "player:   stream (error): Failed to open http://h/….ts"]


def test_a_private_start_says_only_how_much(player, qapp, caplog, monkeypatch):
    from dopeiptv.media import start_said as ss
    monkeypatch.setattr(ss.privacy, "withheld", lambda: True)
    core = _Core()
    with caplog.at_level(logging.INFO, logger="dopeiptv"):
        player._said_arm(core)
        core.send(ss.START_FILE)
        core.send(ss.LOG_MESSAGE, "error", "stream", "Failed to open http://h/A Secret Title.ts")
        player.clock[0] += 30
        player._said_stop()
    said = _said(caplog)
    assert said == ["player: the stream did not start - 1 messages from mpv, not kept: "
                    "it played privately"]
    assert "Secret" not in caplog.text


def test_one_level_for_every_ear_of_the_core(player):
    from dopeiptv.media import start_said as ss
    p = SimpleNamespace()
    assert ss.core_level(p) == "no"
    p._kw_loud = True
    assert ss.core_level(p) == "error"
    p._kw_loud, p._deint_loud = False, True
    assert ss.core_level(p) == "error"
    p._said_loud = True
    assert ss.core_level(p) == "warn"
    # A core that takes no ear: nothing listened to, nothing raised.
    player._said_arm(SimpleNamespace())
    player._said_arm(None)
    assert player._said is None
    # The ClearKey ear made quiet while a start listens leaves it at "warn".
    from dopeiptv.media import key_watch
    core = _Core()
    player._said_arm(core)
    k = SimpleNamespace(_kw_loud=True, _said_loud=True, _kw_core=None)
    key_watch.KeyWatchMixin._kw_quiet(k, core)
    assert core.levels[-1] == "warn"


def test_a_real_core_says_why_a_start_failed_and_nothing_for_one_that_plays(qapp, caplog):
    try:
        import locale

        import mpv
        locale.setlocale(locale.LC_NUMERIC, "C")
        core = mpv.MPV(vo="null", ao="null", terminal=False, ytdl=False)
    except Exception as e:                       # no libmpv on this machine
        pytest.skip(f"libmpv not here: {e}")
    from PyQt6.QtCore import QObject, pyqtSignal

    from dopeiptv.media import start_said

    class Player(start_said.StartSaidMixin, QObject):
        _said_event = pyqtSignal(int)

        def __init__(self):
            super().__init__()
            self._said_init()

    def wait(until, seconds=10.0):
        end = time.monotonic() + seconds
        while time.monotonic() < end and not until():
            qapp.processEvents()
            time.sleep(0.02)

    p = Player()
    try:
        with caplog.at_level(logging.INFO, logger="dopeiptv"):
            p._said_arm(core)
            core.play("av://lavfi:testsrc=duration=3:size=160x120:rate=25")
            wait(lambda: p._said is None)
            if p._said is not None:
                pytest.skip("this libmpv cannot open lavfi's test picture")
            assert _said(caplog) == []
            p._said_arm(core)
            core.play("av://lavfi:nosuchfilter=1")
            wait(lambda: _said(caplog))
        said = _said(caplog)
        assert said and said[0] == "player: the stream did not start - mpv said:"
        assert any("(error)" in s for s in said[1:])
    finally:
        p._said_stop()
        core.terminate()
