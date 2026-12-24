"""The network tools in the window: a source's backup addresses in its Nerd
options (a bad line refused, the one in use said), Test connection's window
(each step as it goes, a copy without the login), the connections to the
account counted and warned about before one more - and the account details
saying how many are in use."""
from __future__ import annotations

import time

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from dopeiptv.core import connections, mirrors, nerd  # noqa: E402
from dopeiptv.i18n import tr  # noqa: E402


class _S(dict):
    def value(self, key, default=None):
        return self.get(key, default)

    def setValue(self, key, value):  # noqa: N802 - Qt's name
        self[key] = value


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def nerd_on(app, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost,::1")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost,::1")
    s = _S(nerd_enabled="true")
    nerd.install(s)
    yield s
    nerd.install(None)


def _wait(cond, secs=20.0) -> bool:
    end = time.monotonic() + secs
    while time.monotonic() < end:
        QApplication.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


# -- backup addresses on the source's page --------------------------------------------

def test_the_backup_addresses_rows_follow_the_kind(nerd_on):
    from tests.test_source_page import shown, source_page, tab_of
    d = source_page({"id": "pl1", "name": "IPTV", "kind": "xtream",
                     "server": "http://main.example.com", "username": "u", "password": "p",
                     "options": {mirrors.KEY: "b.example.com:8080"}})
    p = d.nerd_panel
    assert tab_of(d, p.mirrors_box) == "net" and shown(d, p.mirrors_box) and shown(d, p.mr_line)
    assert d.test_btn is not None
    assert d.values()["options"][mirrors.KEY] == "b.example.com:8080"
    d.kind.setCurrentIndex(d.kind.findData("enigma2"))
    assert not shown(d, p.mirrors_box) and d.test_btn is not None
    assert mirrors.KEY not in p.values()
    d.kind.setCurrentIndex(d.kind.findData("m3u"))
    assert shown(d, p.mirrors_box)
    assert p.mirrors_box.placeholderText().endswith(".m3u")


def test_the_line_says_which_address_is_in_use(nerd_on):
    from tests.test_source_page import source_page
    nerd_on[mirrors.pick_key("pl1")] = "http://b.example.com:8080"
    d = source_page({"id": "pl1", "name": "IPTV", "kind": "xtream",
                     "server": "http://main.example.com", "username": "u", "password": "p",
                     "options": {mirrors.KEY: "b.example.com:8080\nc.example.com"}})
    line = d.nerd_panel.mr_line
    line.show_preview()
    assert line.result.key == "nerd_ck_mr_list"
    assert line.text.text() == tr("nerd_ck_mr_list", host="http://b.example.com:8080", n=2)
    assert d.nerd_panel.test_source()["id"] == "pl1"


def test_a_bad_line_keeps_the_page_open(nerd_on, monkeypatch):
    from dopeiptv.ui import message_box
    from tests.test_source_page import source_page
    said: list[str] = []
    monkeypatch.setattr(message_box, "warning", lambda _p, _t, text, *a, **k: said.append(text))
    backs: list[int] = []
    d = source_page({"id": "pl1", "name": "IPTV", "kind": "xtream",
                     "server": "http://main.example.com", "username": "u", "password": "p",
                     "options": {}}, back=lambda: backs.append(1))
    d.nerd_panel.mirrors_box.setPlainText("ok.example.com\nrtmp://wrong.example.com")
    d.go_back()
    assert said == [tr("nerd_ck_mr_scheme", n=2)] and not backs
    assert d.current_tab() == "net"
    d.nerd_panel.mirrors_box.setPlainText("ok.example.com")
    d.go_back()
    assert backs == [1]


# -- Test connection's window ------------------------------------------------------------

def test_the_test_window_shows_each_step_and_copies_no_login(nerd_on):
    from dopeiptv.providers.client import make_client
    from dopeiptv.ui import conn_test_dialog as ctd
    from tests.test_conn_test import Xtream
    srv = Xtream()
    try:
        src = {"id": "pl1", "name": "My Provider", "kind": "xtream", "server": srv.url,
               "username": "alice", "password": "s3cretpw"}
        d = ctd.ConnTestDialog(None, src, nerd_on, make_client, speed_secs=0.3, autostart=False)
        d.start()
        assert d.close_btn.text() == tr("ct_stop") and not d.again_btn.isEnabled()
        assert _wait(lambda: d.test is not None and d.test.finished and not d._timer.isActive())
        marks = {name: row.mark.text() for name, row in d.rows.items()}
        assert marks == {"dns": "✓", "tcp": "✓", "tls": "–", "login": "✓", "stream": "✓",
                         "speed": "✓"}
        assert (tr("conn_count_own", own=0, max=2)
                in d.rows["login"].more.text())
        assert d.again_btn.isEnabled() and d.close_btn.text() == tr("common_close")
        d.copy()
        text = QApplication.clipboard().text()
        assert "s3cretpw" not in text and "alice" not in text and "My Provider" not in text
        assert tr("ct_step_speed") in text and "Mbit/s" in text
        d.done(0)
    finally:
        srv.close()


