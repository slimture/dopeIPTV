"""The frame a recording is shown by over the home server's API
(services/server_rec_pictures.py; docs/design/server-api.md 10.2)."""
from __future__ import annotations

import os
import threading
import time

from dopeiptv.core import rec_view
from dopeiptv.services import server_rec_pictures as rp
from tests import test_server_api_rec as base
from tests.own_player import needs_player
from tests.test_server_api import Client, _pair

served, rec = base.served, base.rec
JPEG = b"\xff\xd8\xff" + b"j" * 500


def _frames(api, tmp_path, make=None):
    made = []

    def one(path, changed):
        made.append(os.path.basename(path))
        out = tmp_path / (os.path.basename(path) + ".jpg")
        out.write_bytes(JPEG)
        return str(out)

    def kept(path, changed):
        out = tmp_path / (os.path.basename(path) + ".jpg")
        return str(out) if out.exists() else ""
    api._rec_frames = rp.Frames(make or one, kept)
    return made


def test_a_picture_is_given_to_who_may_see_the_recording_alone(rec, tmp_path):
    _home, api, _fake, _p = rec
    root = tmp_path / "recordings"
    base._old(root / "a.ts", info={"title": "A", "channel": ""})
    made = _frames(api, tmp_path)
    admin, watch, sees = (Client(api, _pair(api, s)[0]) for s in ("admin", "watch", base.SEES))
    kid = Client(api, _pair(api, "watch", kids=True)[0])
    rid = admin.call("GET", "/api/v1/recordings")[2]["items"][0]["id"]
    at = f"/api/v1/recordings/{rid}/thumbnail"
    assert base._code(watch.call("GET", at)) == (403, "scope")
    assert base._code(kid.call("GET", at)) == (403, "kids")
    assert base._raw(api, "GET", at)[0] == 401 and made == []
    for c, named in ((sees, True), (watch, False), (kid, False)):
        caps = c.call("GET", "/api/v1/info")[2]["capabilities"]
        assert ("recordings_thumbnails" in caps) is named
    auth = {"Authorization": f"Bearer {sees.token}"}
    status, headers, body = base._raw(api, "GET", at, auth)
    assert status == 200 and body == JPEG and headers["Content-Type"] == "image/jpeg"
    assert headers["Cache-Control"].startswith("private")
    status, _h, body = base._raw(api, "GET", at, {**auth, "If-None-Match": headers["ETag"]})
    assert status == 304 and body == b"" and made == ["a.ts"], "made once"
    assert base._raw(api, "POST", at, auth)[0] == 405
    # Hidden and never there answer alike, kept picture or not.
    assert admin.call("PATCH", f"/api/v1/recordings/{rid}", {"hidden": True})[0] == 200
    gone = sees.call("GET", at)
    assert base._code(gone) == (404, "recording_gone")
    assert gone[2] == sees.call("GET", f"/api/v1/recordings/r_{'0' * 20}/thumbnail")[2]


def test_hidden_while_its_picture_is_made_is_not_shown(rec, tmp_path):
    _home, api, fake, _p = rec
    base._old(tmp_path / "recordings" / "a.ts", info={"title": "A", "channel": ""})
    c = Client(api, _pair(api, base.SEES)[0])
    rid = c.call("GET", "/api/v1/recordings")[2]["items"][0]["id"]
    out = tmp_path / "f.jpg"
    out.write_bytes(JPEG)

    class Hides:
        def of(self, path, size, changed):
            fake.set_hidden(path, True)
            return str(out)
    api._rec_frames = Hides()
    assert base._code(c.call("GET", f"/api/v1/recordings/{rid}/thumbnail")) \
        == (404, "recording_gone")


def test_not_ready_is_asked_again_and_none_to_be_had_is_said(rec, tmp_path, monkeypatch):
    _home, api, _fake, _p = rec
    base._old(tmp_path / "recordings" / "a.ts")
    go = threading.Event()

    def make(path, changed):
        go.wait(20)
        return ""
    _frames(api, tmp_path, make)
    monkeypatch.setattr(rp.Frames.of, "__defaults__", (0.05,))
    c = Client(api, _pair(api, base.SEES)[0])
    rid = c.call("GET", "/api/v1/recordings")[2]["items"][0]["id"]
    at = f"/api/v1/recordings/{rid}/thumbnail"
    got = c.call("GET", at)
    assert base._code(got) == (503, "thumbnail_later") and got[1]["Retry-After"] == "5"
    go.set()
    until = time.monotonic() + 20
    while api._rec_frames._running:
        assert time.monotonic() < until
        time.sleep(0.01)
    assert base._code(c.call("GET", at)) == (404, "no_thumbnail")


