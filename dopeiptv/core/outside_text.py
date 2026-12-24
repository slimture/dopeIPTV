"""Words from outside - a device's, a server's - as they are kept and shown.

One rule, so what one end takes out the other does too: a terminal's
escape, a right-to-left override, a line's end and the like never reach a
list, a log or a file.
"""

from __future__ import annotations

import unicodedata
from typing import Any

_OUT = frozenset(("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"))


def clean(value: Any, most: int) -> str:
    """*value* with control, format, private-use and separator characters
    taken out, runs of space made one, at most *most* characters; "" for
    anything that is no text. No more than four times *most* is read."""
    if not isinstance(value, str):
        return ""
    kept = []
    for ch in value[:most * 4]:
        cat = unicodedata.category(ch)
        if cat not in _OUT:
            kept.append(" " if cat == "Zs" else ch)
    return " ".join("".join(kept).split())[:most].strip()
