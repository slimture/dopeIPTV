"""VLC's user agent for a stream's server that turns dopeIPTV's away (#77):
a 403 to the app's own puts the server on trial as VLC, let in it keeps
VLC's for the run - the player, the rewind buffer and the look at a failed
stream all send it then -, refused again it is never tried again."""
from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from dopeiptv.core import agent_fallback as af
from dopeiptv.core import nerd
from dopeiptv.core.dvr_ingest import Ingest, wait_until
from dopeiptv.core.dvr_store import SegmentStore
from dopeiptv.providers import diagnostics as diag

URL = "http://iptv.example:8080/live/one.ts"


@pytest.fixture(autouse=True)
def fresh():
    af.forget()
    yield
    af.forget()


class S(dict):
    def value(self, key, default=None):
        return self.get(key, default)


# -- the servers and their state ---------------------------------------------

def test_a_server_is_its_scheme_host_and_port_never_its_path_or_login():
    assert af.server_of(URL) == ("http", "iptv.example", 8080)
    assert af.server_of("http://user:pw@IPTV.example:8080/x?token=1") == \
        ("http", "iptv.example", 8080)
    assert af.server_of("https://cdn.example/a.m3u8") == ("https", "cdn.example", 443)
    assert af.server_of("http://cdn.example/a") == ("http", "cdn.example", 80)
    for no in ("", None, "rtsp://cam.example/1", "file:///x.ts", "udp://239.0.0.1:1234",
               "http://127.0.0.1:6878/ace/getstream", "http://localhost/x", "http://[::1]/x",
               "http:///nothing", "http://bad:port/x"):
        assert af.server_of(no) is None, no


def test_a_403_to_the_apps_own_puts_the_server_on_trial_as_vlc():
    assert af.agent(URL) == af.DEFAULT
    assert af.refused(URL, af.DEFAULT) is True
    # The same server, any path or login: VLC's while on trial.
    assert af.agent("http://iptv.example:8080/movie/2.mkv") == af.OTHER
    assert af.agent("http://u:p@iptv.example:8080/x") == af.OTHER
    assert not af.chosen(URL)
    af.answered(URL, af.OTHER)
    assert af.chosen(URL)
    assert af.agent(URL) == af.OTHER
    # Another server, another port: untouched.
    assert af.agent("http://iptv.example:8081/live/one.ts") == af.DEFAULT
    assert af.agent("https://iptv.example:8080/live/one.ts") == af.DEFAULT


def test_refused_as_vlc_too_the_apps_own_again_and_never_tried_again():
    assert af.refused(URL, af.DEFAULT)
    assert af.refused(URL, af.OTHER) is False
    assert af.agent(URL) == af.DEFAULT
    assert af.refused(URL, af.DEFAULT) is False, "tried again in the same run"
    assert af.agent(URL) == af.DEFAULT


def test_a_user_agent_the_person_or_the_playlist_chose_is_never_replaced():
    assert af.refused(URL, "TiviMate/5.1.6 (Android 12)") is False
    assert af.refused(URL, "") is False
    assert af.refused(URL, None) is False
    assert af.agent(URL) == af.DEFAULT
    af.answered(URL, af.OTHER)              # no trial: nothing kept
    assert not af.chosen(URL)


def test_kept_for_a_bounded_number_of_servers(monkeypatch):
    monkeypatch.setattr(af, "MAX_SERVERS", 3)
    for n in range(5):
        af.refused(f"http://s{n}.example/x", af.DEFAULT)
    assert len(af._STATE) == 3
    assert af.agent("http://s0.example/x") == af.DEFAULT
    assert af.agent("http://s4.example/x") == af.OTHER


def test_the_agents_are_the_apps_and_nerds_vlc_preset():
    assert af.DEFAULT == nerd.DEFAULT_UA
    assert af.OTHER == nerd.UA_PRESETS["vlc"]


# -- one try of its own --------------------------------------------------------

class Answer:
    def __init__(self, code):
        self.status_code = code
        self.closed = False

    def close(self):
        self.closed = True


def asks(codes):
    seen = []

    def get(url, **kw):
        seen.append((url, kw))
        code = codes.pop(0)
        if isinstance(code, Exception):
            raise code
        ans = Answer(code)
        seen[-1] = (url, kw, ans)
        return ans
    return seen, get


def test_try_other_asks_once_as_vlc_with_the_channels_other_headers():
    seen, get = asks([200])
    assert af.try_other(URL, {"User-Agent": af.DEFAULT, "Referer": "https://site.example/"},
                        get=get) is True
    url, kw, ans = seen[0]
    assert url == URL and kw["stream"] is True
    assert kw["headers"] == {"Referer": "https://site.example/", "User-Agent": af.OTHER}
    assert ans.closed, "the stream was left open"
    assert af.chosen(URL)
    # Never a second request for that server this run.
    assert af.try_other(URL, get=get) is False
    assert len(seen) == 1


