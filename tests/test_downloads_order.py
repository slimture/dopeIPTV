"""The download queue in the person's own order (core/downloads.py
``Downloads.move``): a job that waits, is paused or failed moves one place up
or down, or next - first of those that do not run; the one running is never
stopped nor moved behind them; a move that would change nothing - the first
up, the last down, the next to next, a job not known - does nothing; the new
order is kept in the settings as every change to the queue is, read back at
the next start, and is the order the worker starts them in. The download
itself, its rest and Start now, are in tests/test_downloads.py."""
from __future__ import annotations

import json
import random
import threading

import pytest

from dopeiptv.core import downloads as dl
from dopeiptv.core import privacy


class Settings(dict):
    def value(self, key, default=None):
        return self.get(key, default)

    def setValue(self, key, value):  # noqa: N802 - Qt's name
        self[key] = value


@pytest.fixture(autouse=True)
def _not_private():
    privacy.set_private(False)
    yield
    privacy.set_private(False)


def _queue(tmp_path, n: int = 4) -> tuple[dl.Downloads, Settings, list[dl.Job]]:
    """A queue of *n* films, A, B, C... - no worker: nothing downloads."""
    s = Settings({dl.DIR_KEY: str(tmp_path)})
    m = dl.Downloads(s, gated=False)
    jobs = []
    for i in range(n):
        job = m.add("movie", "a1b2c3d4", 9001 + i, title=chr(ord("A") + i), ext="mp4")
        assert job is not None
        jobs.append(job)
    return m, s, jobs


def _titles(m: dl.Downloads) -> str:
    return "".join(j.title for j in m.jobs())


def test_each_move_and_where_it_takes_a_job(tmp_path):
    m, _s, (a, b, c, d) = _queue(tmp_path)
    assert _titles(m) == "ABCD"
    assert m.move(a.id, dl.DOWN) and _titles(m) == "BACD"
    assert m.move(d.id, dl.UP) and _titles(m) == "BADC"
    assert m.move(c.id, dl.NEXT) and _titles(m) == "CBAD"
    assert m.move(b.id, dl.DOWN) and _titles(m) == "CABD"
    assert m.move(d.id, dl.NEXT) and _titles(m) == "DCAB"


def test_what_each_job_may_do(tmp_path):
    m, _s, (a, b, c, d) = _queue(tmp_path)
    assert m.moves(a.id) == {dl.DOWN}                    # already next, and first
    assert m.moves(b.id) == {dl.UP, dl.DOWN, dl.NEXT}
    assert m.moves(c.id) == {dl.UP, dl.DOWN, dl.NEXT}
    assert m.moves(d.id) == {dl.UP, dl.NEXT}             # the last
    alone, _s2, (only,) = _queue(tmp_path / "one", 1)
    assert alone.moves(only.id) == frozenset()


def test_a_move_that_changes_nothing_does_nothing(tmp_path):
    m, s, (a, _b, _c, d) = _queue(tmp_path)
    m.save()
    kept, version = s[dl.QUEUE_KEY], m.version
    assert not m.move(a.id, dl.UP)                          # the first up
    assert not m.move(a.id, dl.NEXT)                        # next already
    assert not m.move(d.id, dl.DOWN)                        # the last down
    assert not m.move("no-such-job", dl.UP)             # not known
    assert not m.move(d.id, "sideways")                 # no such move
    assert m.moves("no-such-job") == frozenset()
    assert _titles(m) == "ABCD" and m.version == version and not m.dirty
    m.save()
    assert s[dl.QUEUE_KEY] == kept


def test_the_running_one_stays_and_next_goes_right_after_it(tmp_path):
    m, _s, (a, b, c, d) = _queue(tmp_path)
    run = m._next()                                     # the worker starts the first
    assert run is not None and run.id == a.id
    assert m.moves(a.id) == frozenset()                 # the one running never moves
    assert not m.move(a.id, dl.DOWN) and not m.move(a.id, dl.NEXT)
    assert m.moves(b.id) == {dl.DOWN}                   # next after it already
    assert not m.move(b.id, dl.UP)
    assert m.move(d.id, dl.NEXT) and _titles(m) == "ADBC"
    assert m.move(c.id, dl.UP) and _titles(m) == "ADCB"
    cur = m.current()
    assert cur is not None and cur.id == a.id and m.job(a.id).state == dl.RUNNING
    assert not m._halt and not m._halted.is_set()       # never told to stop


def test_the_running_one_is_ahead_of_those_before_it_that_do_not_run(tmp_path):
    """A paused job ahead of the one running: the running one goes on first,
    and next is right after it - before the paused one."""
    m, _s, (a, b, c, d) = _queue(tmp_path)
    m.pause(a.id)
    run = m._next()
    assert run is not None and run.id == b.id
    assert m.moves(a.id) == {dl.DOWN}
    assert m.move(d.id, dl.NEXT) and _titles(m) == "BDAC"
    assert m.job(b.id).state == dl.RUNNING and m.job(a.id).state == dl.PAUSED


def test_the_next_to_start_is_the_first_in_the_new_order(tmp_path):
    m, _s, (a, b, c, d) = _queue(tmp_path)
    assert m._next().id == a.id
    m.move(c.id, dl.NEXT)
    m.move(b.id, dl.DOWN)                                   # A, C, D, B
    with m._lock:                                       # A done, as the worker ends it
        m._jobs.remove(m._current)
        m._current = None
    assert m._next().id == c.id
    with m._lock:
        m._jobs.remove(m._current)
        m._current = None
    m.pause(d.id)                                       # a paused one is passed over
    assert m._next().id == b.id


def test_paused_and_failed_jobs_move_too(tmp_path):
    m, _s, (a, b, c, _d) = _queue(tmp_path)
    m.pause(c.id)
    with m._lock:
        m._jobs[1].state, m._jobs[1].why = dl.FAILED, dl.WHY_DROPS
    assert m.move(c.id, dl.NEXT) and _titles(m) == "CABD"
    assert m.move(b.id, dl.UP) and _titles(m) == "CBAD"
    assert m.job(c.id).state == dl.PAUSED and m.job(b.id).state == dl.FAILED


def test_the_new_order_is_kept_and_read_back(tmp_path):
    m, s, (a, b, c, d) = _queue(tmp_path)
    m.save()
    version = m.version
    assert m.move(d.id, dl.NEXT) and m.move(a.id, dl.DOWN)       # D, B, A, C
    assert m.dirty and m.version > version              # the window's beat saves it
    m.save()
    assert [k["id"] for k in json.loads(s[dl.QUEUE_KEY])] == [d.id, b.id, a.id, c.id]
    again = dl.Downloads(s, gated=False)
    assert [j.id for j in again.jobs()] == [d.id, b.id, a.id, c.id]
    assert again._next().id == d.id


def test_moves_from_several_threads_keep_every_job_once(tmp_path):
    m, _s, jobs = _queue(tmp_path, 12)
    ids = [j.id for j in jobs]
    m._next()

    def mover(seed: int) -> None:
        r = random.Random(seed)
        for _ in range(300):
            m.move(r.choice(ids), r.choice(dl.MOVES))

    threads = [threading.Thread(target=mover, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    order = [j.id for j in m.jobs()]
    assert sorted(order) == sorted(ids) and order[0] == jobs[0].id
    assert m.job(jobs[0].id).state == dl.RUNNING
