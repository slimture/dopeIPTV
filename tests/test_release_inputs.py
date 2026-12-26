"""Every input of a release build is one somebody looked at: the Intel Mac
build's mpv - conda-forge's package and the source its libmpv is built
from - at a version packaging/build-inputs.json lists with its tag's
commit, and no step that lets an unlisted tag through with a warning (an
outside review of 2.0.1). Read as text: CI installs no YAML parser."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from tests import workflows
import pytest

from tools import build_inputs

ROOT = Path(__file__).resolve().parent.parent
workflows.need(module=True)
RELEASE = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
INPUTS = json.loads((ROOT / "packaging/build-inputs.json").read_text(encoding="utf-8"))


def test_no_release_input_is_let_through_unlisted():
    assert "--unknown-ok" not in RELEASE


def test_the_mac_builds_mpv_is_pinned_to_a_listed_tag():
    pins = re.findall(r"^\s+mpv=([0-9][0-9.]*) ffmpeg meson ninja pkg-config$", RELEASE, re.M)
    assert len(pins) == 1, pins
    tags = INPUTS["git"]["mpv"]["tags"]
    assert f"v{pins[0]}" in tags and re.fullmatch(r"[0-9a-f]{40}", tags[f"v{pins[0]}"])
    assert 'build_inputs.py clone mpv "${RUNNER_TEMP}/mpv-src" --tag "v${MPV_VER}"\n' in RELEASE


def test_no_source_is_fetched_in_a_single_try():
    # One 403 from GitHub on a public repository dropped the Apple Silicon
    # .dmg from a nightly: a source is cloned through tools/build_inputs.py,
    # which tries again and checks the commit; what installs a tool loops.
    whisper = (ROOT / "packaging/whisper/build.sh").read_text(encoding="utf-8")
    for text in (RELEASE, whisper):
        assert not re.search(r"\bgit\b[^\n#]*\bclone\b", text)
    for tool in ("brew install create-dmg", "govulncheck@v1.10.0"):
        assert re.search(r"for try in 1 2 3 4; do\n[^\n]*" + re.escape(tool) + " && break\n", RELEASE), tool


def _origin(folder: Path) -> str:
    """A repository with one commit tagged v1; its commit."""
    def git(*args):
        return subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@t",
                               "-c", "commit.gpgsign=false", *args], check=True, capture_output=True,
                              text=True).stdout.strip()
    folder.mkdir()
    git("init", "-q")
    (folder / "f").write_text("x")
    git("add", "f")
    git("commit", "-qm", "one")
    git("tag", "v1")
    return git("rev-parse", "HEAD")


def test_a_clone_that_fails_is_tried_again_and_its_commit_checked(tmp_path, monkeypatch):
    commit = _origin(tmp_path / "ready")
    origin, tree = tmp_path / "origin", tmp_path / "tree"
    pins = {"git": {"x": {"url": str(origin), "tag": "v1", "commit": commit}}}
    waited = []

    def wait(secs):                       # the server is back during the second wait
        waited.append(secs)
        if len(waited) == 2:
            (tmp_path / "ready").rename(origin)
    monkeypatch.setattr(build_inputs.time, "sleep", wait)
    assert build_inputs.clone("x", str(tree), pins=pins, waits=(1, 2, 3)) == commit
    assert waited == [1, 2] and (tree / "f").read_text() == "x"
    # A tag that moved is refused at once, never tried again.
    pins["git"]["x"]["commit"] = "0" * 40
    with pytest.raises(build_inputs.Refused, match="the tag was moved"):
        build_inputs.clone("x", str(tree), pins=pins, waits=(1, 2, 3))
    assert waited == [1, 2]
    pins["git"]["x"]["url"] = str(tmp_path / "nowhere")
    with pytest.raises(build_inputs.Refused, match="in 3 tries"):
        build_inputs.clone("x", str(tree), pins=pins, waits=(1, 2))
    with pytest.raises(build_inputs.Refused, match="not in packaging"):
        build_inputs.clone("y", str(tree), pins=pins)


def test_a_clone_takes_the_submodules_only_when_asked(tmp_path, monkeypatch):
    commit = _origin(tmp_path / "origin")
    pins = {"git": {"x": {"url": str(tmp_path / "origin"), "tag": "v1", "commit": commit}}}
    ran, real = [], subprocess.run
    monkeypatch.setattr(build_inputs.subprocess, "run", lambda args, **kw: (ran.append(args), real(args, **kw))[1])
    for asked in (False, True):
        ran.clear()
        assert build_inputs.clone("x", str(tmp_path / "tree"), pins=pins, waits=(), submodules=asked) == commit
        assert ("--recurse-submodules" in ran[0]) is asked
