"""``dopeiptv --pair``: a source brought to a computer without a window - a
NAS, a container, a server in a cupboard - from its terminal (headless.py
runs it after the start's own steps: the settings this user's alone, the
build's verdict asked for).

It asks for the short code another computer shows under Settings > Sync
between computers > Add another computer (core/sync_pair.py) - or the long
sync code itself - on the terminal, never as an argument: whatever is in a
program's arguments every account on the computer reads (AGENTS.md rule 8).
The code is never logged (core/sync_pair.derive and core/sync.keep_secret
give it to the log's mask) nor sent (only what is made of it). Its package
is taken as the window's join takes it - the same checks, the same errors,
never from a modified build - and the first round runs here and now
(services/server_sync.run_round): the sources and the household's settings
come, a copy older than core/sync.STALE_DAYS only once the person typed
yes (no is the default, as the window's), and the sync code is stored
where the window keeps it only once that round came back. The connection
settings sync holds back (core/sync.hold_back: a playlist's proxy, headers,
address rewrite...) are shown and taken only with a typed yes; otherwise
they wait, as a running server leaves them. A running ``dopeiptv
--server`` takes the code up at its next look and keeps in step.

Every word from outside - a source's name, a value sync brought - is shown
with its control characters escaped (``printable``): a name that carries a
terminal's escape sequence moves no cursor and colours nothing.
"""
from __future__ import annotations

import getpass
import logging
import os
import threading
import unicodedata
from pathlib import Path
from typing import Any

from .core.log import log
from .i18n import tr

#: The commands this module answers (headless.py starts them).
PAIR = "--pair"


class Console:
    """The terminal: what is asked, what is said. Tests hand in their own."""

    def ask(self, prompt: str) -> str | None:
        """A line typed after *prompt* - shown as it is typed; None when
        there is none to read (Ctrl+D, Ctrl+C, no terminal)."""
        try:
            return input(prompt)
        except (EOFError, KeyboardInterrupt):
            self.say()
            return None

    def secret(self, prompt: str) -> str | None:
        """A line typed after *prompt* without its echo (getpass)."""
        try:
            return getpass.getpass(prompt)
        except (EOFError, KeyboardInterrupt):
            self.say()
            return None

    def say(self, text: str = "") -> None:
        print(text, flush=True)


#: Characters that turn text round or over on a terminal: shown escaped.
_BIDI = frozenset({*range(0x202A, 0x202F), *range(0x2066, 0x206A), 0x200E, 0x200F, 0x061C})


def printable(text: Any) -> str:
    """Words from outside as a terminal may show them: every control
    character (an escape sequence's start among them, a line's end) and
    every mark that turns text round written out as ``\\x1b``, ``\\u202e``."""
    out = []
    for ch in str(text):
        o = ord(ch)
        if unicodedata.category(ch) == "Cc" or o in _BIDI:
            out.append(f"\\x{o:02x}" if o < 0x100 else f"\\u{o:04x}")
        else:
            out.append(ch)
    return "".join(out)


def _fold(text: str) -> str:
    """*text* as an answer is compared: no accent, no case, no space round it."""
    decomposed = unicodedata.normalize("NFKD", text.strip())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()


def yes(console: Console, question: str) -> bool:
    """*question* asked; True only for the word for yes typed (the app's
    language's, or "yes" / "y") - anything else, or nothing, is no."""
    word = tr("cli_yes")
    got = console.ask(question + "\n" + tr("cli_ask_yes", yes=word) + " ")
    return got is not None and _fold(got) in {_fold(word), "yes", "y"}


def _mb(n: int) -> str:
    return f"{n / 1_000_000:.1f} MB"


def why(kind: str, size: int = 0) -> str:
    """Why a pair code or the first round brought nothing (core/sync.SyncError's
    kind), in the person's words - nothing is tried again by itself here."""
    from .core import build_check, sync
    if kind == "modified":
        return build_check.notice("sync")
    if kind == "pair":
        return tr("sync_err_pair")
    if kind == "net":
        return tr("sync_pair_net")
    if kind == "big":
        return tr("sync_err_big", size=_mb(size), limit=_mb(sync.MAX_BLOB))
    if kind in ("read", "newer", "none", "stale"):
        return tr(f"sync_err_{kind}")
    return tr("onb_sync_err_other")


def quiet_log() -> None:
    """The terminal is the person's conversation: the log's lines on it from
    warnings up only, unless DOPEIPTV_LOG asks for more (a log file, if one
    is kept, has everything)."""
    if os.environ.get("DOPEIPTV_LOG"):
        return
    for h in log.handlers:
        if type(h) is logging.StreamHandler:
            h.setLevel(logging.WARNING)


def window_runs(settings: Any) -> bool:
    """Whether the app's window runs on this computer (its presence among
    the recordings' claims, core/rec_claims.py) - False when that cannot be
    known."""
    from .core import rec_claims
    claims = rec_claims.for_settings(settings, rec_claims.SERVER)
    try:
        return claims is not None and claims.present(rec_claims.WINDOW)
    except OSError:
        return False


