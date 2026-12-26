"""The Windows bundle is built on a runner that cannot show what a user's
PC lacks, so the DLLs we ship are checked for importing anything Windows
itself does not provide (issue #19: 1.2.11's player asked for vulkan-1.dll,
a driver-installed file, so PCs without a Vulkan driver had no in-app video).

The audit reads PE import tables itself, so it is exercised here on a
hand-built PE.
"""
from __future__ import annotations

import importlib.util
import struct
from pathlib import Path

import pytest

from tests import workflows

_REPO = Path(__file__).resolve().parent.parent


def _tool(name: str):
    spec = importlib.util.spec_from_file_location(
        name, _REPO / "tools" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


win_dll_audit = _tool("win_dll_audit")


# ------------------------------------------------------------- the audit ---

def _pe(imports: list[str], pe32plus: bool = True) -> bytes:
    """A minimal PE whose import directory names *imports*: DOS stub, PE
    signature, COFF header, optional header (data directories only), one
    section holding the import descriptors and the name strings."""
    sect_va, sect_raw = 0x1000, 0x400
    names_off = 20 * (len(imports) + 1)
    descriptors, strings = bytearray(), bytearray()
    for name in imports:
        name_rva = sect_va + names_off + len(strings)
        strings += name.encode() + b"\0"
        descriptors += struct.pack("<IIIII", 0, 0, 0, name_rva, 0)
    descriptors += b"\0" * 20
    section = bytes(descriptors + strings)

    opt_size, dirs_off = (240, 112) if pe32plus else (224, 96)
    opt = bytearray(opt_size)
    struct.pack_into("<H", opt, 0, 0x20B if pe32plus else 0x10B)
    struct.pack_into("<II", opt, dirs_off + 8, sect_va, len(descriptors))
    coff = struct.pack("<HHIIIHH", 0x8664 if pe32plus else 0x14C, 1, 0, 0, 0,
                       opt_size, 0x2022)
    header = struct.pack("<8sIIIIIIHHI", b".rdata", len(section), sect_va,
                         len(section), sect_raw, 0, 0, 0, 0, 0x40000040)

    head = bytearray(sect_raw)
    head[:2] = b"MZ"
    struct.pack_into("<I", head, 0x3C, 0x40)
    head[0x40:0x44] = b"PE\0\0"
    head[0x44:0x58] = coff
    head[0x58:0x58 + opt_size] = opt
    head[0x58 + opt_size:0x58 + opt_size + 40] = header
    return bytes(head) + section


_IMPORTS = ["KERNEL32.dll", "vulkan-1.dll", "api-ms-win-crt-runtime-l1-1-0.dll"]


@pytest.mark.parametrize("pe32plus", [True, False])
def test_the_import_table_is_read_in_order(tmp_path, pe32plus):
    dll = tmp_path / "mpv-2.dll"
    dll.write_bytes(_pe(_IMPORTS, pe32plus))
    assert win_dll_audit.imports_of(str(dll)) == _IMPORTS


def test_the_vulkan_loader_counts_only_when_shipped_beside_the_dll(tmp_path):
    dll = tmp_path / "mpv-2.dll"
    dll.write_bytes(_pe(_IMPORTS))
    assert win_dll_audit.unresolved(str(dll)) == ["vulkan-1.dll"]
    # Windows file names are case-insensitive; the check must be too.
    (tmp_path / "Vulkan-1.DLL").write_bytes(b"x")
    assert win_dll_audit.unresolved(str(dll)) == []


def test_extra_search_dirs_count_too(tmp_path):
    dll = tmp_path / "mpv-2.dll"
    dll.write_bytes(_pe(_IMPORTS))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "vulkan-1.dll").write_bytes(b"x")
    assert win_dll_audit.unresolved(str(dll), [str(elsewhere)]) == []


def test_the_audit_cli_fails_loud_and_names_the_file(tmp_path, capsys):
    dll = tmp_path / "mpv-2.dll"
    dll.write_bytes(_pe(_IMPORTS))
    assert win_dll_audit.main([str(dll)]) == 1
    out = capsys.readouterr().out
    assert "MISSING  vulkan-1.dll" in out
    assert "::error::mpv-2.dll needs vulkan-1.dll" in out
    (tmp_path / "vulkan-1.dll").write_bytes(b"x")
    assert win_dll_audit.main([str(dll)]) == 0


def test_a_non_pe_file_is_refused(tmp_path):
    bogus = tmp_path / "mpv-2.dll"
    bogus.write_bytes(b"not a dll at all")
    with pytest.raises(ValueError):
        win_dll_audit.imports_of(str(bogus))


# What dopeplayer.dll imports, read from its import table: all of it ships
# with Windows 10, and the allowlist must keep saying so.
_PLAYER_IMPORTS = """
    bcryptprimitives.dll api-ms-win-core-synch-l1-2-0.dll KERNEL32.dll
    WS2_32.dll avrt.dll ole32.dll secur32.dll crypt32.dll ntdll.dll
    api-ms-win-crt-runtime-l1-1-0.dll api-ms-win-crt-math-l1-1-0.dll
    api-ms-win-crt-private-l1-1-0.dll api-ms-win-crt-string-l1-1-0.dll
    api-ms-win-crt-stdio-l1-1-0.dll api-ms-win-crt-environment-l1-1-0.dll
    api-ms-win-crt-heap-l1-1-0.dll
""".split()


def test_everything_the_player_imports_is_inbox(tmp_path):
    dll = tmp_path / "dopeplayer.dll"
    dll.write_bytes(_pe(_PLAYER_IMPORTS))
    assert win_dll_audit.unresolved(str(dll)) == []


# ------------------------------------------------------- the release job ---

def test_the_windows_player_is_audited_as_built_and_as_packed():
    """Read as text on purpose (PyYAML is not a test dependency)."""
    text = workflows.read("release.yml")
    assert "win_dll_audit.py built/windows-x64/dopeplayer.dll built/windows-arm64/dopeplayer.dll" in text
    assert "win_dll_audit.py dist/dopeiptv/_internal/dopeplayer.dll" in text
    assert "releases/latest" not in text and "api.github.com" not in text
