"""packaging/build-inputs.json: what a build downloads, each by its SHA-256."""
from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PINS = json.loads((ROOT / "packaging" / "build-inputs.json").read_text(encoding="utf-8"))


def _own_player():
    spec = importlib.util.spec_from_file_location("own_player_tool", ROOT / "packaging" / "own_player.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_every_input_has_its_hash_and_an_https_source():
    for name, entry in PINS["inputs"].items():
        assert re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]), name
        assert entry["sources"] and all(s["url"].startswith("https://") for s in entry["sources"]), name


def test_the_rust_each_build_takes_is_listed_and_nothing_more(monkeypatch):
    # The player job's matrix (release.yml): which computer builds which.
    tool = _own_player()
    used = set()
    for own, names in (("linux-x86_64", ["linux-x86_64"]), ("linux-aarch64", ["linux-aarch64"]),
                       ("linux-x86_64", ["windows-x64", "windows-arm64"]),
                       ("macos-x86_64", ["macos-arm64", "macos-x86_64"]),
                       # run.sh, on a Mac without Rust of its own.
                       ("macos-arm64", ["macos-arm64"])):
        monkeypatch.setattr(tool, "this_target", lambda own=own: own)
        used |= set(tool.rust_parts(names))
    rust = {n for n in PINS["inputs"] if n.startswith(("rust", "cargo-"))}
    assert used == rust
    assert all(f"-{tool.RUST}-" in s["url"] for n in rust for s in PINS["inputs"][n]["sources"])
