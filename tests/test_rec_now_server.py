"""Record now through the paired home server (ui/mw_rec_now_server.py) on
a stand-in window - no server, no recorder: where it records as chosen
(the server by default, this computer, both), no connection question for
the channel watched through the server, the question for any other, what
plays privately never sent, a refusal said on a card with recording here
for the server alone, Stop from here, the server's word that one ended,
the record menu's choice, and the paths that record now - the record
menu's, TV mode's and the phone's - taking it."""
from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest
from PyQt6.QtWidgets import QApplication, QMenu

from dopeiptv.core import privacy
from dopeiptv.core import server_link as sl
from dopeiptv.i18n import tr
from dopeiptv.ui import mw_rec_now_server as rn
from dopeiptv.ui import notices


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


class Settings:
    def __init__(self) -> None:
        self.d: dict[str, Any] = {}

    def value(self, key: str, default: Any = None) -> Any:
        return self.d.get(key, default)

    def setValue(self, key: str, value: Any) -> None:  # noqa: N802 - QSettings' name
        self.d[key] = value


class Hub:
    def __init__(self) -> None:
        self.said: list[tuple[str, dict]] = []

    def post(self, text: str, **k: Any) -> int:
        self.said.append((text, k))
        return 1


class Window(rn._RecNowServerMixin):
    pool = None

    def __init__(self, takes: bool = True, way: str = "server", playing: str = "") -> None:
        self.settings = Settings()
        self.takes, self.way = takes, way
        self.asked: list[str] = []
        self.here: list[tuple] = []
        self.changed = 0
        self._playing_key = playing
        self._hsw_cur = SimpleNamespace(key="the player's own key") if playing else None

    def _rec_source(self) -> dict:
        return {"source": "p1"}

    def _hs_takes(self, source: str) -> bool:
        return self.takes and source == "p1"

    def _hs_paired(self) -> Any:
        return object()

    def _hs_connection_ok(self, source: str, here_words: str) -> str:
        self.asked.append(here_words)
        return self.way

    def _hsw_owns_player(self) -> bool:
        return self._hsw_cur is not None

    @staticmethod
    def _item_key(it: dict) -> str:
        return f"live:{it['stream_id']}"

    def channel_display_name(self, it: dict) -> str:
        return str(it.get("name") or "")

    def _record_now(self, it, minutes, title_override=None, where=None, *, source=None):  # noqa: ANN001
        self.here.append((it["stream_id"], minutes, where, source))

    def _recordings_changed(self) -> None:
        self.changed += 1


ONE = {"stream_id": 7, "name": "One HD"}


@pytest.fixture
def server(monkeypatch):
    sent: dict[str, list] = {"add": [], "cancel": [], "jobs": []}
    state = {"refuse": None, "jobs": []}

    def add_job(paired, source, stream, title, start, stop, programme=False, channel=""):
        if state["refuse"]:
            raise sl.LinkError(state["refuse"])
        sent["add"].append((source, stream, title, start, stop, channel))
        return sl.Job("j1", title, channel, start, stop, "recording", False)

    monkeypatch.setattr(sl, "add_job", add_job)
    monkeypatch.setattr(sl, "cancel_job", lambda paired, jid: sent["cancel"].append(jid))
    monkeypatch.setattr(sl, "jobs", lambda paired: state["jobs"])
    monkeypatch.setattr(rn, "run_async", lambda pool, fn, done, failed: done(fn()))
    hub = Hub()
    monkeypatch.setattr(notices, "hub_of", lambda _w: hub)
    monkeypatch.setattr(privacy, "playback_private", lambda kind, key: False)
    monkeypatch.setattr(rn._RecNowServerMixin, "_rnow_watch", lambda self: None)
    return SimpleNamespace(sent=sent, state=state, hub=hub)


