"""The Docker image of server mode (packaging/docker/Dockerfile, release.yml's
docker jobs, docs/DOCKER.md): built of the official .deb, pinned, never
root, and pushed by one job alone."""
from __future__ import annotations

import os
import re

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
    wf = _read(".github", "workflows", "release.yml")
    build = _job(wf, "docker")
    assert re.search(r"permissions:\n\s+contents: read", build)
    assert "packages:" not in build and "docker push" not in build and "docker login" not in build
    assert "needs: linux-bundle" in build, "made of this run's own .deb"
    publish = _job(wf, "docker-publish")
    perms = re.search(r"permissions:\n((?:\s{6}\S.*\n)+)", publish)
    assert perms
    granted = {ln.split(":")[0].strip() for ln in perms.group(1).splitlines()}
    assert granted == {"contents", "packages", "id-token", "attestations"}
    assert "IMAGE: ghcr.io/slimture/dopeiptv" in publish
    assert "needs: docker" in publish
    assert "actions/attest-build-provenance@" in publish, "every image's provenance signed"
    assert "inputs.replace_macos_dmg" in publish, "never on a run that only rebuilds the .dmg"


def test_a_test_build_may_hand_its_image_to_the_publish_job():
    nightly = _read(".github", "workflows", "nightly.yml")
    build = _job(nightly, "build")
    assert "packages: write" in build, "a called workflow gets no more than its caller grants"


def test_the_image_is_tried_before_it_is_handed_on():
    build = _job(_read(".github", "workflows", "release.yml"), "docker")
    for what in ("server: settings in a browser at", "docker stop", "State.ExitCode", "Traceback"):
        assert what in build, what


def test_the_docs_say_how_to_run_it_safely():
    doc = _read("docs", "DOCKER.md")
    for what in ("--network host", "/config", "/cache", "/recordings", "never as root",
                 "Never forward the server's port from the internet", "gh attestation verify",
                 "pair code", "backup"):
        assert what in doc, what
