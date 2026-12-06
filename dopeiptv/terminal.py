"""``dopeiptv --pair``, ``dopeiptv --restore <file>`` and ``dopeiptv
--sync-review``: a source brought to a computer without a window - a NAS, a
container, a server in a cupboard - from its terminal, and what sync held
back answered there (headless.py runs them after the start's own steps: the
settings this user's alone, the build's verdict asked for).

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

``--restore`` reads a backup (core/backup.read_any) - in Docker a file the
person put in /config -, asks for its password without echo when it has
one (getpass) and opens it as the window does (Locked.unlock: a wrong
password asked again, a file that is no backup said why), shows what it
holds and what it leaves as it is here (core/restore_words, the window's
words), and each risky thing it would bring - a command after a recording,
server mode's adult channels, other networks, a sync code, a source's
proxy... (core/backup.risky_choices) - is brought only with a typed yes,
none by default (backup.without). Then, asked once more, it goes back over
everything here, as the window's "Replace everything" does: at once when
neither a ``dopeiptv --server`` nor the app's window runs on this computer
- else it is staged (backup.stage) and goes in place as either starts next
(core/backup.put_back_waiting, before anything reads the settings): a
running server or window holds its recordings and stores in memory and
would write them over a restore made under it. Either way sync, if it is
on, joins again as a new computer (core/sync.rejoin). Nothing of the
backup goes to the internet.

``--sync-review`` shows, per playlist, each connection setting sync held
back (core/sync.held_changes) as it is here and as the synced copy has it,
in the window's review's words (ui/sync_review.py; core/restore_words.
held_label), and asks Apply or Keep mine, Keep mine the default. Apply
takes them as the window's does (core/sync.take_held). Keep mine forgets
what this computer has a value of its own for - that value goes to the
others with the next round, as the window's Keep mine sends it - and leaves
waiting what it has none of (core/sync.keep_own): a server that joined came
without them, and forgetting them would take them away from every computer.
A running ``dopeiptv --server`` reads the state file again at its next look.

Every word from outside - a source's name, a value sync brought, a
backup's settings - is shown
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
RESTORE = "--restore"
SYNC_REVIEW = "--sync-review"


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
    what = ", ".join(dict.fromkeys(restore_words.held_label(s)
                                   for c in changes for s in c.settings))
    console.say()
    console.say(tr("sync_held", name=", ".join(printable(c.name) for c in changes), what=what))
    for c in changes:
        console.say(printable(c.name))
        for name, _here, there in c.rows:
            console.say(f"  {restore_words.held_label(name)}:")
            for line in (there or "-").splitlines():
                console.say("    " + printable(line))
    if not yes(console, tr("cli_held_take")):
        return
    with lock:
        settings.sync()
        sync.take_held(PlaylistStore(settings), state.held, changes)
        sync.write_private(state.path, state.dump())
        settings.sync()


def _shown(text: str) -> list[str]:
    """A value from sync as lines to show, each with its control characters
    escaped; "Not set" for none."""
    return [printable(line) for line in text.splitlines()] if text else [tr("sync_review_none")]


def sync_review(settings: Any, lock: Any, console: Console, *, path: Path | None = None,
                window: bool | None = None) -> int:
    """``dopeiptv --sync-review``: the connection settings sync held back,
    shown per playlist and answered - Apply, or Keep mine (the default).
    0 when looked at (or none waits), 1 when it cannot be (said why).
    *path*: the tests' state file; *window*: whether the app's window runs
    (asked of the claims when None) - its own review is then the place."""
    from .core import restore_words, sync
    from .core.stores import PlaylistStore
    if window if window is not None else window_runs(settings):
        console.say(tr("cli_review_window"))
        return 1
    with lock:
        settings.sync()
        raw = sync.code_of(settings)
    if raw is None:
        console.say(tr("cli_review_off"))
        return 1
    state = sync.State.load(path if path is not None else sync.state_path(),
                            sync.derive(raw)[0])
    with lock:
        store = PlaylistStore(settings)
        settled = sync.settle_held(store, state.held)
        changes = sync.held_changes(store, state.held)
    if settled:
        sync.write_private(state.path, state.dump())
    if not changes:
        console.say(tr("cli_review_none"))
        return 0
    console.say(tr("sync_review_title"))
    console.say(tr("sync_review_intro"))
    console.say(tr("sync_review_warn"))
    for c in changes:
        console.say()
        console.say(printable(c.name))
        for name, here, there in c.rows:
            console.say(f"  {restore_words.held_label(name)}")
            for caption, value in ((tr("sync_review_here"), here),
                                   (tr("sync_review_new"), there)):
                lines = _shown(value)
                console.say(f"    {caption}: {lines[0]}")
                for line in lines[1:]:
                    console.say("      " + line)
        apply = yes(console, tr("cli_review_apply", name=printable(c.name)))
        still: set[str] = set()
        with lock:
            settings.sync()
            if apply:
                sync.take_held(PlaylistStore(settings), state.held, [c])
            else:
                _gone, still = sync.keep_own(state.held, [c])
            sync.write_private(state.path, state.dump())
            settings.sync()
        if still:
            console.say(tr("cli_review_still", what=", ".join(
                restore_words.held_label(n) for n in sorted(still))))
    return 0


def others_run(settings: Any) -> bool:
    """Whether a ``dopeiptv --server`` or the app's window runs on this
    computer (their presence among the recordings' claims) - True when that
    cannot be known: a restore then waits for their next start."""
    from .core import rec_claims
    claims = rec_claims.for_settings(settings, rec_claims.SERVER)
    if claims is None:
        return True
    try:
        return claims.present(rec_claims.SERVER) or claims.present(rec_claims.WINDOW)
    except OSError:
        return True


def _when(created: str) -> str:
    from datetime import datetime
    try:
        return datetime.fromisoformat(created).astimezone().strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OverflowError, OSError):
        return printable(created) or "?"


def _unlock(locked: Any, console: Console) -> Any:
    """A backup with a password opened with the one typed, without its
    echo; a wrong one - or a changed file, never told apart - said and asked
    again. None when none was typed or what it opened is no backup."""
    from .core import backup, restore_words
    console.say(tr("restore_pw_ask"))
    while True:
        password = console.secret(tr("login_password") + ": ")
        if not password:
            console.say(tr("cli_nothing_changed"))
            return None
        console.say(tr("restore_unlocking"))
        try:
            return locked.unlock(password)
        except backup.BackupError as e:
            if e.reason != "password":
                log.warning("restore: what the password opened is refused (%s)", e.reason)
                console.say(restore_words.refusal(e.reason, e.detail))
                return None
            log.info("restore: the password did not open the backup")
            console.say(tr("restore_pw_wrong"))
        finally:
            password = None


def restore(settings: Any, console: Console, file: str | None, *, others: bool | None = None,
            pending: str | None = None, state: Path | None = None,
            stores: Any = None) -> int:
    """``dopeiptv --restore <file>``: the backup in *file* put back over
    everything here. 0 when it is in place or waits for the next start, 1
    when not (said why), 2 for no file named. *others*: whether a server or
    the window runs (asked of the claims when None); *pending*, *state*,
    *stores*: the tests' stand-ins for the waiting file, sync's state and the
    settings files."""
    from .core import backup, restore_words, sync
    if not file:
        console.say(tr("cli_restore_usage"))
        return 2
    try:
        got = backup.read_any(file)
    except backup.BackupError as e:
        log.warning("restore: %s", e)
        console.say(restore_words.refusal(e.reason, e.detail))
        return 1
    b = _unlock(got, console) if isinstance(got, backup.Locked) else got
    if b is None:
        return 1
    if not backup.replaceable(b):
        console.say(tr("restore_cannot_replace"))
        return 1
    console.say(tr("restore_made", version=printable(b.app_version or "?"),
                   date=_when(b.created)))
    console.say(tr("restore_holds"))
    for line in restore_words.holds(backup.summary(b)):
        console.say("  • " + line)
    syncing = sync.code_of(settings) is not None
    for note in restore_words.notes(b, len(backup.missing_paths(b)), syncing):
        console.say(note)
    # What runs something, lets others in or sends the connections
    # elsewhere: each asked on its own, none brought unless yes is typed.
    lines = restore_words.risky_lines([(k, printable(v)) for k, v in backup.risky(b)],
                                      [(printable(n), keys) for n, keys in backup.risky_sources(b)])
    choices = backup.risky_choices(b)
    take: list[str] = []
    if lines and len(lines) == len(choices):
        console.say()
        console.say(tr("restore_risky"))
        for key, line in zip(choices, lines, strict=True):
            console.say("  • " + line)
            if yes(console, tr("cli_bring")):
                take.append(key)
    b = backup.without(b, take)
    if not yes(console, tr("cli_restore_go")):
        console.say(tr("cli_nothing_changed"))
        return 1
    try:
        path = backup.stage(b, pending)
    except (OSError, ValueError) as e:
        log.warning("restore: not staged: %s", e)
        console.say(tr("pl_export_failed", error=e))
        return 1
    if others if others is not None else others_run(settings):
        console.say(tr("cli_restore_staged"))
        return 0
    ok = backup.put_back_waiting(path, state, stores)
    settings.sync()
    if not ok:
        console.say(tr("restore_invalid"))
        return 1
    console.say(tr("restore_done_start"))
    return 0


def main(argv: list[str], settings: Any, lock: Any = None,
         console: Console | None = None) -> int:
    """The command *argv* asks for, on the settings the start opened."""
    console = console or Console()
    lock = lock if lock is not None else threading.RLock()
    if RESTORE in argv:
        i = argv.index(RESTORE)
        return restore(settings, console, argv[i + 1] if i + 1 < len(argv) else None)
    if SYNC_REVIEW in argv:
        return sync_review(settings, lock, console)
    return pair(settings, lock, console)