def test_stop_ends_a_test_under_way(nerd_on):
    from dopeiptv.providers.client import make_client
    from dopeiptv.ui import conn_test_dialog as ctd
    from tests.test_conn_test import Xtream
    srv = Xtream(rate=100_000)
    try:
        src = {"kind": "xtream", "server": srv.url, "username": "a", "password": "b"}
        d = ctd.ConnTestDialog(None, src, None, make_client, speed_secs=30, autostart=False)
        d.start()
        assert _wait(lambda: d.test.snapshot()[-1].state == "run")
        d._close_or_stop()
        assert _wait(lambda: d.test.finished, 10)
        assert _wait(lambda: d.rows["speed"].result.text() == tr("ct_skip_cancel"), 5)
        assert d.close_btn.text() == tr("common_close") and d.again_btn.isEnabled()
        d.done(0)
    finally:
        srv.close()


# -- connections to the account ---------------------------------------------------------

class _Dvr:
    def __init__(self, streaming=True, recording=False):
        self.streaming, self.recording, self.closed = streaming, recording, False


class _Pool:
    def __init__(self, sessions):
        self.sessions = sessions


class _Player:
    def __init__(self, url=None, dvr=None, pool=()):
        self.current_url = url
        self._dvr = dvr
        self._dvr_pool = _Pool(list(pool)) if pool else None


class _Cell:
    def __init__(self, url=None, source=""):
        self.url, self.source_id = url, source


class _Win:
    def __init__(self, cells):
        self.cells = cells
        self._focused = cells[0] if cells else None


class _Rec:
    def __init__(self, jobs):
        self.jobs = jobs


class _Store:
    active_id = "pl1"


def _window(limit=None, player=None, jobs=(), cells=None, mv_stop="true"):
    from dopeiptv.ui.mw_connections import _ConnectionsMixin
    from dopeiptv.ui.mw_recording import _RecordingMixin

    class W(_ConnectionsMixin, _RecordingMixin):
        def __init__(self):
            self.client = type("C", (), {"max_connections": limit})()
            self.player = player
            self.rec = _Rec(list(jobs))
            self._multiview_win = _Win(cells) if cells is not None else None
            self.playlist_store = _Store()
            self.settings = _S(mv_stop_docked=mv_stop)
            self._failover_source = None
            self.asked: list[str] = []
            self.answer = 0

        def _choice_dialog(self, title, message, options, dont_ask_setting=None):
            self.asked.append(message)
            return self.answer
    return W()


def test_the_apps_own_connections_are_counted():
    dvr = _Dvr()
    kept = _Dvr(recording=True)
    w = _window(player=_Player("http://h.example.com/live/u/p/1.ts", dvr, [dvr, kept, _Dvr(streaming=False)]),
                jobs=[{"status": "recording", "url": "http://h.example.com/live/u/p/2.ts", "source": "pl1"},
                      {"status": "recording", "url": "http://h.example.com/live/u/p/3.ts",
                       "inplayer": True},
                      {"status": "recording", "url": "http://h.example.com/x", "recorder": object()},
                      {"status": "scheduled", "url": "http://h.example.com/x"},
                      {"status": "recording", "url": "http://other.example.com/x", "source": "pl2"}],
                cells=[_Cell("http://h.example.com/live/u/p/4.ts", "pl1"), _Cell(None),
                       _Cell("/home/me/film.mkv")])
    kinds = sorted(u.kind for u in w._conn_uses())
    assert kinds == ["buffer", "buffer", "multiview", "recording", "recording"]
    assert connections.own_count(w._conn_uses(), "pl1") == 4
    # Let go: the player's buffer goes, unless a recording reads it.
    assert sorted(u.kind for u in w._conn_uses(free_player=True)) == [
        "buffer", "multiview", "recording", "recording"]
    direct = _window(player=_Player("http://h.example.com/live/u/p/1.ts"))
    assert [u.kind for u in direct._conn_uses()] == ["player"]
    local = _window(player=_Player("/home/me/film.mkv"))
    assert local._conn_uses() == []


