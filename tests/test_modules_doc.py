"""docs/MODULES.md has a row for every module, and AGENTS.md stays short.

AGENTS.md is loaded whole by every AI session; with the module table in it, it
had grown to 800 kB before a line of code was read.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AGENTS_MAX = 40_000


def _rows() -> list[str]:
    text = (ROOT / "docs" / "MODULES.md").read_text(encoding="utf-8")
    named: list[str] = []
    for line in text.splitlines():
        if line.startswith("| `"):
            named += re.findall(r"`([\w/.]+\.py)`", line.split(" | ")[0])
    return named


def test_every_module_has_one_row_and_no_row_is_left_behind():
    package = ROOT / "dopeiptv"
    # What a build writes, never in git (.gitignore), is no module.
    made = {"_tmdb_key.py", "_opensubtitles_key.py", "_simkl_key.py"}
    modules = {p.relative_to(package).as_posix() for p in package.rglob("*.py")
               if p.name != "__init__.py"} - made
    rows = _rows()
    assert sorted(modules - set(rows)) == [], "a module without its row in docs/MODULES.md"
    assert sorted(set(rows) - modules) == [], "a row of a module that is gone"
    assert len(rows) == len(set(rows)), "a module with two rows"


def test_agents_md_stays_short_enough_to_load_every_time():
    size = (ROOT / "AGENTS.md").stat().st_size
    assert size <= AGENTS_MAX, f"AGENTS.md is {size} bytes: what one module does goes in docs/MODULES.md"
