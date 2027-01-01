"""The Windows packages' signature (tools/win_sign.py, release.yml)."""
from __future__ import annotations

import importlib.util
import io
import json
import re
import subprocess
import urllib.error
from pathlib import Path

import pytest

from tests import workflows

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def tool(monkeypatch):
    spec = importlib.util.spec_from_file_location("win_sign_tool", ROOT / "tools" / "win_sign.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module.time, "sleep", lambda s: None)
    return module


def _bundle(tmp_path, *names):
    inner = tmp_path / "dopeiptv" / "_internal"
    inner.mkdir(parents=True)
    for name in names:
        (inner.parent / name if name == "dopeiptv.exe" else inner / name).write_bytes(b"MZ")
    return inner.parent


def test_only_what_the_project_built_is_signed(tool, tmp_path):
    folder = _bundle(tmp_path, "dopeiptv.exe", "dopeplayer.dll", "dopeiptv-wg.exe", "whisper-cli.exe",
                     "whisper.dll", "ggml.dll", "ggml-cpu-x64.dll", "python312.dll", "Qt6Core.dll",
                     "VCRUNTIME140.dll", "QtCore.pyd", "dopeplayer.dll.txt")
    assert {Path(f).name for f in tool.own_files(str(folder))} == {
        "dopeiptv.exe", "dopeplayer.dll", "dopeiptv-wg.exe", "whisper-cli.exe", "whisper.dll",
        "ggml.dll", "ggml-cpu-x64.dll"}


def test_a_bundle_without_the_player_is_not_signed(tool, tmp_path):
    with pytest.raises(tool.Failed, match="dopeplayer.dll"):
        tool.own_files(str(_bundle(tmp_path, "dopeiptv.exe")))


def _answers(tool, monkeypatch, *bodies):
    asked, left = [], list(bodies)

    def urlopen(req, timeout):
        asked.append(req)
        body = left.pop(0)
        if isinstance(body, Exception):
            raise body
        return io.BytesIO(json.dumps(body).encode())
    monkeypatch.setattr(tool.urllib.request, "urlopen", urlopen)
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", "https://pipelines.example/token?api-version=2")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "bearer-of-the-job")
    return asked


def test_the_jobs_identity_is_exchanged_for_access(tool, monkeypatch):
    asked = _answers(tool, monkeypatch, {"value": "jwt-of-github"}, {"access_token": "access"})
    assert tool.access_token() == "access"
    assert asked[0].full_url.endswith("&audience=api%3A%2F%2FAzureADTokenExchange")
    assert asked[1].full_url == f"https://login.microsoftonline.com/{tool.TENANT}/oauth2/v2.0/token"
    assert b"client_assertion=jwt-of-github" in asked[1].data and b"client_secret" not in asked[1].data


def test_a_refused_sign_in_says_why(tool, monkeypatch):
    said = json.dumps({"error_description": "AADSTS700213: No matching federated identity\r\nTrace ID"}).encode()
    _answers(tool, monkeypatch, {"value": "jwt-of-github"},
             urllib.error.HTTPError("https://x", 401, "no", {}, io.BytesIO(said)))
    with pytest.raises(tool.Failed, match=r"HTTP 401 AADSTS700213: No matching federated identity$") as e:
        tool.access_token()
    assert "jwt-of-github" not in str(e.value)


def test_no_identity_is_an_error_not_an_unsigned_file(tool, monkeypatch, tmp_path, capsys):
    for var in tool.IDENTITY_VARS:
        monkeypatch.delenv(var, raising=False)
    for name in ("jsign.jar", "setup.exe"):
        (tmp_path / name).write_bytes(b"MZ")
    monkeypatch.setenv("JSIGN_JAR", str(tmp_path / "jsign.jar"))
    assert tool.main(["file", str(tmp_path / "setup.exe")]) == 1
    assert "::error::Windows signing: no GitHub identity" in capsys.readouterr().out


def _signing(tool, monkeypatch, tmp_path, codes):
    jar, runs, left = tmp_path / "jsign.jar", [], list(codes)
    jar.write_bytes(b"PK")
    monkeypatch.setenv("JSIGN_JAR", str(jar))
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "bearer-of-the-job")
    monkeypatch.setenv("DOPEIPTV_BUILD_KEY", "the-build-key")
    monkeypatch.setattr(tool, "access_token", lambda: "s3cret-access")
    monkeypatch.setattr(tool, "java", lambda: "java")

    def run(cmd, env, **kw):
        runs.append((cmd, env))
        return subprocess.CompletedProcess(cmd, left.pop(0), "asked with s3cret-access", "")
    monkeypatch.setattr(tool.subprocess, "run", run)
    checked = []
    monkeypatch.setattr(tool, "check", checked.append)
    return runs, checked


