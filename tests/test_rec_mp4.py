"""Recordings saved as MP4: when the MP4 passes, and the files - the .ts
deleted only once it did, kept (and no half MP4 left) otherwise, its info
moving along - with a stand-in for the player that writes it. Then the
recorder: off by default, the command after a recording getting the final
file, the jobs list showing it, a remux the closing cut short done at the
next start. With the player here, a real remux too."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from dopeiptv.core import rec_mp4
from tests.own_player import CLIP, app_player, endless_repacks, needs_player, until

PY = sys.executable
REAL_OWN = rec_mp4._own

def test_only_a_ts_is_remuxed_and_its_mp4_is_named_beside_it(tmp_path):
    assert rec_mp4.wanted("/r/Show 2026-11-15 21.00.ts") and rec_mp4.wanted("/r/X.TS")
    assert not rec_mp4.wanted("/r/x.mp4") and not rec_mp4.wanted("/r/x.mkv") and not rec_mp4.wanted("")
    src = str(tmp_path / "SVT1 HD" / "Nyheterna 2026-11-15.ts")
    assert rec_mp4.target(src) == str(tmp_path / "SVT1 HD" / "Nyheterna 2026-11-15.mp4")
    assert rec_mp4.part_path(src) == str(tmp_path / "SVT1 HD" / "Nyheterna 2026-11-15.mp4.part")
    taken = {str(tmp_path / "SVT1 HD" / "Nyheterna 2026-11-15.mp4"),
             str(tmp_path / "SVT1 HD" / "Nyheterna 2026-11-15 (2).mp4")}
    assert rec_mp4.target(src, taken.__contains__) == str(
        tmp_path / "SVT1 HD" / "Nyheterna 2026-11-15 (3).mp4")


#: What the player says it left out of an MP4.
TELETEXT = "Undertext 3 (teletext)"


class FakeOwn:
    """The player as remux() calls it (rec_mp4._own): writes *ratio* of the
    recording into the part and answers (*code*, *said*, *seconds*)."""

    def __init__(self, code=0, said="", seconds=60.0, ratio=0.95, between=None):
        self.calls: list[str] = []
        self.answer, self.ratio, self.between = (code, said, seconds), ratio, between

    def __call__(self, src, part, timeout):
        self.calls.append(src)
        assert timeout > 0
        with open(part, "wb") as fh:
            fh.write(b"\0" * int(os.path.getsize(src) * self.ratio))
        if self.between:
            self.between()
        return self.answer


@pytest.fixture
def own(monkeypatch):
    """own(...) puts a FakeOwn in the player's place."""
    def put(**kw):
        fake = FakeOwn(**kw)
        monkeypatch.setattr(rec_mp4, "_own", fake)
        return fake
    return put


def _ts(tmp_path, name="Show.ts", size=100_000, info=True):
    p = tmp_path / name
    p.write_bytes(b"\x47" * size)
    if info:
        (tmp_path / (name + ".info.json")).write_text('{"title": "Show", "icon": "x"}')
    return str(p)


def _room(_folder):
    return 10 ** 12


def test_a_good_remux_replaces_the_ts_and_takes_its_info_along(tmp_path, own):
    src = _ts(tmp_path)
    fake = own()
    res = rec_mp4.remux(src, free=_room)
    assert res == rec_mp4.Result(True, str(tmp_path / "Show.mp4"))
    assert sorted(os.listdir(tmp_path)) == ["Show.mp4", "Show.mp4.info.json"]
    assert json.loads((tmp_path / "Show.mp4.info.json").read_text(encoding="utf-8"))["title"] == "Show"
    assert fake.calls == [src]


@pytest.mark.parametrize("how", [
    {"code": 1, "said": "no such codec"},
    {"seconds": 0.0},
    {"ratio": 0.05},
    {"said": "Ljud 2 (AAC-LATM)"},
])
def test_anything_short_of_a_whole_mp4_keeps_the_ts_and_leaves_no_half_mp4(tmp_path, own, how):
    src = _ts(tmp_path)
    own(**how)
    res = rec_mp4.remux(src, free=_room)
    assert not res.ok and res.path == src and res.why == "the player made no MP4: " + (
        how.get("said", "") or ("it has no length" if "seconds" in how
                                else "it is only 0.0 MB of the recording's 0.1"))
    assert sorted(os.listdir(tmp_path)) == ["Show.ts", "Show.ts.info.json"]


