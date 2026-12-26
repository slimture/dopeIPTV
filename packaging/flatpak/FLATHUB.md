# Submitting dopeIPTV to Flathub

`io.github.slimture.dopeIPTV.yaml` in this folder is a **Flathub-ready,
fully offline** manifest: the Python deps are vendored as pinned wheels
(declared `sources`), and the app's own player is built from `player/` with
the `rust-stable` SDK extension and no crates, so the build needs no network — only the runtime does
(`--share=network` in `finish-args`, for streaming).

## Before you submit — checklist

- [ ] **Screenshots are live.** The AppStream metainfo points at
  `https://raw.githubusercontent.com/slimture/dopeIPTV/main/docs/screenshots/*.png`.
  Flathub validates these are reachable, so push the PNGs to `main`
  first (see `docs/screenshots/README.md`).
- [ ] The app is **tagged and released** (e.g. `v0.6.2`) — the Flathub
  manifest builds from that tag.
- [ ] `flatpak run org.freedesktop.appstream-glib validate
  io.github.slimture.dopeIPTV.metainfo.xml` passes (or `appstreamcli
  validate`).

## One change for the Flathub PR: git source instead of `dir`

The committed manifest builds the app from `type: dir` (`path: ../..`) so
this repo's CI can build the `.flatpak` from a checkout. Flathub builds from
a **pinned git commit** instead. In the copy you submit, replace the last
source of the `dopeiptv` module:

```yaml
      - type: dir
        path: ../..
```

with the release tag + its commit:

```yaml
      - type: git
        url: https://github.com/slimture/dopeIPTV.git
        tag: v0.6.2
        commit: <full 40-char sha of that tag>
```

Everything else (the 14 vendored wheels, whisper.cpp, Kerberos, the Go
modules) stays the same.

## Submission steps

1. Fork `https://github.com/flathub/flathub` and create a branch named
   `io.github.slimture.dopeIPTV`.
2. Add the (git-source) manifest as
   `io.github.slimture.dopeIPTV.yaml` at the repo root of that branch.
3. Open a PR against `flathub/flathub` **targeting the `new-pr` branch**.
   The Flathub bot builds it; fix anything it flags.
4. Common review points to expect:
   - `--filesystem=home` — used for recordings + playlists written directly
     to disk. Be ready to explain, or narrow to `xdg-videos`/portal if asked.
   - Wheel updates must stay pinned (regenerate with the same pip-download
     recipe when bumping deps).

## Regenerating the vendored wheels (when bumping deps)

Download the whole tree for the runtime's Python (26.08 → 3.14) and emit the
`type: file` sources with their PyPI URL + sha256. Pin the versions
`packaging/requirements-release.txt` has, so every package ships the same
Python packages:

```bash
pip download --only-binary=:all: --python-version 3.14 --implementation cp \
  --abi cp314 --abi abi3 --abi none \
  --platform manylinux_2_34_x86_64 --platform manylinux_2_28_x86_64 \
  --platform manylinux_2_17_x86_64 --platform manylinux2014_x86_64 \
  --platform manylinux_2_5_x86_64 --platform manylinux1_x86_64 \
  --platform any --dest wheels \
  PyQt6 requests cryptography "setuptools>=77" wheel
# then, for each wheel, look up its files.pythonhosted.org URL + sha256 on
# the PyPI JSON API (check it against the file's own) and paste them as
# `- type: file` entries.
```

## dopeiptv-wg's Go modules (when `packaging/wireguard/go.sum` changes)

`dopeiptv-wg` (WireGuard in the server) is built in its own module with
Flathub's Go extension (`org.freedesktop.Sdk.Extension.golang`, at build
time only). Its Go modules are sources like the wheels: each `.mod` and
`.zip` go.sum names, from Go's module proxy with its sha256, laid out as a
proxy of its own that `GOPROXY=file://` points at. They are written - and
each checked against go.sum's hash first - by

```bash
python3 tools/flatpak_go_sources.py --write
```

which replaces the lines between `# go-sources begin` and `# go-sources end`.
`tests/test_flatpak_manifest.py` fails while they name other modules than
go.sum does.

`cryptography` (the server's API makes its key and certificate with it)
comes as its `cp311-abi3-manylinux_2_28_x86_64` wheel, with `cffi`'s
`cp314-cp314-manylinux2014_x86_64` one and `pycparser`'s `py3-none-any`;
`tests/test_flatpak_manifest.py` fails while a wheel's version differs from
the release lock's, or one of those three is missing.
