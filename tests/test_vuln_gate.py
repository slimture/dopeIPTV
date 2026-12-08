"""tools/vuln_gate.py: govulncheck's JSON read for release.yml's wireguard
job - a vulnerability the program calls in a module go.sum pins fails, one
in Go itself (Ubuntu's build names a version its fixes do not change) is a
warning, one only imported passes."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "tools" / "vuln_gate.py"
spec = importlib.util.spec_from_file_location("vuln_gate_tool", TOOL)
assert spec is not None and spec.loader is not None
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


def _stream(*findings: dict) -> str:
    """As govulncheck writes it: indented objects one after another."""
    msgs = [{"config": {"scanner_name": "govulncheck"}}, {"progress": {"message": "x"}},
            {"osv": {"id": "GO-2026-0001"}}]
    msgs += [{"finding": f} for f in findings]
    return "\n".join(json.dumps(m, indent=2) for m in msgs)


def _finding(osv: str, module: str, function: str = "", package: str = "") -> dict:
    top: dict = {"module": module, "version": "v1.0.0"}
    if package:
        top["package"] = package
    if function:
        top["function"] = function
    return {"osv": osv, "trace": [top]}


def test_a_called_flaw_in_a_pinned_module_fails_and_go_itself_only_warns():
    text = _stream(_finding("GO-1", "gvisor.dev/gvisor", "Read", "gvisor.dev/gvisor/pkg/tcpip"),
                   _finding("GO-2", "stdlib", "Get", "net/http"),
                   _finding("GO-3", "golang.org/x/net", package="golang.org/x/net/http2"),
                   _finding("GO-3", "golang.org/x/net"))
    failing, warned, imported = gate.verdict(text)
    assert len(failing) == 1 and "GO-1" in failing[0] and "gvisor" in failing[0]
    assert len(warned) == 1 and "GO-2" in warned[0]
    assert len(imported) == 1 and "GO-3" in imported[0], "imported only, once"


def test_nothing_found_passes_and_the_tool_says_so():
    run = subprocess.run([sys.executable, str(TOOL)], input=_stream(), text=True,
                         capture_output=True, check=False)
    assert run.returncode == 0 and "0 failing" in run.stdout
    bad = _stream(_finding("GO-9", "golang.zx2c4.com/wireguard", "Send", "x"))
    run = subprocess.run([sys.executable, str(TOOL)], input=bad, text=True,
                         capture_output=True, check=False)
    assert run.returncode == 1 and "::error::" in run.stdout
