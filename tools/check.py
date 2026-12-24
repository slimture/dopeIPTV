#!/usr/bin/env python3
"""Every check before a push, in one command.

    .venv/bin/python tools/check.py             # lint, types, the suite twice at once
    .venv/bin/python tools/check.py --quick     # lint, types, the tests of what changed
    .venv/bin/python tools/check.py --runs 1    # the suite once

The suite runs with a home, settings and a runtime folder made for the run
and removed after it, no desktop's session bus and no screen, so nothing of
the person's own dopeIPTV is read or changed. Two runs at once have found
what one alone did not: tests that only pass on a computer with nothing else
to do. It does not start while the computer is busy (--wait 0: at once).

--quick picks tests by name: those of the changed files (tests/test_x.py for
x.py, and every test file that names the module), never a replacement for the
whole suite before a push. Exits 0 only when everything passed.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FOLDERS = {"HOME": "", "XDG_CONFIG_HOME": "config", "XDG_CACHE_HOME": "cache", "XDG_DATA_HOME": "data",
           "XDG_STATE_HOME": "state", "XDG_RUNTIME_DIR": "run"}


def tool(name: str) -> list[str]:
    """*name* as this Python has it, else the one on the PATH."""
    beside = os.path.join(os.path.dirname(sys.executable), name)
    return [beside] if os.path.exists(beside) else [name]


def environment(home: str) -> dict[str, str]:
    """A home of its own for one run of the suite, under *home*."""
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", DBUS_SESSION_BUS_ADDRESS="unix:path=/dev/null")
    for key in ("DISPLAY", "WAYLAND_DISPLAY"):
        env.pop(key, None)
    for key, part in FOLDERS.items():
        path = os.path.join(home, part) if part else home
        os.makedirs(path, mode=0o700, exist_ok=True)
        env[key] = path
    return env


def changed(base: str) -> list[str]:
    """The files that differ from *base*, committed or not."""
    said = subprocess.run(["git", "diff", "--name-only", base], cwd=ROOT, capture_output=True, text=True,
                          check=True).stdout.split("\n")
    new = subprocess.run(["git", "ls-files", "--others", "--exclude-standard"], cwd=ROOT, capture_output=True,
                         text=True, check=True).stdout.split("\n")
    return sorted({f for f in said + new if f and os.path.exists(os.path.join(ROOT, f))})


def tests_of(files: list[str], texts: dict[str, str]) -> list[str]:
    """The test files among *texts* (path -> its text) that go with *files*:
    themselves, and those that name a changed module."""
    out = {f for f in files if f in texts}
    names = [os.path.basename(f)[:-3] for f in files
             if f.startswith("dopeiptv/") and f.endswith(".py") and not f.endswith("__init__.py")]
    if names:
        word = re.compile(r"\b(?:" + "|".join(map(re.escape, names)) + r")\b")
        out |= {f for f, text in texts.items() if word.search(text)}
    return sorted(out)


def test_files() -> dict[str, str]:
    out = {}
    folder = os.path.join(ROOT, "tests")
    for name in sorted(os.listdir(folder)):
        if name.startswith("test_") and name.endswith(".py"):
            with open(os.path.join(folder, name), encoding="utf-8") as fh:
                out["tests/" + name] = fh.read()
    return out


def wait_for_quiet(most: float, cores: int) -> None:
    """Until fewer than two thirds of the processors are busy, *most* s."""
    if not most or not hasattr(os, "getloadavg"):
        return
    end = time.monotonic() + most
    told = False
    while os.getloadavg()[0] > cores * 2 / 3 and time.monotonic() < end:
        if not told:
            print("waiting for the computer to have room...", flush=True)
            told = True
        time.sleep(5)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--quick", action="store_true", help="only the tests of what changed")
    ap.add_argument("--base", default="origin/testing", help="what --quick compares with")
    ap.add_argument("--runs", type=int, default=2, choices=(1, 2, 3), help="the whole suite this many times at once")
    ap.add_argument("--each", type=int, default=0, help="parts per run (by default from the processors)")
    ap.add_argument("--wait", type=float, default=600, help="seconds to wait for a busy computer")
    args = ap.parse_args(argv)
    began = time.monotonic()
    failed = []
    checks = {"lint": tool("ruff") + ["check", "dopeiptv", "tests", "tools"], "types": tool("mypy")}
    running = {name: subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
               for name, cmd in checks.items()}
    for name, proc in running.items():
        said = proc.communicate()[0].strip()
        print(f"{name}: {said.splitlines()[-1] if said and not proc.returncode else said}", flush=True)
        if proc.returncode:
            failed.append(name)
    if failed:
        return 1                                          # the suite is minutes: first what takes seconds
    cores = os.cpu_count() or 4
    each = args.each or max(2, min(6, cores // (2 * args.runs)))
    commands = [[sys.executable, "tools/test_parts.py", "--each", str(each)]] * args.runs
    if args.quick:
        files = tests_of(changed(args.base), test_files())
        if not files:
            print("tests: nothing that changed has any")
            return 0
        print(f"tests: {len(files)} files", flush=True)
        parts = min(len(files), args.each or max(2, min(6, cores // 4)))
        commands = [[sys.executable, "-m", "pytest", "-q", *files[k::parts]] for k in range(parts)]
    wait_for_quiet(args.wait, cores)
    base = tempfile.mkdtemp(prefix="dopeiptv-check-")
    procs = []
    try:
        for n, command in enumerate(commands, 1):
            log = os.path.join(base, f"run{n}.log")
            with open(log, "w", encoding="utf-8") as fh:
                procs.append((n, log, subprocess.Popen(command, cwd=ROOT, env=environment(os.path.join(base, str(n))),
                                                       stdout=fh, stderr=subprocess.STDOUT)))
        for n, log, proc in procs:
            code = proc.wait()
            with open(log, encoding="utf-8", errors="replace") as fh:
                lines = fh.read().splitlines()
            shown = lines if code else lines[-1:]
            print(f"run {n}: " + "\n".join(shown[-400:]), flush=True)
            if code:
                failed.append(f"run {n}")
    finally:
        for _n, _log, proc in procs:
            if proc.poll() is None:
                proc.terminate()
                proc.wait()
        shutil.rmtree(base, ignore_errors=True)
    minutes = (time.monotonic() - began) / 60
    print(f"{'FAILED: ' + ', '.join(failed) if failed else 'everything passed'} ({minutes:.0f} min)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
