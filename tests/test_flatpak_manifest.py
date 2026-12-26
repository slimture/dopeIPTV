"""The Flatpak's manifest against what the app needs (#36): Qt's network
library links Kerberos' GSSAPI library, which the freedesktop runtime does
not carry, and every start crashed from 1.5.0 to 1.6.5. Read as text - a
test imports only what CI installs."""
from __future__ import annotations

import ast
import os
import re
import subprocess
import sys

from tests import workflows

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MANIFEST = os.path.join(ROOT, "packaging", "flatpak", "io.github.slimture.dopeIPTV.yaml")


def _manifest() -> str:
    with open(MANIFEST, encoding="utf-8") as fh:
        return fh.read()


def _qt_modules_the_code_imports() -> set[str]:
    found: set[str] = set()
    for folder, _dirs, files in os.walk(os.path.join(ROOT, "dopeiptv")):
        for name in files:
            if name.endswith(".py"):
                with open(os.path.join(folder, name), encoding="utf-8") as fh:
                    found.update(re.findall(r"(?:from|import)\s+PyQt6\.(Qt\w+)", fh.read()))
    return found


def test_kerberos_is_built_before_the_app():
    text = _manifest()
    assert "  - name: krb5\n" in text
    assert text.index("  - name: krb5\n") < text.index("  - name: dopeiptv\n")
    block = text.split("  - name: krb5\n", 1)[1].split("\n  - name: ", 1)[0]
    assert re.search(r"url: https://kerberos\.org/dist/krb5/[\d.]+/krb5-[\d.]+\.tar\.gz", block)
    assert re.search(r"sha256: [0-9a-f]{64}\b", block)
    # Its K&R declarations do not build as C23, the SDK's compiler's default.
    assert "cflags: -std=gnu17" in block


def test_the_build_imports_every_qt_module_the_app_uses():
    # A library one of them needs and nothing in the bundle has stops the
    # build, never a start.
    line = next(ln for ln in _manifest().splitlines() if '"import PyQt6.' in ln)
    checked = set(re.findall(r"PyQt6\.(Qt\w+)", line))
    used = _qt_modules_the_code_imports()
    assert "QtNetwork" in used and "QtNetwork" in checked
    assert used <= checked, sorted(used - checked)


def _app_constant(name: str) -> tuple[str, ...]:
    with open(os.path.join(ROOT, "dopeiptv", "app.py"), encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"app.py has no {name}")


def test_the_self_check_loads_every_qt_module_the_app_uses():
    # Every package's CI runs --self-check on what it built (the Flatpak
    # inside its own runtime): a Qt module one of them cannot load fails
    # that build.
    listed = set(_app_constant("QT_MODULES"))
    linux = set(_app_constant("QT_MODULES_LINUX"))
    assert listed | linux == _qt_modules_the_code_imports()
    assert "QtNetwork" in listed and linux == {"QtDBus"}


def test_the_self_check_names_a_qt_module_that_cannot_load():
    code = (
        "import sys\n"
        "sys.modules['PyQt6.QtNetwork'] = None\n"
        "from dopeiptv import app\n"
        "missing = app._qt_modules_missing()\n"
        "assert len(missing) == 1 and missing[0].startswith('QtNetwork ('), missing\n"
        "print('NAMED_OK')\n"
    )
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          cwd=ROOT, env=env, timeout=120)
    assert "NAMED_OK" in proc.stdout, proc.stderr[-2000:]


def test_the_app_starts_without_qts_network_library():
    # As in the Flatpak without Kerberos: the import fails, a second start
    # hands nothing over and opens its own window - nothing crashes.
    code = (
        "import sys\n"
        "sys.modules['PyQt6.QtNetwork'] = None\n"
        "from dopeiptv.core import instance\n"
        "assert instance.UNAVAILABLE, 'the missing library was not noticed'\n"
        "assert instance.send_to_running({'open': True}) is False\n"
        "server = instance.CommandServer(lambda cmd: None)\n"
        "assert server.listening is False\n"
        "server.close()\n"
        "print('STARTS_OK')\n"
    )
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          cwd=ROOT, env=env, timeout=60)
    assert "STARTS_OK" in proc.stdout, proc.stderr[-2000:]


