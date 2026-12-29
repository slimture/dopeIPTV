"""Where the app's memory goes, for Nerd > Diagnostics and the error report,
no Qt.

Linux says it in /proc: the process's resident memory split into what is
the app's own (``RssAnon``: Python's objects, Qt's, the player's caches, the
decoders' frames, the GPU driver's buffers), what is files it maps
(``RssFile``: the libraries) and what is shared (``RssShmem``), and per
mapping - grouped here by the file's own name, never a path, so the
largest libraries (a GPU driver's, Qt's, the player's) and the anonymous
memory stand out (``mappings``). ``trim`` hands back to the system what
glibc's malloc keeps free but held (``malloc_trim``): how much that was
says whether memory is in use or only held. Elsewhere only the peak is
known (``resource``), or nothing.

Every number is read as from outside - a line that is not one is passed
over, never an error - and nothing names a person's file or folder.
"""
from __future__ import annotations

import ctypes
import os
import sys
from typing import Any, Callable

#: The fields of /proc/self/status said, in kB as the kernel gives them.
FIELDS = ("VmRSS", "RssAnon", "RssFile", "RssShmem", "VmSwap", "Threads")
#: The largest mappings named.
TOP = 8
#: A mapping's name is never longer than this.
NAME_MAX = 60
#: /proc/self/smaps is read no further than this (a process with very many
#: mappings).
SMAPS_MAX = 32 * 1024 * 1024


def status(text: str) -> dict[str, int]:
    """FIELDS from /proc/self/status's *text*: kB, Threads a count."""
    out: dict[str, int] = {}
    for line in text.splitlines():
        key, _sep, rest = line.partition(":")
        if key in FIELDS:
            word = rest.split()[:1]
            if word and word[0].isdigit() and len(word[0]) <= 15:
                out[key] = int(word[0])
    return out


def _name(path: str) -> str:
    path = path.strip()
    if not path:
        return "anonymous"
    if path.startswith("["):
        return path[:NAME_MAX]
    deleted = path.endswith(" (deleted)")
    base = os.path.basename(path[: -len(" (deleted)")] if deleted else path) or path
    return (base + (" (deleted)" if deleted else ""))[:NAME_MAX]


def mappings(text: str, top: int = TOP) -> list[tuple[str, int]]:
    """The *top* largest resident mappings in /proc/self/smaps's *text*,
    grouped by their file's own name (``anonymous`` for none): (name, kB)."""
    sums: dict[str, int] = {}
    current: str | None = None
    for line in text.splitlines():
        head = line.split(None, 5)
        if len(head) >= 5 and "-" in head[0] and ":" in head[3]:
            current = _name(head[5] if len(head) == 6 else "")
        elif current is not None and line.startswith("Rss:"):
            word = line[4:].split()[:1]
            if word and word[0].isdigit() and len(word[0]) <= 15:
                sums[current] = sums.get(current, 0) + int(word[0])
    return sorted(sums.items(), key=lambda kv: (-kv[1], kv[0]))[:max(0, top)]


def _read(path: str, most: int = SMAPS_MAX) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read(most)
    except OSError:
        return ""


def trim(loader: Callable[[str], Any] = ctypes.CDLL) -> bool:
    """glibc's malloc_trim(0): what malloc holds free goes back to the
    system. False where there is no glibc."""
    if not sys.platform.startswith("linux"):
        return False
    try:
        return bool(loader("libc.so.6").malloc_trim(0))
    except (OSError, AttributeError):
        return False


def mb(kb: int) -> str:
    return f"{kb / 1024:.0f} MB"


def lines(parts: list[tuple[str, str]] | None = None, *,
          read: Callable[[str], str] = _read,
          trimmer: Callable[[], bool] = trim) -> list[str]:
    """The Memory section: the process (resident, its own, files, shared,
    swap, threads), what *parts* the window adds (the player's cache, the picture
    caches...), the largest mappings, and what malloc_trim handed back."""
    out = ["Memory:"]
    st = status(read("/proc/self/status"))
    if "VmRSS" not in st:
        try:
            import resource
            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            # macOS says bytes, Linux kB.
            out.append(f"  peak resident: {mb(peak // 1024 if sys.platform == 'darwin' else peak)}")
        except (ImportError, OSError, ValueError):
            out.append("  not measured on this system")
        out += [f"  {k}: {v}" for k, v in parts or []]
        return out
    out.append("  resident: " + mb(st["VmRSS"])
               + "".join(f", {label} {mb(st[key])}" for key, label in
                         (("RssAnon", "own"), ("RssFile", "files"), ("RssShmem", "shared"))
                         if key in st))
    if st.get("VmSwap"):
        out.append(f"  swapped out: {mb(st['VmSwap'])}")
    if "Threads" in st:
        out.append(f"  threads: {st['Threads']}")
    out += [f"  {k}: {v}" for k, v in parts or []]
    top = mappings(read("/proc/self/smaps"))
    if top:
        out.append("  largest: " + ", ".join(f"{name} {mb(kb)}" for name, kb in top))
    if trimmer():
        after = status(read("/proc/self/status")).get("VmRSS")
        if after is not None:
            out.append(f"  handed back by malloc_trim: {mb(max(0, st['VmRSS'] - after))}"
                       f" (resident now {mb(after)})")
    return out
