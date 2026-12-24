"""The player's side of the app-kept buffer: when it is used, the session's
time, seeks inside mpv's own cache versus from the store, and an end of
file or a stall answered from the store - not by the app's reconnect."""
from __future__ import annotations

from types import SimpleNamespace

from dopeiptv.core.dvr_store import Segment
from dopeiptv.core.local_buffer import BufferWindow
from dopeiptv.media.dvr_player import DvrPlayerMixin


class Settings(dict):
    def value(self, key, default=None):
        return self.get(key, default)


class Mpv(dict):
    def __init__(self, playback_time=0.0, held=None) -> None:
        super().__init__()
        self.playback_time = playback_time
        self.demuxer_cache_state = {"seekable-ranges": held or []}
        self.commands: list = []
        self.played: list[str] = []

    def command(self, *a):
        self.commands.append(a)

    def play(self, url):
        self.played.append(url)


class Session:
    def __init__(self, state="streaming") -> None:
        self.state = state
        self.server = SimpleNamespace(last_opened_t0=1000.0)
        self.segs = [Segment(i, 0, 1000.0 + 2 * i, 1002.0 + 2 * i, 188, None)
                     for i in range(50)]

    def url_for(self, seg):
        return f"local:{seg.seq}"

    def span(self):
        return self.segs[0].t0, self.segs[-1].t1

    def segment_at(self, t):
        return [s for s in self.segs if s.t0 <= t][-1]

    def segment_after(self, t):
        return next((s for s in self.segs if s.t0 > t), None)

    def next_run_after(self, t, seq=None):
        cur = next((s for s in self.segs if s.seq == seq), None) \
            if seq is not None else None
        if cur is None:
            cur = [s for s in self.segs if s.t0 <= t][-1]
        return next((s for s in self.segs
                     if s.seq > cur.seq and s.run != cur.run), None)

    def live_segment(self):
        return self.segs[-2]

    def run_of(self, seq):
        return next((s.run for s in self.segs if s.seq == seq), None)


class Player(DvrPlayerMixin):
    def __init__(self, mpv, session=None, settings=None) -> None:
        self.video = SimpleNamespace(mpv=mpv)
        self._settings = settings or Settings()
        self._dvr = session
        self._dvr_origin = 1000.0
        self._user_paused = False
        self._eof_seen = True
        self._stall_since = 5.0
        self.mpv_sets: list = []

    def _set_mpv(self, k, v):
        self.mpv_sets.append((k, v))

    def playback_position(self):
        return self.video.mpv.playback_time


def test_only_keyed_local_player_urls_skip_the_environment_proxy(monkeypatch):
    from dopeiptv.media.embedded import buffer_options
    loop = "http://127.0.0.1:41870/"
    live = loop + "a" * 24 + "/live.ts"
    relay = loop + "b" * 32 + "/"
    monkeypatch.setenv("http_proxy", "http://proxy.invalid:8080")
    for url in (live, relay + "w_" + "1" * 20 + ".ts", relay + "m_" + "2" * 24 + ".mkv?indexed=1",
                relay + "l_" + "3" * 20 + ".mp4", relay + "r_" + "4" * 20 + ".ts"):
        assert buffer_options(url) == {"stream-lavf-o": "http_proxy="}
    for url in (loop + "live.ts", live + "?next=1", live.replace("127.0.0.1", "provider.invalid"),
                live.replace("127.0.0.1", "127.0.0.1.example.org")):
        assert buffer_options(url) == {}
    monkeypatch.delenv("http_proxy")
    assert buffer_options(live) == {}


def test_reopening_a_segment_keeps_its_token_local_even_when_options_are_refused(monkeypatch):
    monkeypatch.setenv("http_proxy", "http://proxy.invalid:8080")
    session, core = Session(), Mpv()
    session.url_for = lambda seg: "http://127.0.0.1:41120/" + "a" * 24 + f"/s/{seg.seq}.ts"
    player = Player(core, session)
    player._user_paused = True
    player._dvr_open(session.segs[4])
    assert player._own_file_options
    assert core.commands == [("loadfile", session.url_for(session.segs[4]), "replace", "-1",
                              "stream-lavf-o=%11%http_proxy=")]

    def refuse(*args):
        raise RuntimeError("unsupported")

    core.command = refuse
    player._dvr_open(session.segs[5])
    assert not core.played