def test_a_multiview_cell_over_the_limit_is_asked_about():
    playing = _Player("http://h.example.com/live/u/p/1.ts")
    w = _window(limit=2, player=playing, cells=[_Cell("http://h.example.com/a.ts", "pl1"), _Cell()],
                mv_stop="false")
    w.answer = 1                                   # Cancel
    assert not w._conn_ok_multiview(None, "http://h.example.com/b.ts")
    assert len(w.asked) == 1 and tr("conn_what_multiview") in w.asked[0]
    assert tr("conn_count_own", own=2, max=2) in w.asked[0]
    assert tr("conn_k_player") in w.asked[0] and tr("conn_k_multiview") in w.asked[0]
    w.answer = 0                                   # Go ahead anyway
    assert w._conn_ok_multiview(None, "http://h.example.com/b.ts")
    # The docked player lets go first (Settings): room for it.
    w.settings["mv_stop_docked"] = "true"
    w.asked.clear()
    assert w._conn_ok_multiview(None, "http://h.example.com/b.ts") and not w.asked
    # A cell that plays gives its stream up for the new one.
    w.settings["mv_stop_docked"] = "false"
    assert w._conn_ok_multiview(0, "http://h.example.com/b.ts") and not w.asked
    # A file takes no connection; no limit known: nothing said.
    assert w._conn_ok_multiview(None, "/home/me/film.mkv") and not w.asked
    unknown = _window(limit=None, player=playing, mv_stop="false",
                      cells=[_Cell("http://h.example.com/a.ts", "pl1"), _Cell()])
    assert unknown._conn_ok_multiview(None, "http://h.example.com/b.ts") and not unknown.asked


def test_another_device_is_never_counted():
    """What a provider says is in use is not counted: only the app's own
    against the account's limit (core/connections.py)."""
    w = _window(limit=None, player=_Player("http://h.example.com/live/u/p/1.ts"))
    w._conn_seen("pl1", {"user_info": {"max_connections": "3", "active_cons": "3"}})
    assert w._conn_verdict(w._conn_uses()) is None          # 1 of 3: room
    w._conn_seen("pl1", {"user_info": {"max_connections": "1", "active_cons": "0"}})
    v = w._conn_verdict(w._conn_uses())
    assert v is not None and (v.limit, v.own, v.after) == (1, 1, 2)
    said = w._conn_warning(v)
    assert tr("conn_count_own", own=1, max=1) in said
    assert tr("conn_used_by", who=tr("conn_k_player")) in said


def test_the_recording_questions_carry_the_warning_when_over():
    w = _window(limit=2, player=_Player("http://h.example.com/live/u/p/1.ts"),
                jobs=[{"status": "recording", "url": "http://h.example.com/2.ts", "source": "pl1"}])
    v = w._one_more_over()
    assert v is not None and v.after == 3
    body = w._with_conn_warning("Body.", v)
    assert body.startswith("Body.\n\n") and tr("conn_risk") in body
    assert w._one_more_over(free_player=True) is None        # 1 + 1 of 2
    roomy = _window(limit=5, player=_Player("http://h.example.com/live/u/p/1.ts"))
    assert roomy._one_more_over() is None and roomy._with_conn_warning("B", None) == "B"


def test_a_tests_stream_beside_what_plays_is_asked_about_first():
    # Test connection's speed, a catch-up or rewrite Test: one more
    # connection to the account. Nothing of the app's on it: no question.
    idle = _window()
    assert idle._conn_ok_test("pl1") and not idle.asked
    # Something plays from it and the limit is not known (most accounts
    # allow one): asked, and Cancel leaves the stream unread.
    playing = _window(player=_Player("http://h.example.com/live/u/p/1.ts"))
    playing.answer = 1
    assert not playing._conn_ok_test("pl1")
    assert len(playing.asked) == 1 and tr("conn_what_test") in playing.asked[0]
    assert tr("conn_test_unknown") in playing.asked[0]
    playing.answer = 0
    assert playing._conn_ok_test("")              # the active source's, read anyway
    # A known limit with room: on with it; a full one: asked, with who uses it.
    roomy = _window(limit=2, player=_Player("http://h.example.com/live/u/p/1.ts"))
    assert roomy._conn_ok_test("pl1") and not roomy.asked
    full = _window(limit=1, player=_Player("http://h.example.com/live/u/p/1.ts"))
    full.answer = 1
    assert not full._conn_ok_test("pl1")
    assert tr("conn_count_own", own=1, max=1) in full.asked[0] and tr("conn_k_player") in full.asked[0]
    # What plays is another source's: this account has nothing of the app's.
    other = _window(player=_Player("http://h.example.com/live/u/p/1.ts"))
    assert other._conn_ok_test("pl2") and not other.asked