def pair(settings: Any, lock: Any, console: Console, *, endpoint: str | None = None,
         pair_endpoint: str | None = None, path: Path | None = None,
         window: bool | None = None) -> int:
    """``dopeiptv --pair``: this computer joins the household's sync with the
    code typed, and the sources come. 0 once joined, 1 when not (said why).
    *endpoint*, *pair_endpoint*, *path*: the tests' stand-ins for the site
    and the state file; *window*: whether the app's window runs (asked of
    the claims when None) - it joins from its own Settings instead."""
    from .core import sync, sync_pair
    from .services import server_sync
    if window if window is not None else window_runs(settings):
        console.say(tr("cli_window_runs"))
        return 1
    with lock:
        settings.sync()
        on = sync.code_of(settings) is not None
    if on and not yes(console, tr("cli_pair_replace")):
        console.say(tr("cli_nothing_changed"))
        return 1
    text = console.ask(tr("sync_join_prompt") + " ")
    if text is None or not text.strip():
        console.say(tr("cli_nothing_changed"))
        return 1
    kind = sync_pair.code_kind(text)
    raw: bytes | None = None
    if kind == "pair":
        console.say(tr("sync_pair_fetching"))
        try:
            raw = sync_pair.take(text, pair_endpoint)
        except sync.SyncError as e:
            console.say(why(e.kind))
            return 1
        except Exception as e:      # noqa: BLE001 - said to the person, never a traceback
            log.info("sync: a pair code not taken (%s)", type(e).__name__)
            console.say(why("fail"))
            return 1
    elif kind == "sync":
        raw = sync.parse_code(text)
    del text
    if raw is None:
        console.say(tr("sync_code_bad"))
        return 1
    sync.keep_secret(raw)
    state = sync.State(path if path is not None else sync.state_path(), sync.derive(raw)[0])
    state.fresh = state.joining = True
    try:
        try:
            server_sync.run_round(settings, lock, state, raw, endpoint, join=True)
        except sync.SyncError as e:
            if e.kind != "stale":
                raise
            # A copy a month old for a computer new to it: asked first, as
            # the window asks - no, the default, leaves sync off.
            if not yes(console, tr("sync_stale_ask", n=sync.age_days(e.saved))):
                log.info("sync: not joined - the copy there was %d days old",
                         sync.age_days(e.saved))
                console.say(tr("sync_err_stale"))
                return 1
            server_sync.run_round(settings, lock, state, raw, endpoint, stale_ok=True,
                                  join=True)
    except sync.SyncError as e:
        log.info("sync: not joined (%s)", e.kind)
        console.say(why(e.kind, e.size))
        return 1
    except Exception:
        log.warning("sync: not joined", exc_info=True)
        console.say(why("fail"))
        return 1
    _came(settings, lock, console)
    _held(settings, lock, state, console)
    return 0


def _came(settings: Any, lock: Any, console: Console) -> None:
    """What the server has now, plainly: how many sources, and their names."""
    from .core.stores import PlaylistStore
    with lock:
        names = [str(p.get("name") or "?") for p in PlaylistStore(settings).playlists()
                 if p.get("kind") != "local"]
    if not names:
        console.say(tr("cli_joined_none"))
        return
    console.say(tr("cli_joined_one") if len(names) == 1 else tr("cli_joined", n=len(names)))
    for name in names:
        console.say("  • " + printable(name))


def _held(settings: Any, lock: Any, state: Any, console: Console) -> None:
    """The connection settings the round did not put in place (core/sync.
    held_changes): shown - what sync brought, as the window's review shows
    it - and taken only with a typed yes; otherwise they wait."""
    from .core import restore_words, sync
    from .core.stores import PlaylistStore
    with lock:
        changes = sync.held_changes(PlaylistStore(settings), state.held)
    if not changes:
        return
    what = ", ".join(dict.fromkeys(restore_words.label(s) for c in changes for s in c.settings))
    console.say()
    console.say(tr("sync_held", name=", ".join(printable(c.name) for c in changes), what=what))
    for c in changes:
        console.say(printable(c.name))
        for name, _here, there in c.rows:
            console.say(f"  {restore_words.label(name)}:")
            for line in (there or "-").splitlines():
                console.say("    " + printable(line))
    if not yes(console, tr("cli_held_take")):
        return
    with lock:
        settings.sync()
        sync.take_held(PlaylistStore(settings), state.held, changes)
        sync.write_private(state.path, state.dump())
        settings.sync()


def main(argv: list[str], settings: Any, lock: Any = None,
         console: Console | None = None) -> int:
    """The command *argv* asks for, on the settings the start opened."""
    console = console or Console()
    lock = lock if lock is not None else threading.RLock()
    return pair(settings, lock, console)