def test_everyone_s_unless_nerd_chose_the_player_s_way_and_not_for_hls():
    p = Player(Mpv())
    assert p._dvr_wanted("http://p.invalid/live/u/p/1.ts")
    assert p._dvr_wanted("https://p.invalid/live/u/p/1")
    assert not p._dvr_wanted("http://p.invalid/live/u/p/1.m3u8")
    assert not p._dvr_wanted("file:///tmp/x.ts")
    p._settings["nerd_rewind_player"] = "true"
    assert p._dvr_wanted("http://p.invalid/live/u/p/1.ts"), "read only while Nerd is on"
    p._settings["nerd_enabled"] = "true"
    assert not p._dvr_wanted("http://p.invalid/live/u/p/1.ts")
    p._settings["nerd_rewind_player"] = "false"
    assert p._dvr_wanted("http://p.invalid/live/u/p/1.ts")


def test_the_position_is_the_opened_segment_plus_mpvs():
    p = Player(Mpv(playback_time=7.0), Session())
    assert p._dvr_pos(7.0) == 7.0                 # opened at 1000, origin 1000
    p._dvr_open_wall = 1040.0
    assert p._dvr_pos(3.0) == 43.0
    assert p._local_position() == 47.0
    assert p._dvr_window() == BufferWindow(0.0, 100.0)


def test_a_seek_inside_mpvs_cache_is_mpvs_own():
    m = Mpv(playback_time=20.0, held=[{"start": 0.0, "end": 30.0}])
    p = Player(m, Session())
    p._dvr_seek(10.0, BufferWindow(0, 100))
    assert m.commands == [("seek", 10.0, "absolute+exact")]
    assert m.played == []


def test_further_back_opens_the_store_not_the_provider():
    m = Mpv(playback_time=20.0, held=[{"start": 15.0, "end": 30.0}])
    p = Player(m, Session())
    p._dvr_open_wall = 1060.0
    p._dvr_seek(9.0, BufferWindow(0, 100))
    assert m.played == ["local:4"]                # 1009 is in seq 4 (1008-1010)
    assert p._dvr_open_wall == 1008.0
    assert p._eof_seen is False and p._stall_since == 0.0
    assert ("pause", False) in p.mpv_sets


def test_an_end_of_file_goes_on_from_the_next_run():
    m = Mpv(playback_time=9.0)
    s = Session()
    for seg in s.segs[15:]:
        seg.run = 1                               # a reconnect at seq 15
    p = Player(m, s)
    p._dvr_open_wall = 1020.0
    assert p._dvr_on_eof() is True
    assert m.played == ["local:15"]               # the next run's first


def test_after_a_live_start_the_end_of_its_run_goes_on_to_the_next():
    """Measured on 1.7.1.375: a channel started live (the server picked the
    segment, so the player knew no segment of its own), a reconnect that
    began a new run, and the picture stood still at the run's end for good:
    the run was found from a time - where it was opened plus mpv's position
    - and the provider's bursts had carried that past the next run's start,
    so no run came after it."""
    m = Mpv(playback_time=60.0)                   # 1006 + 60: inside run 1
    s = Session()
    for seg in s.segs[15:]:
        seg.run = 1                               # the new run from seq 15
    s.server = SimpleNamespace(last_opened_t0=1006.0, last_opened=3)
    p = Player(m, s)
    assert p._dvr_on_eof() is True
    assert m.played == ["local:15"]               # run 0's end, on to run 1