def test_the_window_above_a_test_is_the_one_asked(app):
    from PyQt6.QtWidgets import QWidget

    from dopeiptv.ui.mw_connections import may_read_stream

    class Top(QWidget):
        def __init__(self, answer):
            super().__init__()
            self.answer, self.asked = answer, []

        def _conn_ok_test(self, source_id):
            self.asked.append(source_id)
            return self.answer

    top = Top(False)
    inner = QWidget(QWidget(top))
    assert may_read_stream(inner, "pl1") is False and top.asked == ["pl1"]
    assert may_read_stream(QWidget(), "pl1") is True     # no window: a test alone


def test_a_sources_catchup_and_rewrite_tests_ask_before_their_stream(nerd_on):
    from PyQt6.QtWidgets import QWidget

    from dopeiptv.core.nerd_check import INFO
    from dopeiptv.core.url_rewrite import Rule, dump
    from dopeiptv.ui.source_nerd import SourceNerdPanel

    class Top(QWidget):
        def __init__(self, answer):
            super().__init__()
            self.answer, self.asked = answer, []

        def _conn_ok_test(self, source_id):
            self.asked.append(source_id)
            return self.answer

    src = {"id": "pl1", "kind": "m3u", "server": "http://h.example.com/list.m3u"}
    opts = {"rewrite": dump([Rule("/live/", "/live2/")]), "catchup_template": "?utc={utc}"}
    no = Top(False)
    p = SourceNerdPanel("m3u", opts, no, source=lambda: dict(src))
    for job in (p._cu_job, p._rw_job):
        got = job()()
        assert (got.state, got.key) == (INFO, "ct_skip_conn")
    assert no.asked == ["pl1", "pl1"]
    yes = Top(True)
    p2 = SourceNerdPanel("m3u", opts, yes, source=lambda: dict(src))
    assert p2._cu_job().__name__ == "job" and p2._rw_job().__name__ == "job"


def test_the_test_window_leaves_the_stream_out_when_not_wanted(nerd_on):
    from PyQt6.QtWidgets import QWidget

    from dopeiptv.providers.client import make_client
    from dopeiptv.ui import conn_test_dialog as ctd
    from tests.test_conn_test import Xtream

    class Top(QWidget):
        def _conn_ok_test(self, source_id):
            return False

    srv = Xtream()
    top = Top()
    try:
        src = {"id": "pl1", "kind": "xtream", "server": srv.url, "username": "a", "password": "b"}
        d = ctd.ConnTestDialog(top, src, None, make_client, speed_secs=0.3, autostart=False)
        d.start()
        assert _wait(lambda: d.test is not None and d.test.finished and not d._timer.isActive())
        assert d.test.stream is False
        assert d.rows["stream"].result.text() == tr("ct_skip_conn")
        assert d.rows["login"].mark.text() == "✓"
        assert not [p for p in srv.asked if p.startswith("/live/")]
        d.done(0)
    finally:
        srv.close()


def test_account_details_say_the_apps_own_against_the_limit():
    from dopeiptv.ui.mw_settings import _SettingsMixin

    def words(text):
        return text.replace("\u00a0", " ")
    text = words(_SettingsMixin._format_account(None, {"user_info": {
        "status": "Active", "exp_date": None, "max_connections": "2", "active_cons": "1"}}))
    assert tr("conn_count_own", own=0, max=2) in text
    only = words(_SettingsMixin._format_account(None, {"user_info": {
        "status": "Active", "active_cons": "1"}}))
    assert tr("conn_count_own_open", own=0) in only
    # In the window: the same sentence Nerd > Diagnostics says - the app's
    # own; what the provider says is in use is not counted.
    w = _window(limit=None, player=_Player("http://h.example.com/live/u/p/1.ts"))
    w._conn_seen("pl1", {"user_info": {"max_connections": "2", "active_cons": "2"}})
    shown = words(_SettingsMixin._format_account(w, {"user_info": {
        "status": "Active", "max_connections": "2", "active_cons": "2"}}, "pl1"))
    assert tr("conn_count_own", own=1, max=2) in shown


