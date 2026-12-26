"""The app's own player's library (dopeiptv/core/host_libs.py): named before
anything of the app that plays or records loads."""
from __future__ import annotations

from pathlib import Path


def test_the_start_names_it_before_the_app_loads():
    src = (Path(__file__).resolve().parent.parent / "dopeiptv.py").read_text(encoding="utf-8")
    at = src.index("\nown_library()")
    assert src.index("maybe_preload_allocator()") < at < src.index("from dopeiptv.headless import") \
        < src.index("from dopeiptv.app import main")
