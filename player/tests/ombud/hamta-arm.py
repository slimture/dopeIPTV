"""Fetches the small part of Debian for aarch64 needed to link and run
the tests under qemu: glibc, libgcc, OpenSSL and ALSA. Unpacked into a folder of its own.

    python3 hamta-arm.py FOLDER
"""
import hashlib
import io
import lzma
import pathlib
import sys
import tarfile
import urllib.request

SITE = "https://deb.debian.org/debian/"
WANTED = {"libc6", "libc6-dev", "libgcc-s1", "libgcc-12-dev", "libssl3", "libasound2", "libasound2-data"}


def fetch(path):
    with urllib.request.urlopen(SITE + path) as answer:
        return answer.read()


def data(deb):
    """The contents of a package, which is an ar archive."""
    at = 8
    while at < len(deb):
        name, size = deb[at:at + 16].decode().strip(" /"), int(deb[at + 48:at + 58])
        if name.startswith("data.tar"):
            return deb[at + 60:at + 60 + size]
        at += 60 + size + size % 2
    raise ValueError("inget innehåll")


def main():
    folder = pathlib.Path(sys.argv[1])
    if (folder / "klar").exists():
        return
    folder.mkdir(parents=True, exist_ok=True)
    listing = lzma.decompress(fetch("dists/bookworm/main/binary-arm64/Packages.xz")).decode()
    for entry in listing.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in entry.splitlines() if ": " in line and line[0] != " ")
        if fields.get("Package") not in WANTED:
            continue
        deb = fetch(fields["Filename"])
        if hashlib.sha256(deb).hexdigest() != fields["SHA256"]:
            raise SystemExit(f"fel innehåll: {fields['Filename']}")
        with tarfile.open(fileobj=io.BytesIO(data(deb))) as archive:
            # Strictest filter: nothing ends up outside the folder.
            archive.extractall(folder, filter="tar")
        print(fields["Package"], fields["Version"])
    (folder / "klar").touch()


main()
