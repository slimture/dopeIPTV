"""The person's scripts as they are kept, and which are on.

``own_scripts`` is a JSON list, each with its id, name and text. Which are on
is kept apart (``own_scripts_on``), by the text that was agreed to: a script
from a backup, or one whose text was changed behind the app, is off until the
person has seen what it can do and turned it on. That key is never in a
backup (core/backup.py) and neither syncs.
"""
from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass
from typing import Any

from .own_script import MAX_CODE

KEY = "own_scripts"
ON_KEY = "own_scripts_on"
MOST = 50
MAX_NAME = 60


@dataclass(frozen=True)
class Script:
    id: str
    name: str
    code: str


def _sum(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def _json(settings: Any, key: str, kind: type) -> Any:
    raw = settings.value(key, "")
    try:
        out = json.loads(raw) if isinstance(raw, str) and len(raw) < 8 * MOST * MAX_CODE else None
    except (ValueError, RecursionError):
        out = None
    return out if isinstance(out, kind) else kind()


class ScriptStore:
    def __init__(self, settings: Any) -> None:
        self._settings = settings

    def all(self) -> list[Script]:
        out: list[Script] = []
        for each in _json(self._settings, KEY, list)[:MOST]:
            if isinstance(each, dict) and all(isinstance(each.get(k), str) for k in ("id", "name", "code")):
                script = Script(each["id"][:40], each["name"][:MAX_NAME], each["code"])
                if script.id and len(script.code) <= MAX_CODE and script.id not in {s.id for s in out}:
                    out.append(script)
        return out

    def get(self, id: str) -> Script | None:
        return next((s for s in self.all() if s.id == id), None)

    def is_on(self, script: Script) -> bool:
        return _json(self._settings, ON_KEY, dict).get(script.id) == _sum(script.code)

    def _keep(self, scripts: list[Script]) -> None:
        self._settings.setValue(KEY, json.dumps([vars(s) for s in scripts], ensure_ascii=False))

    def add(self, name: str, code: str) -> Script | None:
        """A new one, off. None when there are too many."""
        scripts = self.all()
        if len(scripts) >= MOST:
            return None
        script = Script(secrets.token_hex(8), name.strip()[:MAX_NAME] or "?", code[:MAX_CODE])
        self._keep([*scripts, script])
        return script

    def change(self, id: str, name: str, code: str) -> Script | None:
        """Another name or text. A changed text is off until ``turn``."""
        scripts = self.all()
        new = Script(id, name.strip()[:MAX_NAME] or "?", code[:MAX_CODE])
        if id not in {s.id for s in scripts}:
            return None
        self._keep([new if s.id == id else s for s in scripts])
        return new

    def remove(self, id: str) -> None:
        self._keep([s for s in self.all() if s.id != id])
        self.turn(id, False)

    def turn(self, id: str, on: bool) -> None:
        """On, as its text is now, or off."""
        script, was = self.get(id), _json(self._settings, ON_KEY, dict)
        known = {s.id for s in self.all()}
        now = {k: v for k, v in was.items() if k in known and k != id}
        if on and script is not None:
            now[id] = _sum(script.code)
        if now != was:
            self._settings.setValue(ON_KEY, json.dumps(now))