def _module(name: str) -> str:
    return _manifest().split(f"  - name: {name}\n", 1)[1].split("\n  - name: ", 1)[0]


def test_the_flatpak_plays_with_the_mpv_the_other_linux_packages_build():
    # The same mpv release as packaging/linux-media/build.sh (the newest tag
    # packaging/build-inputs.json names), and the libplacebo it asks - each
    # by its tag's commit, so flatpak-builder refuses a tag moved since.
    import json
    with open(os.path.join(ROOT, "packaging", "build-inputs.json"), encoding="utf-8") as fh:
        pins = json.load(fh)["git"]

    def newest(tags: dict[str, str]) -> str:
        return max(tags, key=lambda t: tuple(int(p) for p in re.findall(r"\d+", t)))

    mpv_tag = newest(pins["mpv"]["tags"])
    for name, tag, commit in (
            ("mpv", mpv_tag, pins["mpv"]["tags"][mpv_tag]),
            ("libplacebo", pins["libplacebo"]["tag"], pins["libplacebo"]["commit"])):
        block = _module(name)
        assert "type: git\n" in block, name
        assert re.search(rf"\n\s+tag: {re.escape(tag)}\n", block), (name, tag)
        assert re.search(rf"\n\s+commit: {commit}\b", block), (name, commit)
        assert re.search(r"url: https://github\.com/", block), name
    # libplacebo is built before the mpv that links it.
    text = _manifest()
    assert text.index("  - name: libplacebo\n") < text.index("  - name: mpv\n")


def test_the_flatpak_takes_the_same_vaapi_patch():
    block = _module("mpv")
    assert "type: patch\n" in block
    assert "path: ../linux-media/mpv-vaapi-drm.patch" in block
    assert os.path.isfile(os.path.join(ROOT, "packaging", "linux-media", "mpv-vaapi-drm.patch"))
    # After the source it patches.
    assert block.index("type: git") < block.index("type: patch")


def test_the_wheels_are_the_release_lock_s_and_carry_the_api_s_cryptography():
    """Every package the Flatpak vendors as a wheel at the version the
    release lock pins - the same Python packages in every package - and
    the server's API's cryptography with what it needs (cffi, pycparser)
    among them, as an abi3 wheel the runtime's Python takes."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("audit_deps",
                                                  os.path.join(ROOT, "tools", "audit_deps.py"))
    audit = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(audit)
    with open(os.path.join(ROOT, "packaging", "requirements-release.txt"), encoding="utf-8") as fh:
        lock = dict(audit.lock_pins(fh.read()))
    text = _manifest()
    wheels = dict(audit.flatpak_pins(text))
    for name, version in wheels.items():
        if name in lock:
            assert lock[name] == version, (name, version, lock[name])
    for name in ("cryptography", "cffi", "pycparser"):
        assert wheels.get(name) == lock.get(name), name
    assert re.search(r"/cryptography-[\d.]+-cp311-abi3-manylinux_2_28_x86_64\.whl\n\s+sha256: "
                     r"[0-9a-f]{64}\n", text)


# -- dopeiptv-wg (WireGuard in the server), built from source ------------------------------------

def _go_tool():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "flatpak_go_sources", os.path.join(ROOT, "tools", "flatpak_go_sources.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _block(text: str, name: str) -> str:
    start = text.index(f"\n  - name: {name}\n")
    end = text.find("\n  - name: ", start + 5)
    return text[start:end if end > 0 else len(text)]


def test_dopeiptv_wg_is_built_from_source_with_go_offline():
    """The SDK's Go extension, the toolchain it has (go.mod's line never
    fetches another), go.sum's modules alone, and before the app."""
    text = _manifest()
    assert "sdk-extensions:\n  - org.freedesktop.Sdk.Extension.golang\n" in text
    wg = _block(text, "dopeiptv-wg")
    assert text.index("\n  - name: dopeiptv-wg\n") < text.index("\n  - name: dopeiptv\n")
    for want in ("append-path: /usr/lib/sdk/golang/bin", "GOTOOLCHAIN: local",
                 "-mod=readonly", "GOSUMDB: 'off'", "CGO_ENABLED: '0'",
                 'GOPROXY="file://${PWD}/goproxy"', "path: ../wireguard",
                 '-o "${FLATPAK_DEST}/bin/dopeiptv-wg"'):
        assert want in wg, want
    # Nothing in it reaches the network: every source is go.sum's or ours.
    assert "GOPROXY=https" not in wg and "GOFLAGS=-mod=mod" not in wg


