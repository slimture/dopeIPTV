"""Which of the player's libraries a frozen Linux build takes from the host
(dopeiptv/core/host_libs.py, issue #56): VA-API's from the host, the
bundle's copy only where the host has none, and another libmpv only with
the host's own libraries - anything that fails leaves the bundle's.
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
    monkeypatch.setattr(hl, "CHOSEN", [""])
    monkeypatch.setattr(hl, "_SETTLED", [False])
    monkeypatch.delenv(hl.ENV, raising=False)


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


def test_a_bundle_from_before_with_libva_beside_libmpv_is_left_alone(tmp_path):
    env = {}
    assert hl.settle(str(tmp_path), lambda name: pytest.fail("nothing loaded"), env) == {}
    assert env == {}


def test_outside_a_frozen_linux_build_nothing_happens(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert hl.settle() == {} and hl.line() == ""
    assert hl.prepare_libmpv.__name__                      # nothing else asked


LDCONFIG = """1234 libs found in cache `/etc/ld.so.cache'
\tlibmpv.so.2 (libc6,AArch64) => /usr/lib/aarch64-linux-gnu/libmpv.so.2
\tlibmpv.so.2 (libc6,x86-64) => /lib64/libmpv.so.2
\tlibmpv.so.1 (libc6,x86-64) => /lib64/libmpv.so.1
"""


def test_the_systems_libmpv_from_ldconfig_for_this_machine(monkeypatch):
    monkeypatch.setattr(hl, "_ldconfig", lambda: "/sbin/ldconfig")
    monkeypatch.setattr(hl, "_arch_word", lambda: "x86-64")
    assert hl.system_libmpv(lambda cmd: LDCONFIG, lambda p: True) == "/lib64/libmpv.so.2"
    monkeypatch.setattr(hl, "_arch_word", lambda: "AArch64")
    assert hl.system_libmpv(lambda cmd: LDCONFIG, lambda p: True) == "/usr/lib/aarch64-linux-gnu/libmpv.so.2"


def test_without_ldconfig_the_usual_folders(monkeypatch):
    monkeypatch.setattr(hl, "_ldconfig", lambda: "")
    assert hl.system_libmpv(lambda cmd: "", lambda p: p == "/usr/lib/libmpv.so.2") == "/usr/lib/libmpv.so.2"
    assert hl.system_libmpv(lambda cmd: "", lambda p: False) == ""


LDD = """\tlinux-vdso.so.1 (0x00007ffd)
\tlibavcodec.so.61 => /lib64/libavcodec.so.61 (0x00007f01)
\tlibglib-2.0.so.0 => /lib64/libglib-2.0.so.0 (0x00007f02)
\tlibdav1d.so.7 => /lib64/libdav1d.so.7 (0x00007f03)
\t/lib64/ld-linux-x86-64.so.2 (0x00007f04)
"""


def test_the_hosts_dependencies_and_what_it_lacks():
    found, missing = hl.host_deps("/lib64/libmpv.so.2", lambda cmd: LDD + "\tlibfoo.so.1 => not found\n")
    assert found == [("libavcodec.so.61", "/lib64/libavcodec.so.61"),
                     ("libglib-2.0.so.0", "/lib64/libglib-2.0.so.0"),
                     ("libdav1d.so.7", "/lib64/libdav1d.so.7")]
    assert missing == ["libfoo.so.1"]


def _system(monkeypatch):
    monkeypatch.setenv(hl.ENV, "system")
    monkeypatch.setattr(hl, "system_libmpv", lambda run=None, exists=None: "/lib64/libmpv.so.2")


def test_the_systems_libmpv_after_its_own_libraries_deepest_first(monkeypatch):
    _system(monkeypatch)
    loads = []
    path = hl.prepare_libmpv(run=lambda cmd: LDD, load=lambda p, mode=0: loads.append(p) or True,
                             loaded=lambda name: name == "libglib-2.0.so.0", exists=lambda p: True)
    assert path == "/lib64/libmpv.so.2" and hl.CHOSEN == [path]
    # glib, which the process holds already, is not loaded a second time.
    assert loads == ["/lib64/libdav1d.so.7", "/lib64/libavcodec.so.61", "/lib64/libmpv.so.2"]
    assert any("libglib-2.0.so.0 kept" in m for _, m in hl.NOTES)


def test_a_library_the_system_lacks_leaves_the_bundles(monkeypatch):
    _system(monkeypatch)
    assert hl.prepare_libmpv(run=lambda cmd: LDD + "\tlibplacebo.so.349 => not found\n",
                             load=lambda p, mode=0: pytest.fail("nothing loaded"),
                             loaded=lambda n: False, exists=lambda p: True) == ""
    assert any("libplacebo.so.349" in m and "bundled one plays" in m for _, m in hl.NOTES)


def test_one_that_will_not_load_leaves_the_bundles(monkeypatch):
    _system(monkeypatch)
    assert hl.prepare_libmpv(run=lambda cmd: LDD, load=lambda p, mode=0: not p.endswith("libmpv.so.2"),
                             loaded=lambda n: False, exists=lambda p: True) == ""
    assert hl.CHOSEN == [""] and any("would not load" in m for _, m in hl.NOTES)


def test_a_path_is_taken_as_written_and_only_a_libmpv(monkeypatch, tmp_path):
    lib = tmp_path / "libmpv.so.2"
    lib.write_bytes(b"\x7fELF")
    monkeypatch.setenv(hl.ENV, str(lib))
    assert hl.prepare_libmpv(run=lambda cmd: "", load=lambda p, mode=0: True,
                             loaded=lambda n: False) == str(lib)
    other = tmp_path / "libevil.so"
    other.write_bytes(b"\x7fELF")
    monkeypatch.setenv(hl.ENV, str(other))
    assert hl.prepare_libmpv(run=lambda cmd: "", load=lambda p, mode=0: pytest.fail("not loaded"),
                             loaded=lambda n: False) == ""


def test_nothing_picked_is_the_bundles():
    assert hl.prepare_libmpv(run=lambda cmd: pytest.fail("nothing run")) == ""


def test_the_diagnostics_line(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    hl.STATE.update(dict.fromkeys(hl.VA_LIBS, "system"))
    assert hl.line() == "Video acceleration libraries: the system's; libmpv: the bundle's"
    hl.STATE["libvdpau.so.1"] = "bundled"
    hl.CHOSEN[0] = "/lib64/libmpv.so.2"
    assert "libvdpau bundled" in hl.line() and "libmpv: the system's (/lib64/libmpv.so.2)" in hl.line()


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
    # Staged into the folder, and Analysis' own finds dropped beside libmpv.
    assert "VA_FALLBACK_DIR if base.startswith(HOST_VA) else \".\"" in spec
    assert "os.path.dirname(b[0]) != VA_FALLBACK_DIR" in spec


def test_the_start_settles_them_before_libmpv_or_the_app_loads():
    src = open(os.path.join(ROOT, "dopeiptv.py"), encoding="utf-8").read()
    at = src.index("settle()")
    assert src.index("maybe_preload_allocator()") < at < src.index("from dopeiptv.headless import") \
        < src.index("from dopeiptv.app import main")
    players = open(os.path.join(ROOT, "dopeiptv", "media", "players.py"), encoding="utf-8").read()
    assert players.index("host_libs.prepare_libmpv()") < players.index("import mpv as _libmpv")
