"""The nightly workflow builds with the release workflow and publishes a
pre-release the app recognises - and a release is not changed by it. Read
as text: CI installs no YAML parser."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

from dopeiptv.core.updates import NIGHTLY_PREFIX
from tests import workflows

ROOT = Path(__file__).resolve().parent.parent
workflows.need(module=True)
RELEASE = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
NIGHTLY = (ROOT / ".github/workflows/nightly.yml").read_text(encoding="utf-8")


def test_the_release_workflow_can_be_called_with_a_nightly_version():
    assert "workflow_call:" in RELEASE and "nightly_version:" in RELEASE
    # Every job stamps it right after checkout (the action by its commit,
    # its token not left in the clone), and only for a nightly.
    checkouts = re.findall(r"      - uses: (actions/checkout@[0-9a-f]{40}   # v[\d.]+)\n", RELEASE)
    assert len(set(checkouts)) == 1
    # Between the two, the yt-dlp release the ytdlp-pin job named.
    pin = re.search(r"      - name: The yt-dlp release this build names \(the ytdlp-pin job\)\n"
                    r"        uses: actions/download-artifact@[0-9a-f]{40}   # v[\d.]+\n"
                    r"        with:\n          name: ytdlp-pin\n          path: dopeiptv/core\n", RELEASE)
    assert pin is not None
    stamp = (f"      - uses: {checkouts[0]}\n"
             "        with:\n"
             "          persist-credentials: false\n"
             + pin.group(0) +
             "      - name: Nightly version\n"
             "        if: ${{ inputs.nightly_version }}\n")
    assert RELEASE.count(stamp) == 5
    # The other eight checkouts are the publish job's, the checksums job's,
    # the ytdlp-pin job's, the wireguard and player jobs' (no version in
    # what they build), the audit's, the Docker image's and the Snap's, which build
    # from the .deb another job made.
    assert RELEASE.count("uses: actions/checkout@") == len(checkouts) == 13


def test_a_release_still_attaches_only_on_a_tag():
    attaches = RELEASE.count("- name: Attach to release")
    guarded = RELEASE.count("- name: Attach to release\n"
                            "        if: startsWith(github.ref, 'refs/tags/')")
    assert attaches == guarded == 1
    assert "- name: Attach to release" in _jobs(RELEASE)["publish"]


def test_no_job_that_builds_may_write_to_the_release():
    """The build jobs build, install their tools and start the app with
    read rights alone and hand their files on; the publish job - which runs
    nothing of theirs - attaches them, and the checksums job signs (an
    outside review of 1.7.1)."""
    jobs = _jobs(RELEASE)
    writers = sorted(name for name, body in jobs.items() if "contents: write" in body)
    assert writers == ["checksums", "publish"], writers
    for build in ("python-dist", "linux-bundle", "macos-dmg", "windows-zip", "flatpak"):
        assert "contents: read" in jobs[build], build
        assert "action-gh-release" not in jobs[build] and "gh release" not in jobs[build], build
    publish = jobs["publish"]
    assert "needs: [python-dist, linux-bundle, macos-dmg, windows-zip, flatpak]" in publish
    for ran in ("pip install", "npm ", "python -m", "apt-get", "make "):
        assert ran not in publish, ran
    assert "persist-credentials: false" in publish
    # Nightly must use the same tested handoffs, including the portable
    # zip paired with its installer, rather than zip another folder later.
    for job, artifact in [("windows-zip", "release-windows-"), ("flatpak", "release-flatpak")]:
        handoff = jobs[job].split("- name: Tested packages for the release or nightly", 1)[1]
        assert "inputs.nightly_version != ''" in handoff.split("uses:", 1)[0]
        assert "name: " + artifact in handoff
    assert "needs: [publish, audit, " in jobs["checksums"]
    assert "needs.publish.result == 'success'" in jobs["checksums"]


def test_nightly_publishes_a_pre_release_the_app_reads():
    assert "uses: ./.github/workflows/release.yml" in NIGHTLY
    assert "secrets: inherit" in NIGHTLY
    assert f'gh release create "{NIGHTLY_PREFIX}${{V}}"' in NIGHTLY
    assert "--prerelease" in NIGHTLY and "--latest=false" in NIGHTLY
    # Built from testing: on its pushes, or by hand while work lands often.
    assert "branches: [testing]" in NIGHTLY or "workflow_dispatch:" in NIGHTLY
    # Never a v-tag: release.yml runs on those.
    assert not NIGHTLY_PREFIX.startswith("v")


def test_nightly_never_mixes_attempts_or_replaces_an_existing_release():
    jobs = _jobs(NIGHTLY)
    # Failed jobs can be retried alone, reusing a successful version job.
    for name in ("build", "publish", "attest"):
        assert "github.run_attempt == '1'" in jobs[name].split("runs-on:")[0]
    for name in ("docker-publish", "snap-store"):
        assert "github.run_attempt == '1'" in _jobs(RELEASE)[name].split("runs-on:")[0]
    assert "github.run_attempt == '1'" in NIGHTLY.split("\njobs:")[0]
    # The late Apple Silicon .dmg's job alone adds to a build that is out:
    # that file, the list signed with it on, and the notes.
    for name, body in jobs.items():
        if name != "add-mac":
            assert "gh release upload" not in body and "--clobber" not in body and "gh release edit" not in body, name
    for name in ("late-mac", "add-mac", "attest-mac"):
        assert "github.run_attempt == '1'" in jobs[name].split("runs-on:")[0].split("uses:")[0]
    assert "needs.publish.result == 'success'" in jobs["attest"]
    assert 'gh api --method POST "repos/$GITHUB_REPOSITORY/git/refs"' in jobs["publish"]
    assert "--verify-tag" in jobs["publish"]


@pytest.mark.skipif(not shutil.which("bash") or os.name == "nt", reason="Ubuntu workflow")
def test_nightly_preflight_requires_a_fresh_number_and_a_successful_lookup(tmp_path):
    block = _jobs(NIGHTLY)["version"].split("run: |", 1)[1]
    script = textwrap.dedent(block)
    (tmp_path / "dopeiptv").mkdir()
    # The code's number is raised before its release: never the build's.
    (tmp_path / "dopeiptv/__init__.py").write_text('__version__ = "2.0.3"\n')
    env = dict(os.environ, GITHUB_REF="refs/heads/testing", GITHUB_RUN_NUMBER="567",
               GITHUB_OUTPUT="outputs", GITHUB_REPOSITORY="owner/repo", GITHUB_SHA="abcdef0")

    def preflight(attempt, lookup, latest="echo 2.0.2"):
        # A shell function stands in for gh, so no repository is contacted.
        gh = 'gh() { case "$2" in */releases/latest) ' + latest + ";; *) " + lookup + ";; esac; }\n"
        return subprocess.run(["bash", "-e", "-c", gh + script],
                              env=dict(env, GITHUB_RUN_ATTEMPT=attempt), cwd=tmp_path,
                              capture_output=True).returncode

    assert preflight("2", "true") != 0
    assert preflight("1", "exit 1") != 0
    assert preflight("1", "echo refs/tags/nightly-2.0.2.567") != 0
    for latest in ("exit 1", "echo", "echo null", "echo 2.0.2.566"):
        assert preflight("1", "true", latest) != 0, latest
    assert not (tmp_path / "outputs").exists()
    assert preflight("1", "echo refs/tags/nightly-2.0.2.5670") == 0
    assert (tmp_path / "outputs").read_text().strip() == "version=2.0.2.567"


@pytest.mark.skipif(not shutil.which("bash") or os.name == "nt", reason="Ubuntu workflow")
def test_nightly_gathers_only_this_versions_packages_from_their_own_jobs(tmp_path):
    # Exercise the actual shell on fake artifacts. The builder's raw Flatpak
    # and the loose Windows folder did not pass through the paired handoff.
    version = "2.0.2.567"
    prefix = "dopeIPTV-" + version
    image = prefix + "-x86_64.AppImage"
    deb = f"dopeiptv_{version}_amd64.deb"
    dmg = prefix + "-macOS-x86_64.dmg"
    portable = prefix + "-windows-x64.zip"
    installer = prefix + "-windows-x64-setup.exe"
    wheel = f"dopeiptv-{version}-py3-none-manylinux_2_35_x86_64.whl"
    mac_wheel = f"dopeiptv-{version}-py3-none-macosx_14_0_arm64.whl"
    source = f"dopeiptv-{version}.tar.gz"
    bundle = prefix + ".flatpak"

    def put(job, name, data):
        folder = tmp_path / "artifacts" / job
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(data)

    def gather():
        block = NIGHTLY.split("- name: Gather the packages", 1)[1].split("      - name:", 1)[0]
        script = textwrap.dedent(block.split("run: |", 1)[1])
        return subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path, capture_output=True,
                              env={**os.environ, "GITHUB_OUTPUT": "outputs", "V": version})

    for job, files in [("linux-bundle-x86_64", (image, deb)), ("macos-dmg-x86_64", (dmg,)),
                       ("python-dist", (wheel, mac_wheel, source)), ("release-flatpak", ("dopeIPTV.flatpak",)),
                       ("release-windows-x64", (portable, installer)),
                       ("docker-x86_64", ("docker-x86_64.tar.gz",))]:
        for name in files:
            put(job, name, b"current")
    put("dopeIPTV-windows-x64", "dopeiptv.exe", b"loose")
    put("dopeIPTV-windows-setup-x64", installer, b"old")
    put("dopeIPTV-x86_64.flatpak", "dopeIPTV.flatpak", b"untested")
    put("other", dmg, b"wrong job")
    put("other", "dopeIPTV-2.0.2.566-aarch64.AppImage", b"old")
    result = gather()
    assert result.returncode == 0, result.stderr
    out = tmp_path / "out"
    assert {f.name for f in out.iterdir()} == {
        image, deb, dmg, portable, installer, bundle, wheel, mac_wheel, source, "docker-x86_64.tar.gz"}
    assert all(f.read_bytes() == b"current" for f in out.iterdir())
    assert "publish=true" in (tmp_path / "outputs").read_text()
    assert "AppImage (aarch64)" in (tmp_path / "missing.txt").read_text()

    # An ARM-only batch must not publish, even with an unrelated x86 image.
    out.rename(tmp_path / "full")
    (tmp_path / "artifacts" / "linux-bundle-x86_64").rename(tmp_path / "unused")
    put("linux-bundle-aarch64", prefix + "-aarch64.AppImage", b"arm")
    put("linux-bundle-aarch64", f"dopeiptv_{version}_arm64.deb", b"arm")
    put("other", image, b"wrong")
    assert gather().returncode == 0
    assert (tmp_path / "outputs").read_text().endswith("publish=false\n")
    assert (out / (prefix + "-aarch64.AppImage")).read_bytes() == b"arm"

    # Reject an incomplete pair, even with a separate installer available.
    out.rename(tmp_path / "previous")
    (tmp_path / "artifacts" / "release-windows-x64" / installer).unlink()
    assert gather().returncode != 0


def test_a_test_build_publishes_what_built_and_a_release_fails_loud():
    # Every job of release.yml may fail without failing a test build (a
    # download that times out sends no failure mail) - never a release.
    expr = "(inputs.nightly_version || '') != ''"
    # With the Docker image's, the Snap's and its upload's, the Mac's
    # second go and its six late ones.
    assert RELEASE.count(f"continue-on-error: ${{{{ {expr} }}}}") == 14
    assert f"continue-on-error: ${{{{ matrix.experimental || {expr} }}}}" \
        in RELEASE
    # What did not build is named in the notes; no AppImage, no nightly.
    assert "missing.txt" in NIGHTLY and "Not in this build" in NIGHTLY
    # Gather's publish guard on the signed checksums, the notes, the
    # pre-release and keeping the newest three.
    assert NIGHTLY.count("if: steps.gather.outputs.publish == 'true'") == 4


def test_a_release_fails_loud_when_its_flatpak_does_not_build_or_start():
    # #36: the leg was allowed to fail, and every start of 1.5.0 to 1.6.5
    # crashed. Only a test build may go on without it.
    job = RELEASE.split("\n  flatpak:\n", 1)[1].split("\n  # ----", 1)[0]
    assert "continue-on-error: ${{ (inputs.nightly_version || '') != '' }}" in job
    assert "continue-on-error: true\n    container:" not in job
    # The SDK installed over the image's own copy on a filesystem that can.
    assert "volumes:\n        - /var/lib/flatpak" in job
    # Installed, then run in the runtime the users get: the self-check and
    # a start on a virtual screen, both failing the job.
    smoke = job.split("Smoke test - install the Flatpak", 1)[1]
    assert '"$APP" --self-check' in smoke
    assert 'flatpak run "$APP" >/tmp/flatpak-start.log' in smoke
    assert "did not keep running for 15 s" in smoke and "exit 1" in smoke


def test_a_macos_rebuild_replaces_only_the_dmg_of_the_same_app():
    # workflow_dispatch with replace_macos_dmg: the other jobs stay out, the
    # app's code must be the tag's, and only a signed .dmg of the tag's
    # version replaces the one on the release.
    assert RELEASE.count("replace_macos_dmg:") == 2
    skip = "    if: ${{ (inputs.replace_macos_dmg || '') == '' }}\n"
    # The Linux and Windows packages also run whatever became of the
    # wireguard job (built without WireGuard when it failed), and the wheels
    # whichever players were built.
    after_wg = ("    if: ${{ !cancelled() && needs.ytdlp-pin.result == 'success' && "
                "(inputs.replace_macos_dmg || '') == '' }}\n")
    assert RELEASE.count(skip) == 1 and RELEASE.count(after_wg) == 3
    for job in ("docker", "snap", "docker-publish", "snap-store"):
        assert not _runs(job, replace="v1.2.3"), job
    assert 'git diff --quiet "$TAG" HEAD -- dopeiptv requirements.txt' in RELEASE
    # The .dmg checked in its own job, put on the release by the publish
    # job alone once the macOS job passed, and the checksum list signed
    # again after it (checksums job).
    jobs = _jobs(RELEASE)
    assert 'if [ "$TAG" != "v${V}" ]; then' in jobs["macos-dmg"]
    check = jobs["macos-dmg"].index("- name: A replacement is the release's own version, signed")
    assert check < jobs["macos-dmg"].index("name: macos-dmg-${{ matrix.arch }}")
    assert 'gh release upload "$REPLACE" release/*.dmg --clobber' in jobs["publish"]
    assert 'if [ "$MACOS" != success ]; then' in jobs["publish"]
    assert RELEASE.count('gh release upload "$TAG"') == 1


def test_a_test_build_lists_its_changes_since_the_newest_release():
    # A release's tag sits on main's merge commit, which testing never
    # holds: git describe on testing found v1.6.4 long after 1.6.9 was out,
    # and every test build listed sixty changes from months before.
    notes = NIGHTLY[NIGHTLY.index("- name: Notes"):]
    notes = notes[:notes.index("\n      - name:", 1) if "\n      - name:" in notes[1:] else len(notes)]
    assert "$(git describe" not in notes
    assert "git tag --list 'v[0-9]*' --sort=-v:refname | head -n 1" in notes
    assert "${LAST:+$LAST..HEAD}" in notes


def test_three_test_builds_are_kept():
    # The newest release stays near the top of the releases page.
    assert "- name: Keep the newest three" in NIGHTLY
    assert "| sort_by(.createdAt) | reverse | .[3:] | .[].tagName'" in NIGHTLY


def _jobs(text: str) -> dict[str, str]:
    """A workflow's jobs, each its block of lines (read as text: no YAML
    library in CI's installs)."""
    body = text[text.index("\njobs:\n") + 7:]
    out: dict[str, str] = {}
    name = None
    for line in body.splitlines():
        if line.startswith("  ") and not line.startswith("   ") and line.rstrip().endswith(":") \
                and not line.lstrip().startswith("#"):
            name = line.strip()[:-1]
            out[name] = ""
        elif name is not None:
            out[name] += line + "\n"
    return out


