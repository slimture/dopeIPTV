"""Who plays this computer's own files, for the home server's own window
(core/file_watch.py): told to no client."""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

from dopeiptv.core import file_watch as fw
from dopeiptv.core import privacy
from tests import test_server_api_rec as base
from tests.test_server_api import Client, _pair

served, rec = base.served, base.rec
PHONE, TV = SimpleNamespace(id="d1", name="Phone"), SimpleNamespace(id="d2", name="TV")


def _watch():
    now, told = [100.0], []
    w = fw.FileWatch(lambda: now[0])
    w.on_watch = lambda: told.append(1)
    return w, now, told


def _says(w):
    return [(c["name"], c["viewers"][0].get("device")) for c in w.channels()]


def test_a_file_read_in_pieces_is_one_thing_played_until_a_while_after_the_last():
    w, now, told = _watch()
    film = fw.Played("/f/a.mkv", "A film")
    for _ in range(5):
        w.end(w.begin(PHONE, "192.0.2.1", film))
        now[0] += 30
    assert _says(w) == [("A film", "Phone")] and told == [1], "told once"
    now[0] += fw.LINGER_S
    assert _says(w) == []
    row = w.begin(PHONE, "192.0.2.1", film)
    now[0] += 10 * fw.LINGER_S
    assert _says(w) == [("A film", "Phone")], "still read"
    w.end(row)


def test_a_device_plays_one_thing_and_says_when_it_stops():
    w, _now, told = _watch()
    a = w.begin(PHONE, "192.0.2.1", fw.Played("/f/a", "A"))
    b = w.begin(PHONE, "192.0.2.1", fw.Played("/f/b", "B"))
    c = w.begin(TV, "192.0.2.2", fw.Played("/f/b", "B"))
    assert _says(w) == [("B", "Phone"), ("B", "TV")] and len(told) == 3
    w.end(a)
    w.left("d1", "/f/a")                    # the one before: nothing ends
    assert len(_says(w)) == 2
    w.left("d1", "/f/b")
    assert _says(w) == [("B", "TV")] and len(told) == 4
    w.end(b)
    w.end(c)
    assert _says(w) == [("B", "TV")]


def test_a_song_read_at_once_is_played_as_long_as_it_is():
    w, now, _told = _watch()
    w.end(w.begin(PHONE, "192.0.2.1", fw.Played("/m/a.flac", "Song", 240.0)))
    now[0] += 200
    assert _says(w) == [("Song", "Phone")]
    now[0] += 50
    assert _says(w) == []


def test_what_is_private_here_has_neither_name_nor_device(monkeypatch):
    w, _now, _told = _watch()
    w.begin(PHONE, "192.0.2.1", fw.Played("/f/a", "Secret"))
    monkeypatch.setattr(privacy, "private_key", lambda key: key == "/f/a")
    (row,) = w.channels()
    assert row["private"] and row["name"] == "" and "device" not in row["viewers"][0]


def test_what_was_private_once_is_not_named_when_private_viewing_ends(monkeypatch):
    on = [True]
    monkeypatch.setattr(privacy, "private_key", lambda key: on[0])

    def said(w):
        (row,) = w.channels()
        assert "Secret" not in repr(w._rows) and "Phone" not in repr(w._rows), "not even kept"
        return row["private"], row["name"], row["viewers"][0].get("device")
    hidden, film = (True, "", None), fw.Played("/f/a", "Secret")
    w, now, _told = _watch()
    w.end(w.begin(PHONE, "192.0.2.1", film))            # private as it began and ended
    on[0] = False
    assert said(w) == hidden
    w.end(w.begin(PHONE, "192.0.2.1", film))            # its next piece
    assert said(w) == hidden
    w.end(w.begin(PHONE, "192.0.2.1", fw.Played("/f/b", "Next")))
    assert _says(w) == [("Next", "Phone")], "a new file is a row of its own"
    w, now, _told = _watch()
    row = w.begin(PHONE, "192.0.2.1", film)
    on[0] = True
    w.end(row)                                          # private as it ended alone
    on[0] = False
    assert said(w) == hidden
    w, now, _told = _watch()
    w.begin(PHONE, "192.0.2.1", film)
    on[0] = True
    w.begin(PHONE, "192.0.2.1", film)                   # private as a piece began alone
    on[0] = False
    assert said(w) == hidden
    w, now, _told = _watch()
    w.begin(PHONE, "192.0.2.1", film)
    on[0] = True
    assert said(w) == hidden                            # private as it was looked at
    on[0] = False
    assert said(w) == hidden


def test_two_tvs_of_one_name_are_two_devices():
    from dopeiptv.ui import serving_line
    w, _now, _told = _watch()
    tv = SimpleNamespace(name="DLNA")
    w.begin(tv, "192.0.2.1", fw.Played("/f/a", "A"))
    w.begin(tv, "192.0.2.2", fw.Played("/f/b", "B"))
    w.begin(PHONE, "192.0.2.3", fw.Played("/f/b", "B"))
    st = {"channels": [*w.channels(), {"name": "News", "private": False, "viewers": [
        {"client": "192.0.2.4", "device": "Phone"}]}]}
    assert serving_line.devices(st) == 3, "the phone's channel and file are one phone's"
    assert sorted(serving_line.watching(st).values()) == [("DLNA", "A"), ("DLNA", "B"), ("Phone", "News")]
    for named in (True, False):
        assert "192.0.2" not in serving_line.tip(serving_line.lines(st, named))


def test_devices_without_end_are_not_kept():
    w, _now, _told = _watch()
    for i in range(fw.DEVICES_MAX + 50):
        w.end(w.begin(SimpleNamespace(id=f"d{i}", name="x"), "192.0.2.1", fw.Played("/f", "F")))
    assert len(w.channels()) <= fw.DEVICES_MAX


def test_a_recording_a_phone_plays_is_known_here_and_told_to_no_client(rec, tmp_path):
    from dopeiptv.services import server_transcode as st
    home, api, _fake, _p = rec
    base._old(tmp_path / "recordings" / "a.ts", info={"title": "The match", "channel": ""})
    base._lengths(api, lambda path: None)
    api.library_plays = st.Plays(api, base=str(tmp_path / "cache"))
    c = Client(api, _pair(api, base.SEES, name="Phone")[0])
    rid = c.call("GET", "/api/v1/recordings")[2]["items"][0]["id"]
    files = home.media_traffic.files
    c.call("HEAD", f"/api/v1/recordings/{rid}/file")
    assert files.channels() == [], "asking what it is plays nothing"
    play = c.call("POST", f"/api/v1/recordings/{rid}/play", {})[2]
    assert base._raw(api, "GET", play["url"])[0] == 200
    (row,) = files.channels()
    assert row["name"] == "The match" and row["viewers"][0]["device"] == "Phone"
    assert "The match" not in json.dumps([home.status("http://192.0.2.1"), home.media_traffic.readers()], default=str)
    assert c.call("DELETE", f"/api/v1/library/play/{play['play']}")[0] == 200
    until = time.monotonic() + 5
    while files.channels() and time.monotonic() < until:
        time.sleep(0.01)
    assert files.channels() == []
