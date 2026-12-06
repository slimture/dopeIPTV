"""A source's id names files in the cache folder and nowhere else
(core/source_files.py): an id from a backup, sync or a playlist file such
as "a/../../elsewhere" stays a file name in the cache, while every id the
app makes names the very file it always named."""
from __future__ import annotations

import os
import secrets
import uuid

import pytest

from dopeiptv.core import m3u_ids
from dopeiptv.core.source_files import file_part
from dopeiptv.providers import epg
from dopeiptv.providers.client import XtreamClient, _list_cache_path

HOSTILE = ("a/../../outside/escaped", "..", "../x", "..\\..\\x", "C:\\Windows\\x", "/etc/x",
           "\\\\host\\share\\x", "a\x00b", "x" * 65, "ä", "a b", "CON:", "")


def test_the_app_s_own_ids_name_the_files_they_always_named(monkeypatch, tmp_path):
    monkeypatch.setattr(epg, "_epg_cache_dir", lambda: tmp_path)
    for pid in ("default", uuid.uuid4().hex[:8], secrets.token_hex(4), "5"):
        assert file_part(pid) == pid
        assert epg.epg_cache_path(pid) == str(tmp_path / f"epg_{pid}.xml")
        assert _list_cache_path({"id": pid}) == str(tmp_path / f"lists_{pid}.json")
        assert m3u_ids.map_path(str(tmp_path), pid) == os.path.join(str(tmp_path), f"m3u_ids_{pid}.json")
    assert epg.epg_cache_path(None) == str(tmp_path / "epg_default.xml")
    assert file_part(5) == "5"


def test_an_id_from_outside_stays_a_name_in_the_cache_folder(monkeypatch, tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    (tmp_path / "outside").mkdir()
    monkeypatch.setattr(epg, "_epg_cache_dir", lambda: cache)
    names = set()
    for pid in HOSTILE:
        part = file_part(pid)
        assert part.startswith("~") and len(part) == 25 and part == file_part(pid), pid
        names.add(part)
        for path in (epg.epg_cache_path(pid) if pid else epg.epg_cache_path("~"),
                     _list_cache_path({"id": pid}) or str(cache / "x"),
                     m3u_ids.map_path(str(cache), pid)):
            assert os.path.dirname(os.path.normpath(path)) == str(cache), (pid, path)
    assert len(names) == len(HOSTILE)
    # The provider's bytes, written where the list cache keeps a list.
    client = XtreamClient("http://127.0.0.1:0", "u", "p",
                          cache_path=_list_cache_path({"id": "a/../../outside/escaped"}))
    client._save_list(("get_live_streams", None), 0.0, b"PROVIDER-BYTES")
    assert not any((tmp_path / "outside").rglob("*"))
    assert any(cache.rglob("*.json"))


def test_a_kept_source_s_guide_is_not_pruned_whatever_its_id(monkeypatch, tmp_path):
    monkeypatch.setattr(epg, "_epg_cache_dir", lambda: tmp_path)
    odd, gone = "my/list", "ab12cd34"
    for pid in (odd, gone, "default"):
        open(epg.epg_cache_path(pid), "wb").close()
    assert epg.prune_epg_caches([odd]) == 1
    assert os.path.exists(epg.epg_cache_path(odd)) and not os.path.exists(epg.epg_cache_path(gone))


def _mode(path) -> int:
    return os.lstat(path).st_mode & 0o777


@pytest.mark.skipif(os.name != "posix", reason="modes are POSIX's")
def test_what_the_cache_keeps_of_a_source_is_this_users_alone(monkeypatch, tmp_path):
    """A portal's lists and the links it knows name its MAC or a play token,
    a playlist's map every channel's address with the login in it: written
    0600 in 0700 folders whatever the umask, never through a link."""
    import json as _json

    from dopeiptv.providers.stalker import StalkerClient
    old = os.umask(0o022)
    try:
        cache = tmp_path / "cache" / "dopeiptv"
        monkeypatch.setattr(epg, "_epg_cache_dir", lambda: cache)
        path = _list_cache_path({"id": "0a1b2c3d"})
        st = StalkerClient("http://127.0.0.1:0/c/", "00:1A:79:AA:BB:CC", cache_path=path)
        st._save_list(("itv_all",), 1796540000.0, b'{"js": {"data": [{"cmd": "ffmpeg http://p/x?mac=M"}]}}')
        st._remember({"live:1": {"cmd": "ffmpeg http://portal.invalid/live/U/P/1.ts"}})
        mp = m3u_ids.map_path(str(cache), "11223344")
        m3u_ids.save_map(mp, [(1, 123456, "News", "http://tv.invalid:8080/U/P/1.ts")])
        assert _mode(cache) == 0o700 and _mode(path[:-5] + ".d") == 0o700
        files = [p for p in cache.rglob("*") if p.is_file()]
        assert len(files) == 3 and all(_mode(p) == 0o600 for p in files), files
        assert _json.loads(open(mp, encoding="utf-8").read())["rows"][0][3].endswith("/1.ts")
        assert not list(cache.rglob("*.part"))
        # A link where the file goes is replaced, never written through.
        target = tmp_path / "elsewhere.txt"
        target.write_text("theirs")
        os.unlink(mp)
        os.symlink(target, mp)
        m3u_ids.save_map(mp, [(2, 1, "X", "http://tv.invalid/U/P/2.ts")])
        assert target.read_text() == "theirs" and not os.path.islink(mp) and _mode(mp) == 0o600
    finally:
        os.umask(old)


@pytest.mark.skipif(os.name != "posix", reason="modes are POSIX's")
def test_the_cache_folder_is_narrowed_at_start_only_when_it_is_the_apps_own(tmp_path):
    from dopeiptv.core.source_files import private_cache
    mine = tmp_path / "home" / ".cache" / "dopeiptv"
    mine.mkdir(parents=True, mode=0o755)
    os.chmod(mine, 0o755)
    assert private_cache(str(mine)) and _mode(mine) == 0o700
    os.chmod(mine, 0o750)
    assert private_cache(str(mine)) and _mode(mine) == 0o700
    os.chmod(mine, 0o500)                       # only ever narrowed
    assert private_cache(str(mine)) and _mode(mine) == 0o500
    os.chmod(mine, 0o700)
    # Not the app's own, or a link to a folder: left as it is.
    other = tmp_path / "home" / ".cache" / "shared"
    other.mkdir(mode=0o755)
    os.chmod(other, 0o755)
    assert not private_cache(str(other)) and _mode(other) == 0o755
    theirs = tmp_path / "srv" / "dopeiptv-shared"
    theirs.mkdir(parents=True, mode=0o755)
    os.chmod(theirs, 0o755)
    link = tmp_path / "home" / ".cache" / "dopeiptv-link"
    os.symlink(theirs, link)
    assert not private_cache(str(link)) and _mode(theirs) == 0o755
    assert not private_cache("")
