"""The home server's remote in the window, its decisions alone
(ui/mw_home_server.py on a stand-in window - no Qt window, no server): the
one-connection question before anything is scheduled on the server, the
channel's name sent with a job, recording here offered with No the default
when the server does not take one, a recording of the server never cast,
and nothing drawn of its library once Recordings is left."""
from __future__ import annotations

from typing import Any

import pytest

from dopeiptv.core import server_link as sl
from dopeiptv.i18n import tr
from dopeiptv.ui import mw_home_server as hs


class Settings:
    def __init__(self) -> None:
        self.d: dict[str, Any] = {}

    def value(self, key: str, default: Any = None) -> Any:
        return self.d.get(key, default)

    def setValue(self, key: str, value: Any) -> None:  # noqa: N802 - QSettings' name
        self.d[key] = value

    def remove(self, key: str) -> None:
        self.d.pop(key, None)


class Window(hs._HomeServerMixin):
    def __init__(self, cap: Any = None, answer: int | None = 0, tick: bool = False) -> None:
        self.settings = Settings()
        self.cap = cap
        self.answer, self.tick = answer, tick
        self.asked: list[tuple[str, str, list, Any]] = []
        self.sent: list[tuple] = []
        self.jobs: list = []
        self.here_calls = 0

    # mw_connections
    def _conn_account(self, source: str) -> str:
        return "acc:" + source

    def _conn_cap(self, account: str) -> Any:
        assert account == "acc:p1"
        if isinstance(self.cap, Exception):
            raise self.cap
        return self.cap

    # mw_recording
    def _choice_dialog(self, title: str, message: str, options: list,
                       dont_ask_setting: str | None = None, **_k: Any) -> int | None:
        self.asked.append((title, message, options, dont_ask_setting))
        if self.tick and dont_ask_setting and self.answer is not None:
            self.settings.setValue(dont_ask_setting, "true")
        return self.answer

    def _rec_source(self) -> dict:
        return {"source": "p1"}

    def _hs_takes(self, source: str) -> bool:
        return source == "p1"

    def _hs_rec_id(self, local: str) -> str:
        return local

    def _hs_paired(self) -> Any:
        return object()

    def _hs_send(self, job, ok, here, question, here_words) -> None:  # noqa: ANN001
        self.sent.append((question, here_words))
        self.jobs.append(job)

    def here(self) -> None:
        self.here_calls += 1


@pytest.mark.parametrize("cap", [None, 1, RuntimeError("no ledger")])
def test_one_connection_or_none_known_asks_first_in_plain_words(cap):
    w = Window(cap=cap)
    assert w._hs_connection_ok("p1", "hs_rec_here_btn") == "server"
    (title, message, options, key), = w.asked
    assert title == tr("hs_one_conn_title") and key == sl.K_ONE_CONN
    assert message == tr("hs_one_conn_one" if cap == 1 else "hs_one_conn_unknown")
    assert [o[0] for o in options] == [tr("hs_record"), tr("hs_rec_here_btn"),
                                       tr("common_cancel")]


@pytest.mark.parametrize("cap", [2, 4, 1_000_000])
def test_a_known_limit_with_room_asks_nothing(cap):
    w = Window(cap=cap)
    assert w._hs_connection_ok("p1", "hs_rec_here_btn") == "server" and not w.asked


def test_the_answers_and_don_t_show_this_again_kept_only_with_the_server():
    for answer, way in ((1, "here"), (2, ""), (None, "")):
        w = Window(cap=1, answer=answer, tick=True)
        assert w._hs_connection_ok("p1", "hs_series_here_btn") == way
        assert w.asked[0][2][1][0] == tr("hs_series_here_btn")
        assert sl.K_ONE_CONN not in w.settings.d, "not kept with anything but the server"
    w = Window(cap=1, answer=0, tick=True)
    assert w._hs_connection_ok("p1", "hs_rec_here_btn") == "server"
    assert w.settings.d[sl.K_ONE_CONN] == "true"
    w.asked.clear()
    assert w._hs_connection_ok("p1", "hs_rec_here_btn") == "server" and not w.asked


def test_each_way_onto_the_server_asks_and_follows_the_answer():
    for answer, sent, here, handled in ((0, 1, 0, True), (1, 0, 1, False), (2, 0, 0, True)):
        w = Window(cap=None, answer=answer)
        got = w._hs_record_programme({"stream_id": 7, "name": "One"}, "News", 2e9, 2e9 + 60,
                                     w.here)
        assert got is handled and len(w.sent) == sent and w.here_calls == 0
        w = Window(cap=None, answer=answer)
        w._hs_schedule({"stream_id": 7}, "News", 2_000_000_000, 2_000_000_060, w.here)
        assert len(w.sent) == sent and w.here_calls == here
        w = Window(cap=None, answer=answer)
        w._hs_rule("title", "News", {"stream_id": 7}, False, w.here)
        assert len(w.sent) == sent and w.here_calls == here
        assert w.asked[0][2][1][0] == tr("hs_series_here_btn")
    w = Window(cap=3)
    assert w._hs_record_programme({"stream_id": 7}, "News", 2e9, 2e9 + 60, w.here)
    assert w.sent and not w.asked