@pytest.mark.parametrize("nulls, ok", [(9, True), (0, False)])
def test_a_recording_that_is_mostly_padding_still_becomes_an_mp4(tmp_path, own, nulls, ok):
    """Nine null packets to each one that holds something: no MP4 has them."""
    src = _ts(tmp_path)
    Path(src).write_bytes((b"\x47\x01\x00\x10" + bytes(184)) * 400 if not nulls else
                          (b"\x47\x01\x00\x10" + bytes(184) + (b"\x47\x1f\xff\x10" + bytes(184)) * nulls) * 400)
    own(ratio=0.08)
    assert rec_mp4.remux(src, free=_room).ok is ok


def _holds(monkeypatch, seconds, *sounds):
    from types import SimpleNamespace as NS
    from dopeiptv.core import own_convert
    tracks = [NS(kind=0, sample_rate=0), *(NS(kind=1, sample_rate=rate) for rate in sounds)]
    monkeypatch.setattr(own_convert, "look", lambda *_a: (NS(seconds=seconds), tracks))


def test_an_mp4_shorter_than_the_recording_never_replaces_it(tmp_path, own, monkeypatch):
    src = _ts(tmp_path)
    _holds(monkeypatch, 1200.0, 48000)
    own(seconds=480.0)
    assert not rec_mp4.remux(src, free=_room).ok and os.path.exists(src)
    own(seconds=1185.0)
    assert rec_mp4.remux(src, free=_room).ok


def _clocked(times) -> bytes:
    """A transport stream of 1400 packets for each second, *times* its clock."""
    out = []
    for t in times:
        base = int(t * 90000) >> 1
        out.append(b"\x47\x01\x00\x30\x07\x10" + base.to_bytes(4, "big") + b"\0\0" + b"\xff" * 176)
        out.append((b"\x47\x01\x00\x10" + b"\xff" * 184) * 1399)
    return b"".join(out)


def _aac(channels: int) -> bytes:
    frame = bytes((0xFF, 0xF1, 0x4C | channels >> 2, (channels & 3) << 6, 0, 0x1F, 0xFC))
    pes = b"\0\0\1\xc0\0\0\x80\0\0" + frame
    return b"\x47\x41\x01\x10" + pes + b"\0" * (184 - len(pes))


def _an_mp4(*lasting: tuple[bytes, list[tuple[int, int]]]) -> bytes:
    def box(name: bytes, *parts: bytes) -> bytes:
        body = b"".join(parts)
        return (len(body) + 8).to_bytes(4, "big") + name + body
    n = lambda v: v.to_bytes(4, "big")  # noqa: E731
    return box(b"ftyp", b"isom") + box(b"mdat", b"\xff" * 64) + box(b"moov", *(box(
        b"trak", box(b"mdia", box(b"mdhd", n(0), n(0), n(0), n(1000), n(0), n(0)),
                     box(b"hdlr", n(0), n(0), kind),
                     box(b"minf", box(b"stbl", box(b"stts", n(0), n(len(runs)), *(
                         n(c) + n(d) for c, d in runs)))))) for kind, runs in lasting))


def test_an_mp4_whose_sound_ends_early_or_has_a_hole_never_replaces_the_recording(tmp_path, own, monkeypatch):
    from dopeiptv.core import mp4_tracks
    src, whole = _ts(tmp_path), (b"vide", [(1500, 40)])
    _holds(monkeypatch, 60.0, 48000)
    own(seconds=60.0)
    for sounds, ok in (
            ([(b"soun", [(3000, 20)])], True),
            ([(b"soun", [(1500, 20)]), (b"soun", [(1500, 20)])], False),    # its language changed
            ([(b"soun", [(1500, 20), (1, 20000), (500, 20)])], False)):     # nothing for 20 s
        out = tmp_path / "x.mp4"
        out.write_bytes(_an_mp4(whole, *sounds))
        got = mp4_tracks.tracks(str(out))
        assert got is not None and got[0] == mp4_tracks.Track("picture", 60.0, 0.04)
        assert (rec_mp4._lost(src, "", 60.0, str(out)) == "") is ok, sounds
    # Nothing of anything for 8 s: the channel's own break, and all there is came along.
    out.write_bytes(_an_mp4((b"vide", [(1000, 40), (1, 8000), (300, 40)]),
                            (b"soun", [(2000, 20), (1, 8000), (600, 20)])))
    assert rec_mp4._lost(src, "", 60.0, str(out)) == ""
    out.write_bytes(_an_mp4(whole)[:-30])
    assert mp4_tracks.tracks(str(out)) is None and mp4_tracks.tracks(str(tmp_path / "no")) is None