# -- a stream's server down: the next address ------------------------------------------------

def test_a_stream_found_on_the_next_address_starts_again():
    from dopeiptv.ui.mw_mirrors import _MirrorsMixin

    class W(_MirrorsMixin):
        def __init__(self):
            self.client = object()
            self._last_playback = {"key": "k1", "kind": "live"}
            self.player = _Player(None)
            self.toasts: list[str] = []
            self.retried = 0
            self._mirror_for = ("k1", self.client)

        def _show_toast(self, text, ms=0):
            self.toasts.append(text)

        def _retry_last_stream(self):
            self.retried += 1
    w = W()
    w._mirror_found("http://b.example.com:8080")
    assert w.retried == 1 and w.toasts == [tr("mirror_switched", host="http://b.example.com:8080")]
    assert w._stream_retries == 0 and w._diag_shown is False
    w._last_playback = {"key": "k2", "kind": "live"}
    w._mirror_found("http://b.example.com:8080")
    assert w.retried == 1                           # another channel since
    w._mirror_found(None)
    assert w.retried == 1


def test_a_saved_set_over_the_limit_is_asked_about_once_for_all_its_cells():
    # mw_multiview._mv_open_set: one question naming how many cells, the
    # grid there is counted as closed; then no cell of it asks again - once
    # each - while any other cell still does.
    url = "http://h.example.com/live/u/p/%d.ts"
    w = _window(limit=2, cells=[_Cell(url % 8, "pl1"), _Cell(url % 9, "pl1"), _Cell(), _Cell()])
    w.answer = 1                                   # Cancel
    assert w._conn_ok_set([0, 1, 2]) is None
    assert len(w.asked) == 1 and tr("conn_what_mv_set", n=3) in w.asked[0]
    assert tr("conn_count_own", own=0, max=2) in w.asked[0]     # the old grid gives way
    w.answer = 0                                   # Go ahead anyway
    agreed = w._conn_ok_set([0, 1, 2])
    assert agreed == {0, 1, 2} and len(w.asked) == 2
    assert w._conn_ok_set([0, 1]) == set() and len(w.asked) == 2   # within the limit
    assert w._conn_ok_set([0]) == set()                            # one cell: its own question
    w._multiview_win.set_agreed = agreed
    w.answer = 1
    assert w._conn_ok_multiview(2, url % 3) and len(w.asked) == 2  # agreed with the set
    assert agreed == {0, 1}
    assert not w._conn_ok_multiview(2, url % 4)                    # again: asked as ever
    assert len(w.asked) == 3 and tr("conn_what_multiview") in w.asked[2]
    assert not w._conn_ok_multiview(3, url % 5) and len(w.asked) == 4


def test_a_test_reading_a_stream_is_a_connection_server_mode_counts():
    """Test connection reads a stream, and server mode let a device's channel
    go for it: from before it opens until it has ended - through, failed or
    its window closed - the app's own use says so (mw_server's app_use), or
    the device opens a channel beside it."""
    from dopeiptv.ui import mw_connections as mc
    w = _window()
    dialog = type("Dialog", (), {"parentWidget": lambda self: w})()
    assert w._conn_testing("pl1") == 0
    assert mc.may_read_stream(dialog, "pl1") and w._conn_testing("pl1") == 1
    assert w._conn_testing("pl2") == 0
    over = mc.read_over_call(dialog, "pl1")
    assert mc.may_read_stream(dialog, "pl1") and w._conn_testing("pl1") == 2    # a second beside it
    over()
    assert w._conn_testing("pl1") == 1, "each ends its own"
    mc.read_over_call(dialog, "pl1")()
    assert w._conn_testing("pl1") == 0
    mc.read_over_call(dialog, "pl1")()                   # said twice: nothing
    assert w._conn_testing("pl1") == 0
    # Nobody said it was over (its window gone without a word): a while at most.
    assert w._conn_ok_test("pl1") and w._conn_testing("pl1") == 1
    w._conn_tests["pl1"][0] -= mc.TEST_READ_S
    assert w._conn_testing("pl1") == 0
    # Asked about and cancelled: nothing is read, nothing counted.
    playing = _window(player=_Player("http://h.example.com/live/u/p/1.ts"))
    playing.answer = 1
    assert not playing._conn_ok_test("pl1") and playing._conn_testing("pl1") == 0
    playing.answer = 0
    assert playing._conn_ok_test("pl1") and playing._conn_testing("pl1") == 1


