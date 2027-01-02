"""The Docker image of server mode (packaging/docker/Dockerfile, release.yml's
docker jobs, docs/DOCKER.md): built of the official .deb, pinned, never
root, and pushed by one job alone."""
from __future__ import annotations

import os
import re
import subprocess
import sys

import pytest

from tests import workflows

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*parts: str) -> str:
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


def _job(workflow: str, name: str) -> str:
    """A job's own lines of a workflow: from `  name:` to the next job."""
    m = re.search(rf"^  {re.escape(name)}:\n(.*?)(?=^  [a-z0-9_-]+:\n|\Z)", workflow, re.M | re.S)
    assert m, f"no job {name}"
    return m.group(1)


def test_the_image_is_the_official_bundle_on_a_pinned_base():
    df = _read("packaging", "docker", "Dockerfile")
    base = re.search(r"^ARG BASE=(\S+)$", df, re.M)
    assert base and re.search(r"@sha256:[0-9a-f]{64}$", base.group(1)), "the base pinned by its digest"
    assert "FROM ${BASE}" in df
    assert "COPY bundle/opt/dopeiptv /opt/dopeiptv" in df
    assert not re.search(r"^\s*ADD\s", df, re.M), "nothing fetched by ADD"
    assert not re.search(r"curl|wget|pip install", df), "nothing downloaded into the image but Debian's packages"


def test_the_image_runs_server_mode_as_a_user_of_its_own():
    df = _read("packaging", "docker", "Dockerfile")
    users = re.findall(r"^USER\s+(\S+)", df, re.M)
    assert users and users[-1] not in ("root", "0", "0:0")
    assert re.search(r'^ENTRYPOINT \["/usr/bin/tini", "--", "/opt/dopeiptv/dopeiptv", "--server"\]$', df, re.M)
    assert "chmod 0700 /config /cache" in df, "the settings, every login in them, the container user's alone"
    for env in ("XDG_CONFIG_HOME=/config", "XDG_CACHE_HOME=/cache"):
        assert env in df


def test_only_the_publish_job_may_push_and_only_its_own_package():
    wf = workflows.read("release.yml")
    build = _job(wf, "docker")
    assert re.search(r"permissions:\n\s+contents: read", build)
    assert "packages:" not in build and "docker push" not in build and "docker login" not in build
    assert "needs: [linux-bundle, wireguard]" in build, "made of this run's own .deb"
    publish = _job(wf, "docker-publish")
    perms = re.search(r"permissions:\n((?:\s{6}\S.*\n)+)", publish)
    assert perms
    granted = {ln.split(":")[0].strip() for ln in perms.group(1).splitlines()}
    assert granted == {"contents", "packages", "id-token", "attestations"}
    assert "IMAGE: ghcr.io/slimture/dopeiptv" in publish
    assert "needs: [docker, checksums]" in publish
    assert ("startsWith(github.ref, 'refs/tags/') && needs.docker.result == 'success' "
            "&& needs.checksums.result == 'success'") in publish, "a release's image waits for the signed files"
    assert "actions/attest-build-provenance@" in publish, "every image's provenance signed"
    assert "inputs.replace_macos_dmg" in publish, "never on a run that only rebuilds the .dmg"


def test_a_test_build_may_hand_its_image_to_the_publish_job():
    nightly = workflows.read("nightly.yml")
    build = _job(nightly, "build")
    assert "packages: write" in build, "a called workflow gets no more than its caller grants"


def test_the_image_is_tried_before_it_is_handed_on():
    build = _job(workflows.read("release.yml"), "docker")
    for what in ("server: settings in a browser at", "docker stop", "State.ExitCode", "Traceback"):
        assert what in build, what


def test_the_recordings_go_to_the_volume_while_no_folder_is_chosen(tmp_path, monkeypatch):
    from PyQt6.QtCore import QSettings

    from dopeiptv.core import recording
    df = _read("packaging", "docker", "Dockerfile")
    assert "DOPEIPTV_RECORDINGS=/recordings" in df and 'VOLUME ["/config", "/cache", "/recordings"]' in df
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    rm = recording.RecordingManager(s)
    monkeypatch.setenv(recording.FOLDER_ENV, "/recordings")
    assert rm.directory() == "/recordings"
    for not_a_folder in ("recordings", ""):
        monkeypatch.setenv(recording.FOLDER_ENV, not_a_folder)
        assert rm.directory() == os.path.join(os.path.expanduser("~"), "Videos", "dopeIPTV")
    assert recording.env_folder({recording.FOLDER_ENV: "/rec\0x"}) == ""
    monkeypatch.setenv(recording.FOLDER_ENV, "/recordings")
    s.setValue("recordings_dir", str(tmp_path / "mine"))
    assert rm.directory() == str(tmp_path / "mine"), "the folder chosen wins"


_NO_UPDATE = r"""
import os, signal, sys, threading, time
def later():
    time.sleep(2.0)
    checks = ("dopeiptv.core.updates", "dopeiptv.core.selfupdate", "dopeiptv.core.winupdate",
              "dopeiptv.core.macupdate", "dopeiptv.core.usage_count", "dopeiptv.ui.mw_updates")
    found = sorted(m for m in checks if m in sys.modules)
    sys.stdout.write("LOADED %r\n" % found)
    sys.stdout.flush()
    os.kill(os.getpid(), signal.SIGTERM)
threading.Thread(target=later, daemon=True).start()
from dopeiptv.launcher import main
sys.argv = ["dopeiptv", "--server", "--port", "0", "--no-discovery"]
sys.exit(main())
"""


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM")
def test_the_server_offers_no_update_of_its_own(tmp_path):
    """A new image is the update: the server without a window has no update
    check at all - nothing of it is even loaded - so the image needs nothing
    to turn one off."""
    env = dict(os.environ, HOME=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path / "config"),
               XDG_CACHE_HOME=str(tmp_path / "cache"), QT_QPA_PLATFORM="offscreen")
    r = subprocess.run([sys.executable, "-c", _NO_UPDATE], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=60)
    assert "LOADED []" in r.stdout, r.stdout + r.stderr


def test_the_docs_say_how_to_run_it_safely():
    doc = _read("docs", "DOCKER.md")
    for what in ("--network host", "/config", "/cache", "/recordings", "never as root",
                 "Never forward the server's port from the internet", "gh attestation verify",
                 "pair code", "backup"):
        assert what in doc, what