def test_a_recording_whose_sound_went_from_stereo_to_surround_stays_a_ts(tmp_path, own, monkeypatch):
    src = _ts(tmp_path)
    _holds(monkeypatch, 60.0, 48000)
    own(seconds=60.0)
    (tmp_path / "Show.ts").write_bytes(_aac(2) * 900 + _aac(6) * 900)
    got = rec_mp4.remux(src, free=_room)
    assert not got.ok and "changed" in got.why and os.path.exists(src)
    (tmp_path / "Show.ts").write_bytes(_aac(2) * 1800)
    assert rec_mp4.remux(src, free=_room).ok


@pytest.mark.parametrize("times, jumped", [
    (list(range(60)), 0), (list(range(30)) + list(range(60, 90)), 30),
    (list(range(1000, 1030)) + list(range(30)), 971)])
def test_time_nothing_was_sent_in_is_not_missing_from_the_mp4(tmp_path, own, monkeypatch, times, jumped):
    src = _ts(tmp_path)
    (tmp_path / "Show.ts").write_bytes(_clocked(times))
    assert abs(rec_mp4._jumped(rec_mp4._looks(src)[0]) - jumped) <= 1.5
    _holds(monkeypatch, 59.0 + jumped, 48000)
    own(seconds=20.0)
    assert not rec_mp4.remux(src, free=_room).ok, "a part of it is still too short"
    own(seconds=59.0)
    assert rec_mp4.remux(src, free=_room).ok


def test_a_sound_that_is_listed_and_never_sent_is_no_loss(tmp_path, own, monkeypatch):
    empty = "Eac3 " + rec_mp4._EMPTY
    src = _ts(tmp_path)
    own(said=empty)
    _holds(monkeypatch, 60.0, 48000, 48000)         # both have sound: one is lost
    assert not rec_mp4.remux(src, free=_room).ok
    _holds(monkeypatch, 60.0, 48000, 0)
    own(said=empty + ", Dts can't be saved in MP4")
    assert not rec_mp4.remux(src, free=_room).ok
    own(said=empty)
    assert rec_mp4.remux(src, free=_room).ok


def test_the_words_for_an_empty_track_are_the_player_s():
    source = Path(__file__).resolve().parents[1] / "player" / "src" / "record" / "mp4" / "mod.rs"
    assert rec_mp4._EMPTY in source.read_text(encoding="utf-8")


def test_keep_teletext_and_subtitles_leaves_such_a_recording_a_ts(tmp_path, own):
    class S(dict):
        def value(self, key, default=None):
            return self.get(key, default)

    assert not rec_mp4.keep_subs(S()) and not rec_mp4.keep_subs(None)
    assert rec_mp4.keep_subs(S({rec_mp4.SUBS_SETTING: "true"}))
    src = _ts(tmp_path)
    own(said=TELETEXT)
    res = rec_mp4.remux(src, free=_room, keep_subtitles=True)
    assert res == rec_mp4.Result(False, src, rec_mp4.SUBS_KEPT)
    assert sorted(os.listdir(tmp_path)) == ["Show.ts", "Show.ts.info.json"]
    # A recording without any is saved as MP4 all the same, and one with
    # them where they are not to be kept.
    own()
    assert rec_mp4.remux(src, free=_room, keep_subtitles=True).ok
    own(said=TELETEXT)
    assert rec_mp4.remux(_ts(tmp_path, "Other.ts"), free=_room).ok


def test_too_little_room_keeps_the_ts_without_asking_the_player(tmp_path, own):
    src = _ts(tmp_path)
    fake = own()
    res = rec_mp4.remux(src, free=lambda _f: 100_000 + 1000)
    assert not res.ok and "room" in res.why and fake.calls == []
    assert os.path.exists(src)


def test_a_recording_deleted_while_it_was_copied_leaves_nothing(tmp_path, own):
    src = _ts(tmp_path, info=False)
    own(between=lambda: os.remove(src))
    res = rec_mp4.remux(src, free=_room)
    assert not res.ok and os.listdir(tmp_path) == []
    gone = rec_mp4.remux(str(tmp_path / "nothing.ts"), free=_room)
    assert not gone.ok and "not there" in gone.why


