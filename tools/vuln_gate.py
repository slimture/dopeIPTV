#!/usr/bin/env python3
"""Read ``govulncheck -format json`` and decide (release.yml's wireguard job).

    govulncheck -format json ./... | python3 tools/vuln_gate.py

A known vulnerability the program calls in a module go.sum pins fails
(exit 1): no package then carries dopeiptv-wg. One in Go's own standard
library or toolchain is said as a warning and does not fail: the build's Go
is Ubuntu's, which takes security fixes into the version it names, so the
version govulncheck reads says nothing of them. What is only imported, not
called, is listed and passes. Standard library only.
"""
from __future__ import annotations

import json
import sys

#: govulncheck's names for Go itself.
GO_ITSELF = ("stdlib", "toolchain")


def messages(text: str) -> list[dict]:
    """govulncheck's stream: JSON objects one after another."""
    out: list[dict] = []
    dec = json.JSONDecoder()
    i, n = 0, len(text)
    while i < n:
        while i < n and text[i].isspace():
            i += 1
        if i >= n:
            break
        obj, i = dec.raw_decode(text, i)
        if isinstance(obj, dict):
            out.append(obj)
    return out


def verdict(text: str) -> tuple[list[str], list[str], list[str]]:
    """(failing, warned, imported only): one line per vulnerability."""
    called: dict[str, str] = {}
    seen: dict[str, str] = {}
    for m in messages(text):
        f = m.get("finding")
        if not isinstance(f, dict):
            continue
        osv = str(f.get("osv") or "?")
        trace = f.get("trace") or []
        top = trace[0] if trace and isinstance(trace[0], dict) else {}
        module = str(top.get("module") or "?")
        line = f"{osv} in {module} {top.get('version') or ''}".rstrip()
        if top.get("function"):
            called[osv] = line + f" (calls {top.get('package') or ''}.{top['function']})"
            called[osv + "#module"] = module
        else:
            seen.setdefault(osv, line)
    failing, warned = [], []
    for osv, line in called.items():
        if osv.endswith("#module"):
            continue
        (warned if called[osv + "#module"] in GO_ITSELF else failing).append(line)
    imported = [line for osv, line in seen.items() if osv not in called]
    return sorted(failing), sorted(warned), sorted(imported)


def main() -> int:
    failing, warned, imported = verdict(sys.stdin.read())
    for line in imported:
        print(f"imported, not called: {line}")
    for line in warned:
        print(f"::warning::Go itself (Ubuntu's build may have it fixed): {line}")
    for line in failing:
        print(f"::error::dopeiptv-wg calls a known vulnerability: {line}")
    print(f"govulncheck: {len(failing)} failing, {len(warned)} in Go itself, "
          f"{len(imported)} imported only")
    return 1 if failing else 0


if __name__ == "__main__":
    sys.exit(main())
