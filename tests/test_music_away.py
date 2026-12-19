"""Music on a share that comes back is not read from its first file again.

A folder of Local files that is not there when Music walks - a share not
connected this time, a mount point left empty, a folder taken out and
added again - once lost its songs from the index, and every tag was read
anew over the network when it was back. What a walk does not find is now
remembered a while beside the index (core/music.py: ``away_after``, the
cache's ``music_away.json``), by path, size and modified time; back, it is
known. Never shown meanwhile: only what a walk found is in the place."""
from __future__ import annotations

import json
import os
import time

from dopeiptv.core import audiotags, music


def _t(path: str, **kw) -> music.Track:
    return music.Track(path=path, title=os.path.basename(path), size=3, mtime=4, **kw)


def test_what_a_walk_did_not_find_is_remembered_for_a_while():
    a, b, c = _t("/nas/a.mp3"), _t("/nas/b.mp3"), _t("/home/c.mp3")
    away = music.away_after([a, b, c], {}, [c], today=100)
    assert away == {"/nas/a.mp3": (a, 100), "/nas/b.mp3": (b, 100)}
    # Still away: remembered from the day they were last there, not from today.
    assert music.away_after([c], away, [c], today=130) == away
    # One back: the index's own again, forgotten here.
    assert music.away_after([c], away, [c, a], today=131) == {"/nas/b.mp3": (b, 100)}
    # Past its time - and a day from a clock that was ahead - gone.
    assert music.away_after([c], away, [c], today=100 + music.AWAY_DAYS + 1) == {}
    assert music.away_after([], {"/x.mp3": (_t("/x.mp3"), 500)}, [], today=100) == {}


def test_the_most_it_remembers_are_those_last_there(monkeypatch):
    monkeypatch.setattr(music, "TRACKS_MAX", 3)
    old = {f"/o/{i}.mp3": (_t(f"/o/{i}.mp3"), 90) for i in range(3)}
    new = [_t(f"/n/{i}.mp3") for i in range(2)]
    away = music.away_after(new, old, [], today=100)
    assert len(away) == 3 and {"/n/0.mp3", "/n/1.mp3"} <= set(away)


def test_it_is_kept_and_read_back_as_from_outside(tmp_path):
    t = _t("/nas/a.flac", artist="A", album="B", track=3, disc=1, year="1999", length=200.5)
    kept = tmp_path / "music_away.json"
    assert music.save_away(str(kept), {t.path: (t, 100)})
    assert oct(kept.stat().st_mode & 0o777) == "0o600"
    assert music.load_away(str(kept), 120) == {t.path: (t, 100)}
    assert music.load_away(str(kept), 100 + music.AWAY_DAYS + 1) == {}, "past its time"
    assert music.load_away(str(tmp_path / "none.json"), 120) == {}
    row = json.loads(music.dumps([t]))["tracks"][0]
    bad = json.dumps({"v": 1, "away": [
        [100, row], [100, row],                                 # the same song twice: once
        ["100", row], [True, row], [100.5, row], [99999, row],  # no day, or one ahead
        [100, ["rel.mp3"] + row[1:]], [100, row[:5]], "x", [100], None]})
    assert music.parse_away(bad, 120) == {t.path: (t, 100)}
    for junk in ("[]", "{}", b"\xff", '{"v":2,"away":[]}', '{"v":1,"away":{}}', "[" * 5000):
        assert music.parse_away(junk, 120) == {}
    os.symlink(kept, tmp_path / "link.json")
    assert music.load_away(str(tmp_path / "link.json"), 120) == {}, "never a link"


def test_folder_change_invalidates_the_index_even_while_an_old_walk_runs(tmp_path, monkeypatch):
    from dopeiptv.ui import mw_music

    a, b = tmp_path / "A", tmp_path / "A2"
    for root in (a, b):
        root.mkdir()
        (root / "Song.mp3").touch()
    tasks = []
    monkeypatch.setattr(mw_music, "run_async",
                        lambda pool, work, done, failed: tasks.append((work, done)))
    w = mw_music._MusicMixin()
    w._mu_init()
    w._mu_away = {}
    w._mu_render = lambda: None
    w._mu_loaded = True
    w.pool = None
    w._mu_index_path = lambda: str(tmp_path / "music.json")
    w._mu_away_path = lambda: str(tmp_path / "away.json")
    roots = [str(a), str(b)]
    w._local_dirs = lambda: roots
    w._mu_look()
    work, done = tasks.pop(0)
    done(work())
    assert len(w._mu_tracks) == 2
    w._mu_walk()
    original = w._mu_scan
    roots.remove(str(a))
    w._mu_look()
    assert original.cancelled
    assert [t.path for t in w._mu_tracks] == [str(b / "Song.mp3")]
    while tasks:
        work, done = tasks.pop(0)
        done(work())
    assert [t.path for t in w._mu_tracks] == [str(b / "Song.mp3")]
    assert str(a / "Song.mp3") in w._mu_away
    assert len(music.load(w._mu_index_path())[0]) == 1


