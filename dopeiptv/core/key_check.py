"""A ClearKey stream played with a key that does not fit, no Qt.

CENC has no check of its own that a key is right: a stream decrypted with
a wrong one - its key id right, the key not - is refused nowhere, and the
picture would be a mess of blocks. The player looks at its pictures itself
and says so in these words, which media/key_watch.py listens for. Where a key
id does not match the manifest the diagnosis says so before anything plays
(providers/diagnostics.body_reason).
"""
from __future__ import annotations

OWN, OWN_WORDS = "dopeplayer", "the key does not fit"


def said_outright(prefix: str, text: str) -> bool:
    """The player's own word that the key does not fit."""
    return prefix == OWN and OWN_WORDS in text