BUILDS = ("python-dist", "linux-bundle", "macos-dmg", "windows-zip", "flatpak")


def _runs(job: str, failed: tuple[str, ...] = (), nightly: str = "", replace: str = "",
          ref: str = "refs/tags/v1.2.3", handed: str | None = None, late: str = "",
          skipped: tuple[str, ...] = (), gave: str = "") -> bool:
    """Whether *job* of release.yml runs once *failed* did not succeed and
    the rest did: its own if:, read as GitHub reads it - without a status
    function in it a job is skipped when anything before it, however far,
    did not succeed. *handed*: what the macOS job says it handed on, else
    as it ended. *late*: late_macos_dmg; *skipped*: jobs that did not run;
    *gave*: the late job that handed the file on."""
    jobs = _jobs(RELEASE)

    def needs(name: str) -> list[str]:
        m = re.search(r"^    needs: (.+)$", jobs[name], re.M)
        return re.findall(r"[\w-]+", m.group(1)) if m else []

    def before(name: str) -> set[str]:
        return {n for d in needs(name) for n in {d, *before(d)}}
    ends = {n: "failure" if n in failed else "skipped" if n in skipped else "success" for n in jobs}
    head = jobs[job].split("    runs-on:", 1)[0].split("    permissions:", 1)[0]
    asks = re.search(r"^    if: (?:>-)?\s*\$\{\{(.+?)\}\}$", head, re.M | re.S)
    said = asks.group(1) if asks else "True"
    named = set(re.findall(r"needs\.([\w-]+)", said))
    assert named <= set(needs(job)), named        # another job's result reads as empty
    if "cancelled()" not in said and any(ends[n] != "success" for n in before(job)):
        return False
    if handed is None:
        handed = "" if "macos-dmg" in failed else "yes"
    said = said.replace("needs.macos-dmg.outputs.handed_arm64", "handed")
    said = re.sub(r"needs\.(macos-late-\d)\.outputs\.handed_arm64", r"('yes' if gave == '\1' else '')", said)
    for was, now in ((r"needs\.([\w-]+)\.result", r"ends['\1']"), (r"startsWith\((.+?), ('.+?')\)", r"\1.startswith(\2)"),
                     (r"inputs\.nightly_version", "nightly"), (r"inputs\.replace_macos_dmg", "replace"),
                     (r"inputs\.late_macos_dmg", "late"),
                     (r"github\.ref", "ref"), (r"github\.run_attempt", "'1'"),
                     (r"github\.event_name", "'push'"),
                     (r"!cancelled\(\)", "True"), ("&&", " and "), (r"\|\|", " or "), (r"\s+", " ")):
        said = re.sub(was, now, said)
    return bool(eval(said.strip(), {}, {"ends": ends, "handed": handed, "nightly": nightly, "replace": replace,
                                           "ref": ref, "late": late, "gave": gave}))


