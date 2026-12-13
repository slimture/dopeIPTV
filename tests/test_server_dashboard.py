"""The local admin page counts actual media, independently of provider slots."""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from dopeiptv.core.restream import MediaTraffic, write_media
from dopeiptv.services import server_rec
from tests import test_server_library as lib
from tests.test_server_api import Client
from tests.test_server_host import _live, _window
from tests.test_server_mode import provider  # noqa: F401
from tests.test_server_sessions import _open, _read, watching  # noqa: F401
from tests.test_server_transcode import _raw


def test_ten_files_and_a_phone_while_the_window_uses_the_only_tuner(watching, tmp_path, monkeypatch):  # noqa: F811
    home, api, host, prov = watching
    base = "http://127.0.0.1:3675"
    _window(host, _live("1"))
    host.app = 1
    buf = host.pool().acquire(f"http://127.0.0.1:{prov.server_address[1]}/live/1.ts",
                              "on-screen", "player", source="p1")
    monkeypatch.setattr(home.restream, "_app_session", lambda pid, sid: buf if sid == "1" else None)
    _, token = api.store.add("My phone", "phone", ["watch"])
    status, _, shared = _open(api, token, {"source": "p1", "stream": "1"})
    assert status == 201 and shared["host"]
    assert _read(api, f"/api/v1/sessions/{shared['session']}/stream.ts", token)[0] == 200
    report = home.status(base)
    viewer = report["channels"][0]["viewers"][0]
    assert (viewer["kind"], viewer["device"]) == ("phone", "My phone")
    assert report["tuners"] == report["in_use"] == 1
    media = tmp_path / "media"
    media.mkdir()
    for i in range(10):
        (media / f"Film {i} (2001).mkv").write_bytes(bytes([i]) * 32768)
    (media / "Song.flac").write_bytes(b"fLaC" * 8192)
    api.store.settings.setValue(lib.sl.K_MUSIC, "true")
    lib._share(api.store.settings, (media, False))
    snap = lib._walked(api, lambda s: len(s.items) == 10 and s.music is not None)
    urls = []
    for i, item in enumerate(snap.items.values()):
        _, token = api.store.add(f"Computer {i}", "desktop", ["watch"])
        status, _, play = Client(api, token).call("POST", f"/api/v1/library/items/{item.iid}/play", {})
        assert status == 201 and play["how"] == "file", play
        urls.append(play["url"])

    _, token = api.store.add("Music", "desktop", ["watch"])
    iid = next(iter(snap.music.files))
    status, _, song = Client(api, token).call("POST", f"/api/v1/music/tracks/{iid}/play",
                                            {"can": ["flac"]})
    assert status == 201 and song["how"] == "file"
    urls.append(song["url"])
    # Hold all eleven responses *inside* the server before writing the first byte.
    ready = threading.Barrier(12, timeout=15)
    release = threading.Event()

    def hold(handler, data):
        ready.wait()
        assert release.wait(15)
        write_media(handler, data)

    monkeypatch.setattr(server_rec, "write_media", hold)
    with ThreadPoolExecutor(max_workers=11) as pool:
        responses = [pool.submit(_raw, api, "GET", url) for url in urls]
        try:
            ready.wait()
            during = home.status(base)
            assert during["in_use"] == during["tuners"] == 1
            assert len(during["readers"]) == 11
            assert all(r["kind"] == "desktop" and r["type"] == "library" for r in during["readers"])
            assert str(tmp_path) not in str(during["readers"])
        finally:
            release.set()
        for item, response in zip([*snap.items.values(), snap.music.files[iid]], responses, strict=True):
            status, _, data = response.result()
            assert status == 200 and data == Path(item.path).read_bytes()
    after = home.status(base)
    assert not after["readers"]
    assert after["sent_bytes"] == during["sent_bytes"] + 11 * 32768
    assert prov.connections == {"/live/1.ts": 1}


def test_broken_write_does_not_inflate_total_or_keep_a_reader():
    traffic = MediaTraffic()

    def broken(data):
        raise BrokenPipeError

    handler = SimpleNamespace(client_address=("127.0.0.1", 1), media_traffic=traffic,
                              wfile=SimpleNamespace(write=broken))
    with pytest.raises(BrokenPipeError):
        with traffic.reading(handler, SimpleNamespace(name="Phone", kind="phone"), "library"):
            write_media(handler, b"lost")
    assert traffic.sent() == 0 and not traffic.readers()