def test_one_at_a_time_and_a_failed_one_again_only_after_a_while():
    now, calls, busy, most = [0.0], [], [0], [0]

    def make(path, changed):
        busy[0] += 1
        most[0] = max(most[0], busy[0])
        calls.append(path)
        time.sleep(0.01)
        busy[0] -= 1
        raise OSError("no")
    f = rp.Frames(make, lambda p, c: "", lambda: now[0])
    got = []
    ts = [threading.Thread(target=lambda i=i: got.append(f.of(str(i), 1, 1, 20))) for i in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(20)
    assert got == [""] * 8 and most == [1] and sorted(calls) == [str(i) for i in range(8)]
    assert f.of("0", 1, 1, 20) == "" and len(calls) == 8
    now[0] = rp.AGAIN_S
    assert f.of("0", 1, 1, 20) == "" and len(calls) == 9


def test_what_waits_to_be_made_is_bounded():
    go = threading.Event()
    f = rp.Frames(lambda p, c: "" if go.wait(20) else "", lambda p, c: "")
    try:
        for i in range(rp.WAITING_MAX + 20):
            assert f.of(str(i), 1, 1, 0) is None
        assert len(f._wanted) <= rp.WAITING_MAX
    finally:
        go.set()


def test_a_picture_older_than_its_file_is_not_shown_and_goes_with_it(tmp_path, monkeypatch):
    thumbs = str(tmp_path / "thumbs")
    os.makedirs(thumbs)
    path = "/r/a.ts"
    fp = rec_view.frame_path(thumbs, path)
    line, length = rec_view.thumb_path(thumbs, path, 60), rec_view.length_path(thumbs, path)
    other = rec_view.frame_path(thumbs, "/r/b.ts")
    for p in (fp, line, length, other):
        with open(p, "wb") as fh:
            fh.write(b"1")
    os.utime(fp, (1000, 1000))
    assert rec_view.kept_frame(thumbs, path, 1000) == fp
    assert rec_view.kept_frame(thumbs, path, 1001) == ""
    seen = []
    monkeypatch.setattr(rec_view, "probe",
                        lambda d, p: seen.append(os.path.exists(fp)) or rec_view.Probe("new"))
    assert rec_view.fresh_frame(thumbs, path, 1001) == "new" and seen == [False]
    assert not os.path.exists(line) and not os.path.exists(length) and os.path.exists(other)


def test_deleting_a_recording_takes_its_picture_too(tmp_path, monkeypatch):
    from dopeiptv.core import workers
    from dopeiptv.core.recording import RecordingManager
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir()
    monkeypatch.setattr(workers, "default_image_cache_dir", lambda sub="images": thumbs)
    film = tmp_path / "a.ts"
    film.write_bytes(b"x")
    fp = rec_view.frame_path(str(thumbs), str(film))
    with open(fp, "wb") as fh:
        fh.write(JPEG)
    m = RecordingManager.__new__(RecordingManager)
    m._remuxing = set()
    monkeypatch.setattr(RecordingManager, "comskip_folder", lambda self: str(tmp_path / "cs"))
    m.remove_files(str(film))
    assert not film.exists() and not os.path.exists(fp)


@needs_player
def test_a_real_recording_gives_a_real_picture(rec, tmp_path, monkeypatch):
    from dopeiptv.core import workers
    from tests import test_server_transcode as tr
    monkeypatch.setattr(workers, "default_image_cache_dir", lambda sub="images": tmp_path / sub)
    monkeypatch.setattr(rp.Frames.of, "__defaults__", (30.0,))
    _home, api, _fake, _p = rec
    clip = tmp_path / "recordings" / "a.ts"
    tr._clip(clip, acodec="aac")
    t = time.time() - 3600
    os.utime(clip, (t, t))
    c = Client(api, _pair(api, base.SEES)[0])
    rid = c.call("GET", "/api/v1/recordings")[2]["items"][0]["id"]
    began = time.monotonic()
    status, headers, body = base._raw(api, "GET", f"/api/v1/recordings/{rid}/thumbnail",
                                      {"Authorization": f"Bearer {c.token}"})
    print("made in", round(time.monotonic() - began, 2), "s", len(body), "bytes")
    assert status == 200 and headers["Content-Type"] == "image/jpeg"
    img = workers.decode_image(body, own=True)
    assert img is not None and 0 < img.width() <= rec_view.FRAME_W