def test_try_other_refused_or_unanswered_is_not_tried_again():
    seen, get = asks([403])
    assert af.try_other(URL, get=get) is False
    assert af.agent(URL) == af.DEFAULT
    other = "http://down.example/live/1.ts"
    seen2, get2 = asks([OSError("no route")])
    assert af.try_other(other, get=get2) is False
    assert af.agent(other) == af.DEFAULT
    assert af.try_other(URL, get=get) is False and af.try_other(other, get=get2) is False
    assert len(seen) == 1 and len(seen2) == 1


# -- the player ------------------------------------------------------------------

def test_the_player_says_vlc_to_a_server_that_let_vlc_in():
    off = nerd.Nerd(S())
    assert off.stream_options(None, URL)["user-agent"] == af.DEFAULT
    af.refused(URL, af.DEFAULT)
    af.answered(URL, af.OTHER)
    assert off.stream_options(None, URL)["user-agent"] == af.OTHER
    # The buffer's own address mpv opens on this computer changes nothing.
    assert off.stream_options(None, URL, "http://127.0.0.1:5000/t/live.ts")["user-agent"] == af.OTHER
    assert off.stream_options(None, "http://other.example/x")["user-agent"] == af.DEFAULT
    # The person's own, and the playlist's own, still win.
    mine = nerd.Nerd(S(nerd_enabled="true", nerd_user_agent="Mine/1"))
    assert mine.stream_options(None, URL)["user-agent"] == "Mine/1"
    theirs = SimpleNamespace(user_agent="Theirs/2", header_dict=lambda: {})
    assert off.stream_options(None, URL, extras=theirs)["user-agent"] == "Theirs/2"
    # nerd.user_agent for a stream's address, the app's own for the API.
    on = nerd.Nerd(S(nerd_enabled="true"))
    assert on.user_agent(None, URL) == af.OTHER
    assert on.user_agent(None) == af.DEFAULT


# -- the look at a failed stream --------------------------------------------------

def by_agent(let_in):
    """A server that lets in only the user agents *let_in* accepts."""
    seen = []

    def get(url, **kw):
        ua = (kw.get("headers") or {}).get("User-Agent", "")
        seen.append(ua)
        return Answer(200 if let_in(ua) else 403)
    return seen, get


def test_stream_check_learns_vlc_from_a_403(monkeypatch):
    seen, get = by_agent(lambda ua: ua.startswith("VLC/"))
    monkeypatch.setattr(diag.requests, "get", get)
    assert diag.stream_check(URL) == (403, True)
    assert seen == [af.DEFAULT, af.OTHER]
    assert af.chosen(URL)
    # Asked again: as VLC at once, nothing more to learn.
    assert diag.stream_check(URL) == (200, False)
    assert seen[-1] == af.OTHER
    assert diag.stream_status(URL) == 200


def test_stream_check_a_403_for_everyone_is_still_a_403(monkeypatch):
    seen, get = by_agent(lambda ua: False)
    monkeypatch.setattr(diag.requests, "get", get)
    assert diag.stream_check(URL) == (403, False)
    assert diag.stream_check(URL) == (403, False)
    assert seen == [af.DEFAULT, af.OTHER, af.DEFAULT], "VLC's asked more than once"


def test_stream_check_never_replaces_the_playlists_own_agent(monkeypatch):
    from dopeiptv.core import stream_extras
    seen, get = by_agent(lambda ua: ua.startswith("VLC/"))
    monkeypatch.setattr(diag.requests, "get", get)
    ext = SimpleNamespace(header_dict=lambda: {"User-Agent": "Theirs/1"})
    monkeypatch.setattr(stream_extras, "of", lambda url, use=False: ext)
    assert diag.stream_check(URL) == (403, False)
    assert seen == ["Theirs/1"]
    assert not af.chosen(URL)


def test_the_full_look_asks_as_vlc_on_a_403(monkeypatch):
    seen, get = by_agent(lambda ua: ua.startswith("VLC/"))
    monkeypatch.setattr(diag.requests, "get", get)
    assert "403" in diag._probe_url(URL)
    assert seen == [af.DEFAULT, af.OTHER]
    assert af.chosen(URL)


# -- the rewind buffer -----------------------------------------------------------

def packet(n: int) -> bytes:
    return b"\x47" + n.to_bytes(4, "big") + b"x" * 183


class Resp:
    def __init__(self, code, headers):
        self.status_code = code
        self.request = SimpleNamespace(headers=dict(headers or {}))

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_content(self, _n):
        for i in range(400):
            yield packet(i) * 7

    def close(self):
        pass