def test_no_next_run_for_long_goes_on_at_live_never_stands_still(monkeypatch):
    import dopeiptv.media.dvr_player as dp
    clock = [100.0]
    monkeypatch.setattr(dp.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(dp, "QTimer", SimpleNamespace(singleShot=lambda *a: None))
    m = Mpv(playback_time=5.0)
    s = Session()
    for seg in s.segs[40:]:
        seg.run = 1
    s.next_run_after = lambda t, seq=None: None   # whatever goes wrong there
    p = Player(m, s)
    p._dvr_open_wall, p._dvr_open_seq = 1006.0, 3
    assert p._dvr_on_eof() is True and m.played == []
    clock[0] += 4.0
    assert p._dvr_on_eof() is True and m.played == []      # still waiting
    clock[0] += 2.0
    assert p._dvr_on_eof() is True
    assert m.played == ["local:48"]               # live, in the newer run


def test_going_on_at_live_never_plays_the_same_runs_end_again(monkeypatch):
    import dopeiptv.media.dvr_player as dp
    clock = [100.0]
    monkeypatch.setattr(dp.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(dp, "QTimer", SimpleNamespace(singleShot=lambda *a: None))
    m = Mpv(playback_time=5.0)
    s = Session()                                 # one run: the next not begun
    p = Player(m, s)
    p._dvr_open_wall, p._dvr_open_seq = 1006.0, 3
    for _ in range(5):
        assert p._dvr_on_eof() is True
        clock[0] += 3.0
    assert m.played == []                         # waits for the next run


def test_one_look_at_a_time_and_never_at_the_next_channel(monkeypatch):
    import dopeiptv.media.dvr_player as dp
    clock, looks = [100.0], []
    monkeypatch.setattr(dp.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(dp, "QTimer", SimpleNamespace(singleShot=lambda ms, cb: looks.append(cb)))
    p = Player(Mpv(playback_time=5.0), Session())       # the next run not begun
    p._dvr_open_wall, p._dvr_open_seq = 1006.0, 3
    for _ in range(6):                                  # the poll says it each time
        assert p._dvr_on_eof() is True
        clock[0] += 0.2
    assert len(looks) == 1
    looks.pop()()
    assert len(looks) == 1                              # still nothing: one more
    m = p.video.mpv
    p._dvr = Session()                                  # another channel by now
    p._dvr.segs[-1].run = 5
    clock[0] += 60
    looks.pop()()
    assert not looks and m.played == []


def test_the_end_of_a_short_run_does_not_reopen_it():
    # A run of one segment, read to its end within half a second: playback
    # opened that same segment again and again.
    m = Mpv(playback_time=0.3)
    s = Session()
    for seg in s.segs[37:]:
        seg.run = 1
    for seg in s.segs[38:]:
        seg.run = 2                               # 37 alone is run 1
    p = Player(m, s)
    p._dvr_open_wall = s.segs[37].t0
    p._dvr_open_seq = 37
    p._dvr_reopened = 0.0
    assert p._dvr_on_eof() is True
    assert m.played == ["local:38"]


def test_when_its_own_connection_gave_up_the_app_takes_over():
    p = Player(Mpv(playback_time=9.0), Session(state="failed"))
    assert p._dvr_on_eof() is False
    assert p._dvr_on_stall() is False


def test_once_it_gave_up_a_connection_opened_under_it_is_not_played_by_itself():
    # Auto-reconnect off: the picture stays. A connection opened under the
    # player later (a device asking the server for the channel) brings a
    # new run - never played on by itself, until the next play().
    m = Mpv(playback_time=9.0)
    s = Session(state="failed")
    for seg in s.segs[38:]:
        seg.run = 1
    p = Player(m, s)
    p._dvr_open_wall = s.segs[37].t0
    p._dvr_open_seq = 37
    assert p._dvr_on_eof() is False
    s.state = "streaming"                         # opened again under it
    for _ in range(3):
        assert p._dvr_on_eof() is False
    assert m.played == []
    s.closed, s.origin = False, 1000.0
    s.live_url = lambda: "local:live"
    p._dvr_pool = SimpleNamespace(adopt=lambda session: None)
    p._dvr_private = lambda session: None
    assert p._dvr_adopt(s) == "local:live"        # the next play()
    p._dvr_open_wall = s.segs[37].t0
    p._dvr_open_seq = 37
    assert p._dvr_on_eof() is True and m.played == ["local:38"]


def test_the_app_s_own_reconnect_plays_on_from_the_buffer_again():
    # The twin of the next play() above along the path the app's own
    # reconnect takes (_dvr_start): once it opens the buffer again, an end
    # of file goes on from the next run as ever.
    m = Mpv(playback_time=9.0)
    s = Session(state="failed")
    for seg in s.segs[38:]:
        seg.run = 1
    p = Player(m, s)
    p._dvr_open_wall = s.segs[37].t0
    p._dvr_open_seq = 37
    assert p._dvr_on_eof() is False and p._dvr_gave_up
    s.state, s.closed, s.origin = "streaming", False, 1000.0
    s.live_url = lambda: "local:live"
    p._dvr_pool = SimpleNamespace(configure=lambda *_a: None,
                                  open=lambda *_a, **_k: s)
    p._live_rewind_minutes = lambda: 30
    p._dvr_source = lambda: "p1"
    p._dvr_private = lambda session: None
    assert p._dvr_start("http://p.invalid/live/u/p/1.ts", "k") == "local:live"
    assert not p._dvr_gave_up
    p._dvr_open_wall = s.segs[37].t0
    p._dvr_open_seq = 37
    assert p._dvr_on_eof() is True and m.played == ["local:38"]


def test_a_stall_after_its_connection_ended_is_given_up_as_an_end_is():
    # Stopped or failed: the app's reconnect takes over - or, off, the
    # picture stays: a connection opened under it later is not played on
    # by a stall either, nor by an end of file after it.
    m = Mpv(playback_time=4.0)
    s = Session(state="stopped")
    p = Player(m, s)
    p._dvr_open_wall = 1030.0
    assert p._dvr_on_stall() is False and p._dvr_gave_up
    s.state = "streaming"                         # opened again under it
    assert p._dvr_on_stall() is False and p._dvr_on_eof() is False
    assert m.played == []


def test_a_recording_in_the_player_keeps_its_stream():
    m = Mpv(playback_time=9.0, held=[{"start": 5.0, "end": 30.0}])
    m["stream-record"] = "/tmp/rec.ts"
    p = Player(m, Session())
    p._dvr_seek(90.0, BufferWindow(0, 100))
    assert m.played == []
    assert p._dvr_on_eof() is False


def test_a_stall_reopens_where_it_was():
    m = Mpv(playback_time=4.0)
    p = Player(m, Session())
    p._dvr_open_wall = 1030.0
    assert p._dvr_on_stall() is True
    assert m.played == ["local:17"]               # 1034 is in seq 17


def test_the_row_marks_a_gap_and_says_so_under_the_pointer():
    from dopeiptv.i18n import tr
    s = Session()
    s.runs = lambda: [(0, 1000.0, 1050.0), (1, 1100.0, 1198.0)]
    p = Player(Mpv(), s)
    assert p._dvr_gaps(0.0, 198.0) == [round(100 / 198, 3)]
    assert p._dvr_hover(0.0, 198.0, 0.3).endswith(tr("dvr_gap")), \
        "nothing was kept between the two runs"
    assert tr("dvr_gap") not in p._dvr_hover(0.0, 198.0, 0.9)


def test_a_recording_reads_the_buffer_from_what_is_on_screen():
    s = Session()
    asked = []

    class Rec:
        stopped = False

        def stop(self):
            Rec.stopped = True

    s.record = lambda path, at: asked.append((path, at)) or Rec()
    p = Player(Mpv(playback_time=30.0), s)
    assert p._dvr_record("/tmp/x.ts")
    assert asked == [("/tmp/x.ts", 1030.0)], "from the picture on screen"
    rec = p.take_buffer_recorder()
    assert isinstance(rec, Rec) and p.take_buffer_recorder() is None
    p._buffer_rec = rec
    p._stop_buffer_record()
    assert Rec.stopped


def test_leaving_a_channel_hands_it_back_to_the_pool():
    released = []

    def release(session, *, stopped=False):
        released.append((session, stopped))

    for stop in (False, True):
        p = Player(Mpv(), Session())
        p._dvr_pool = SimpleNamespace(release=release, sessions=[])
        s = p._dvr
        if stop:
            p._end_dvr(stopped=True)
        else:
            p._end_dvr()
        assert released.pop() == (s, stop) and p._dvr is None


def test_a_wait_at_the_end_of_a_run_is_not_carried_to_the_next_channel():
    # An end of file with no run after it yet starts a wait (five seconds
    # before the player goes on at live): the channel played next begins its
    # own, not the rest of that one.
    p = Player(Mpv(), Session())
    p._dvr_eof_since = 123.0
    s = Session()
    s.closed, s.origin = False, 1000.0
    s.live_url = lambda: "local:live"
    p._dvr_pool = SimpleNamespace(configure=lambda *_a: None, open=lambda *_a, **_k: s,
                                  adopt=lambda session: session)
    p._live_rewind_minutes = lambda: 30
    p._dvr_source = lambda: "p1"
    p._dvr_private = lambda session: None
    assert p._dvr_start("http://p.invalid/live/u/p/2.ts", "k2") == "local:live"
    assert p._dvr_eof_since is None
    p._dvr_eof_since = 123.0
    s.source = "p1"
    assert p._dvr_adopt(s) == "local:live" and p._dvr_eof_since is None
