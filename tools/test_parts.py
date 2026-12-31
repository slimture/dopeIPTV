"""The suite in parts at once on one machine (tests/shard.py).

    QT_QPA_PLATFORM=offscreen python3 tools/test_parts.py          # the whole suite, 4 parts
    QT_QPA_PLATFORM=offscreen python3 tools/test_parts.py --job 2/6 --each 4

A runner of CI's has four processors and one pytest used one of them, so
each test job runs its share as parts at once: job k of J with E parts each
runs parts (k-1)*E+1 .. k*E of J*E (`DOPEIPTV_SHARD`). Every job works out
the same split, so each test file runs in exactly one part of one job.

Each part is a pytest process of its own with a short temporary folder of
its own - a socket's path has room for about a hundred bytes, and the tests
that listen on one failed under a long TMPDIR. A part's output is kept and
printed whole once every part has ended, a failed one last and unfolded, so
one part's words never run through another's. It exits 0 only when every
part passed; a part with no tests at all fails (pytest's 5), as a split
that silently ran nothing would look green. Each part notes what it
collected (DOPEIPTV_SHARD_NOTE, conftest.py): parts that saw different
suites - a file changed while they ran - split them differently, and that
fails too; a run of every part checks that each test ran exactly once.
A part that dies on a signal says in which test and where each thread was
(DOPEIPTV_SHARD_CRASH, conftest.py).
--junit DIR writes each part's junit file there, for tools/shard_times.py.
What follows -- goes to pytest.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import IO

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EACH = 4
MAX_PARTS = 999   # tests/shard.parse takes three digits


def job_parts(job: str, each: int) -> tuple[list[int], int]:
    """The parts job "k/J" runs with *each* parts at once, and how many
    parts the whole suite is split into."""
    m = re.fullmatch(r"\s*(\d{1,3})/(\d{1,3})\s*", job or "")
    if not m or not 1 <= int(m[1]) <= int(m[2]):
        raise ValueError(f"--job wants k/J with 1 <= k <= J, not {job!r}")
    if not 1 <= each <= 64:
        raise ValueError(f"--each wants 1 to 64 parts, not {each}")
    k, jobs = int(m[1]), int(m[2])
    total = jobs * each
    if total > MAX_PARTS:
        raise ValueError(f"{jobs} jobs of {each} parts is more than {MAX_PARTS} parts")
    first = (k - 1) * each + 1
    return list(range(first, first + each)), total


def judge(notes: list[dict], whole: bool) -> tuple[str | None, str]:
    """(what is wrong or None, a line saying what ran) from the parts'
    notes. Every part must have collected the same suite; a run of every
    part must keep each of its tests exactly once."""
    if not notes:
        return "no part said what it collected", ""
    digests = {n.get("digest") for n in notes}
    collected = notes[0].get("collected")
    kept = sum(int(n.get("kept") or 0) for n in notes)
    if len(digests) != 1 or None in digests:
        return ("the parts collected different suites, so each split them differently "
                "and a test may have run in none - did a file change while they ran?"), ""
    if whole and kept != collected:
        return f"the parts kept {kept} of {collected} tests, not each test once", ""
    if whole:
        return None, f"{collected} tests, each in one part"
    return None, f"{kept} of the suite's {collected} tests in these parts"


def _read_note(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _crash(folder: str, code: int) -> str:
    """What a part that died on a signal left behind; empty for any other."""
    if code >= 0:
        return ""
    try:
        with open(os.path.join(folder, "crash.txt"), encoding="utf-8", errors="replace") as f:
            said = f.read().strip()
    except OSError:
        said = ""
    return f"died on signal {-code}, {said or 'before its first test'}"


def _short_base() -> str:
    """Where the parts' folders go: /tmp where it can be written, the
    system's temporary folder otherwise (whatever TMPDIR says - it may be
    the long one that broke the sockets)."""
    if os.name == "posix" and os.path.isdir("/tmp") and os.access("/tmp", os.W_OK | os.X_OK):
        return "/tmp"
    return tempfile.gettempdir()


def _minutes(seconds: float) -> str:
    return f"{int(seconds // 60)}m{int(seconds % 60):02d}s"


def _last_line(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = [ln.strip() for ln in f.read().splitlines() if ln.strip()]
    except OSError:
        return ""
    return lines[-1] if lines else ""


def run(parts: list[int], total: int, pytest_args: list[str], junit: str | None) -> int:
    base = _short_base()
    github = os.environ.get("GITHUB_ACTIONS") == "true"
    if junit:
        os.makedirs(junit, exist_ok=True)
    started = time.monotonic()
    running: list[tuple[int, str, subprocess.Popen, IO[str]]] = []
    try:
        for part in parts:
            folder = tempfile.mkdtemp(prefix=f"p{part}-", dir=base)
            env = dict(os.environ, TMPDIR=folder, DOPEIPTV_SHARD=f"{part}/{total}",
                       DOPEIPTV_SHARD_NOTE=os.path.join(folder, "note.json"),
                       DOPEIPTV_SHARD_CRASH=os.path.join(folder, "crash.txt"))
            args = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *pytest_args]
            if junit:
                args.append(f"--junitxml={os.path.join(os.path.abspath(junit), f'part-{part}.xml')}")
            out = open(os.path.join(folder, "output.txt"), "w", encoding="utf-8")
            proc = subprocess.Popen(args, cwd=ROOT, env=env, stdout=out, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL)
            running.append((part, folder, proc, out))
        print(f"parts {parts[0]}-{parts[-1]} of {total}, {len(parts)} at once", flush=True)
        ended: list[tuple[int, str, int, float]] = []
        for part, folder, proc, log in running:
            code = proc.wait()
            log.close()
            ended.append((part, folder, code, time.monotonic() - started))
    except KeyboardInterrupt:
        for _part, _folder, proc, _out in running:
            if proc.poll() is None:
                proc.terminate()
        for _part, folder, _proc, _out in running:
            shutil.rmtree(folder, ignore_errors=True)
        return 130
    failed = [e for e in ended if e[2] != 0]
    notes = [_read_note(os.path.join(folder, "note.json")) for _p, folder, _c, _t in ended]
    wrong: str | None
    if None in notes:
        wrong, said = "a part did not say what it collected", ""
    else:
        wrong, said = judge([n for n in notes if n is not None], parts == list(range(1, total + 1)))
    for part, folder, code, _took in sorted(ended, key=lambda e: (e[2] != 0, e[0])):
        output = os.path.join(folder, "output.txt")
        head = f"part {part}/{total}: {'passed' if code == 0 else f'FAILED (exit {code})'} - {_last_line(output)}"
        fold = github and code == 0
        print(f"::group::{head}" if fold else f"===== {head}", flush=True)
        try:
            with open(output, encoding="utf-8", errors="replace") as f:
                sys.stdout.write(f.read())
        except OSError as e:
            print(f"(its output could not be read: {e})")
        crash = _crash(folder, code)
        if crash:
            print(f"\n{crash}", flush=True)
        if fold:
            print("::endgroup::")
        shutil.rmtree(folder, ignore_errors=True)
    print(f"{len(parts) - len(failed)} of {len(parts)} parts passed in "
          f"{_minutes(time.monotonic() - started)}" + (f" - {said}" if said else ""), flush=True)
    for part, _folder, code, _took in failed:
        print(f"part {part}/{total} failed (exit {code})")
    if wrong:
        print(f"{'::error::' if github else ''}{wrong}", flush=True)
    return 1 if failed or wrong else 0


def main(argv: list[str]) -> int:
    if "--" in argv:
        cut = argv.index("--")
        argv, pytest_args = argv[:cut], argv[cut + 1:]
    else:
        pytest_args = []
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--job", default="1/1", help="this job's number of all jobs, k/J (1/1)")
    p.add_argument("--each", type=int, default=EACH, help=f"parts at once in this job ({EACH})")
    p.add_argument("--junit", help="a folder for each part's junit file")
    a = p.parse_args(argv)
    try:
        parts, total = job_parts(a.job, a.each)
    except ValueError as e:
        p.error(str(e))
    return run(parts, total, pytest_args, a.junit)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