def test_a_share_that_comes_back_is_not_read_again(tmp_path, monkeypatch):
    """The whole round through the Music place's own walk: there, away
    (its songs out of the place but remembered), and back - no file read."""
    from dopeiptv.ui import mw_music

    home, nas = tmp_path / "Home", tmp_path / "nas"
    (home / "Album").mkdir(parents=True)
    (nas / "Artist" / "Record").mkdir(parents=True)
    (home / "Album" / "01 Here.mp3").write_bytes(b"1")
    for i in range(1, 4):
        (nas / "Artist" / "Record" / f"0{i} Far.flac").write_bytes(b"1")
    read: list[str] = []

    def probe(path):
        read.append(os.path.basename(path))
        return audiotags.Probe({"artist": "A", "album": "R"}, 10.0)
    monkeypatch.setattr(music.audiotags, "probe", probe)
    real_scan = music.Scan
    monkeypatch.setattr(music, "Scan", lambda roots, known=(): real_scan(roots, known, probe=probe))
    tasks: list = []
    monkeypatch.setattr(mw_music, "run_async",
                        lambda pool, work, done, failed: tasks.append((work, done)))

    def window():
        w = mw_music._MusicMixin()
        w._mu_init()
        w.pool = None
        w._mu_index_path = lambda: str(tmp_path / "cache" / "music_index.json")
        w._mu_away_path = lambda: str(tmp_path / "cache" / "music_away.json")
        w._local_dirs = lambda: [str(home), str(nas)]
        w._mu_render = lambda: None
        return w

    def walk(w):
        # Due whatever the clock says: time.monotonic() begins near zero on a
        # machine just started, where a walk "at 0.0" is one made a moment ago.
        w._mu_walked = float("-inf")
        w._mu_look()
        while tasks:
            work, done = tasks.pop(0)
            done(work())
        return sorted(os.path.basename(t.path) for t in w._mu_tracks)

    w = window()
    assert walk(w) == ["01 Far.flac", "01 Here.mp3", "02 Far.flac", "03 Far.flac"]
    assert len(read) == 4 and w._mu_away == {}
    # -- the share is not connected: its songs leave the place, and are remembered
    del read[:]
    os.rename(nas, tmp_path / "unplugged")
    assert walk(w) == ["01 Here.mp3"] and read == []
    assert sorted(os.path.basename(p) for p in w._mu_away) == [
        "01 Far.flac", "02 Far.flac", "03 Far.flac"]
    # -- the app started again meanwhile: read from the cache, still away
    w = window()
    assert walk(w) == ["01 Here.mp3"] and read == []
    assert len(w._mu_away) == 3
    # -- connected again: every song back, none of them read
    os.rename(tmp_path / "unplugged", nas)
    assert walk(w) == ["01 Far.flac", "01 Here.mp3", "02 Far.flac", "03 Far.flac"]
    assert read == [] and w._mu_away == {}
    assert music.load_away(str(tmp_path / "cache" / "music_away.json"),
                           int(time.time() // 86400)) == {}
    # -- a mount point left empty is the same thing: there, but nothing in it
    os.rename(nas, tmp_path / "unplugged")
    nas.mkdir()
    assert walk(w) == ["01 Here.mp3"] and len(w._mu_away) == 3
    nas.rmdir()
    os.rename(tmp_path / "unplugged", nas)
    assert len(walk(w)) == 4 and read == []
    # -- one changed while it was away is read, alone
    os.rename(nas, tmp_path / "unplugged")
    walk(w)
    (tmp_path / "unplugged" / "Artist" / "Record" / "02 Far.flac").write_bytes(b"22")
    os.rename(tmp_path / "unplugged", nas)
    assert len(walk(w)) == 4 and read == ["02 Far.flac"]
    # -- no folder at all: nothing in the place, everything remembered
    del read[:]
    os.rename(nas, tmp_path / "unplugged")
    os.rename(home, tmp_path / "home-away")
    assert walk(w) == [] and len(w._mu_away) == 4
    os.rename(tmp_path / "unplugged", nas)
    os.rename(tmp_path / "home-away", home)
    assert len(walk(w)) == 4 and read == [] and w._mu_away == {}
