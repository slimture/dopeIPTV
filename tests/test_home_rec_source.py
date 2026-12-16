"""Recording on the paired home server for a playlist added on each
computer (ui/mw_home_server.py's ``_hs_rec_source``): the server's id of
the same account, as watching through the server finds it, offered and sent
under that id - the same id as before, nothing for another account under
this id, the account asked when it is not known yet, and nothing while the
device may not record or Record on the server is off."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from dopeiptv.core import server_link as sl
from dopeiptv.ui import mw_home_server as hs


class Settings:
    def __init__(self, d: dict[str, Any]) -> None:
        self.d = d

    def value(self, key: str, default: Any = None) -> Any:
        return self.d.get(key, default)


class Window:
    _hs_rec_source = hs._HomeServerMixin._hs_rec_source
    _hs_takes = hs._HomeServerMixin._hs_takes
    _hs_rec_id = hs._HomeServerMixin._hs_rec_id
    _hs_record_programme = hs._HomeServerMixin._hs_record_programme

    def __init__(self, served=(), known=(), matches=(), live="", may=True,
                 record="true") -> None:
        self.settings = Settings({sl.K_RECORD: record})
        self.served, self.known, self.matches = set(served), set(known), set(matches)
        self.live, self.may = live, may
        self.checked = 0
        self.sent: list[tuple] = []

    def _hs_paired(self) -> Any:
        return SimpleNamespace(may=lambda scope: self.may)

    def _hs_sources_soon(self) -> None:
        pass

    def _hs_served(self) -> set[str]:
        return set(self.served)

    def _hs_account_sources(self, local: str) -> tuple[set, set]:
        return set(self.known), set(self.matches)

    def _hs_live_source(self, local: str) -> str:
        return self.live or (min(self.matches) if self.matches else local)

    def _conn_source(self) -> str:
        return "mine"

    def _rec_source(self) -> dict:
        return {"source": "mine"}

    def _hs_check_account(self, paired: Any) -> bool:
        self.checked += 1
        return True

    def _hs_connection_ok(self, source: str, here_words: str) -> str:
        assert source == "mine", "the account's limit is this computer's own source's"
        return "server"

    def _hs_send(self, fn, ok, here, *words) -> None:   # noqa: ANN001
        fn()


def test_the_same_id_as_before():
    w = Window(served={"mine"})
    assert w._hs_rec_source("mine") == "mine" and w._hs_takes("mine")
    assert not w.checked


def test_a_playlist_added_on_each_computer_goes_under_the_server_s_id():
    w = Window(served={"theirs"}, known={"theirs"}, matches={"theirs"})
    assert w._hs_takes("mine")
    assert w._hs_rec_source("mine") == "theirs" == w._hs_rec_id("mine")


def test_the_source_watched_through_wins_among_several():
    w = Window(served={"a", "b"}, known={"a", "b"}, matches={"a", "b"}, live="b")
    assert w._hs_rec_source("mine") == "b"


def test_not_known_yet_is_asked_and_offered_once_answered():
    w = Window(served={"theirs"})
    assert not w._hs_takes("mine") and w.checked == 1
    w.known = w.matches = {"theirs"}
    assert w._hs_takes("mine")


def test_another_account_under_this_id_is_not_recorded_there():
    w = Window(served={"mine"}, known={"mine"}, matches=set())
    assert not w._hs_takes("mine") and w._hs_rec_id("mine") == "mine"


@pytest.mark.parametrize("may,record", [(False, "true"), (True, "false")])
def test_nothing_without_the_right_or_with_it_turned_off(may, record):
    w = Window(served={"theirs"}, known={"theirs"}, matches={"theirs"}, may=may,
               record=record)
    assert not w._hs_takes("mine") and w._hs_rec_source("mine") == ""


def test_a_programme_is_sent_under_the_server_s_id(monkeypatch):
    sent = []
    monkeypatch.setattr(sl, "add_job", lambda paired, source, stream, *a, **k:
                        sent.append((source, stream)))
    w = Window(served={"theirs"}, known={"theirs"}, matches={"theirs"})
    assert w._hs_record_programme({"stream_id": 7, "name": "One"}, "News", 100.0, 200.0,
                                  lambda: None)
    assert sent == [("theirs", "7")]