def test_a_test_build_without_wireguard_still_has_its_docker_image_and_snap():
    # The packages are built without WireGuard when its job failed, and the
    # image and the snap are made of them: both were skipped, because a job
    # with no status function in its if: needs everything before it.
    testing = {"nightly": "1.2.3.45", "ref": "refs/heads/testing"}
    for job in ("docker", "docker-publish", "snap", "snap-store"):
        assert _runs(job, **testing), job
        assert _runs(job, ("wireguard",), **testing), job
    for job in ("docker", "snap"):
        assert not _runs(job, ("linux-bundle",), **testing), job


def test_a_nightlys_apple_silicon_dmg_gets_a_second_go():
    # Eight of nine failed test builds failed on that job alone, most often
    # because GitHub had no free Mac within 15 minutes.
    testing = {"nightly": "1.2.3.45", "ref": "refs/heads/testing"}
    assert _runs("macos-dmg-again", ("macos-dmg",), **testing)
    assert _runs("macos-dmg-again", ("macos-dmg", "wireguard"), **testing)
    # A test build's job that failed may read as a success: the file tells.
    assert _runs("macos-dmg-again", handed="", **testing)
    assert not _runs("macos-dmg-again", **testing)
    assert not _runs("macos-dmg-again", ("macos-dmg",))                # never a release's
    assert not _runs("macos-dmg-again", ("macos-dmg",), replace="v1.2.3")
    jobs = _jobs(RELEASE)
    mac = jobs["macos-dmg"]
    # Said only after the upload, by the leg itself.
    assert mac.index("name: macos-dmg-${{ matrix.arch }}") < mac.index("id: handed\n")
    assert 'echo "handed_${{ matrix.arch }}=yes" >> "$GITHUB_OUTPUT"' in mac
    assert "handed_arm64: ${{ steps.handed.outputs.handed_arm64 }}" in mac
    # The Apple Silicon leg's own entry, and what the leg's name means.
    assert re.search(r"- &macos_arm64\n\s+runner: macos-15\n\s+arch: arm64\n", mac)
    assert "- *macos_arm64\n" in jobs["macos-dmg-again"]
    # Nothing else in release.yml waits for it.
    assert not any("macos-dmg-again" in b.split("    steps:")[0] for n, b in jobs.items() if n != "macos-dmg-again")


