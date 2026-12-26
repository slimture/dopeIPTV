"""What the player has learnt of each channel, kept till the next time it plays.

The player gives a short text (how uneven the stream came, how long its
server was silent) and takes it back before the same channel is opened. The
channel is kept under a keyed hash of its address: the address itself, which
holds the login, is never written. Nothing is read or kept of a private
playback, and nothing here can stop a channel from playing.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import threading
from pathlib import Path

from ..core import privacy
from ..core.log import log
from ..core.source_files import write_private

#: So many channels are kept; the one played longest ago goes first.
MOST = 2000
_LONGEST = 500


def _path() -> Path:
    from ..core.app_folders import data
    return data() / "channel_memory.json"


class ChannelMemory:
    def __init__(self, path: Path | None = None) -> None:
        self._path = path or _path()
        self._lock = threading.Lock()
        self._salt = ""
        self._kept: dict[str, str] | None = None        # read the first time

    def _load(self) -> dict[str, str]:
        if self._kept is None:
            self._kept = {}
            try:
                data = json.loads(self._path.read_text("utf-8"))
                salt, kept = data["salt"], data["channels"]
                if isinstance(salt, str) and len(salt) == 32 and isinstance(kept, dict):
                    self._salt = salt
                    self._kept = {k: v for k, v in kept.items() if isinstance(v, str) and len(v) < _LONGEST}
            except FileNotFoundError:
                pass
            except Exception as e:
                log.info("channel memory: begun afresh (%s)", type(e).__name__)
            self._salt = self._salt or secrets.token_hex(16)
        return self._kept

    def _key(self, url: str) -> str:
        return hashlib.blake2b(url.encode("utf-8", "replace"), key=bytes.fromhex(self._salt), digest_size=16).hexdigest()

    def recall(self, url: str) -> str:
        """What is known of the channel at *url*, or nothing."""
        with self._lock:
            kept = self._load()
            return "" if privacy.withheld() else kept.get(self._key(url), "")

    def keep(self, url: str, text: str | None) -> None:
        if not text or len(text) >= _LONGEST:
            return
        with self._lock:
            kept = self._load()
            key = self._key(url)
            if privacy.withheld() or kept.get(key) == text:
                return
            kept.pop(key, None)
            kept[key] = text                             # the newest last
            while len(kept) > MOST:
                del kept[next(iter(kept))]
            try:
                write_private(str(self._path), json.dumps({"salt": self._salt, "channels": kept}).encode())
            except OSError as e:
                log.info("channel memory: not kept (%s)", type(e).__name__)
