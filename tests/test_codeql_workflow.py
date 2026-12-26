"""CodeQL as the repository sets it up (.github/workflows/codeql.yml): the
tests left out, pinned actions, the least it may write, and never on
testing. Read as text: CI installs no YAML parser."""
from __future__ import annotations

import re
from pathlib import Path

from tests import workflows

ROOT = Path(__file__).resolve().parent.parent
workflows.need(module=True)
FLOW = (ROOT / ".github/workflows/codeql.yml").read_text(encoding="utf-8")
CONFIG = (ROOT / ".github/codeql/codeql-config.yml").read_text(encoding="utf-8")


#: The kinds of finding not looked for: in three rounds each one was by
#: design or a false positive (docs/SECURITY_REVIEWS.md).
EXCLUDED = {
    "py/clear-text-logging-sensitive-data",
    "py/clear-text-storage-sensitive-data",
    "py/weak-sensitive-data-hashing",
    "py/bind-socket-all-network-interfaces",
    "py/overly-large-range",
}


def test_the_tests_are_left_out_and_nothing_else():
    assert "config-file: ./.github/codeql/codeql-config.yml" in FLOW
    paths = CONFIG.split("paths-ignore:", 1)[1].split("query-filters:", 1)[0]
    assert re.findall(r"^  - (\S+)$", paths, re.M) == ["tests"]
    assert "paths:" not in CONFIG.replace("paths-ignore:", "") and "queries:" not in CONFIG


def test_only_the_kinds_answered_as_by_design_are_left_out():
    filters = CONFIG.split("query-filters:", 1)[1]
    excluded = re.findall(r"^  - exclude:\n      id: (\S+)$", filters, re.M)
    assert sorted(excluded) == sorted(EXCLUDED)
    assert filters.count("exclude:") == len(EXCLUDED) and "include:" not in filters
    # Where a fault in the home server would show stays looked for.
    for kept in ("py/path-injection", "py/xml-bomb", "py/command-line-injection",
                 "py/full-ssrf", "py/insecure-protocol"):
        assert kept not in CONFIG


def test_every_action_is_pinned_by_its_commit():
    uses = re.findall(r"uses: (\S+)(.*)", FLOW)
    assert len(uses) == 3
    for ref, rest in uses:
        assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", ref), ref
        assert re.match(r"\s+# v\d", rest), ref
    assert len({ref.split("@")[1] for ref, _ in uses if ref.startswith("github/codeql-action/")}) == 1


def test_it_writes_only_its_results_and_never_runs_on_testing():
    assert re.search(r"^permissions:\n  contents: read\n\n", FLOW, re.M)
    job = FLOW.split("\njobs:\n", 1)[1]
    assert "security-events: write" in job and job.count(": write") == 1
    assert "persist-credentials: false" in job
    trigger = FLOW.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
    assert "testing" not in trigger and trigger.count("branches: [main]") == 2
    assert "pull_request_target" not in FLOW
