"""The web player's view of the server's own use (#118, services/web_live.py)
and its subtitles (#121, services/web_play._subtitles): what the server's
window plays, told as the browser's device may see it - nothing of a
private playback -; a channel that cannot be opened now marked, the
browser's own channel given back as it zaps; following the window joins
its read of the channel and never opens a connection; a shared file's
subtitles as cues in the play's own time, a page at a time."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import types

import pytest

from dopeiptv.core import web_page
from dopeiptv.services import server_sessions as ss_mod
from dopeiptv.services import server_subtitles as ss
from dopeiptv.services import web_live, web_play
from tests import test_web_player as wp
from tests.test_server_host import _live, _window

served = wp.served
web = wp.web
films = wp.films


def _live_now(home, did, key):
    status, _h, got = wp._signed(home, did, key, "GET", "/web/api/live")
    assert status == 200, got
    return got


# -- what the server's window plays -------------------------------------------------------------

def test_the_window_s_channel_is_told_and_its_account_held(web):
    home, api, host, _s = web
    did, key = wp._pair(home, api)
    box = _window(host, {"window": True, "playing": None})
    got = _live_now(home, did, key)
    assert got["known"] and got["window"] and got["playing"] is None
    assert got["sources"]["p1"]["window"] is False and got["sources"]["p1"]["free"] >= 1

    box["state"] = _live("1")
    got = _live_now(home, did, key)
    p = got["playing"]
    assert (p["source"], p["stream"], p["channel"]["name"], p["shared"]) == ("p1", "1", "One", True)
    logo = p["channel"]["logo"]
    assert logo is None or logo.startswith(f"/web/pic/{did}/"), "a picture the page signs"
    assert got["sources"]["p1"]["window"] is True, "only the window's own channel may be watched"

    box["state"] = _live("1", private=True)
    got = _live_now(home, did, key)
    assert got["playing"] is None and "One" not in json.dumps(got), "nothing of a private play"
    assert got["sources"]["p1"]["window"] is True, "its account is held all the same"


def test_a_window_that_does_not_answer_judges_nothing(web, monkeypatch):
    home, api, _host, _s = web
    did, _key = wp._pair(home, api)
    dev = api.store.get(did)
    from dopeiptv.services import server_host

    def slow(_home):
        raise TimeoutError("window status unavailable")
    monkeypatch.setattr(server_host, "read_window", slow)
    got = web_live.live(api, dev)
    assert got["known"] is False and got["playing"] is None
    assert got["sources"]["p1"]["window"] is False


def _status(channels, per, in_use):
    return {"in_use": in_use, "tuners": 4, "channels": channels}, per


def test_a_full_account_leaves_no_room_but_the_browser_s_own_channel_is_given_back(web, monkeypatch):
    home, api, host, _s = web
    did, _key = wp._pair(home, api)
    dev = api.store.get(did)
    _window(host, {"window": True, "playing": None})
    monkeypatch.setattr(home, "limit", lambda pid: 1)
    taken = [{"source": "p1", "stream": "2", "name": "Two", "private": False, "shared": False,
              "idle": False, "state": "live", "viewers": [{"device": "Phone"}]}]
    monkeypatch.setattr(api, "_in_use", lambda: _status(taken, {"p1": 1}, 1))
    sessions = ss_mod.sessions_of(api)
    monkeypatch.setattr(sessions, "of_device", lambda _did: [])
    got = web_live.live(api, dev)
    assert got["sources"]["p1"] == {"free": 0, "window": False}
    assert got["streaming"] == [{"source": "p1", "stream": "2"}], "joined without a connection"

    # The browser itself is the one watching it: its next play ends it first.
    mine = types.SimpleNamespace(ended=False, direct=False, file=None, viewer=object(),
                                 source="p1", stream="2")
    monkeypatch.setattr(sessions, "of_device", lambda _did: [mine])
    assert web_live.live(api, dev)["sources"]["p1"]["free"] == 1

    # Watched by another device too: nothing given back.
    taken[0]["viewers"] = [{"device": "Phone"}, {"device": "Laptop"}]
    assert web_live.live(api, dev)["sources"]["p1"]["free"] == 0

    # Nobody's channel waiting to go gives way, as it does to a session.
    taken[0].update(viewers=[], idle=True)
    monkeypatch.setattr(sessions, "of_device", lambda _did: [])
    assert web_live.live(api, dev)["sources"]["p1"]["free"] == 1


def test_a_kids_browser_hears_nobody_s_viewing(web, monkeypatch):
    home, api, host, _s = web
    kid, _key = wp._pair(home, api, kids=True)
    _window(host, {"window": True, "playing": None})
    taken = [{"source": "p1", "stream": "1", "name": "One", "private": False, "shared": False,
              "idle": False, "state": "live", "viewers": [{"device": "Phone"}]}]
    monkeypatch.setattr(api, "_in_use", lambda: _status(taken, {"p1": 1}, 1))
    assert web_live.live(api, api.store.get(kid))["streaming"] == []


# -- following the window ------------------------------------------------------------------------

def test_following_joins_the_window_s_read_and_never_opens_a_connection(web, monkeypatch):
    home, api, _host, _s = web
    grown, _k = wp._pair(home, api)
    kid, _k2 = wp._pair(home, api, kids=True, name="Tablet")
    asked = []

    class Stop(Exception):
        pass

    def begin_live(_h, _api, _dev, _who, ask, _can, _wish):
        asked.append(ask)
        raise Stop
    monkeypatch.setattr(web_play, "_begin_live", begin_live)
    monkeypatch.setattr(web_play, "_end_device_plays", lambda *_a: None)
    for did, follow in ((grown, True), (grown, False), (kid, True)):
        with pytest.raises(Stop):
            web_play.begin(None, api, api.store.get(did), "127.0.0.1",
                           {"what": "live", "source": "p1", "stream": "1", "follow": follow})
    assert asked == [{"source": "p1", "stream": "1", "follow": "host"},
                     {"source": "p1", "stream": "1"},
                     {"source": "p1", "stream": "1"}], "a child's device cannot follow"

    opened = []

    class Sessions:
        def open(self, dev, body, who, host, alive=None, join=False, away=False):
            opened.append((dict(body), join))
            return 201, {"session": "s"}

        def find(self, dev, sid):
            return sid
    with monkeypatch.context() as patch:
        patch.setattr(ss_mod, "sessions_of", lambda _api: Sessions())
        h = types.SimpleNamespace(headers={"Host": "127.0.0.1"})
        patch.setattr(web_play.home_gate, "from_away", lambda _h: False)
        web_play._session(h, api, api.store.get(grown), "127.0.0.1",
                          {"source": "p1", "stream": "1", "follow": "host"})
        web_play._session(h, api, api.store.get(grown), "127.0.0.1", {"source": "p1", "stream": "2"})
    assert [j for _b, j in opened] == [True, False], "join: the window's read alone"


def test_joining_the_window_when_it_changed_channel_meanwhile_is_a_conflict(web):
    home, api, host, _s = web
    did, key = wp._pair(home, api)
    _window(host, _live("2"))
    status, _h, got = wp._signed(home, did, key, "POST", "/web/api/play",
                                 {"what": "live", "source": "p1", "stream": "1", "follow": True})
    assert status == 409 and got["error"]["code"] == "conflict", got


# -- subtitles ------------------------------------------------------------------------------------

def test_cues_are_told_in_the_play_s_own_time_their_words_as_webvtt_s():
    cues = (ss.Cue(1.0, 2.0, "gone"), ss.Cue(9.0, 12.5, "both <ends>"),
            ss.Cue(20.25, 22.0, "said & done"))
    assert ss.cue_list(cues, 10.0) == [[0.0, 2.5, "both &lt;ends&gt;"],
                                       [10.25, 12.0, "<i>said</i> &amp; done"]]
    assert ss.cue_list(cues, 0.0)[0] == [1.0, 2.0, "gone"]


@wp.needs_ffmpeg
def test_a_shared_file_s_subtitles_come_by_its_play_s_key_a_page_at_a_time(films, monkeypatch, tmp_path):
    home, api, _work = films
    folder = next(p for p in tmp_path.iterdir() if p.name == "films")
    (folder / "Web.2021.sv.srt").write_text(
        "1\n00:00:01,000 --> 00:00:02,500\n<i>Hej</i> <font color=red>där</font>\n\n"
        "2\n00:00:03,000 --> 00:00:04,000\nTvå\n", encoding="utf-8")
    did, key = wp._pair(home, api)
    fid = wp._film_id(home, did, key, "Web")
    status, _h, play = wp._signed(home, did, key, "POST", "/web/api/play", {"what": "file", "id": fid})
    assert status == 200, play
    subs = play["subtitles"]
    assert [(t["id"], t["lang"], t["by_lang"]) for t in subs] == [("s0", "sv", True)], \
        "named by its language alone: the page names it in its own"
    url = subs[0]["url"]
    assert re.fullmatch(r"/web/media/p_[0-9a-f]{20}/[A-Za-z0-9_-]{22}/s0\.json", url), url
    status, _h, raw = wp._call(home, "GET", url)
    got = json.loads(raw)
    assert status == 200 and got == {"cues": [[1.0, 2.5, "<i>Hej</i> där"], [3.0, 4.0, "Två"]],
                                     "next": 2, "done": True}
    monkeypatch.setattr(web_play, "CUES_PAGE", 1)
    got = json.loads(wp._call(home, "GET", url + "?from=1")[2])
    assert got == {"cues": [[3.0, 4.0, "Två"]], "next": 2, "done": True}
    got = json.loads(wp._call(home, "GET", url + "?from=0")[2])
    assert got["next"] == 1 and got["done"] is False, "more to ask for"
    for bad in ("?from=-1", "?from=x", "?from=%C2%B9", "?from=1234567"):
        assert wp._call(home, "GET", url + bad)[0] == 400, bad
    assert wp._call(home, "GET", url.replace("s0.json", "s1.json"))[0] == 404
    assert wp._call(home, "HEAD", url)[0] == 405
    wrong = re.sub(r"^(/web/media/p_[0-9a-f]{20}/)[A-Za-z0-9_-]{22}/", r"\1" + "A" * 22 + "/", url)
    assert wrong != url
    assert wp._call(home, "GET", wrong)[0] == 401


def test_a_recording_s_subtitles_are_read_only_beside_it(tmp_path):
    rec = tmp_path / "recs" / "News.ts"
    rec.parent.mkdir()
    rec.write_bytes(b"x")
    beside = rec.parent / "News.srt"
    beside.write_text("1\n00:00:01,000 --> 00:00:02,000\nHi\n", encoding="utf-8")
    elsewhere = tmp_path / "Other.srt"
    elsewhere.write_text("1\n00:00:01,000 --> 00:00:02,000\nNo\n", encoding="utf-8")
    play = types.SimpleNamespace(iid="rec:r_1", path=str(rec))
    t = ss.Track("s0", "", "Subtitles", False, False, False, ss.BESIDE, path=str(beside), kind="srt")
    assert [c.text for c in web_play._beside(None, play, t)] == ["Hi"]
    other = ss.Track("s1", "", "Other", False, False, False, ss.BESIDE, path=str(elsewhere),
                     kind="srt")
    with pytest.raises(wp.web_player.Refused):
        web_play._beside(None, play, other)


# -- the page -------------------------------------------------------------------------------------

def _script():
    html, _csp = web_page.render({}, {}, {})
    return re.search(r"<script>(.*?)</script>", html.decode("utf-8"), re.S).group(1)


def test_the_page_s_script_reads(tmp_path):
    node = wp._node()
    path = tmp_path / "page.js"
    path.write_text(_script(), encoding="utf-8")
    out = subprocess.run([node, "--check", str(path)], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr


def _function(script, name):
    start = script.index(f"function {name}(")
    depth, i = 0, script.index("{", start)
    while True:
        depth += {"{": 1, "}": -1}.get(script[i], 0)
        i += 1
        if depth == 0:
            return script[start:i]


@pytest.mark.skipif(shutil.which("node") is None and not __import__("os").path.exists(
    "/opt/node22/bin/node"), reason="no node here")
def test_the_page_marks_what_cannot_be_opened_as_the_server_judges_it(tmp_path):
    script = _script()
    harness = ("const W = {hs_join_only: 'held', hsw_full_status: 'full'};\n"
               "const liveKey = (a, b) => String(a) + '\\t' + String(b);\n"
               "let LIVE = null;\n" + _function(script, "liveMark") + "\n"
               "const out = [];\n"
               "function at(live, r) { LIVE = live; if (live) live.on = new Set((live.streaming || [])"
               ".map((x) => liveKey(x.source, x.stream))); out.push(liveMark(r)); }\n"
               "const r1 = {source: 'p1', stream: '1'}, r2 = {source: 'p1', stream: '2'};\n"
               "at(null, r1);\n"
               "at({known: false, sources: {p1: {free: 0, window: true}}}, r1);\n"
               "at({known: true, playing: {source: 'p1', stream: '1', shared: true},"
               " sources: {p1: {free: 0, window: true}}}, r1);\n"
               "at({known: true, playing: {source: 'p1', stream: '1', shared: true},"
               " sources: {p1: {free: 0, window: true}}}, r2);\n"
               "at({known: true, playing: {source: 'p1', stream: '1', shared: false},"
               " sources: {p1: {free: 1, window: true}}}, r1);\n"
               "at({known: true, playing: null, streaming: [{source: 'p1', stream: '2'}],"
               " sources: {p1: {free: 0, window: false}}}, r2);\n"
               "at({known: true, playing: null, sources: {p1: {free: 0, window: false}}}, r1);\n"
               "at({known: true, playing: null, sources: {p1: {free: 1, window: false}}}, r1);\n"
               "console.log(JSON.stringify(out));\n")
    path = tmp_path / "marks.js"
    path.write_text(harness, encoding="utf-8")
    out = subprocess.run([wp._node(), str(path)], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == [
        None, None, {"off": False}, {"off": True, "why": "held"}, {"off": True, "why": "held"},
        None, {"off": True, "why": "full"}, None]


def test_web_title_uses_only_the_visible_media_name_and_episode(web, monkeypatch):
    from dopeiptv.services import server_vod
    home, api, host, _ = web
    did, key = wp._pair(home, api)
    state = {"kind": "film", "source": "p1", "stream": "1", "private": False}
    _window(host, {"window": True, "playing": state})

    def title(api, dev, source, **kw):
        return types.SimpleNamespace(name="Show" if "series_id" in kw else "Film",
                                     episode_title="Pilot" if "series_id" in kw else "")

    monkeypatch.setattr(server_vod, "playable", title)
    assert _live_now(home, did, key)["title"] == "Film"
    state.update(kind="episode", series="10")
    assert _live_now(home, did, key)["title"] == "Show · Pilot"
    state["private"] = True
    assert _live_now(home, did, key)["title"] == ""
