"""A package built late is put into a test build that is out already
(tools/nightly_add.py, nightly.yml's add-mac): only a list dopeIPTV's key
signed is ever signed again, and what is on the release always belongs
together."""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import os
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

from dopeiptv.core import ed25519
from tests import workflows

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("nightly_add", ROOT / "tools" / "nightly_add.py")
nightly_add = importlib.util.module_from_spec(spec)
spec.loader.exec_module(nightly_add)

SEED = bytes(range(32))
KEYS = (base64.b64encode(ed25519.public_key(SEED)).decode(),)
V = "2.1.0.634"
DMG = f"dopeIPTV-{V}-macOS-arm64.dmg"
SUM = "ab" * 32


def _list(*names: str) -> bytes:
    return "".join(f"{hashlib.sha256(n.encode()).hexdigest()}  {n}\n" for n in names).encode()


def _sig(data: bytes, seed: bytes = SEED) -> str:
    return base64.b64encode(ed25519.sign(seed, data)).decode() + "\n"


HAD = _list(f"dopeIPTV-{V}-x86_64.AppImage", f"dopeIPTV-{V}.flatpak", f"dopeiptv-{V}.tar.gz", f"dopeiptv_{V}_amd64.deb",
            "docker-x86_64.tar.gz")


def test_the_late_file_is_added_and_nothing_else_changes():
    out = nightly_add.add(HAD, _sig(HAD), V, DMG, SUM, KEYS)
    assert out == HAD + f"{SUM}  {DMG}\n".encode()


@pytest.mark.parametrize("data, sig, name, why", [
    (HAD, _sig(HAD, bytes(32)), DMG, "not signed"),                        # another's key
    (HAD + _list(f"dopeIPTV-{V}-x.AppImage"), _sig(HAD), DMG, "not signed"),   # changed on the release
    (HAD, "", DMG, "not signed"),
    (HAD, "not base64!", DMG, "not signed"),
    (HAD, _sig(HAD), f"dopeIPTV-{V}.flatpak", "already"),
    (HAD, _sig(HAD), "dopeIPTV-2.1.0.6341-macOS-arm64.dmg", "is not of"),
    (HAD, _sig(HAD), "dopeIPTV-12.1.0.634-macOS-arm64.dmg", "is not of"),
    (HAD, _sig(HAD), f"../dopeIPTV-{V}-macOS-arm64.dmg", "not a package"),
])
def test_a_list_or_a_file_that_is_not_this_builds_is_refused(data, sig, name, why):
    with pytest.raises(ValueError, match=why):
        nightly_add.add(data, sig, V, name, SUM, KEYS)


def test_an_older_builds_signed_list_is_refused():
    old = _list("dopeIPTV-2.1.0.633-x86_64.AppImage")
    with pytest.raises(ValueError, match="is not of"):
        nightly_add.add(old, _sig(old), V, DMG, SUM, KEYS)


NOTES = """## dopeIPTV 2.1.0.634 (test build)

Built from `testing`.

Not in this build (a step failed - see the run, https://example.org/1):
- macOS (Apple Silicon)
{more}
### Changes since v2.1.0

- macOS (Apple Silicon)
"""


def test_the_notes_no_longer_say_it_is_missing():
    alone = nightly_add.without(NOTES.format(more=""), "macOS (Apple Silicon)")
    assert "Not in this build" not in alone
    assert "Built from `testing`.\n\n### Changes since v2.1.0\n\n- macOS (Apple Silicon)\n" in alone
    two = nightly_add.without(NOTES.format(more="- Flatpak\n"), "macOS (Apple Silicon)")
    assert "https://example.org/1):\n- Flatpak\n\n### Changes" in two
    assert nightly_add.without(alone, "macOS (Apple Silicon)") == alone


GH = r"""#!/usr/bin/env bash
# GitHub, played by a folder: rel/ is what the release holds.
echo "$*" >> calls
case "$1 $2" in
  "release view") ls rel ;;
  "release download")
    dir="${@: -1}"
    cp rel/SHA256SUMS rel/SHA256SUMS.sig "$dir"/ ;;
  "release upload")
    shift 3
    for f in "$@"; do
      [ "$f" = --clobber ] && continue
      if [ -e cut ] && [[ "$f" == *.sig ]]; then rm cut "rel/SHA256SUMS.sig"; exit 1; fi
      cp "$f" rel/
    done ;;
esac
"""


@pytest.mark.skipif(not shutil.which("bash") or os.name == "nt", reason="Ubuntu workflow")
@pytest.mark.parametrize("cut", [False, True])
def test_the_list_and_its_signature_end_up_together(tmp_path, cut):
    job = workflows.read("nightly.yml").split("\n  add-mac:\n", 1)[1].split("\n  attest-mac:\n", 1)[0]
    step = job.split("- &add_file\n", 1)[1].split("      # Once more", 1)[0]
    assert "if: ${{ always() && steps.sign.outcome == 'success' }}" in step
    assert "      - *add_file\n" in job                       # again, for a run cut off in the middle
    script = textwrap.dedent(step.split("run: |\n", 1)[1])
    for d in ("rel", "add", "bin"):
        (tmp_path / d).mkdir()
    gh = tmp_path / "bin" / "gh"
    gh.write_text(GH)
    gh.chmod(0o755)
    (tmp_path / "bin" / "sleep").write_text("#!/bin/sh\n")
    (tmp_path / "bin" / "sleep").chmod(0o755)
    for n in ("SHA256SUMS", "SHA256SUMS.sig"):
        (tmp_path / "rel" / n).write_text("old " + n)
        (tmp_path / "add" / n).write_text("new " + n)
    (tmp_path / "add" / DMG).write_text("dmg")
    if cut:
        (tmp_path / "cut").touch()

    def run():
        return subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path, capture_output=True, text=True,
                              env={**os.environ, "V": V, "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}"})
    first = run()
    assert first.returncode == 0, first.stdout + first.stderr
    assert {f.name: f.read_text() for f in (tmp_path / "rel").iterdir()} == {
        DMG: "dmg", "SHA256SUMS": "new SHA256SUMS", "SHA256SUMS.sig": "new SHA256SUMS.sig"}
    calls = [c for c in (tmp_path / "calls").read_text().splitlines() if "upload" in c]
    assert DMG in calls[0] and "SHA256SUMS" not in calls[0], "the file before the list that names it"
    assert run().returncode == 0
    assert [c for c in (tmp_path / "calls").read_text().splitlines() if "upload" in c] == calls, "nothing sent twice"
