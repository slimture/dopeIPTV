"""Every input of a release build is one somebody looked at: the Intel Mac
build's mpv - conda-forge's package and the source its libmpv is built
from - at a version packaging/build-inputs.json lists with its tag's
commit, and no step that lets an unlisted tag through with a warning (an
outside review of 2.0.1). Read as text: CI installs no YAML parser."""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RELEASE = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
INPUTS = json.loads((ROOT / "packaging/build-inputs.json").read_text(encoding="utf-8"))


def test_no_release_input_is_let_through_unlisted():
    assert "--unknown-ok" not in RELEASE


def test_the_mac_builds_mpv_is_pinned_to_a_listed_tag():
    pins = re.findall(r"^\s+mpv=([0-9][0-9.]*) ffmpeg meson ninja pkg-config$", RELEASE, re.M)
    assert len(pins) == 1, pins
    tags = INPUTS["git"]["mpv"]["tags"]
    assert f"v{pins[0]}" in tags and re.fullmatch(r"[0-9a-f]{40}", tags[f"v{pins[0]}"])
    assert 'verify-git mpv "${RUNNER_TEMP}/mpv-src" --tag "v${MPV_VER}"\n' in RELEASE