def test_the_channel_s_name_goes_with_a_job_and_a_rule(monkeypatch):
    got = []
    monkeypatch.setattr(sl, "add_job", lambda *a, **k: got.append(("job", k.get("channel"))))
    monkeypatch.setattr(sl, "add_rule", lambda *a, **k: got.append(("rule", k.get("channel"))))
    w = Window(cap=5)
    w._hs_record_programme({"stream_id": 7, "name": "One HD"}, "News", 2e9, 2e9 + 60, w.here)
    w._hs_schedule({"stream_id": 7, "name": "One HD"}, "News", 2_000_000_000,
                   2_000_000_060, w.here)
    w._hs_rule("title", "News", {"stream_id": 7, "name": "One HD"}, False, w.here)
    for job in w.jobs:
        job()
    assert got == [("job", "One HD"), ("job", "One HD"), ("rule", "One HD")]


class Sending(hs._HomeServerMixin):
    """_hs_send itself, its worker run at once."""

    pool = None


def test_recording_here_after_a_refusal_is_offered_with_no_the_default(monkeypatch):
    monkeypatch.setattr(hs, "run_async", lambda pool, fn, done, failed: done(fn()))
    asked = []
    for answer in (False, True):
        monkeypatch.setattr(hs.message_box, "confirm",
                            lambda *a, _r=answer, **k: asked.append(k) or _r)
        here = []

        def refused():
            raise sl.LinkError(sl.UNREACHABLE)
        Sending()._hs_send(refused, lambda _j: None, lambda h=here: h.append(1),
                           "hs_rec_failed_q", "hs_rec_here_btn")
        assert asked[-1]["default_yes"] is False and asked[-1]["yes"] == tr("hs_rec_here_btn")
        assert here == ([1] if answer else [])


def test_a_recording_of_the_server_is_never_cast():
    class Relay:
        def owns(self, url):
            return isinstance(url, str) and url.startswith("http://127.0.0.1:9/k/")

    class W(hs._HomeServerMixin):
        _hs_relay = Relay()

        def __init__(self):
            self.toasts = []

        def _show_toast(self, text, ms):
            self.toasts.append(text)
    w = W()
    assert w._hs_cast_refused({"_srv": "r_" + "0" * 20, "name": "News"})
    assert w._hs_cast_refused({"_cast_url": "http://127.0.0.1:9/k/r_1.ts"})
    assert w.toasts == [tr("hs_cast_refused")] * 2
    assert not w._hs_cast_refused({"_cast_url": "http://provider.invalid/live/1.ts"})
    assert not w._hs_cast_refused(None) and len(w.toasts) == 2
    from dopeiptv.ui import mw_cast
    import inspect
    src = inspect.getsource(mw_cast._CastMixin._open_cast_dialog)
    assert "_hs_cast_refused" in src, "the cast window asks it first"


def test_nothing_is_drawn_of_the_server_s_library_once_recordings_is_left(monkeypatch):
    """ui/mw_rec_server.py: an answer that comes once Recordings is left
    is kept for LIBRARY and draws nothing; a server that does not answer
    keeps what it said before, and says why only where its library shows."""
    from dopeiptv.ui import mw_rec_server as rs
    waiting = []
    monkeypatch.setattr(rs, "run_async", lambda pool, fn, done, failed: waiting.append(
        (fn, done)))
    paired = type("P", (), {"kids": False, "sid": "s1", "name": "NAS",
                            "may": lambda self, scope: True})()
    rec = sl.Recording("r_" + "1" * 20, "News", "One", 1767297420, 1800, 10, "mp4", "")

    class W(rs.RecServer):
        pool = None
        mode = "rec"

        def __init__(self):
            self.settings, self.drawn, self._last_cat = Settings(), [], {}

        def _hs_paired(self):
            return paired

        def _rec_side_libs_refresh(self):
            self.drawn.append("libs")

        def _rp_head(self):
            self.drawn.append("head")

        def _load_categories(self):
            self.drawn.append("categories")

        def _load_items(self, cat):
            self.drawn.append("items")

        def _rp_cat(self):
            return None

    w = W()
    w._rec_srv_look()
    w.mode = "live"                           # Recordings left meanwhile
    waiting.pop()[1](("ok", ([rec], [])))
    assert w._rec_srv == ("s1", [rec], []) and w.drawn == ["libs"]
    assert w._rec_srv_offered() and w._rec_at == rs.OWN
    w.mode, w._rec_at, w.drawn = "rec", rs.SERVER, []
    w._rec_srv_look(force=True)
    waiting.pop()[1](("error", sl.UNREACHABLE))
    assert w._rec_srv == ("s1", [rec], []) and w._rec_srv_error == sl.UNREACHABLE
    assert w.drawn == ["head"], "why, where its library shows"