class Slow(Ingest):
    # A backoff long enough that a try counted as a failure would show.
    BACKOFF = 5.0


def test_the_buffer_asks_again_at_once_as_vlc_and_keeps_it(tmp_path):
    asked = []

    def opener(url, **kw):
        ua = (kw.get("headers") or {}).get("User-Agent", "")
        asked.append(ua)
        return Resp(200 if ua.startswith("VLC/") else 403, kw.get("headers"))

    s = SegmentStore(tmp_path / "s", 60, 10**9, min_free=0)
    ing = Slow(URL, s, opener=opener)
    began = time.monotonic()
    ing.start()
    assert wait_until(lambda: s.newest() is not None, 10)
    assert time.monotonic() - began < 4.0, "waited a backoff before asking as VLC"
    ing.stop(wait=5)
    assert asked[:2] == [af.DEFAULT, af.OTHER]
    assert af.chosen(URL)


def test_the_buffer_refused_as_vlc_too_goes_on_as_before(tmp_path):
    asked = []

    def opener(url, **kw):
        asked.append((kw.get("headers") or {}).get("User-Agent", ""))
        return Resp(403, kw.get("headers"))

    class Quick(Ingest):
        BACKOFF = 0.01

    s = SegmentStore(tmp_path / "s", 60, 10**9, min_free=0)
    ing = Quick(URL, s, opener=opener)
    ing.start()
    assert wait_until(lambda: ing.state == "failed", 10)
    ing.stop(wait=5)
    assert asked.count(af.OTHER) == 1
    assert asked[0] == af.DEFAULT and asked[2:] == [af.DEFAULT] * (len(asked) - 2)
    assert len(asked) == Ingest.MAX_FAILURES + 1


# -- a real server: the buffer's own connection, end to end ------------------------

class OnlyVlc(BaseHTTPRequestHandler):
    agents: list[str] = []

    def log_message(self, *a) -> None:
        pass

    def do_GET(self) -> None:
        ua = self.headers.get("User-Agent", "")
        type(self).agents.append(ua)
        if not ua.startswith("VLC/"):
            self.send_error(403)
            return
        self.send_response(200)
        self.send_header("Content-Type", "video/mp2t")
        self.end_headers()
        try:
            for i in range(200):
                self.wfile.write(packet(i))
                self.wfile.flush()
                time.sleep(0.005)
        except OSError:
            pass


def test_a_server_that_lets_only_vlc_in_plays_through_the_buffer(tmp_path, monkeypatch):
    monkeypatch.setattr(af, "_on_this_computer", lambda host: False)
    OnlyVlc.agents = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), OnlyVlc)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/live/1.ts"
        s = SegmentStore(tmp_path / "s", 60, 10**9, min_free=0)
        ing = Slow(url, s)
        ing.start()
        assert wait_until(lambda: s.newest() is not None and s.newest().size > 188 * 20, 15)
        ing.stop(wait=5)
        assert OnlyVlc.agents[:2] == [af.DEFAULT, af.OTHER]
        assert af.chosen(url)
    finally:
        srv.shutdown()
        srv.server_close()


# -- the window: played again as VLC, once -----------------------------------------

class Win:
    """What the window's failure path touches, nothing more."""

    def __init__(self, lp):
        from dopeiptv.ui.main_window import MainWindow
        self.MW = MainWindow
        self.MAX_STREAM_RETRIES = MainWindow.MAX_STREAM_RETRIES
        self._last_playback = lp
        self.player = SimpleNamespace(current_url=None)
        self.health = SimpleNamespace(current=("src", "1"))
        self.pool = None
        self.client = None
        self.series_ctx = None
        self._diag_shown = False
        self._stream_retries = 2
        self._sp_start_once = None
        self._agent_began = {"url": lp.get("url"), "key": lp.get("key"),
                             "start_at": lp.pop("start_at", 0.0),
                             "as_vlc": lp.pop("as_vlc", False)}
        self.calls = []

    def _agent_replay(self, lp):
        return self.MW._agent_replay(self, lp)

    def _retry_last_stream(self):
        self.calls.append(("retry",))

    def _start_playback(self, url, title, icon_url, key, kind, record=True, item=None, **kw):
        self.calls.append(("play", url, key, kind, record, self._sp_start_once,
                           self.series_ctx, getattr(self, "_ep_queue_override", None),
                           getattr(self, "_ep_index_override", None)))

    def _upcoming_prompt_plausible(self, item):
        return True

    def _health_failed(self, reason, hkey=None):
        self.calls.append(("health", reason))

    def _show_stream_error(self, reason):
        self.calls.append(("error", reason))

    def _offer_upcoming_actions(self, item):
        pass

    def _tls_offer(self, lp):
        pass

    def _mirror_probe_said(self, url, code):
        pass