LATE = tuple(f"macos-late-{n}" for n in range(1, 7))


def test_the_late_tries_run_alone_and_only_for_a_test_build():
    # Half the test builds after 29 December had no Apple Silicon .dmg: no
    # free Mac in two goes of 15 minutes. The rest is out by then, so the
    # tries after it hold nothing up - and build, publish and sign nothing
    # else a second time.
    testing = {"nightly": "1.2.3.45", "ref": "refs/heads/testing"}
    jobs = _jobs(RELEASE)
    ran: list[str] = []
    for job in jobs:                                    # in their order: each after what it needs
        if _runs(job, late="yes", skipped=tuple(n for n in jobs if n not in ran), **testing):
            ran.append(job)
    assert tuple(ran) == LATE
    for job in LATE:
        assert not _runs(job), job                      # never a release's
        assert not _runs(job, late="yes"), job
        assert not _runs(job, **testing), job           # nor a test build's first call
        assert not _runs(job, replace="v1.2.3", ref="refs/heads/main"), job
    # A go that found no Mac leads to the next; the one that did ends them.
    for n, job in enumerate(LATE):
        assert _runs(job, LATE[:n], late="yes", **testing), job
        for gave in LATE[:n]:
            assert not _runs(job, late="yes", gave=gave, **testing), (job, gave)
    # As before without it: every job of a release that ran still does.
    for job in ("ytdlp-pin", "wireguard", "player", "audit", *BUILDS, "docker", "docker-publish", "snap",
                "snap-store", "publish", "checksums", "attest"):
        assert _runs(job), job


