"""The app's own recorder against a server on this computer: one that turns
dopeIPTV's user agent away is asked once more as VLC, and an archive's
stretch ends where it ends."""
from __future__ import annotations

import http.server
import threading
from pathlib import Path

import pytest

from dopeiptv.core import agent_fallback, nerd, own_recorder, stream_extras
from dopeiptv.core.playlist_extras import Extras
from tests.own_player import CLIP, app_player, needs_player, until

BYTES = Path(CLIP).read_bytes()


class Server:
    """Answers with what *answer*(the request's number, its headers) gives:
    a status, a body and headers. ``asked``: each request's user agent; ``most``: the
    most answered at one time."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.answer = lambda _n, _headers: (200, BYTES)
        self.now = self.most = 0
        lock, outer = threading.Lock(), self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_a) -> None:
                pass

            def do_GET(self) -> None:  # noqa: N802
                with lock:
                    outer.asked.append(str(self.headers.get("User-Agent") or ""))
                    n = len(outer.asked)
                    outer.now += 1
                    outer.most = max(outer.most, outer.now)
                try:
                    code, body, *more = outer.answer(n, self.headers)
                    self.send_response(code)
                    self.send_header("Content-Type", "video/mp2t")
                    for name, value in more[0].items() if more else ():
                        self.send_header(name, value)
                    if code >= 400:
                        self.send_header("Content-Length", "0")
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass
                finally:
                    with lock:
                        outer.now -= 1
        self._srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._srv.daemon_threads = True
        self.base = f"http://127.0.0.1:{self._srv.server_address[1]}"
        threading.Thread(target=self._srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def close(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()


@pytest.fixture
def server(monkeypatch):
    app_player(monkeypatch)
    monkeypatch.setattr(agent_fallback, "_on_this_computer", lambda _host: False)
    agent_fallback.forget()
    srv = Server()
    yield srv
    srv.close()
    agent_fallback.forget()


def _vlc_alone(_n, headers):
    return (200, BYTES) if "VLC" in str(headers.get("User-Agent")) else (403, b"")


@needs_player
def test_a_server_that_turns_dopeiptv_away_is_recorded_as_vlc(server, tmp_path):
    server.answer = _vlc_alone
    url = server.base + "/live/1.ts"
    out = tmp_path / "out.ts"
    rec = own_recorder.OwnRecorder(url, str(out))
    assert rec.wait(30) == 0, rec.error
    assert out.stat().st_size > 30_000
    assert server.asked[0] == agent_fallback.DEFAULT and server.asked[-1] == agent_fallback.OTHER
    assert server.most == 1, "two connections at a time"
    assert agent_fallback.chosen(url)
    # The next one there goes out as VLC at once - a download's too.
    server.asked.clear()
    got: list[bytes] = []
    rec = own_recorder.OwnRecorder(url, lambda data: got.append(data) or True)
    assert rec.wait(30) == 0 and sum(map(len, got)) > 30_000
    assert set(server.asked) == {agent_fallback.OTHER}


@needs_player
def test_refused_as_vlc_too_it_fails_and_is_not_tried_again(server, tmp_path):
    server.answer = lambda _n, _headers: (403, b"")
    url = server.base + "/live/1.ts"
    rec = own_recorder.OwnRecorder(url, str(tmp_path / "out.ts"))
    assert rec.wait(30) == 1
    assert rec.reason == own_recorder.BLOCKED
    assert agent_fallback.OTHER in server.asked
    assert agent_fallback.agent(url) == agent_fallback.DEFAULT
    server.asked.clear()
    rec = own_recorder.OwnRecorder(url, str(tmp_path / "out.ts"))
    assert rec.wait(30) == 1
    assert set(server.asked) == {agent_fallback.DEFAULT}


class _Settings(dict):
    def value(self, key, default=None):
        return self.get(key, default)


@needs_player
@pytest.mark.parametrize("named", ["Mine/1.0", agent_fallback.DEFAULT])
def test_a_user_agent_the_person_chose_is_never_replaced(server, tmp_path, monkeypatch, named):
    server.answer = _vlc_alone
    mine = nerd.Nerd(_Settings(nerd_enabled="true", nerd_user_agent=named))
    monkeypatch.setattr(nerd, "current", lambda: mine)
    assert mine.own_user_agent(None) == named
    url = server.base + "/live/1.ts"
    rec = own_recorder.OwnRecorder(url, str(tmp_path / "out.ts"))
    assert rec.wait(30) == 1 and rec.reason == own_recorder.BLOCKED
    assert set(server.asked) == {named}
    assert not agent_fallback.agent_for(url)


@needs_player
def test_a_user_agent_the_playlist_names_is_never_replaced(server, tmp_path):
    server.answer = _vlc_alone
    url = server.base + "/live/1.ts"
    stream_extras.note(url, Extras(user_agent=agent_fallback.DEFAULT))
    try:
        rec = own_recorder.OwnRecorder(url, str(tmp_path / "out.ts"), {"id": "a"})
        assert rec.wait(30) == 1 and rec.reason == own_recorder.BLOCKED
    finally:
        stream_extras.clear()
    assert set(server.asked) == {agent_fallback.DEFAULT}
    assert not agent_fallback.agent_for(url)


# -- an archive's stretch ------------------------------------------------------------

LONG = BYTES * 30


def _archive(server, tmp_path, live=False):
    out = tmp_path / "out.ts"
    return own_recorder.OwnRecorder(server.base + "/timeshift/u/p/60/2026-12-29:20-00/1.ts", str(out), live=live), out


@needs_player
def test_an_archive_that_ends_is_ended_where_asking_again_is_refused(server, tmp_path, monkeypatch):
    monkeypatch.setattr(own_recorder, "ENDED_S", 1.5)
    server.answer = lambda n, _headers: (200, LONG) if n == 1 else (404, b"")
    rec, out = _archive(server, tmp_path)
    assert rec.wait(15) == 0, rec.error
    assert out.stat().st_size > len(BYTES) * 20


@needs_player
def test_an_archive_is_never_recorded_from_its_top_once_more(server, tmp_path):
    """A server whose stream does not begin with the very same bytes the next
    time is one the player takes for a channel that is back."""
    server.answer = lambda n, _headers: (200, LONG if n == 1 else LONG[188 * 7:])
    rec, _out = _archive(server, tmp_path)
    asked = until(lambda: len(server.asked) > 1, 10)
    assert rec.wait(15) == 0 and asked
    assert len(server.asked) == 2, "asked for it again and again"


@needs_player
def test_an_archive_cut_halfway_is_still_gone_on_with_from_there(server, tmp_path):
    """Its server says how long it is and gives parts of it."""
    begun: list[int] = []

    def answer(_n, headers):
        at = int(str(headers.get("Range") or "bytes=0-").split("=")[1].split("-")[0])
        begun.append(at)
        # Every connection is cut a third further on.
        return 206, LONG[at:at + len(LONG) // 3], {
            "Content-Range": f"bytes {at}-{len(LONG) - 1}/{len(LONG)}",
            "Accept-Ranges": "bytes", "Content-Length": str(len(LONG) - at)}
    server.answer = answer
    rec, out = _archive(server, tmp_path)
    assert rec.wait(40) == 0, rec.error
    assert out.stat().st_size > len(BYTES) * 22 and any(begun)


@needs_player
def test_a_channel_is_gone_on_with_as_ever(server, tmp_path, monkeypatch):
    monkeypatch.setattr(own_recorder, "ENDED_S", 0.5)
    server.answer = lambda n, _headers: (200, LONG[188 * 7 * n:]) if n != 2 else (404, b"")
    rec, _out = _archive(server, tmp_path, live=True)
    assert until(lambda: len(server.asked) > 3, 20) and rec.poll() is None
    rec.terminate()
    assert rec.wait(15) == 0