def test_the_server_by_default_from_the_connection_watched_no_question(server):
    w = Window(playing="live:7")
    assert w._rnow_where() == rn.SERVER
    before = time.time()
    assert w._rnow_take(ONE, None, None) is True
    (source, stream, title, start, stop, channel), = server.sent["add"]
    assert (source, stream, title, channel) == ("p1", "7", "One HD", "One HD")
    assert before - 1 <= start <= time.time() and stop - start == rn.UNTIL_STOPPED_S
    assert not w.asked and not w.here, "rides the connection it has: nothing asked"
    (j,), = [w._rnow_live()]
    assert j["id"] == rn.PREFIX + "j1" and j["server"] and j["inplayer"]
    assert server.hub.said[-1][0] == "● " + tr("hs_rec_now_started", title="One HD",
                                               length=tr("rec_until_stopped"))


def test_minutes_are_the_job_s_length(server):
    w = Window(playing="live:7")
    w._rnow_take(ONE, 30, "News")
    (_s, _st, title, start, stop, _c), = server.sent["add"]
    assert title == "News" and stop - start == 30 * 60


def test_this_computer_alone_sends_nothing(server):
    w = Window(playing="live:7")
    w.settings.setValue(rn.WHERE_KEY, rn.HERE)
    assert w._rnow_take(ONE, None, None) is False and not server.sent["add"]


def test_both_sends_it_and_records_here_too(server):
    w = Window(playing="live:7")
    w.settings.setValue(rn.WHERE_KEY, rn.BOTH)
    assert w._rnow_take(ONE, None, None) is False, "this computer records too"
    assert len(server.sent["add"]) == 1


def test_a_choice_not_known_is_the_server(server):
    w = Window()
    w.settings.setValue(rn.WHERE_KEY, "elsewhere")
    assert w._rnow_where() == rn.SERVER


@pytest.mark.parametrize("way,handled,sent", [("server", True, 1), ("here", False, 0),
                                              ("", True, 0)])
def test_another_channel_asks_about_the_connection_first(server, way, handled, sent):
    w = Window(way=way, playing="live:9")
    assert w._rnow_take(ONE, None, None) is handled
    assert w.asked == ["hs_rec_here_btn"] and len(server.sent["add"]) == sent


def test_nothing_of_a_server_this_window_may_not_record_on(server):
    w = Window(takes=False, playing="live:7")
    assert w._rnow_take(ONE, None, None) is False and not server.sent["add"]
    assert w._rnow_take({"stream_id": None}, None, None) is False


def test_what_plays_privately_never_goes_to_the_server(server, monkeypatch):
    monkeypatch.setattr(privacy, "playback_private", lambda kind, key: key == "live:7")
    w = Window(playing="live:7")
    assert w._rnow_take(ONE, None, None) is False and not server.sent["add"]


def test_a_refusal_is_a_card_with_recording_here_for_the_server_alone(server):
    server.state["refuse"] = sl.UNREACHABLE
    w = Window(playing="live:7")
    assert w._rnow_take(ONE, 60, None) is True
    text, k = server.hub.said[-1]
    assert text.startswith(tr("hs_rec_now_failed", why="").rstrip())
    assert k["decide"] and k["action_label"] == tr("hs_rec_here_btn")
    k["action"]()
    assert w.here == [(7, 60, rn.HERE, "p1")] and not w._rnow_live()
    w.settings.setValue(rn.WHERE_KEY, rn.BOTH)
    w._rnow_take(ONE, 60, None)
    _text, k = server.hub.said[-1]
    assert "action" not in k and not k.get("decide"), "both: this computer records already"


def test_stop_from_here_and_only_its_own(server):
    w = Window(playing="live:7")
    w._rnow_take(ONE, None, None)
    assert w._rnow_stop("j1") is False, "a recorder job's id is not the server's"
    assert w._rnow_stop(rn.PREFIX + "j1") is True
    assert server.sent["cancel"] == ["j1"] and not w._rnow_live()
    assert w._rnow_stop(rn.PREFIX + "j1") is False