def test_a_test_counts_while_its_connection_is_still_there(nerd_on):
    """Its window closed while the provider has yet to answer: the request
    waits on, its connection the account's all that time, and server mode
    counts it until it is closed."""
    import socket
    import threading

    from PyQt6.QtWidgets import QWidget

    from dopeiptv.providers.client import make_client
    from dopeiptv.ui import conn_test_dialog as ctd
    from tests.test_conn_test import Xtream

    class Top(QWidget):
        over = 0

        def _conn_ok_test(self, source_id):
            return True

        def _conn_test_over(self, source_id=""):
            self.over += 1

    srv = Xtream()
    slow = socket.create_server(("127.0.0.1", 0))       # takes the stream's request, says nothing yet
    came: list = []
    threading.Thread(target=lambda: came.append(slow.accept()[0]), daemon=True).start()
    url = f"http://127.0.0.1:{slow.getsockname()[1]}/live/a/b/11.ts"

    def client(source):
        c = make_client(source)
        c.live_url = lambda *a, **k: url
        return c
    try:
        top = Top()
        src = {"id": "pl1", "kind": "xtream", "server": srv.url, "username": "a", "password": "b"}
        d = ctd.ConnTestDialog(top, src, None, client, speed_secs=0.3, autostart=False)
        d.start()
        assert _wait(lambda: came), "the stream asked for"
        d.done(0)
        assert not d.test.finished and top.over == 0, "still connected: still counted"
        came[0].close()
        assert _wait(lambda: d.test.finished) and _wait(lambda: top.over == 1)
    finally:
        slow.close()
        srv.close()


def test_a_test_counts_until_it_has_ended_however_it_ended(nerd_on):
    """The window is told once that a test's read is over: as it is through,
    as it fails, as it is stopped and as its window closes under it - and
    never for a test that was not let read a stream."""
    from PyQt6.QtWidgets import QWidget

    from dopeiptv.core.url_rewrite import Rule, dump
    from dopeiptv.providers.client import make_client
    from dopeiptv.ui import conn_test_dialog as ctd
    from dopeiptv.ui.source_nerd import SourceNerdPanel
    from tests.test_conn_test import Xtream

    class Top(QWidget):
        def __init__(self, answer=True):
            super().__init__()
            self.answer, self.began, self.over = answer, 0, []

        def _conn_ok_test(self, source_id):
            self.began += self.answer
            return self.answer

        def _conn_test_over(self, source_id=""):
            self.over.append(source_id)

    srv = Xtream(rate=100_000)
    try:
        src = {"id": "pl1", "kind": "xtream", "server": srv.url, "username": "a", "password": "b"}
        top = Top()
        d = ctd.ConnTestDialog(top, src, None, make_client, speed_secs=0.3, autostart=False)
        d.start()
        assert top.began == 1 and top.over == [], "counted before it opens, while it reads"
        assert _wait(lambda: d.test.finished and not d._timer.isActive())
        assert top.over == ["pl1"]
        d.done(0)
        assert top.over == ["pl1"], "once"
        # Its window closed while it reads.
        top = Top()
        d = ctd.ConnTestDialog(top, src, None, make_client, speed_secs=30, autostart=False)
        d.start()
        assert _wait(lambda: d.test.snapshot()[-1].state == "run") and top.over == []
        d.done(0)
        assert _wait(lambda: d.test.finished, 10) and _wait(lambda: top.over == ["pl1"])
        # Not let read a stream: nothing of it to end.
        top = Top(False)
        d = ctd.ConnTestDialog(top, src, None, make_client, speed_secs=0.3, autostart=False)
        d.start()
        assert _wait(lambda: d.test.finished and not d._timer.isActive())
        d.done(0)
        assert top.began == 0 and top.over == []
    finally:
        srv.close()
    # A source's own Tests, which fail here (no such server): over all the same.
    m3u = {"id": "pl2", "kind": "m3u", "server": "http://127.0.0.1:9/list.m3u"}
    opts = {"rewrite": dump([Rule("/live/", "/live2/")]), "catchup_template": "?utc={utc}"}
    top = Top()
    p = SourceNerdPanel("m3u", opts, top, source=lambda: dict(m3u))
    for n, make in enumerate((p._cu_job, p._rw_job), 1):
        job = make()
        assert top.began == n and len(top.over) == n - 1
        try:
            job()
        except Exception:
            pass
        assert top.over == ["pl2"] * n
