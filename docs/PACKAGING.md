# Packaging dopeIPTV for a Linux distribution

For whoever makes a package of dopeIPTV: what it needs to run, what it needs
to build, and where its files go. Thank you for doing it! Questions are
welcome as an [issue](https://github.com/slimture/dopeIPTV/issues).

A ready recipe for Arch Linux is [`packaging/arch/PKGBUILD`](../packaging/arch/PKGBUILD).

**Since 2.1.0 the app plays, records, downloads, converts and casts with its
own player**, built from [`player/`](../player). `mpv`, `python-mpv`, `ffmpeg`,
`vlc` and `pychromecast` are not used and should not be dependencies.

## To run

| What | Arch | Debian / Ubuntu | Fedora |
|---|---|---|---|
| Python 3.11 or newer | `python` | `python3` | `python3` |
| PyQt6 6.5 or newer | `python-pyqt6` | `python3-pyqt6` | `python3-pyqt6` |
| requests | `python-requests` | `python3-requests` | `python3-requests` |
| cryptography: the home server's API for paired apps | `python-cryptography` | `python3-cryptography` | `python3-cryptography` |
| Qt's SVG plugin: flags and logos | `qt6-svg` | `qt6-svg-plugins` | `qt6-qtsvg` |
| OpenSSL: the player's https | `openssl` | `libssl3t64` or `libssl3` | `openssl-libs` |
| ALSA's library: sound | `alsa-lib` | `libasound2t64` or `libasound2` | `alsa-lib` |

The player opens OpenSSL, ALSA and the libraries below as it runs, so tools
that read what a binary links with (`ldd`, `dh_shlibdeps`, rpm's automatic
requirements) do not find them: name them by hand.

`pyproject.toml` pins one version of `cryptography`, for the builds the project
makes itself. The distribution's own is fine; if your tools check Python
versions from the package's metadata, loosen that line.

Debian 12 has PyQt6 6.4, which is too old.

## Better with, never needed

| What | Arch | Debian / Ubuntu | Fedora |
|---|---|---|---|
| The sound outputs by name, and sound sent untouched to an amplifier | `libpulse` | `libpulse0` | `pulseaudio-libs` |
| Hardware decoding with VA-API (and the card's driver) | `libva` | `libva2`, `libva-drm2` | `libva` |
| Hardware decoding with Vulkan (and the card's driver) | `vulkan-icd-loader` | `libvulkan1` | `vulkan-loader` |
| Posters and logos in WebP | `qt6-imageformats` | `qt6-image-formats-plugins` | `qt6-qtimageformats` |
| Qt's Wayland support, where it is a package of its own | in `qt6-base` | `qt6-wayland` | `qt6-qtwayland` |
| YouTube, Twitch and similar sites | `yt-dlp` | `yt-dlp` | `yt-dlp` |
| Game controllers in TV mode | `python-pysdl2` (AUR) | `python3-sdl2` | |

The app itself tells the person once when one of these is missing (pulseaudio's
library, Wayland and controllers excepted), and lists them in Settings › General
with the command that installs them (`dopeiptv/core/missing.py`). An optional
dependency is enough; the app needs no patch.

Two things the project's own packages have and a build from source does not:

- **yt-dlp by itself.** The app downloads only the release its build names,
  and a build from source names none: YouTube and Twitch need the
  distribution's `yt-dlp` there. The app finds it, also when it is installed
  later; nothing is built again.
- **A key for TMDB** (posters and plots). The person can enter one of their
  own in the app's settings.

## To build

| What | Arch | Debian / Ubuntu | Fedora |
|---|---|---|---|
| Rust 1.95 or newer, with cargo | `rust` | `cargo`, `rustc` | `cargo`, `rust` |
| A C compiler, to link with | with `rust` | `gcc`, `libc6-dev` | `gcc` |
| setuptools 77 or newer | `python-setuptools` | `python3-setuptools` | `python3-setuptools` |
| build, installer and wheel | `python-build`, `python-installer`, `python-wheel` | `python3-build`, `python3-installer`, `python3-wheel` | `python3-build`, `python3-installer`, `python3-wheel` |

Debian 13 has Rust 1.85: take the newer one from its backports.
Rust is for the build alone: do not make it something the package needs to run.

```bash
python3 -m build --wheel --no-isolation
python3 -m installer --destdir="$DEST" dist/*.whl
```

The first line builds the player too (`setup.py`). It uses no crates and no
network. The wheel holds the library, so the package is for one architecture:
`x86_64` and `aarch64` are built and tested by the project.

To build the player in a step of its own, run
`python3 packaging/own_player.py build OUT --cargo` and name the folder it
makes in `DOPEPLAYER_DIR` for the lines above.

## Where the files go

- `dopeiptv.desktop` as `/usr/share/applications/dopeiptv.desktop`. The name
  matters: on Wayland the window gets its icon through it.
- `packaging/icons/io.github.slimture.dopeIPTV-<size>.png` (32, 48, 64, 128 and
  256) as `/usr/share/icons/hicolor/<size>x<size>/apps/dopeiptv.png`.
- `LICENSE` where your distribution keeps licences. The app is
  GPL-3.0-or-later.

`dopeiptv --self-check` starts no window and exits 0 when the player and every
Qt module the app uses load: a good test of a finished package.

## New versions

Build from the release's tag, `v<version>`. When what the app needs changes,
this page changes in the same commit, and the release's entry in
[`CHANGELOG.md`](../CHANGELOG.md) says so under **For packagers**.