def test_the_late_dmg_is_the_very_same_build_and_added_by_a_job_of_its_own():
    jobs, nightly = _jobs(RELEASE), _jobs(NIGHTLY)
    for job in LATE:
        body = jobs[job]
        assert "    steps: *macos_steps\n" in body and "- *macos_arm64\n" in body
        assert "- uses:" not in body and "run: " not in body
        assert f"jobs.{job}.outputs.handed_arm64" in RELEASE.split("\npermissions:", 1)[0]
        assert not any(job in b.split("    steps:")[0] for n, b in jobs.items() if n not in LATE)
    late, add = nightly["late-mac"], nightly["add-mac"]
    assert 'late_macos_dmg: "yes"' in late and "late_macos_dmg" not in nightly["build"]
    assert "needs.publish.outputs.mac_arm64 != 'yes'" in late
    assert "needs.late-mac.outputs.late_handed == 'yes'" in add
    assert "environment: nightly-signing" in add
    # The key in one step, which has no token and runs the signing alone,
    # after the list was found signed.
    assert add.count("secrets.") == 1
    sign = add.split("- name: Sign the checksums again\n", 1)[1].split("      - &add_file", 1)[0]
    assert "secrets.DOPEIPTV_UPDATE_KEY" in sign and "GH_TOKEN" not in sign
    assert sign.rstrip().endswith("run: python3 -I -S tools/sign_sums.py add/SHA256SUMS")
    assert add.index("tools/nightly_add.py sums") < add.index("tools/sign_sums.py")
    assert '[ "$SHA" = "$GITHUB_SHA" ]' in add
    for ran in ("pip install", "npm ", "apt-get", "python3 -m"):
        assert ran not in add, ran


