"""Server mode's slots at the meeting point on dopeiptv.org, kept up to date
(docs/design/remote-access.md, section 5; core/meet.py). No Qt; a thread of
its own.

While devices away are let in (core/remote_find's switch, the API's
``remote``), every paired device that finds the server (``/info`` gives it
its find secret) has a slot there: the addresses ``/info`` would give it
now, sealed for it alone with the server's time, under the slot made from
its find secret. Written when those addresses change - looked at every
``LOOK_S`` - and every ``REFRESH_S`` (the site keeps a slot 14 days after
its last write), never while offline or from a modified build. A device
revoked, or one paired again with a new token, has its old slot taken
away; reach from away turned off takes every slot away
(``MeetKeeper(..., clear=True)``) - after a restart too, from the slots
kept (``K_SLOTS``: each slot and when it was written, this computer's
alone, never synced nor in a backup - core/sync.py, core/backup.py).

It also asks the site's ``whoami`` every ``WHOAMI_S``: the address the
internet sees this network come from - its outside IPv4 - which ``/info``
then names beside the router's (``ApiServer.note_outside_v4``); an answer
that is not an address on the internet (asked from inside the network that
hosts the site) is none. Nothing about anyone goes there: the slot, the
write credential and the sealed bytes (core/meet.py); the find secrets and
hidden names are kept from the site (``meet.never_sent``) and the log.
Neither a slot nor an address is logged.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from typing import Any

from ..core import build_check, meet, offline, remote_find, sync
from ..core.log import log

K_SLOTS = "nerd_server_meet_slots"
#: At most so many devices have a slot (the design's limit per server).
SLOTS_MAX = 64
#: The longest K_SLOTS read.
KEPT_MAX = 16 * 1024
#: How often the addresses are looked at, the first look after START_S.
LOOK_S = 60.0
START_S = 5.0
#: How often the site's whoami is asked.
WHOAMI_S = 900.0
#: A slot written again after so long though nothing changed.
REFRESH_S = 6 * 3600.0
#: After the site did not answer, the next try.
RETRY_S = 300.0
_SLOT = re.compile(r"[0-9a-f]{64}")
_DIGEST = re.compile(r"[0-9a-f]{16}")


def kept_slots(settings: Any) -> dict[str, dict[str, Any]]:
    """The slots written, as kept - read as from outside ({} for none)."""
    from ..core.safe_json import loads
    try:
        raw = settings.value(K_SLOTS, "")
    except Exception:  # noqa: BLE001 - settings that fail: none kept
        return {}
    if not isinstance(raw, str) or not raw or len(raw) > KEPT_MAX:
        return {}
    try:
        got = loads(raw)
    except ValueError:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for slot, row in got.items() if isinstance(got, dict) else ():
        if len(out) >= SLOTS_MAX or not (isinstance(slot, str) and _SLOT.fullmatch(slot)):
            continue
        row = row if isinstance(row, dict) else {}
        w, d = row.get("w"), row.get("d")
        out[slot] = {"w": w if isinstance(w, int) and not isinstance(w, bool) and w > 0 else 0,
                     "d": d if isinstance(d, str) and _DIGEST.fullmatch(d) else ""}
    return out


def digest_of(rows: list[dict[str, Any]]) -> str:
    """What a slot's addresses are, told apart without keeping them."""
    text = json.dumps(rows, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


class MeetKeeper:
    """The API's slots at the meeting point (the module's docstring); with
    *clear*, only every kept slot taken away, then it ends."""

    def __init__(self, api: Any, clear: bool = False) -> None:
        self.api = api
        self._clear = clear
        self._clear_on_stop = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._whoami_at: float | None = None
        self._said: set[str] = set()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="meet-keeper", daemon=True)
        self._thread.start()

    def stop(self, clear: bool = False, wait: float = 0.0) -> None:
        """Stopped - with *clear*, every slot taken away first, on its own
        thread (waited for *wait* seconds at most)."""
        self._clear_on_stop = clear
        self._stop.set()
        t = self._thread
        if t is not None and wait > 0:
            t.join(wait)

    def alive(self) -> bool:
        t = self._thread
        return t is not None and t.is_alive()

    # -- its thread ------------------------------------------------------------------------
    def _run(self) -> None:
        try:
            if self._clear:
                self._take_all_away()
                return
            wait = START_S
            while not self._stop.wait(wait):
                wait = self._tick()
            if self._clear_on_stop:
                self._take_all_away()
        except Exception as e:  # noqa: BLE001 - never takes the server down
            log.warning("server: the meeting point's keeper stopped (%s)", type(e).__name__)

    def _say_once(self, key: str, words: str) -> None:
        if key not in self._said:
            self._said.add(key)
            log.info("server: %s", words)

    def _may(self) -> bool:
        if not build_check.allowed():
            self._say_once("modified", "the meeting point is not used from a modified build")
            return False
        return not offline.on()

    def _kept(self) -> dict[str, dict[str, Any]]:
        store = self.api.store
        with store.lock:
            return kept_slots(store.settings)

    def _save(self, kept: dict[str, dict[str, Any]]) -> None:
        store = self.api.store
        text = json.dumps(kept, sort_keys=True, separators=(",", ":")) if kept else ""
        with store.lock:
            if str(store.settings.value(K_SLOTS, "") or "") == text:
                return
            store.settings.setValue(K_SLOTS, text)
            try:
                store.settings.sync()
            except Exception:  # noqa: BLE001 - a test's store has none
                pass

    def _failed(self, e: sync.SyncError) -> float:
        kind = getattr(e, "kind", "")
        if kind == "modified":
            self._say_once("modified", "the meeting point is not used from a modified build")
            return 3600.0
        if kind == "refused":
            self._say_once("refused", "the meeting point refused a slot's write credential")
            return REFRESH_S
        if kind == "full":
            self._say_once("full", "the meeting point has no room for a new slot now")
            return 3600.0
        log.info("server: the meeting point did not answer (%s) - tried again later", kind)
        return RETRY_S

    def _tick(self) -> float:
        """One look: gone devices' slots taken away, whoami when due, every
        slot whose addresses changed (or are old) written. The next wait."""
        if not self._may():
            return LOOK_S
        api = self.api
        master = api.meet_master()
        if not master:
            return LOOK_S
        current: dict[str, tuple[Any, bytes]] = {}
        for dev, find in api.finding_devices()[:SLOTS_MAX]:
            meet.never_sent(find, remote_find.hidden_name(find))
            current[meet.slot_of(find)] = (dev, find)
        kept = self._kept()
        try:
            for slot in [s for s in kept if s not in current]:
                meet.delete(master, slot)
                kept.pop(slot, None)
                log.info("server: a slot at the meeting point taken away (its device is gone)")
            now = time.monotonic()
            if self._whoami_at is None or now - self._whoami_at >= WHOAMI_S:
                self._whoami_at = now
                try:
                    api.note_outside_v4(meet.whoami())
                except sync.SyncError:
                    pass                # the writes below say whether the site answers
            wrote = 0
            for slot, (dev, find) in current.items():
                if self._stop.is_set():
                    break
                view = api.remote_view(dev)
                if not view or not view.get("on"):
                    continue
                rows = list(view.get("addresses") or [])
                d = digest_of(rows)
                k = kept.get(slot)
                if k is not None and k["d"] == d and time.time() - k["w"] < REFRESH_S:
                    continue
                meet.put(master, slot, meet.seal(find, int(api.clock()), rows))
                kept[slot] = {"w": int(time.time()), "d": d}
                wrote += 1
            if wrote:
                log.info("server: %d slot%s at the meeting point written", wrote,
                         "" if wrote == 1 else "s")
        except sync.SyncError as e:
            self._save(kept)
            return self._failed(e)
        except ValueError as e:         # addresses that would not fit a slot
            self._say_once("big", f"a device's addresses do not fit a slot ({e})")
        self._save(kept)
        return LOOK_S

    def _take_all_away(self) -> None:
        """Every kept slot taken away - reach from away is off. One that the
        site did not answer for stays kept, taken away at the next start."""
        kept = self._kept()
        if not kept:
            return
        if not build_check.allowed() or offline.on():
            return
        master = self.api.meet_master()
        if not master:
            return
        for slot in list(kept):
            try:
                meet.delete(master, slot)
            except sync.SyncError as e:
                log.info("server: the meeting point did not answer (%s) - its slots are "
                         "taken away later", getattr(e, "kind", ""))
                break
            kept.pop(slot)
        self._save(kept)
        if not kept:
            log.info("server: every slot at the meeting point taken away")
