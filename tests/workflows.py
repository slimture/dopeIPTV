"""The build workflows (.github) as text, for the tests that read them. A
copy of the app without that folder - the one the app's own player is tried
in - has none to check: those tests are skipped there, and say why. With the
folder there, a workflow that is missing fails as it always has."""
from __future__ import annotations

from pathlib import Path

import pytest

FOLDER = Path(__file__).resolve().parent.parent / ".github"
WHY = "no .github folder in this copy of the app: there is no build workflow to check"


def here() -> bool:
    return FOLDER.is_dir()


def need(module: bool = False) -> None:
    """Skips the test - or the whole *module*, asked for at its top."""
    if not here():
        pytest.skip(WHY, allow_module_level=module)


def read(name: str) -> str:
    """The workflow file *name* (release.yml, ...)."""
    need()
    return (FOLDER / "workflows" / name).read_text(encoding="utf-8")
