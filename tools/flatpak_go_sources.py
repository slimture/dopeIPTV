"""The Flatpak's Go modules for dopeiptv-wg, written from go.sum.

Flathub builds without the network, so every module ``dopeiptv-wg``
(packaging/wireguard/) is built of is a source of the manifest: its
``.mod`` and ``.zip`` from Go's module proxy, laid out as a proxy of its own
(``goproxy/<module>/@v/<version>.*``) that the build points ``GOPROXY`` at
as a ``file://`` address. Go checks every file against go.sum as it builds;
this tool checks them too before it writes a line - the h1 hash go.sum
names, computed here as Go computes it - and flatpak-builder checks each
download against the sha256 written beside it.

    python3 tools/flatpak_go_sources.py            # print the sources
    python3 tools/flatpak_go_sources.py --write    # put them in the manifest

The manifest's lines between ``# go-sources begin`` and ``# go-sources end``
are this tool's; tests/test_flatpak_manifest.py checks they name exactly
what go.sum does. Standard library only.
"""
from __future__ import annotations

import base64
import hashlib
import io
import os
import re
import sys
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GO_SUM = os.path.join(ROOT, "packaging", "wireguard", "go.sum")
MANIFEST = os.path.join(ROOT, "packaging", "flatpak", "io.github.slimture.dopeIPTV.yaml")
PROXY = "https://proxy.golang.org"
BEGIN, END = "# go-sources begin", "# go-sources end"
#: Where the sources go, under the module's build directory.
DEST = "goproxy"
#: The indent of a source in the manifest's list.
INDENT = " " * 6


def escape(path: str) -> str:
    """A module path or version as the proxy names it: an upper-case letter
    as "!" and the letter in lower case."""
    return re.sub(r"[A-Z]", lambda m: "!" + m.group(0).lower(), path)


def read_sum(text: str) -> dict[tuple[str, str], dict[str, str]]:
    """go.sum's lines as {(module, version): {"mod": h1, "zip": h1}}."""
    out: dict[tuple[str, str], dict[str, str]] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) != 3 or not parts[2].startswith("h1:"):
            continue
        module, version, h1 = parts
        kind = "zip"
        if version.endswith("/go.mod"):
            version, kind = version[: -len("/go.mod")], "mod"
        out.setdefault((module, version), {})[kind] = h1
    return out


def h1(files: list[tuple[str, bytes]]) -> str:
    """Go's dirhash Hash1: the sha256 of each file's sha256 and name, in
    the names' order."""
    summary = "".join(f"{hashlib.sha256(data).hexdigest()}  {name}\n"
                      for name, data in sorted(files))
    return "h1:" + base64.b64encode(hashlib.sha256(summary.encode()).digest()).decode()


def zip_h1(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return h1([(i.filename, z.read(i)) for i in z.infolist() if not i.is_dir()])


def fetch(url: str) -> bytes:
    if not url.startswith(PROXY + "/"):
        raise ValueError(url)
    with urllib.request.urlopen(url, timeout=120) as r:  # noqa: S310 - https, the proxy alone
        return r.read()


def sources(sums: dict[tuple[str, str], dict[str, str]]) -> list[str]:
    """The manifest's lines: for each module the files go.sum names, each
    checked against it."""
    lines: list[str] = []
    for (module, version), hashes in sorted(sums.items()):
        base = f"{escape(module)}/@v"
        for kind in ("mod", "zip"):
            want = hashes.get(kind)
            if want is None:
                continue
            name = f"{escape(version)}.{kind}"
            url = f"{PROXY}/{base}/{name}"
            data = fetch(url)
            got = h1([("go.mod", data)]) if kind == "mod" else zip_h1(data)
            if got != want:
                raise SystemExit(f"{url}: {got}, go.sum says {want}")
            lines += [f"{INDENT}- type: file",
                      f"{INDENT}  url: {url}",
                      f"{INDENT}  sha256: {hashlib.sha256(data).hexdigest()}",
                      f"{INDENT}  dest: {DEST}/{base}",
                      f"{INDENT}  dest-filename: {name}"]
        info = f'{{"Version":"{version}"}}'
        lines += [f"{INDENT}- type: inline",
                  f"{INDENT}  contents: '{info}'",
                  f"{INDENT}  dest: {DEST}/{base}",
                  f"{INDENT}  dest-filename: {escape(version)}.info"]
    return lines


def put(manifest: str, lines: list[str]) -> str:
    start = manifest.index(BEGIN)
    start = manifest.index("\n", start) + 1
    end = manifest.index(END)
    end = manifest.rindex("\n", 0, end) + 1
    return manifest[:start] + "\n".join(lines) + "\n" + manifest[end:]


def main(argv: list[str]) -> int:
    with open(GO_SUM, encoding="utf-8") as f:
        lines = sources(read_sum(f.read()))
    if "--write" not in argv:
        print("\n".join(lines))
        return 0
    with open(MANIFEST, encoding="utf-8") as f:
        text = f.read()
    with open(MANIFEST, "w", encoding="utf-8") as f:
        f.write(put(text, lines))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
