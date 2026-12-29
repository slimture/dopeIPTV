"""A stopped or resumed download owns only its own bytes."""
from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from dopeiptv.core import downloads as dl
from dopeiptv.core import own_recorder, rec_mp4
from tests.test_downloads import Settings


class Answer:
    def __init__(self, body, status=200, **headers):
        self.body, self.status_code, self.headers = body, status, headers

    def iter_content(self, n):
        yield from self.body

    def close(self):
        pass


def queue(tmp_path, ext="mp4", **kw):
    return dl.Downloads(Settings({dl.DIR_KEY: str(tmp_path)}), gated=False,
                        resolve=lambda j: ("https://example.invalid/title." + ext, None),
                        free=lambda folder: 10**12, **kw)


@pytest.mark.parametrize("size", [500_000, 20_000_000])
def test_an_hls_download_respects_other_parts_and_its_own_limit(tmp_path, monkeypatch, size):
    q = queue(tmp_path, "m3u8")
    q.set_full_speed(True)
    paused = q.add("movie", "a", 1, title="News.ts")
    q.pause(paused.id)
    previous = Path(q._part_for(q._jobs[0]))
    previous.write_bytes(b"keep")
    q.add("movie", "a", 2, title="News")
    q.set_cap_gb(size / 10**9)
    body = [bytes(65536)] * (size // 65536 + 1)

    class Recorder:
        """The player, which hands over as much of the film as it is let."""

        returncode, reason, error, missing = 0, 0, "", 0

        def __init__(self, url, take, *_a):
            for piece in body:
                if not take(piece):
                    break

        def poll(self):
            return 0
    monkeypatch.setattr(own_recorder, "OwnRecorder", Recorder)
    monkeypatch.setattr(q, "_own_reads", True)
    monkeypatch.setattr(rec_mp4, "remux", lambda path: SimpleNamespace(path=path, ok=True))
    q._work(q._next())
    event, job, _ = q.take_events()[0]
    assert previous.read_bytes() == b"keep"
    assert event == "failed" and job.why == dl.WHY_CAP
    assert not q.items()


@pytest.mark.parametrize("same_length", [True, False])
def test_changed_file_is_requested_again_without_range(tmp_path, same_length):
    first = b"\x00\x00\x00\x20ftypisom" + b"A" * 10000
    whole = first.replace(b"A", b"B") + b"C" * 100
    a, n = len(first), len(whole)
    responses = iter([
        Answer([first], **{"Content-Length": str(n if same_length else n + 4), "ETag": '"v1"'}),
        Answer([whole[a:]], 206, **{"Content-Range": f"bytes {a}-{n-1}/{n}",
                                      "ETag": '"v2"' if same_length else '"v1"'}),
        Answer([whole], **{"Content-Length": str(n), "ETag": '"v2"'}),
    ])
    sent = []

    def opener(*args, **kw):
        sent.append(kw["headers"])
        return next(responses)

    q = queue(tmp_path, opener=opener)
    q.add("movie", "a", 1, title="News")
    q._work(q._next())
    event, _, item = q.take_events()[0]
    assert event == "done" and Path(item.path).read_bytes() == whole
    assert sent[1]["If-Range"] == '"v1"' and "Range" not in sent[2]


def test_cancel_during_open_beats_later_connection_hold(tmp_path):
    def opener(*a, **kw):
        q.cancel(job.id)
        q.set_holds({job.id: "connection"})
        return Answer([])

    q = queue(tmp_path, opener=opener)
    job = q.add("movie", "a", 1, title="News")
    q._work(q._next())
    assert q.job(job.id) is None


def test_saved_job_checks_the_file_without_persisting_the_providers_etag(tmp_path):
    q = queue(tmp_path)
    job = q.add("movie", "a", 1, title="News")
    part = q._part_for(job)
    body = b"\x00\x00\x00\x20ftypisom" + b"A" * 10000
    total = len(body) + 10
    first = Answer([body], **{"Content-Length": str(total), "ETag": '"private-id"'})
    assert not q._read_answer(job, first, part, str(tmp_path), 0, [])
    saved = job.to_dict()
    assert "private-id" not in repr(saved)
    restored = dl.Job.from_dict(saved)
    assert restored.tag_id and not restored.etag
    new = Answer([b"B" * 10], 206, **{"Content-Range": f"bytes {len(body)}-{total-1}/{total}",
                                        "ETag": '"different"'})
    with pytest.raises(dl._Again):
        q._read_answer(restored, new, part, str(tmp_path), len(body), [0])
    assert Path(part).read_bytes() == b""


# -- a film whole on the disk whose saving as MP4 was cut short ------------------

class _WholeFilm:
    """The player, which reads the film to its end."""

    returncode, reason, error, missing = 0, 0, "", 0

    def __init__(self, _url, take, *_a):
        assert take(b"\x47" * 5000)

    def poll(self):
        return 0


def _cut_short(tmp_path, monkeypatch):
    """The queue as it was saved when the app closed during the remux."""
    asked = []
    settings = Settings({dl.DIR_KEY: str(tmp_path)})

    def make():
        return dl.Downloads(settings, gated=False, free=lambda folder: 10**12,
                            resolve=lambda j: asked.append(j.id) or ("https://example.invalid/f.m3u8", None))
    monkeypatch.setattr(own_recorder, "OwnRecorder", _WholeFilm)
    repacking = threading.Event()

    def endless(_src, part, _timeout):
        Path(part).write_bytes(b"half")
        repacking.set()
        deadline = time.monotonic() + 20
        while not any(rec_mp4._running.values()) and time.monotonic() < deadline:
            time.sleep(0.01)
        return 1, "stopped", 0.0
    monkeypatch.setattr(rec_mp4, "_own", endless)
    monkeypatch.setattr(rec_mp4, "SPARE_BYTES", 0)
    q = make()
    monkeypatch.setattr(q, "_own_reads", True)
    job = q.add("movie", "a", 1, title="News")
    q.start()
    assert repacking.wait(10)
    q.close(5)
    q.save()
    assert len(asked) == 1 and not q.items()
    assert [p.name for p in tmp_path.rglob("*") if p.is_file()] == ["News.ts"]
    return make, asked, job.id


def test_a_film_whole_when_the_app_closed_is_never_fetched_again(tmp_path, monkeypatch):
    make, asked, _id = _cut_short(tmp_path, monkeypatch)

    def whole(src, part, _timeout):
        Path(part).write_bytes(Path(src).read_bytes())
        return 0, "", 60.0
    monkeypatch.setattr(rec_mp4, "_own", whole)
    monkeypatch.setattr(rec_mp4, "_lost", lambda *_a: "")
    q = make()
    q._work(q._next())
    assert q.take_events()[0][0] == "done"
    assert len(asked) == 1, "asked its provider again"
    assert [Path(i.path).name for i in q.items()] == ["News.mp4"]
    assert not list(tmp_path.rglob("*.ts")) and not q.jobs()


def test_cancelled_instead_its_film_goes_too(tmp_path, monkeypatch):
    make, _asked, job_id = _cut_short(tmp_path, monkeypatch)
    q = make()
    q.cancel(job_id)
    assert not [p for p in tmp_path.rglob("*") if p.is_file()] and not q.jobs()


@pytest.mark.parametrize("where", ["another", "outside", "link"])
def test_only_the_jobs_own_film_is_taken_or_removed(tmp_path, where):
    root = tmp_path / "Downloads"
    (root / "Movies").mkdir(parents=True)
    film = root / "Movies" / "Other.ts"
    if where == "another":
        film.write_bytes(b"\x47" * 500)
        Path(str(film) + dl.SIDECAR).write_text(
            '{"format": 1, "kind": "movie", "source": "a", "stream_id": "2", "key": "2", "title": "Other"}')
    else:
        away = tmp_path / "away.ts"
        away.write_bytes(b"\x47" * 500)
        if where == "outside":
            film = away
        else:
            film.symlink_to(away)
    q = queue(root, "m3u8")
    job = q.add("movie", "a", 1, title="News")
    q._jobs[0].whole = str(film)
    assert q._whole_of(q._jobs[0]) == ""
    q.cancel(job.id)
    assert film.read_bytes() == b"\x47" * 500


def test_a_film_whose_mp4_was_ready_is_only_given_its_words(tmp_path, monkeypatch):
    q = queue(tmp_path, "m3u8")
    q.add("movie", "a", 1, title="News")
    (tmp_path / "Movies").mkdir()
    film = tmp_path / "Movies" / "News.mp4"
    film.write_bytes(b"\x00" * 500)
    q._jobs[0].whole = str(film)
    monkeypatch.setattr(q, "_address", lambda _j: pytest.fail("asked its provider"))
    monkeypatch.setattr(rec_mp4, "remux", lambda _p: pytest.fail("made again"))
    q._work(q._next())
    assert [i.path for i in q.items()] == [str(film)] and film.exists()