def test_the_token_is_in_no_argument_and_no_log(tool, monkeypatch, tmp_path, capsys):
    runs, checked = _signing(tool, monkeypatch, tmp_path, [1, 0])
    tool.sign(["a.exe", "b.dll"])
    assert len(runs) == 2 and checked == [["a.exe", "b.dll"]]     # tried again, then asked of Windows
    for cmd, env in runs:
        assert not any("s3cret" in part for part in cmd)
        assert env[tool.TOKEN_VAR] == "s3cret-access"
        assert "ACTIONS_ID_TOKEN_REQUEST_TOKEN" not in env and "DOPEIPTV_BUILD_KEY" not in env
        # Without a timestamp the file would be valid for days.
        assert cmd[cmd.index("--tsaurl") + 1] == tool.TIMESTAMP and "--replace" in cmd
    assert "s3cret" not in capsys.readouterr().out


def test_a_service_that_keeps_refusing_ends_the_build(tool, monkeypatch, tmp_path):
    runs, checked = _signing(tool, monkeypatch, tmp_path, [1] * 4)
    with pytest.raises(tool.Failed):
        tool.sign(["a.exe"])
    assert len(runs) == 4 and not checked


def test_windows_is_asked_for_the_name_the_state_and_the_timestamp():
    script = (ROOT / "packaging" / "windows" / "check_signed.ps1").read_text(encoding="utf-8")
    assert all(s in script for s in ('-ne "Valid"', "O=Solecraft AB", "TimeStamperCertificate"))


# -- the release workflow --------------------------------------------------------------

def _job() -> str:
    text = workflows.read("release.yml")
    return text[text.index("\n  windows-zip:\n"):text.index("\n  flatpak:\n")]


def test_the_windows_job_alone_signs_and_only_from_testing_or_a_version():
    job, text = _job(), workflows.read("release.yml")
    where = ("${{ (github.repository == 'slimture/dopeIPTV' && (github.ref == 'refs/heads/testing' || "
             "startsWith(github.ref, 'refs/tags/v'))) && '%s' || '' }}")
    assert "environment: " + where % "windows-signing" in job
    assert "WIN_SIGN: " + where % "yes" in job
    assert text.count("'windows-signing'") == 1
    assert re.search(r"permissions:\n      contents: read .*\n      id-token: write .*\n    env:", job)


def test_files_are_signed_before_what_lists_or_packs_them():
    job = _job()
    order = [job.index(m) for m in (
        "pyinstaller --noconfirm dopeiptv-win.spec",
        "build_inputs.py fetch jsign",
        "python -I -S tools/win_sign.py bundle dist/dopeiptv",
        "tools/build_manifest.py frozen dist/dopeiptv/dopeiptv.exe",
        "\"-DSIGN=", "\"$MAKENSIS\" -V3",
        "python -I -S tools/win_sign.py file \"dopeIPTV-${V}-windows-${A}-setup.exe\"",
        "check_signed.ps1 $setup \"$dir\\dopeiptv.exe\" \"$dir\\uninstall.exe\"",
        "- name: Package portable zip")]
    assert order == sorted(order)
    nsi = (ROOT / "packaging" / "windows" / "dopeiptv.nsi").read_text(encoding="utf-8")
    assert "!ifdef SIGN\n  !uninstfinalize 'python -I -S \"${SIGN}\" file \"%1\"' = 0\n!endif" in nsi
