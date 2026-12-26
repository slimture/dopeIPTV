"""A stopped or resumed download owns only its own bytes."""
from __future__ import annotations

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