def film(**kw):
    lp = {"url": URL, "title": "A film", "icon_url": None, "key": "vod:7", "kind": "vod",
          "item": {"stream_id": 7}, "series_ctx": None, "start_at": 1200.0, "as_vlc": False}
    lp.update(kw)
    return lp


@pytest.fixture
def sync_pool(monkeypatch):
    from dopeiptv.ui import main_window
    monkeypatch.setattr(main_window, "run_async",
                        lambda pool, fn, ok, err=None: ok(fn()))


def learns(monkeypatch, reason="Refused (HTTP 403)"):
    """diagnose_stream stood in for: its look let the server in as VLC."""
    def diagnose(url, client):
        af.refused(url, af.DEFAULT)
        af.answered(url, af.OTHER)
        return reason
    monkeypatch.setattr(diag, "diagnose_stream", diagnose)


def test_a_film_refused_as_dopeiptv_plays_again_as_vlc_where_it_began(monkeypatch, sync_pool):
    learns(monkeypatch)
    w = Win(film())
    w.MW._diagnose_stream_failure(w, URL)
    assert w.calls == [("play", URL, "vod:7", "vod", False, ("vod:7", 1200.0), None, None, None)]
    assert w._sp_start_once is None, "the one-shot start was left for another play"
    assert w._diag_shown is False


def test_an_episode_plays_again_with_its_series_and_queue(monkeypatch, sync_pool):
    learns(monkeypatch)
    ctx = {"series_id": 3}
    queue = [{"id": 1}, {"id": 2}]
    w = Win(film(kind="episode", key="ep:1", series_ctx=ctx, ep_queue=queue, ep_index=0,
                 start_at=0.0))
    w.series_ctx = {"series_id": 99}
    w.MW._diagnose_stream_failure(w, URL)
    assert w.calls == [("play", URL, "ep:1", "episode", False, ("ep:1", 0.0), ctx, queue, 0)]
    assert w.series_ctx == {"series_id": 99}, "the series shown was not put back"


def test_a_channel_plays_again_through_the_reconnect(monkeypatch, sync_pool):
    learns(monkeypatch)
    w = Win(film(kind="live", key="live:5"))
    w.MW._diagnose_stream_failure(w, URL)
    assert w.calls == [("retry",)]
    assert w._stream_retries == 0 and w._diag_shown is False


def test_what_failed_as_vlc_is_said_as_before(monkeypatch, sync_pool):
    learns(monkeypatch)
    w = Win(film(as_vlc=True))
    w.MW._diagnose_stream_failure(w, URL)
    assert ("error", "Refused (HTTP 403)") in w.calls
    assert not any(c[0] in ("play", "retry") for c in w.calls)
    assert w._diag_shown is True


def test_refused_as_vlc_too_is_said_as_before(monkeypatch, sync_pool):
    def diagnose(url, client):
        af.refused(url, af.DEFAULT)
        af.refused(url, af.OTHER)
        return "Refused (HTTP 403)"
    monkeypatch.setattr(diag, "diagnose_stream", diagnose)
    w = Win(film())
    w.MW._diagnose_stream_failure(w, URL)
    assert ("error", "Refused (HTTP 403)") in w.calls
    assert not any(c[0] == "play" for c in w.calls)


def test_a_station_or_a_file_is_never_played_again(monkeypatch, sync_pool):
    learns(monkeypatch)
    w = Win(film(kind="radio"))
    w.MW._diagnose_stream_failure(w, URL)
    assert ("error", "Refused (HTTP 403)") in w.calls
    assert not any(c[0] in ("play", "retry") for c in w.calls)


def test_the_early_look_says_nothing_when_vlc_was_let_in(monkeypatch, sync_pool):
    monkeypatch.setattr(diag, "stream_check", lambda url: (403, True))
    w = Win(film(kind="live"))
    w.player.current_url = None
    w._stream_retries = 0
    w._diag_gen = 0
    w.MW._early_probe_definitive(w, URL, None)
    assert not any(c[0] in ("error", "health") for c in w.calls)
    assert w._stream_retries == 0 and w._diag_shown is False
    # Not let in: a 403 is said at once, as before.
    monkeypatch.setattr(diag, "stream_check", lambda url: (403, False))
    w.MW._early_probe_definitive(w, URL, None)
    assert any(c[0] == "error" for c in w.calls)


def test_never_another_title_than_the_one_that_failed(monkeypatch, sync_pool):
    learns(monkeypatch)
    w = Win(film())
    w._agent_began = {"url": URL, "key": "vod:8", "start_at": 0.0, "as_vlc": False}
    w.MW._diagnose_stream_failure(w, URL)
    assert not any(c[0] in ("play", "retry") for c in w.calls)
    assert ("error", "Refused (HTTP 403)") in w.calls