def test_one_the_server_no_longer_records_is_let_go(server):
    w = Window(playing="live:7")
    w._rnow_take(ONE, None, None)
    server.state["jobs"] = [sl.Job("j1", "One HD", "One HD", 0, None, "recording", False)]
    w._rnow_look()
    assert w._rnow_live()
    server.state["jobs"] = [sl.Job("j1", "One HD", "One HD", 0, None, "failed", False)]
    w._rnow_look()
    assert not w._rnow_live() and not w._rnow_jobs


def test_the_record_menu_offers_where_and_keeps_the_choice(server, app):
    w = Window(playing="live:7")
    m = QMenu()
    w._rnow_menu(m, ONE)
    (sub,) = [a.menu() for a in m.actions() if a.menu() is not None]
    assert sub.title() == tr("rec_where", where=tr("rec_where_server"))
    acts = sub.actions()
    assert [a.text() for a in acts] == [tr("rec_where_server"), tr("set_card_this_computer"),
                                        tr("rec_where_both")]
    assert [a.isChecked() for a in acts] == [True, False, False]
    acts[2].trigger()
    assert w.settings.d[rn.WHERE_KEY] == rn.BOTH
    none = QMenu()
    Window(takes=False)._rnow_menu(none, ONE)
    assert not none.actions(), "only where the server may record it"


def test_record_now_takes_it_before_anything_here():
    from dopeiptv.ui.mw_recording import _RecordingMixin

    class W(_RecordingMixin):
        _lock_may = staticmethod(lambda *a: True)     # no parental lock here
        _item_key = staticmethod(lambda it: it.get("stream_id"))
        took: list = []

        def _rnow_take(self, it, minutes, title, *, source=None):  # noqa: ANN001
            self.took.append(minutes)
            return True

        def _within_storage_cap(self) -> bool:
            raise AssertionError("nothing of this computer's asked")

    assert W()._record_now(ONE, 30) == "server" and W.took == [30]

    class Here(W):
        def _within_storage_cap(self) -> bool:
            return False

    W.took.clear()
    assert Here()._record_now(ONE, 30, where=rn.HERE) is None and not W.took


def test_the_phone_and_tv_mode_see_and_stop_it(server):
    from dopeiptv.ui.mw_phone_rec import _PhoneRecMixin

    class Phone(Window, _PhoneRecMixin):
        rec = SimpleNamespace(jobs=[], cancel=lambda jid: None)

        def _phone_rec_private(self) -> set:
            return set()

        def _phone_rec_item(self) -> dict:
            return ONE

        def _record_now(self, it, minutes, title_override=None, where=None):  # noqa: ANN001
            return "server" if self._rnow_take(it, minutes, title_override) else None

    p = Phone(playing="live:7")
    assert p._phone_rec({}) == {"ok": True}
    state = p._phone_rec_state()
    assert state is not None and state["id"] == rn.PREFIX + "j1" and state["here"]
    assert p._phone_rec_stop({"id": state["id"]}) == {"ok": True}
    assert server.sent["cancel"] == ["j1"] and p._phone_rec_state() is None


def test_the_choice_is_this_computer_s_never_synced_or_backed_up():
    from dopeiptv.core import backup, sync
    assert rn.WHERE_KEY == sl.K_REC_NOW and sl.K_REC_NOW in sl.KEYS
    assert rn.WHERE_KEY in sync.SETTINGS_DENY and rn.WHERE_KEY in backup._LEFT_OUT


def test_record_now_goes_under_the_server_s_id_of_the_source(server):
    w = Window(playing="live:7")
    w._hs_rec_id = lambda local: "theirs" if local == "p1" else local
    assert w._rnow_take(ONE, None, None) is True
    (source, stream, *_rest), = server.sent["add"]
    assert (source, stream) == ("theirs", "7")