def test_the_go_sources_are_exactly_what_go_sum_names():
    """tools/flatpak_go_sources.py's lines: for each module go.sum names its
    .mod and .zip from Go's proxy with a sha256, and its .info, laid out as
    a proxy's own paths - no module more, none left out."""
    tool = _go_tool()
    with open(tool.GO_SUM, encoding="utf-8") as fh:
        sums = tool.read_sum(fh.read())
    text = _manifest()
    part = text[text.index(tool.BEGIN):text.index(tool.END)]
    files = re.findall(r"- type: file\n\s+url: (\S+)\n\s+sha256: ([0-9a-f]{64})\n"
                       r"\s+dest: (\S+)\n\s+dest-filename: (\S+)\n", part)
    infos = re.findall(r"- type: inline\n\s+contents: '\{\"Version\":\"([^\"]+)\"\}'\n"
                       r"\s+dest: (\S+)\n\s+dest-filename: (\S+)\n", part)
    want = set()
    for (module, version), hashes in sums.items():
        base = f"{tool.DEST}/{tool.escape(module)}/@v"
        for kind in hashes:
            want.add((f"{tool.PROXY}/{tool.escape(module)}/@v/{tool.escape(version)}.{kind}",
                      base, f"{tool.escape(version)}.{kind}"))
        assert (version, base, f"{tool.escape(version)}.info") in infos, module
    assert {(url, dest, name) for url, _sha, dest, name in files} == want
    assert len(files) == len(want) and len(infos) == len(sums)


def test_the_tool_hashes_a_module_as_go_does():
    """Go's dirhash h1 - what go.sum holds - of golang.org/x/time v0.16.0's
    go.mod as the proxy serves it."""
    tool = _go_tool()
    mod = b"module golang.org/x/time\n\ngo 1.26.0\n"
    assert tool.h1([("go.mod", mod)]) == "h1:rVKOqvZeKvrDKTQiAHJ7wmwP0RzleSphoEA9RcdLA0s="
    with open(tool.GO_SUM, encoding="utf-8") as fh:
        assert "golang.org/x/time v0.16.0/go.mod h1:rVKOqvZeKvrDKTQiAHJ7wmwP0RzleSphoEA9RcdLA0s=" in fh.read()
    assert tool.escape("github.com/BurntSushi/toml") == "github.com/!burnt!sushi/toml"
    assert tool.put(f"a\n      {tool.BEGIN}\nold\n      {tool.END}\nb\n", ["new"]) == \
        f"a\n      {tool.BEGIN}\nnew\n      {tool.END}\nb\n"


def test_the_app_finds_the_flatpaks_program(tmp_path, monkeypatch):
    from dopeiptv.core import wireguard as wg
    prog = tmp_path / "dopeiptv-wg"
    prog.write_text("#!/bin/sh\n")
    prog.chmod(0o755)
    monkeypatch.setattr(wg, "FLATPAK_PROGRAM", str(prog))
    monkeypatch.delenv(wg.ENV, raising=False)
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.delenv("FLATPAK_ID", raising=False)
    assert wg.program() is None, "only in the Flatpak"
    monkeypatch.setenv("FLATPAK_ID", "io.github.slimture.dopeIPTV")
    assert wg.program() == str(prog)
    prog.chmod(0o644)
    assert wg.program() is None, "one that does not run is none"


def test_the_flatpak_job_checks_that_the_app_finds_it():
    flow = workflows.read("release.yml")
    job = flow[flow.index("\n  flatpak:\n"):]
    assert "w.program() == w.FLATPAK_PROGRAM" in job