def test_an_mp4_of_that_name_already_there_is_never_replaced(tmp_path, own):
    src = _ts(tmp_path, info=False)
    (tmp_path / "Show.mp4").write_bytes(b"older")
    own()
    res = rec_mp4.remux(src, free=_room)
    assert res.ok and res.path == str(tmp_path / "Show (2).mp4")
    assert (tmp_path / "Show.mp4").read_bytes() == b"older"


# -- the recorder -------------------------------------------------------------------

@pytest.fixture
def manager(tmp_path, monkeypatch, own):
    pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtCore import QSettings
    from PyQt6.QtWidgets import QApplication

    from dopeiptv.core import nerd, player_exec
    from dopeiptv.core.recording import RecordingManager
    monkeypatch.setattr(rec_mp4, "SPARE_BYTES", 0)
    monkeypatch.setattr(player_exec, "own_records", lambda: True)
    own()
    app = QApplication.instance() or QApplication([])
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    s.setValue("recordings_dir", str(tmp_path / "rec"))
    s.setValue("nerd_enabled", "true")
    code = "import sys,pathlib; pathlib.Path(sys.argv[1]+'.done').write_text(sys.argv[2]+'|'+sys.argv[3])"
    s.setValue("nerd_rec_post", f'"{PY}" -c "{code}" "{{path}}" "{{title}}" "{{channel}}"')
    nerd.install(s)
    (tmp_path / "rec").mkdir()

    yield s, lambda: RecordingManager(s), app
    nerd.install(None)


def _wait(app, cond, secs=20.0):
    end = time.monotonic() + secs
    while not cond() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.02)
    assert cond()


def _marked(path):
    """The command after the recording has written its marker for *path*."""
    try:
        return os.path.getsize(path + ".done") > 0
    except OSError:
        return False


def _job(path, **kw):
    return dict({"id": "j1", "title": "Nyheterna", "channel": "SVT1 HD", "status": "done",
                 "path": path, "start": 0, "stop": None}, **kw)


def test_off_by_default_the_ts_stays_and_the_command_gets_it(tmp_path, manager, own):
    s, make, app = manager
    fake = own()
    rm = make()
    assert not rec_mp4.enabled(s)
    src = _ts(tmp_path / "rec", info=False)
    j = _job(src)
    rm.jobs = [j]
    rm._after(j)
    _wait(app, lambda: _marked(src))
    assert j["path"] == src and "remux" not in j and os.path.exists(src)
    assert fake.calls == []


def test_on_the_recording_ends_as_an_mp4_and_the_command_gets_that(tmp_path, manager, own):
    s, make, app = manager
    fake = own()
    s.setValue(rec_mp4.SETTING, "true")
    rm = make()
    src = _ts(tmp_path / "rec")
    j = _job(src)
    rm.jobs = [j]
    told = []
    rm.jobs_changed.connect(lambda: told.append(j.get("remux")))
    rm._after(j)
    assert j["remux"] == "running" and rec_mp4.Journal(s).get(src)
    from dopeiptv.ui.mw_recording import _RecordingMixin
    from dopeiptv.i18n import tr
    assert tr("rec_mp4_saving") in _RecordingMixin._job_item(None, j)["name"]
    _wait(app, lambda: j.get("remux") == "done")
    mp4 = str(tmp_path / "rec" / "Show.mp4")
    assert j["path"] == mp4 and not os.path.exists(src) and told[-1] == "done"
    _wait(app, lambda: _marked(mp4))
    assert open(mp4 + ".done").read() == "Nyheterna|SVT1 HD"
    assert rec_mp4.Journal(s).items() == []
    listed = rm.files()
    assert [f["_path"] for f in listed] == [mp4] and listed[0]["name"] == "Show"
    assert _RecordingMixin._job_item(None, j)["_path"] == mp4
    rm._after(j)                                 # once
    time.sleep(0.2)
    app.processEvents()
    assert fake.calls == [src]