@pytest.fixture
def two_sources(app):
    """Playing A's channel 42 through the server while browsing B's list."""
    from dopeiptv.ui.mw_recording import _RecordingMixin

    class W(Window, _RecordingMixin):
        _lock_may = staticmethod(lambda *a: True)     # no parental lock here
        _record_now = _RecordingMixin._record_now
        active = "b"
        playing = "a"

        def _rec_source(self):
            return {"source": self.active}

        def _rec_player_source(self):
            return {"source": self.playing}

        def _hs_takes(self, source):
            return source in ("a", "b")

        def _hs_rec_id(self, local):
            return "remote-" + local

        def _hs_connection_ok(self, source, here_words):
            self.asked.append(source)
            return self.way

    w = W(playing="live:42")
    w._playing_group = "live"
    w._playing_item = {"stream_id": 42, "name": "A 42"}
    w.rec = SimpleNamespace(jobs=[], session_cap=None)
    return w


@pytest.mark.parametrize("player", [True, False])
def test_record_menu_uses_its_own_source_for_the_server_and_rec_mark(server, two_sources, player):
    w = two_sources
    row = w._playing_item if player else {"stream_id": 42, "name": "B 42"}
    menu = QMenu()
    w._build_record_menu(menu, row, from_player=player)
    next(a for a in menu.actions() if a.text() == tr("rec_record_now_until_stopped")).trigger()
    assert w.asked == ([] if player else ["b"])
    job, = server.sent["add"]
    assert job[:3] == ("remote-a" if player else "remote-b", "42", row["name"])
    assert w._rnow_live()[0]["inplayer"] is player
    w.playing = "b"
    assert w._rnow_live()[0]["inplayer"] is not player


def test_record_target_offered_only_for_the_players_own_served_source(server, two_sources):
    w = two_sources
    w._hs_takes = lambda source: source == "a"
    menu = QMenu()
    w._build_record_menu(menu, w._playing_item, from_player=True)
    assert tr("rec_where", where=tr("rec_where_server")) in [a.text() for a in menu.actions()]
    assert not w._rnow_offered({"stream_id": 42})
    # TV and phone controls pass the playing row directly.
    assert w._record_now(w._playing_item, 30) == "server"
    assert server.sent["add"][0][:2] == ("remote-a", "42")


def test_other_source_with_the_same_id_can_decline_the_server_connection(server, two_sources):
    w = two_sources
    w.way = ""
    w._record_now({"stream_id": 42, "name": "B 42"}, 30)
    assert w.asked == ["b"] and not server.sent["add"] and not w._rnow_live()


@pytest.mark.parametrize("where", ["both", "refused", "moved"])
def test_local_copy_or_refusal_card_keeps_the_players_source(server, two_sources, where):
    w = two_sources
    w._last_playback = {"url": "http://a.invalid/42"}
    w.playback_mode = lambda: "embedded"
    w.player = SimpleNamespace(isVisible=lambda: True, start_stream_record=lambda path: True,
                               take_buffer_recorder=lambda: None)
    w.rec.total_cap_exceeded = lambda: False
    w.rec.reserve_path = lambda title, channel: "unused.ts"
    w.rec.add_inplayer_job = lambda title, path, stop, **kw: w.rec.jobs.append(kw)
    if where == "both":
        w.settings.setValue(rn.WHERE_KEY, rn.BOTH)
    else:
        server.state["refuse"] = sl.UNREACHABLE
    w._record_now(w._playing_item, 30)
    if where == "both":
        assert server.sent["add"][0][:2] == ("remote-a", "42")
    else:
        assert not w.rec.jobs
        if where == "moved":
            w.playing = "b"  # the same number now playing on B
            w._playing_item = {"stream_id": 42, "name": "B 42"}
        server.hub.said[-1][1]["action"]()
    if where == "moved":
        assert not w.rec.jobs
    else:
        job, = w.rec.jobs
        assert job["extra"]["source"] == "a" and job["url"] == "http://a.invalid/42"
