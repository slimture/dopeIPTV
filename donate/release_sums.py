"""Is a release's checksum list signed with dopeIPTV's release key - and
is it that release's?

    python3 -I donate/release_sums.py SHA256SUMS SHA256SUMS.sig [VERSION]

Exit 0 when SHA256SUMS.sig (base64, one line) is the Ed25519 signature of
SHA256SUMS's bytes by one of KEYS and every line of the list is a checksum
and a file name, as `sha256sum` writes them - and, with VERSION, when the
list names installers and every one of them carries that version in its
name, whole, as the app asks of the file it installs (names_version, the
app's core/selfupdate.py's); 1 otherwise, saying why on stderr.
sync-releases.sh mirrors a release's installers, and writes nightly.json,
only then, and only files on that list with its checksum - so someone who
can publish a release on GitHub but does not hold the key cannot change
what dopeiptv.org hands out, as the app already refuses such an update
(its core/selfupdate.py, signed_asset). A list stays signed for good: the
version is what keeps an old release's list, published again under a new
tag, from going out as the newest.

KEYS is the app's dopeiptv/core/update_keys.py, UPDATE_KEYS: the public
halves only. A change of key goes in both, the new key added beside the old
until every release is signed with it.
"""
from __future__ import annotations

import base64
import binascii
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import ed25519  # noqa: E402

KEYS: tuple[str, ...] = (
    "IP6gbDXErt8o1kctkDQsL2gRnXSs7RU92F3yjmIuEdg=",
)
_LINE = re.compile(r"[0-9a-f]{64} [ *][^\s/][^/\n]*")
#: What sync-releases.sh hands out (its own list of them, the mirror's).
INSTALLERS = (".dmg", ".appimage", ".deb", ".rpm", ".flatpak", ".pkg", ".exe", ".msi", ".zip")


def names_version(name: str, tag: str) -> bool:
    """Whether the file *name* is one of the release *tag*'s: its version
    in the name as the build writes it (dopeIPTV-1.6.9-x86_64.AppImage,
    dopeiptv_1.6.9_amd64.deb; a test build's 1.6.9.282), whole - 1.6.9 is
    not 1.6.9.5 nor 11.6.9. The app's core/selfupdate.py names_version,
    as it is there."""
    ver = re.sub(r"^(?:nightly-|[vV])", "", str(tag or "").strip())
    if not re.fullmatch(r"\d+(?:\.\d+){1,3}", ver):
        return False
    return re.search(r"(?<![\d.])" + re.escape(ver) + r"(?![\d]|\.\d)", str(name or "")) is not None


def installers(sums: bytes) -> list[str]:
    """The installers a well-formed list names (INSTALLERS), in its order."""
    names = [ln.split(None, 1)[1].lstrip("*") for ln in sums.decode("utf-8", "replace").splitlines()
             if _LINE.fullmatch(ln)]
    return [n for n in names if n.lower().endswith(INSTALLERS)]


def why_not(sums: bytes, sig: bytes, keys: tuple[str, ...] = KEYS, version: str = "") -> str:
    """"" when *sums* is signed by one of *keys* and well formed - and, with
    *version*, every installer it names carries that version - else why
    not."""
    if not sums.strip():
        return "the release has no SHA256SUMS"
    try:
        raw = base64.b64decode(sig.strip(), validate=True)
    except (binascii.Error, ValueError):
        return "SHA256SUMS.sig is not base64"
    if not any(ed25519.verify(base64.b64decode(k), sums, raw) for k in keys):
        return "SHA256SUMS is not signed with dopeIPTV's release key"
    try:
        lines = sums.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return "SHA256SUMS is not text"
    bad = [ln for ln in lines if ln and not _LINE.fullmatch(ln)]
    if bad:
        return f"SHA256SUMS has a line that is not a checksum and a file name: {bad[0][:80]!r}"
    if version:
        names = installers(sums)
        if not names:
            return "SHA256SUMS names no installer"
        other = [n for n in names if not names_version(n, version)]
        if other:
            return f"SHA256SUMS is not {version}'s: {other[0][:80]!r} is named for another version"
    return ""


def main(argv: list[str]) -> int:
    if len(argv) not in (3, 4):
        print("usage: release_sums.py SHA256SUMS SHA256SUMS.sig [VERSION]", file=sys.stderr)
        return 2
    try:
        with open(argv[1], "rb") as fh:
            sums = fh.read()
        with open(argv[2], "rb") as fh:
            sig = fh.read()
    except OSError as e:
        print(f"cannot read {e.filename}", file=sys.stderr)
        return 1
    why = why_not(sums, sig, version=argv[3] if len(argv) == 4 else "")
    if why:
        print(why, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