def test_a_failed_remux_keeps_the_ts_says_so_and_the_command_gets_the_ts(tmp_path, manager, own):
    s, make, app = manager
    s.setValue(rec_mp4.SETTING, "true")
    own(ratio=0.1)
    rm = make()
    src = _ts(tmp_path / "rec", info=False)
    j = _job(src)
    rm.jobs = [j]
    rm._after(j)
    _wait(app, lambda: j.get("remux") == "failed")
    assert j["path"] == src and "made no MP4" in j["remux_error"] and os.path.exists(src)
    assert sorted(os.listdir(tmp_path / "rec"))[0] == "Show.ts"
    assert not os.path.exists(rec_mp4.part_path(src))
    _wait(app, lambda: _marked(src))
    from dopeiptv.i18n import tr
    from dopeiptv.ui.mw_recording import _RecordingMixin
    assert tr("rec_mp4_kept_ts") in _RecordingMixin._job_item(None, j)["name"]


def test_one_due_as_the_app_closes_is_done_at_the_next_start(tmp_path, manager, own):
    s, make, app = manager
    fake = own()
    s.setValue(rec_mp4.SETTING, "true")
    rm = make()
    src = _ts(tmp_path / "rec")
    j = _job(src, status="recording", proc=None)
    rm.jobs = [j]
    rm._ended_on_quit = [j]
    rm._closing = True                       # what shutdown() sets first
    rm.after_shutdown()
    assert os.path.exists(src) and fake.calls == []
    assert rec_mp4.Journal(s).get(src)["title"] == "Nyheterna"
    # A half MP4 of it left by a remux the closing ended goes first.
    with open(rec_mp4.part_path(src), "wb") as fh:
        fh.write(b"half")
    again = make()
    again._resume_remuxes()
    mp4 = str(tmp_path / "rec" / "Show.mp4")
    _wait(app, lambda: _marked(mp4))
    assert not os.path.exists(src) and rec_mp4.Journal(s).items() == []
    assert open(mp4 + ".done").read() == "Nyheterna|SVT1 HD"
    # One whose .ts went meanwhile is forgotten.
    rec_mp4.Journal(s).add(str(tmp_path / "rec" / "gone.ts"), "Gone")
    make()._resume_remuxes()
    assert rec_mp4.Journal(s).items() == []


def test_the_journal_keeps_one_entry_per_recording():
    class S(dict):
        def value(self, k, d=None):
            return self.get(k, d)

        def setValue(self, k, v):  # noqa: N802
            self[k] = v
    s = S()
    j = rec_mp4.Journal(s)
    j.add("/r/a.ts", "A", "One")
    j.add("/r/a.ts", "A again", "One")
    j.add("/r/b.ts")
    assert [e["ts"] for e in j.items()] == ["/r/a.ts", "/r/b.ts"]
    assert j.get("/r/a.ts")["title"] == "A again"
    j.done("/r/a.ts")
    j.done("/r/b.ts")
    assert j.items() == [] and s[rec_mp4.JOURNAL] == ""
    s[rec_mp4.JOURNAL] = "not json"
    assert j.items() == []


def test_the_other_recorders_entry_is_never_written_over(tmp_path):
    """The window and a `dopeiptv --server` keep one list: each wrote it as
    it had read it, and a recording left for the next start by the other
    was never saved as MP4."""
    from PyQt6.QtCore import QSettings
    path = str(tmp_path / "s.ini")
    ours = rec_mp4.Journal(QSettings(path, QSettings.Format.IniFormat))
    ours.add("/r/a.ts")
    subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1])\n"
                    "from PyQt6.QtCore import QSettings\n"
                    "from dopeiptv.core import rec_mp4\n"
                    "s = QSettings(sys.argv[2], QSettings.Format.IniFormat)\n"
                    "rec_mp4.Journal(s).add('/r/server.ts')",
                    str(Path(__file__).resolve().parent.parent), path], check=True, timeout=60)
    ours.done("/r/a.ts")
    assert [e["ts"] for e in ours.items()] == ["/r/server.ts"]


def test_the_journal_is_this_computers_own():
    from dopeiptv.core import backup, sync
    assert not sync.syncable(rec_mp4.JOURNAL) and backup.left_out(rec_mp4.JOURNAL)
    assert not sync.syncable(rec_mp4.SETTING)


# -- the player itself ------------------------------------------------------------------

