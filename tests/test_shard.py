"""CI's split of the suite (tests/shard.py, conftest.py, ci.yml)."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests import shard, workflows

ROOT = Path(__file__).resolve().parent.parent


def test_every_file_runs_in_exactly_one_part_and_the_parts_are_even():
    counts = {f"tests/test_{i:03d}.py": 1 + i % 7 for i in range(60)}
    times = {f"tests/test_{i:03d}.py": float(1 + (i * 37) % 23) for i in range(0, 60, 2)}
    owner = shard.assign(counts, times, 4)
    assert set(owner) == set(counts) and set(owner.values()) == {0, 1, 2, 3}
    assert owner == shard.assign(dict(reversed(list(counts.items()))), times, 4), "the same split everywhere"
    per_test = sum(times.values()) / sum(counts[f] for f in times)
    load = [0.0] * 4
    for f, part in owner.items():
        load[part] += times.get(f, per_test * counts[f])
    assert max(load) - min(load) <= max(times.values()), load


def test_a_slow_file_has_a_part_of_its_own():
    counts = {"tests/a.py": 1, "tests/b.py": 1, "tests/c.py": 1, "tests/d.py": 1}
    owner = shard.assign(counts, {"tests/a.py": 100.0, "tests/b.py": 1.0,
                                  "tests/c.py": 1.0, "tests/d.py": 1.0}, 2)
    assert owner["tests/a.py"] != owner["tests/b.py"] == owner["tests/c.py"] == owner["tests/d.py"]


@pytest.mark.parametrize("raw", ["0/4", "5/4", "1/0", "x", "1-4", "1/4/2", "-1/4"])
def test_a_wrong_part_stops_the_run(raw):
    with pytest.raises(ValueError):
        shard.parse(raw)


def test_parse_and_no_split():
    assert shard.parse("") is None and shard.parse("  ") is None
    assert shard.parse("2/4") == (2, 4) and shard.parse(" 4/4 ") == (4, 4)
    assert shard.file_of("tests/test_x.py::test_y[a::b]") == "tests/test_x.py"


def _parts_tool():
    spec = importlib.util.spec_from_file_location("test_parts", ROOT / "tools" / "test_parts.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_the_times_name_real_files():
    times = shard.load_times()
    assert times, "tests/shard_times.json is read"
    missing = [f for f in times if not (ROOT / f).is_file()]
    assert len(missing) <= len(times) // 10, f"shard_times.json is stale: {missing[:5]}"


def test_ci_runs_every_part():
    ci = workflows.read("ci.yml")
    tests_job = ci.split("\n  tests:\n", 1)[1].split("\n  lint-test:\n", 1)[0]
    jobs = re.search(r"job:\s*\[([^\]]*)\]", tests_job)
    assert jobs, "ci.yml's test jobs have a job matrix"
    numbers = [int(x) for x in jobs[1].split(",")]
    run = re.search(r'tools/test_parts\.py --job "\$JOB/(\d+)" --each (\d+)', tests_job)
    assert run and "JOB: ${{ matrix.job }}" in tests_job, "each job runs its parts"
    total, each = int(run[1]), int(run[2])
    assert numbers == list(range(1, total + 1)), "every job 1..J runs"
    tool = _parts_tool()
    every = [p for k in numbers for p in tool.job_parts(f"{k}/{total}", each)[0]]
    assert every == list(range(1, total * each + 1)), "every part runs, once"
    ahead = ci.split("\n  newer-python:\n", 1)[1].split("\n  audit:\n", 1)[0]
    assert "tools/test_parts.py --each" in ahead and "DOPEIPTV_SHARD" not in ahead, \
        "the look ahead runs the whole suite on each Python"


def test_a_job_runs_its_own_parts_of_all_the_jobs_parts():
    tool = _parts_tool()
    assert tool.job_parts("1/1", 4) == ([1, 2, 3, 4], 4)
    assert tool.job_parts("2/6", 4) == ([5, 6, 7, 8], 24)
    assert tool.job_parts(" 6/6 ", 4) == ([21, 22, 23, 24], 24)
    for job, each in [("0/6", 4), ("7/6", 4), ("2-6", 4), ("", 4), ("1/1", 0), ("1/1", 65),
                      ("999/999", 2)]:
        with pytest.raises(ValueError):
            tool.job_parts(job, each)
    _parts, total = tool.job_parts("1/249", 4)
    assert shard.parse(f"{total}/{total}") == (total, total), "the parts' number is one shard.parse takes"


def test_a_part_runs_in_a_short_folder_of_its_own(monkeypatch):
    tool = _parts_tool()
    monkeypatch.setenv("TMPDIR", "/" + "long-folder/" * 20)
    base = tool._short_base()
    assert len(base) < 40 and os.path.isdir(base)


def test_parts_that_saw_different_suites_or_missed_a_test_fail():
    tool = _parts_tool()
    same = [{"collected": 10, "kept": 4, "digest": "a"}, {"collected": 10, "kept": 6, "digest": "a"}]
    assert tool.judge(same, whole=True) == (None, "10 tests, each in one part")
    assert tool.judge(same[:1], whole=False) == (None, "4 of the suite's 10 tests in these parts")
    short = [dict(same[0]), dict(same[1], kept=5)]
    wrong, _ = tool.judge(short, whole=True)
    assert wrong and "9 of 10" in wrong
    apart = [dict(same[0]), dict(same[1], digest="b", collected=12)]
    wrong, _ = tool.judge(apart, whole=False)
    assert wrong and "different suites" in wrong
    assert tool.judge([], whole=True)[0]
    assert tool.judge([{"collected": 1, "kept": 1}], whole=True)[0], "a note without a digest says nothing"


def test_every_part_notes_what_it_collected(tmp_path):
    """conftest.py's own hook, run in a pytest of its own on a small suite:
    two parts, each noting what it collected and kept."""
    (tmp_path / "test_a.py").write_text("def test_one():\n    pass\n\n\ndef test_two():\n    pass\n")
    (tmp_path / "test_b.py").write_text("def test_three():\n    pass\n")
    (tmp_path / "conftest.py").write_text("from tests.conftest import pytest_collection_modifyitems  # noqa: F401\n")
    notes = []
    for k in (1, 2):
        note = tmp_path / f"note{k}.json"
        env = dict(os.environ, DOPEIPTV_SHARD=f"{k}/2", DOPEIPTV_SHARD_NOTE=str(note),
                   PYTHONPATH=str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""), QT_QPA_PLATFORM="offscreen")
        done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                               "test_a.py", "test_b.py"],
                              cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
        assert done.returncode == 0, done.stdout + done.stderr
        notes.append(json.loads(note.read_text(encoding="utf-8")))
    assert sorted(n["kept"] for n in notes) == [1, 2], notes
    assert _parts_tool().judge(notes, whole=True) == (None, "3 tests, each in one part"), notes


def test_a_part_that_dies_says_in_which_test_and_where(tmp_path):
    """Though a test before it pointed faulthandler somewhere else, as the
    app's own start does."""
    shutil.copy(os.path.join(ROOT, "tests", "conftest.py"), tmp_path / "conftest.py")
    (tmp_path / "test_a.py").write_text(
        "import faulthandler, os\n\n\ndef test_first(tmp_path):\n"
        "    faulthandler.enable(file=open(tmp_path / 'own.txt', 'w'))\n\n\n"
        "def test_dies():\n    os.abort()\n")
    env = dict(os.environ, DOPEIPTV_SHARD="", DOPEIPTV_SHARD_CRASH=str(tmp_path / "crash.txt"),
               PYTHONPATH=os.pathsep.join((str(ROOT), os.environ.get("PYTHONPATH", ""))))
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(tmp_path)],
                          cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
    tool = _parts_tool()
    if os.name == "posix":
        assert done.returncode < 0
        said = tool._crash(str(tmp_path), done.returncode)
        assert "test_a.py::test_dies" in said and "in test_dies" in said, said
    assert tool._crash(str(tmp_path), 1) == "" and "before its first test" in tool._crash(str(tmp_path / "no"), -6)
