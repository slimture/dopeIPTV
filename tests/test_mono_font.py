"""Fixed-width text (reports, certificates, Nerd's boxes, the stream stats)
in the system's own fixed font, never a family named "monospace": that name
is fontconfig's, Linux's alone - asked for on macOS, Qt went through every
font's aliases first ("Populating font family aliases took 150 ms. Replace
uses of missing font family "Monospace" ...") and warned at every start
of such a window."""
from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent / "dopeiptv"
# The pages a browser shows have CSS's own generic family last.
BROWSER_PAGES = {"core/server_page.py", "core/phone_page.py"}
ASKED = re.compile(r"""QFont\(\s*["']monospace["']|font-family\s*:\s*monospace""", re.I)


def test_no_window_asks_for_a_family_named_monospace():
    found = []
    for path in ROOT.rglob("*.py"):
        rel = path.relative_to(ROOT).as_posix()
        if rel in BROWSER_PAGES:
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if ASKED.search(line):
                found.append(f"{rel}:{n}: {line.strip()}")
    assert not found, "\n".join(found)


def test_the_fixed_font_is_the_systems_own():
    from PyQt6.QtGui import QFont, QFontDatabase
    from PyQt6.QtWidgets import QApplication

    from dopeiptv.ui.widgets import mono_family, mono_font
    QApplication.instance() or QApplication([])
    font = mono_font()
    want = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    assert font.family() == want.family()
    assert font.styleHint() == QFont.StyleHint.TypeWriter
    assert mono_family() == "'" + want.family().replace("'", "") + "'"
