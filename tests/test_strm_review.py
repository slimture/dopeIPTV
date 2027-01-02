"""What a review of the .strm export found (core/strm_export.py): each a
rule the export says of itself, held by the smallest case that broke it."""
from __future__ import annotations

import json
import os

import pytest

from dopeiptv.core import strm_export as se
from dopeiptv.services import vod_serve as vs
from tests.test_strm_export import BASE, KEY, _Client, _addr, _export, _files, _keep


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


def test_a_manifest_adds_no_title_to_what_the_server_opens(tmp_path):
    """The app's own record is the authority (core/strm_served.py): a
    manifest in the export folder - a share - that names one more title of
    the source gets it neither served, nor written to the record, nor
    kept or given an address."""
    from dopeiptv.core import strm_served
    record = str(tmp_path / strm_served.TITLES)
    folder = tmp_path / "out"
    folder.mkdir()
    eid = "0123456789abcdef"

    def export(addr=_addr, export_id=eid, **kw):
        return se.Export(
            str(folder), "p1", _Client(), addr, _keep, pause=0, export=(export_id, KEY),
            known=strm_served.known(record, str(folder), eid).get("p1", set()),
            saved=lambda mine: strm_served.record(record, export_id, str(folder), "p1", mine, eid),
            **kw).run()
    export(cats=["1"])
    wrote = strm_served.read_titles(record)[eid]["p1"]
    assert ("m", "1") in wrote and ("e", "10", "100") in wrote
    # Crafted: a film the lists hide and an episode never exported, each
    # with a file holding an address of the app's form.
    path = folder / se.MANIFEST
    data = json.loads(path.read_text(encoding="utf-8"))
    entry = data["sources"]["p1"]
    entry["films"]["Movies/Extra/Extra.strm"] = ["5", "mp4"]
    entry["series"]["10"]["Shows/The Show/Season 09/The Show S09E09.strm"] = ["999", "mp4"]
    data["sources"]["p2"] = {"films": {"Movies/Other/Other.strm": ["1", "mp4"]}}
    path.write_text(json.dumps(data), encoding="utf-8")
    for rel, kind, ident, sid in (("Movies/Extra/Extra.strm", "m", "5", ""),
                                  ("Shows/The Show/Season 09/The Show S09E09.strm", "e", "999", "10")):
        (folder / rel).parent.mkdir(parents=True)
        (folder / rel).write_text(_addr(kind, ident, "mp4", sid) + "\n", encoding="utf-8")
    # Nothing ticked, and a new address: every file kept is written again.
    new = "n" * 32

    def addr(kind, ident, ext, sid):
        return vs.address(BASE, new, "p1", kind, ident, ext, sid)
    export(addr=addr, films=False, cats=[], export_id="fedcba9876543210")
    got = strm_served.read_titles(record)
    assert set(got) == {"fedcba9876543210"} and got["fedcba9876543210"] == {"p1": wrote}
    served = strm_served.Served(record)
    for title in (("m", "5"), ("e", "10", "999")):
        assert not served.wrote("fedcba9876543210", "p1", title)
    assert not served.wrote("fedcba9876543210", "p2", ("m", "1"))
    assert served.wrote("fedcba9876543210", "p1", ("m", "1"))
    files = _files(folder)
    assert new not in files["Movies/Extra/Extra.strm"]
    assert new not in files["Shows/The Show/Season 09/The Show S09E09.strm"]
    assert new in files["Movies/Inception (2010)/Inception (2010).strm"]
    kept = se.read_state(str(folder))["p1"]
    assert ("m", "5") not in kept.titles() and ("e", "10", "999") not in kept.titles()


def test_the_record_is_by_folder_and_another_folders_is_not_borrowed(tmp_path):
    """A manifest that says another folder's export id borrows nothing of
    that folder's record."""
    from dopeiptv.core import strm_served
    record = str(tmp_path / strm_served.TITLES)
    strm_served.record(record, "a" * 16, "/media/a", "p1", {("m", "1")})
    strm_served.record(record, "b" * 16, "/media/b", "p1", {("m", "2")})
    assert strm_served.known(record, "/media/b", "a" * 16) == {"p1": {("m", "2")}}
    assert strm_served.known(record, "/media/c", "a" * 16) == {}
    # One from before the folders were kept: by the id its manifest says.
    with open(record, encoding="utf-8") as fh:
        doc = json.load(fh)
    doc["exports"]["c" * 16] = {"p1": {"m": ["3"], "e": {}}}
    with open(record, "w", encoding="utf-8") as fh:
        json.dump(doc, fh)
    assert strm_served.known(record, "/media/c", "c" * 16) == {"p1": {("m", "3")}}
    strm_served.record(record, "d" * 16, "/media/c", "p2", {("m", "4")}, "c" * 16)
    assert strm_served.read_titles(record)["d" * 16] == {"p1": {("m", "3")}, "p2": {("m", "4")}}
    assert "c" * 16 not in strm_served.read_titles(record)
    assert strm_served.known(record, "/media/a") == {"p1": {("m", "1")}}


def test_a_portal_is_not_offered_and_the_dialog_says_why(monkeypatch):
    """No .strm export for a Stalker / Ministra portal (its lists are read
    a page at a time): not among the sources to pick, one line saying so."""
    from PyQt6.QtWidgets import QApplication, QComboBox, QDialog, QLabel

    from dopeiptv.i18n import tr
    from dopeiptv.ui import message_box, mw_strm
    app = QApplication.instance() or QApplication([])
    assert app is not None

    class Store:
        active_id = "x1"

        def __init__(self, rows):
            self.rows = rows

        def playlists(self):
            return list(self.rows)

    class Win(mw_strm._StrmMixin):
        def __init__(self, rows):
            self.playlist_store = Store(rows)

        def _strm_load_cats(self, *a, **k):
            pass
    xtream = {"id": "x1", "kind": "xtream", "name": "Mine"}
    portal = {"id": "s1", "kind": "stalker", "name": "Portal"}
    local = {"id": "l1", "kind": "local", "name": "Files"}
    w = Win([xtream, portal, local])
    assert w._strm_sources() == [xtream] and w._strm_portals_out()
    assert not Win([xtream, local])._strm_portals_out()
    seen = {}

    def shown(self):
        pick = self.findChild(QComboBox)
        seen["picks"] = [pick.itemText(i) for i in range(pick.count())]
        note = self.findChild(QLabel, "strmPortalsOut")
        seen["note"] = note.text() if note is not None else None
        return 0
    monkeypatch.setattr(QDialog, "exec", shown)
    w._strm_ask(None, None)
    assert seen == {"picks": ["Mine"], "note": tr("strm_portals_out")}
    seen.clear()
    Win([xtream])._strm_ask(None, None)
    assert seen == {"picks": ["Mine"], "note": None}
    # Only a portal: nothing to pick, and why.
    told = []
    monkeypatch.setattr(message_box, "information", lambda _p, _t, text, **_k: told.append(text))
    Win([portal])._strm_ask(None, None)
    assert told and tr("strm_portals_out") in told[0] and tr("strm_no_source") in told[0]


def test_every_locale_says_why_a_portal_is_left_out():
    import glob

    from dopeiptv import i18n
    files = glob.glob(os.path.join(os.path.dirname(i18n.__file__), "locale", "*.json"))
    assert len(files) == 26
    for path in files:
        with open(path, encoding="utf-8") as fh:
            text = json.load(fh).get("strm_portals_out")
        assert text and "Stalker" in text and "Ministra" in text, path