@needs_player
def test_a_real_remux_is_whole(tmp_path, monkeypatch):
    app_player(monkeypatch)
    from dopeiptv.core import own_convert
    monkeypatch.setattr(rec_mp4, "SPARE_BYTES", 0)
    src = tmp_path / "Real.ts"
    src.write_bytes(Path(CLIP).read_bytes())
    before = own_convert.look(str(src))
    res = rec_mp4.remux(str(src))
    assert res.ok, res
    after = own_convert.look(res.path)
    assert before is not None and after is not None
    assert after[0].seconds == pytest.approx(before[0].seconds, abs=0.5)
    assert os.listdir(tmp_path) == ["Real.mp4"]


@needs_player
def test_a_recording_that_is_a_playlist_is_read_without_fetching_what_it_names(tmp_path, monkeypatch):
    # A recording's bytes came from a provider: whatever they turn out to
    # be, nothing they name is asked for - for the frame, the length or the MP4.
    import http.server
    import threading
    from dopeiptv.core import own_convert, rec_view
    monkeypatch.setattr(rec_mp4, "SPARE_BYTES", 0)
    asked = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            self.send_error(404)

        def log_message(self, *_a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        for name in ("rec.ts", "rec.m3u8", "rec.mkv"):
            rec = tmp_path / name
            rec.write_text("#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\n"
                           f"http://127.0.0.1:{srv.server_port}/a.ts\n#EXT-X-ENDLIST\n")
            assert rec_view.probe(str(tmp_path / "thumbs"), str(rec)) == rec_view.Probe()
            assert rec_view.thumb_at(str(tmp_path / "thumbs"), str(rec), 5.0) == ""
            assert own_convert.look(str(rec)) is None
            assert not rec_mp4.remux(str(rec)).ok and rec.exists()
    finally:
        srv.shutdown()
        srv.server_close()
    assert asked == []


def test_a_ts_that_could_not_be_removed_keeps_its_own_metadata(tmp_path, monkeypatch, own):
    own()
    src = _ts(tmp_path)
    remove = os.remove

    def occupied(path):
        if path == src:
            raise PermissionError("open")
        remove(path)

    monkeypatch.setattr(os, "remove", occupied)
    res = rec_mp4.remux(src, free=_room)
    assert res.ok and os.path.exists(src)
    assert (tmp_path / "Show.mp4.info.json").read_bytes() == (
        tmp_path / "Show.ts.info.json").read_bytes()


def test_resuming_never_deletes_the_other_recorders_part(tmp_path, manager):
    from dopeiptv.core import rec_claims as claims
    settings, make, _app = manager
    rm = make()
    folder = str(tmp_path / "claims")
    rm.claims = claims.Claims(folder, claims.WINDOW)
    server = claims.Claims(folder, claims.SERVER)
    src = _ts(tmp_path / "rec")
    part = tmp_path / "rec" / "Show.mp4.part"
    part.write_bytes(b"in progress")
    rec_mp4.Journal(settings).add(src, "News")
    got, _ = server.take("mp4:" + src, {"path": src}, claims.HELD)
    assert got == claims.TAKEN
    rm._resume_remuxes()
    assert part.read_bytes() == b"in progress" and not rm._remuxing


def _hidden(src) -> str:
    return str(Path(src).with_name(f".dope-{Path(src).stem}.mp4"))


def _halves(src) -> list[str]:
    halves = [rec_mp4.part_path(src), _hidden(src)]
    for half in halves:
        Path(half).write_bytes(b"half")
    return halves


def test_what_a_cut_short_remux_left_goes_first_even_where_there_is_no_room(tmp_path, own):
    own()
    src = _ts(tmp_path)
    halves = _halves(src)
    res = rec_mp4.remux(src, free=lambda _folder: 0)
    assert not res.ok and "room" in res.why and os.path.exists(src)
    assert not any(map(os.path.exists, halves))


def test_what_was_left_of_a_recording_deleted_since_goes_at_the_next_start(tmp_path, manager):
    settings, make, _app = manager
    src = str(tmp_path / "rec" / "gone.ts")
    halves = _halves(src)
    rec_mp4.Journal(settings).add(src, "Gone")
    make()._resume_remuxes()
    assert rec_mp4.Journal(settings).items() == []
    assert not any(map(os.path.exists, halves))


def test_the_closing_ends_a_remux_and_the_next_start_does_it_again(tmp_path, manager, own, monkeypatch):
    settings, make, app = manager
    with monkeypatch.context() as real:
        real.setattr(rec_mp4, "_own", REAL_OWN)
        begun = endless_repacks(real)
        rm = make()
        src = _ts(tmp_path / "rec")
        rm._remux(src, "News", "One")
        _wait(app, lambda: bool(begun))
        assert os.path.exists(_hidden(src))
        started = time.monotonic()
        rm.shutdown()
        assert time.monotonic() - started < 4
        assert not any(n.endswith((".mp4", ".part")) for n in os.listdir(tmp_path / "rec"))
        _wait(app, lambda: not rm._remuxing)
        assert os.path.exists(src) and rec_mp4.Journal(settings).get(src)["title"] == "News"
    own()
    make()._resume_remuxes()
    _wait(app, lambda: _marked(str(tmp_path / "rec" / "Show.mp4")))
    assert not os.path.exists(src) and rec_mp4.Journal(settings).items() == []


def test_a_stopped_repack_is_never_taken_for_a_whole_one(tmp_path, monkeypatch):
    import threading

    from dopeiptv.core import own_recorder
    begun = endless_repacks(monkeypatch)
    got = []
    out = str(tmp_path / "out.mp4")
    t = threading.Thread(target=lambda: got.append(own_recorder.repack("x.ts", out, 30)), daemon=True)
    t.start()
    assert until(lambda: bool(begun))
    # The player says that it went well.
    assert until(lambda: own_recorder.stop_repacks() or not t.is_alive(), 10)
    assert got == [(1, "stopped", None)]


def test_remux_never_replaces_a_file_that_is_still_being_written(tmp_path, manager, monkeypatch):
    from types import SimpleNamespace
    _settings, make, _app = manager
    rm = make()
    src = _ts(tmp_path / "rec")
    monkeypatch.setattr(rec_mp4, "remux", lambda *a, **k: pytest.fail("writer still running"))
    done = []
    rm._remuxed.connect(lambda *a: done.append(a))
    rm._remux_work(src, SimpleNamespace(join=lambda _: None, alive=True))
    _wait(_app, lambda: bool(done))
    assert done == [(src, src, rm._WRITER_NOT_DONE)]
    assert os.path.exists(src)


@pytest.mark.parametrize("who,ours", [("window", True), ("server", False)])
def test_where_the_claims_cannot_be_kept_the_window_still_finishes_its_recordings(
        tmp_path, manager, own, who, ours):
    """The window records there, the server does not (_claims_lost): it
    left the .ts as it was and never ran the command after it."""
    from dopeiptv.core import rec_claims as claims
    s, make, app = manager
    own()
    s.setValue(rec_mp4.SETTING, "true")
    rm = make()
    rm.claims = claims.Claims(str(tmp_path / "claims"), who)
    rm._no_claims = "no locks on this share"
    src = _ts(tmp_path / "rec")
    j = _job(src)
    rm.jobs = [j]
    rm._after(j)
    if not ours:
        assert not rm._remuxing and os.path.exists(src)
        return
    mp4 = str(tmp_path / "rec" / "Show.mp4")
    _wait(app, lambda: _marked(mp4))
    assert j["path"] == mp4 and j["remux"] == "done"


@pytest.mark.parametrize("gone", ["folder", "what is in it"])
def test_one_on_a_disk_not_there_at_the_start_is_done_when_it_is_back(tmp_path, manager, own, gone):
    s, make, app = manager
    own()
    disk = tmp_path / "usb"
    disk.mkdir()
    src = _ts(disk)
    away = tmp_path / "unplugged"
    os.rename(disk, away)
    if gone != "folder":
        disk.mkdir()                    # the empty place it is mounted on
    rec_mp4.Journal(s).add(src, "Show")
    make()._resume_remuxes()
    assert rec_mp4.Journal(s).get(src) is not None
    if gone != "folder":
        disk.rmdir()
    os.rename(away, disk)
    make()._resume_remuxes()
    _wait(app, lambda: _marked(str(disk / "Show.mp4")))
    assert rec_mp4.Journal(s).items() == []


def test_those_on_a_disk_that_never_comes_back_are_not_kept_without_end(tmp_path, manager):
    s, make, _app = manager
    journal = rec_mp4.Journal(s)
    for n in range(rec_mp4.AWAY_MAX + 5):
        journal.add(str(tmp_path / "gone" / f"{n}.ts"))
    make()._resume_remuxes()
    left = [os.path.basename(e["ts"]) for e in journal.items()]
    assert left == [f"{n}.ts" for n in range(5, rec_mp4.AWAY_MAX + 5)]
