"""Profile-level visibility for optional commands. No command starts an automatic job."""
from __future__ import annotations

from typing import Any

NAMES = ("sport", "channels", "subtitles", "recording", "folders", "tips", "virtual", "multiview")
PREFIX = "optional_tool_"


def enabled(settings: Any, name: str) -> bool:
    if name not in NAMES:
        return False
    read = getattr(settings, "value", None)
    if read is None:
        return True
    return str(read(PREFIX + name, "true")).lower() not in ("false", "0", "off")


def set_enabled(settings: Any, name: str, on: bool) -> None:
    if name not in NAMES or type(on) is not bool:
        raise ValueError("invalid tool preference")
    settings.setValue(PREFIX + name, "true" if on else "false")
