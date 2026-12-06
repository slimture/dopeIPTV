"""What a review of the .strm export found (core/strm_export.py): each a
rule the export says of itself, held by the smallest case that broke it."""
from __future__ import annotations

import json
import os

import pytest

from dopeiptv.core import strm_export as se
from dopeiptv.services import vod_serve as vs
from tests.test_strm_export import BASE, _Client, _addr, _export, _files, _keep


def test_a_series_whose_answer_lists_no_episode_keeps_its_files(tmp_path):
    """A panel answers a hiccup with [] - read as no episodes - while the
    series is still listed: its files stay, as a series not read does."""
    c = _Client()
    _export(tmp_path, c)
    before = _files(tmp_path)
    c.infos["10"] = {}
    got = _export(tmp_path, c)
    after = _files(tmp_path)
    assert {k for k in after if k.startswith("Shows/")} == {k for k in before if k.startswith("Shows/")}
    assert got.removed == 0 and got.failed_series == 2


def test_a_new_key_reaches_the_films_left_as_they_are(tmp_path):
    """Movies unticked leaves the films - but not with a key that opens
    nothing any more."""
    c = _Client()
    _export(tmp_path, c)
    new = "n" * 32

    def addr(kind, ident, ext, sid):
        return vs.address(BASE, new, "p1", kind, ident, ext, sid)
    se.Export(str(tmp_path), "p1", c, addr, _keep, films=False, cats=["1"], pause=0).run()
    files = _files(tmp_path)
    files.pop(se.MANIFEST)
    assert files and all(f"token={new}" in text for text in files.values()), files


def test_a_manifest_never_has_a_file_of_the_persons_own_removed(tmp_path):
    """The manifest lies in the folder - a share - and is read as from
    outside: a file it names that holds no address of the app's stays."""
    _export(tmp_path)
    own = tmp_path / "Movies" / "Home video" / "Home video.strm"
    own.parent.mkdir(parents=True)
    own.write_text("http://nas.local/home-video.mkv\n", encoding="utf-8")
    path = tmp_path / se.MANIFEST
    data = json.loads(path.read_text(encoding="utf-8"))
    data["sources"]["p1"]["films"]["Movies/Home video/Home video.strm"] = ["77", "mp4"]
    path.write_text(json.dumps(data), encoding="utf-8")
    _export(tmp_path)
    assert own.read_text(encoding="utf-8") == "http://nas.local/home-video.mkv\n"


@pytest.mark.parametrize("rel", ["Movies/C:x/a.strm", "Movies/a/b.strm:s", "Movies/a\x01/b.strm"])
def test_a_manifest_names_no_path_another_system_reads_otherwise(rel):
    assert se._parts_of(rel) is None


def test_a_file_is_put_in_place_whole_and_never_through_what_is_there(tmp_path):
    """A file is written beside its place and moved onto it: a media server
    never reads half of one, and a link or a folder there is left alone."""
    folder = se.Folder(str(tmp_path))
    made: set = set()
    assert folder.write(("Movies", "A", "A.strm"), "one\n", made)
    seen = []
    real = os.replace

    def replace(src, dst, *a, **kw):
        seen.append((open(src, encoding="utf-8").read(), os.path.basename(dst)))
        return real(src, dst, *a, **kw)
    os.replace = replace
    try:
        assert folder.write(("Movies", "A", "A.strm"), "two\n", made)
    finally:
        os.replace = real
    assert seen == [("two\n", "A.strm")]
    assert sorted(os.listdir(tmp_path / "Movies" / "A")) == ["A.strm"]
    if hasattr(os, "symlink"):
        target = tmp_path / "elsewhere.txt"
        target.write_text("mine", encoding="utf-8")
        os.symlink(target, tmp_path / "Movies" / "A" / "B.strm")
        with pytest.raises(OSError):
            folder.write(("Movies", "A", "B.strm"), "x\n", made)
        assert target.read_text(encoding="utf-8") == "mine"
        assert os.path.islink(tmp_path / "Movies" / "A" / "B.strm")


def test_an_older_manifests_episodes_keep_their_names(tmp_path):
    """A manifest from before the series' ids were kept lists bare files:
    the round that reads the series again writes them under the same names,
    never " (2)" beside them."""
    _export(tmp_path)
    path = tmp_path / se.MANIFEST
    data = json.loads(path.read_text(encoding="utf-8"))
    entry = data["sources"]["p1"]
    files = [rel for got in entry["series"].values() for rel in got] + list(entry["films"])
    data["sources"]["p1"] = {"files": files, "dirs": entry["dirs"]}
    path.write_text(json.dumps(data), encoding="utf-8")
    before = set(_files(tmp_path))
    _export(tmp_path)
    assert set(_files(tmp_path)) == before



def test_two_first_requests_read_a_sources_list_once():
    """A media server scanning its library asks for many titles at once:
    the source's list is fetched once, the others wait for it."""
    import threading
    import time

    class Slow(_Client):
        def __init__(self):
            super().__init__()
            self.fetched = 0

        def vod_streams(self, _cat=None):
            self.fetched += 1
            time.sleep(0.2)
            return super().vod_streams()

    client = Slow()
    cat = vs.Catalogue(lambda _pid: client, lambda _pid, _mode: (set(), set()), lambda: False)
    got = []
    threads = [threading.Thread(target=lambda: got.append(cat.film("p1", "1"))) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert client.fetched == 1
    assert len(got) == 6 and all(r and r["name"] == "Inception (2010)" for r in got)


def test_films_stopped_part_way_are_finished_by_the_export_that_carries_on(tmp_path):
    """Cancel, or the app closed, while the films are written: the folder
    says so, and the export the next start carries on with - Movies not
    ticked, no category - finishes them."""
    c = _Client()
    c.films = [{"stream_id": i, "name": f"Film {i}", "category_id": "1"} for i in range(1, 451)]
    c.series = []
    seen = []

    def keep(mode, row):
        seen.append(row)
        if len(seen) == 250:
            export.cancel()
        return _keep(mode, row)
    export = se.Export(str(tmp_path), "p1", c, _addr, keep, cats=[], pause=0)
    with pytest.raises(se.Cancelled):
        export.run()
    part = [k for k in _files(tmp_path) if k.startswith("Movies/")]
    assert 0 < len(part) < 450 and se.unfinished(str(tmp_path), "p1")
    got = se.Export(str(tmp_path), "p1", c, _addr, _keep, films=False, cats=[], pause=0).run()
    assert got.films == 450 and not se.unfinished(str(tmp_path), "p1")
    assert len([k for k in _files(tmp_path) if k.startswith("Movies/")]) == 450
    # Finished: Movies unticked leaves them alone again.
    c.films = c.films[:10]
    got = se.Export(str(tmp_path), "p1", c, _addr, _keep, films=False, cats=[], pause=0).run()
    assert got.films == 450 and got.removed == 0


def test_the_window_carries_on_with_what_the_folder_says_is_unfinished():
    import inspect

    from dopeiptv.ui import mw_strm
    src = inspect.getsource(mw_strm._StrmMixin._strm_start)
    assert "strm_export.unfinished(folder, pid)" in src and "not unfinished" in src
