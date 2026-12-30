#!/usr/bin/env python3
"""Put a package that was built late into a test build that is out already.

    python3 -I -S tools/nightly_add.py sums VERSION SHA256SUMS PACKAGE
    python3 -I -S tools/nightly_add.py notes NAME NOTES.md

Run by nightly.yml's add-mac job: the Apple Silicon .dmg is built after the
rest when GitHub had no free Mac. *sums* adds the package to the test
build's checksum list, which is then signed again (tools/sign_sums.py) - so
the list as it is must first carry dopeIPTV's own signature (SHA256SUMS.sig
beside it), name nothing but this version's files, and not name the package:
a list someone changed on the release is never signed. *notes* takes the
package's name out of "Not in this build".
"""
import base64
import binascii
import hashlib
import importlib.util
import os
import re
import sys


def _load(name: str):
    here = os.path.dirname(os.path.abspath(__file__))
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(here, "..", "dopeiptv", "core", f"{name}.py"))
    if spec is None or spec.loader is None:
        sys.exit(f"dopeiptv/core/{name}.py not found")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


LINE = re.compile(r"[0-9a-f]{64} [ *]([A-Za-z0-9][A-Za-z0-9._+-]*)")
#: The packages whose name says no version.
PLAIN = {"docker-x86_64.tar.gz", "docker-aarch64.tar.gz"}


def signed(data: bytes, sig: str, keys) -> bool:
    ed25519 = _load("ed25519")
    try:
        raw = base64.b64decode(sig.strip(), validate=True)
    except (binascii.Error, ValueError):
        return False
    return any(ed25519.verify(base64.b64decode(k), data, raw) for k in keys)


def add(data: bytes, sig: str, version: str, name: str, digest: str, keys) -> bytes:
    """The list *data* with *name* added; ValueError where it must not be."""
    if not signed(data, sig, keys):
        raise ValueError("the test build's checksum list is not signed by dopeIPTV's key")
    whole = re.compile(r"(?<![0-9.])" + re.escape(version) + r"(?![0-9]|\.[0-9])")
    named = []
    for line in data.decode("ascii").splitlines():
        m = LINE.fullmatch(line)
        if not m:
            raise ValueError("a line of the checksum list that names no file")
        named.append(m.group(1))
    for n in (*named, name):
        if n not in PLAIN and not whole.search(n):
            raise ValueError(f"{n} is not of {version}")
    if name in named:
        raise ValueError(f"{name} is on the list already")
    if not LINE.fullmatch(f"{digest}  {name}"):
        raise ValueError(f"not a package's name: {name}")
    return data.rstrip(b"\n") + f"\n{digest}  {name}\n".encode("ascii")


def without(notes: str, name: str) -> str:
    """The notes without *name* among what is not in the build, and without
    that paragraph when nothing else is missing."""
    head = re.search(r"(?m)^Not in this build[^\n]*\n(?:- [^\n]*\n)+", notes)
    if not head:
        return notes
    lines = head.group(0).splitlines(keepends=True)
    left = [x for x in lines[1:] if x.strip() != f"- {name}"]
    if left:
        return notes[:head.start()] + lines[0] + "".join(left) + notes[head.end():]
    return notes[:head.start()] + notes[head.end():].lstrip("\n")


def main(argv: list) -> int:
    if len(argv) == 4 and argv[0] == "sums":
        version, path, package = argv[1:]
        with open(path, "rb") as fh:
            data = fh.read()
        with open(path + ".sig", encoding="ascii") as fh:
            sig = fh.read()
        with open(package, "rb") as fh:
            digest = hashlib.file_digest(fh, "sha256").hexdigest()
        try:
            data = add(data, sig, version, os.path.basename(package), digest, _load("update_keys").UPDATE_KEYS)
        except ValueError as e:
            print(f"::error::{e}: nothing added", file=sys.stderr)
            return 1
        with open(path, "wb") as fh:
            fh.write(data)
        return 0
    if len(argv) == 3 and argv[0] == "notes":
        with open(argv[2], encoding="utf-8", newline="") as fh:
            notes = fh.read().replace("\r\n", "\n")
        with open(argv[2], "w", encoding="utf-8", newline="\n") as fh:
            fh.write(without(notes, argv[1]))
        return 0
    print("usage: nightly_add.py sums VERSION SHA256SUMS PACKAGE | notes NAME NOTES.md", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