def test_a_release_is_never_signed_with_something_missing():
    assert _runs("checksums") and _runs("docker") and _runs("snap")
    for gone in (*BUILDS, "wireguard", "audit", "publish"):
        assert not _runs("checksums", (gone,)), gone
    # Neither :latest nor the store's stable channel without WireGuard.
    assert not _runs("docker", ("wireguard",)) and not _runs("snap", ("wireguard",))
    # A rebuilt .dmg on a release that was signed before.
    assert _runs("checksums", ("wireguard",), replace="v1.2.3", ref="refs/heads/main")
    assert not _runs("checksums", ref="refs/heads/testing")


def test_the_apple_secrets_reach_the_macos_job_alone_in_its_own_environment():
    """The Developer ID certificate and the notary key live in the
    environment macos-signing (docs/MAINTAINING.md): only the macOS job,
    which runs in it, names them - no other build job."""
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    jobs = _jobs(text)
    apple = ("MACOS_CERT_P12", "MACOS_CERT_PASSWORD", "APPLE_API_KEY_P8",
             "APPLE_API_KEY_ID", "APPLE_API_ISSUER_ID")
    assert "environment: macos-signing" in jobs["macos-dmg"]
    # Its second go is that job once more: the environment, and the very
    # steps by their alias - nothing of its own.
    again = jobs["macos-dmg-again"]
    assert "environment: macos-signing" in again and "    steps: *macos_steps\n" in again
    assert "steps: &macos_steps\n" in jobs["macos-dmg"] and "- uses:" not in again and "run: " not in again
    assert re.search(r"permissions:\n      contents: read .*\n    runs-on", again)
    assert [n for n, b in jobs.items() if "environment: macos-signing" in b] == ["macos-dmg", "macos-dmg-again", *LATE]
    for name, block in jobs.items():
        named = [s for s in apple if f"secrets.{s}" in block]
        assert not named or name == "macos-dmg", (name, named)


def _named_step(name: str) -> str:
    return RELEASE.split(f"      - name: {name}\n", 1)[1].split("      - name: ", 1)[0]


def test_every_release_ends_a_stuck_app_on_both_windows_builds():
    """The installer's two-minute wait for a stuck app is left to the x64
    build only in a test build on arm64; a release runs it on both."""
    step = RELEASE.split("      - name: Smoke test - install, update over it, start, and remove\n", 1)[1]
    step = step.split("\n      - name: ", 1)[0]
    assert "NIGHTLY: ${{ inputs.nightly_version }}" in step and "ARCH: ${{ matrix.arch }}" in step
    assert step.count("$env:NIGHTLY") == 1 and step.count("$env:ARCH") == 1
    guard = step.index('if ($env:NIGHTLY -and $env:ARCH -eq "arm64") {')
    otherwise = step.index("} else {", guard)
    stuck = step.index('"-n", "400"')
    assert guard < otherwise < stuck < step.index("took -lt 110") < step.index("$reg = Get-ItemProperty $key")
    assert step.count('"-n", "400"') == 1
