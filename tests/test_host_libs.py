"""Which libraries a frozen Linux build takes from the host
(dopeiptv/core/host_libs.py, issue #56): VA-API's from the host, the
bundle's copy only where the host has none.
"""
from __future__ import annotations

import os
import re
import sys

import pytest

from dopeiptv.core import host_libs as hl

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(hl, "STATE", {})
    monkeypatch.setattr(hl, "NOTES", [])
    monkeypatch.setattr(hl, "_SETTLED", [False])


def _bundle(tmp_path, names=hl.VA_LIBS):
    fb = tmp_path / hl.FALLBACK_DIR
    fb.mkdir()
    for n in names:
        (fb / n).write_bytes(b"\x7fELF")
    return str(tmp_path)


def test_the_hosts_libva_first_and_the_bundles_only_for_what_it_lacks(tmp_path):
    base = _bundle(tmp_path)
    host = {"libva.so.2", "libva-drm.so.2"}
    loaded = []

    def load(name):
        loaded.append(name)
        return name in host or name.startswith(base)
    env = {"LD_LIBRARY_PATH": "/bundle/_internal"}
    state = hl.settle(base, load, env)
    assert state["libva.so.2"] == state["libva-drm.so.2"] == "system"
    assert state["libva-x11.so.2"] == state["libva-wayland.so.2"] == state["libvdpau.so.1"] == "bundled"
    # Each library asked of the host first, by name - the loader's own search.
    assert loaded[0] == "libva.so.2" and os.path.join(base, hl.FALLBACK_DIR, "libva-x11.so.2") in loaded
    # The bundle's programs (its ffmpeg) find the copies too, behind its own folder.
    assert env["LD_LIBRARY_PATH"] == "/bundle/_internal:" + os.path.join(base, hl.FALLBACK_DIR)
    hl.settle(base, load, env)
    assert env["LD_LIBRARY_PATH"].count(hl.FALLBACK_DIR) == 1


def test_a_host_with_every_library_changes_nothing_for_the_children(tmp_path):
    base = _bundle(tmp_path)
    env = {"LD_LIBRARY_PATH": "/bundle/_internal"}
    state = hl.settle(base, lambda name: not name.startswith("/"), env)
    assert set(state.values()) == {"system"}
    assert env == {"LD_LIBRARY_PATH": "/bundle/_internal"}
    assert any("system: libva.so.2" in m for _, m in hl.NOTES)


def test_one_the_bundle_lacks_too_is_said_missing(tmp_path):
    base = _bundle(tmp_path, names=("libva.so.2",))
    state = hl.settle(base, lambda name: name.endswith("/libva.so.2"), {})
    assert state["libva.so.2"] == "bundled" and state["libvdpau.so.1"] == "missing"


def test_a_bundle_from_before_with_libva_beside_the_rest_is_left_alone(tmp_path):
    env = {}
    assert hl.settle(str(tmp_path), lambda name: pytest.fail("nothing loaded"), env) == {}
    assert env == {}


def test_outside_a_frozen_linux_build_nothing_happens(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert hl.settle() == {} and hl.line() == ""


def test_the_diagnostics_line(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    hl.STATE.update(dict.fromkeys(hl.VA_LIBS, "system"))
    assert hl.line() == "Video acceleration libraries: the system's"
    hl.STATE["libvdpau.so.1"] = "bundled"
    assert "libvdpau bundled" in hl.line() and "libva system" in hl.line()


def test_what_was_chosen_is_said_once_the_log_is_up(caplog):
    hl._note("info", "video acceleration libraries: %s", "system: libva.so.2")
    with caplog.at_level("INFO", logger="dopeiptv"):
        hl.report()
        hl.report()
    assert [r.getMessage() for r in caplog.records].count("video acceleration libraries: system: libva.so.2") == 1


# -- the build and the start agree with the module -----------------------------------

def test_the_spec_keeps_libva_in_the_fallback_folder_alone():
    spec = open(os.path.join(ROOT, "dopeiptv.spec"), encoding="utf-8").read()
    host_va = eval(re.search(r"^HOST_VA = (\(.*?\))$", spec, re.M | re.S).group(1))
    assert re.search(r'^VA_FALLBACK_DIR = "%s"$' % re.escape(hl.FALLBACK_DIR), spec, re.M)
    assert all(name.startswith(host_va) for name in hl.VA_LIBS)
    # Staged into the folder, and Analysis' own finds dropped beside the rest.
    assert "VA_FALLBACK_DIR if base.startswith(HOST_VA) else \".\"" in spec
    assert "os.path.dirname(b[0]) != VA_FALLBACK_DIR" in spec


def test_the_start_settles_them_before_the_app_loads():
    src = open(os.path.join(ROOT, "dopeiptv.py"), encoding="utf-8").read()
    at = src.index("settle()")
    assert src.index("maybe_preload_allocator()") < at < src.index("from dopeiptv.headless import") \
        < src.index("from dopeiptv.app import main")
