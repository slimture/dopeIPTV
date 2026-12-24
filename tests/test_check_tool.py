"""tools/check.py: the checks before a push, and which tests go with a change."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _check():
    spec = importlib.util.spec_from_file_location("check_tool", ROOT / "tools" / "check.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_tests_of_a_change_are_those_that_name_its_module():
    texts = {"tests/test_a.py": "from dopeiptv.core import recording\n",
             "tests/test_b.py": "from dopeiptv.core import recordings_of_mine\n",
             "tests/test_c.py": "import json\n"}
    pick = _check().tests_of
    assert pick(["dopeiptv/core/recording.py"], texts) == ["tests/test_a.py"]
    assert pick(["tests/test_c.py", "README.md"], texts) == ["tests/test_c.py"]
    assert pick(["dopeiptv/ui/__init__.py", "docs/x.md"], texts) == []


def test_a_run_has_a_home_of_its_own_and_none_of_the_desktops(tmp_path, monkeypatch):
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    env = _check().environment(str(tmp_path / "1"))
    assert "WAYLAND_DISPLAY" not in env and env["QT_QPA_PLATFORM"] == "offscreen"
    for key in ("HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR"):
        assert env[key].startswith(str(tmp_path)) and os.path.isdir(env[key])
    assert env["DBUS_SESSION_BUS_ADDRESS"] == "unix:path=/dev/null"
