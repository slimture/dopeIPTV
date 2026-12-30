# Third-Party Licenses and Licensing Rationale

dopeIPTV is licensed under the **GNU General Public License, version 3 or
later (GPL-3.0-or-later)**. See the [`LICENSE`](../LICENSE) file for the full
text. Its own player, **dopeplayer** ([`player/`](../player)), is part of it
and under the same licence.

## Why GPLv3?

The window is written with PyQt6, whose free edition is GPL-3.0. What is
built on it and handed out must follow the GPLv3 too, so the app does. Every
other part below can be combined with it.

## What the packages hold

| Component | Role in dopeIPTV | License | Where |
|-----------|------------------|---------|-------|
| **PyQt6** (Riverbank Computing) | The window: Python's bindings to Qt | GPL-3.0 (or commercial) | every package |
| **PyQt6-sip** | What the bindings run on | BSD-2-Clause | every package |
| **Qt 6** (The Qt Company), in the PyQt6-Qt6 wheel | The window's toolkit | LGPL-3.0 (some modules GPL-3.0) | every package |
| **Rust's standard library** (the Rust Project) | The only code in dopeplayer's library that is not ours: what the player uses of it is linked in. It has no other crates | MIT or Apache-2.0 | every package |
| **mingw-w64's runtime** and **LLVM's libunwind**, as Rust gives them out (`rust-mingw`) | The C start-up code and the stack unwinder linked into `dopeplayer.dll` | mingw-w64: ZPL-2.1 and other permissive terms; libunwind: Apache-2.0 with LLVM exceptions | Windows |
| **Python** | What the app runs on | PSF-2.0 | AppImage, .deb, Snap, Docker, Windows, macOS (the Flatpak uses its runtime's) |
| **PyInstaller's bootloader** | Starts the packed app | GPL-2.0-or-later with an exception for what it packs | the same packages |
| **requests**, **urllib3**, **idna**, **charset-normalizer** | HTTP client for provider, TMDB and other APIs | Apache-2.0; MIT; BSD-3-Clause; MIT | every package |
| **certifi** | The list of certificate authorities | MPL-2.0 | every package |
| **cryptography** (with OpenSSL, Apache-2.0, in its wheel), **cffi**, **pycparser** | The home server's key and certificate | Apache-2.0 or BSD-3-Clause; MIT-0; BSD-3-Clause | all but the Intel Mac and Windows on ARM |
| **PyObjC** | macOS: media controls, AirPlay | MIT | macOS |
| **PyWinRT** (`winrt-*`) | Windows: the system's media controls | MIT | Windows |
| **whisper.cpp** and **ggml** | `whisper-cli`: subtitles from the sound | MIT | the packages it built in |
| **wireguard-go**, **gVisor** and Go's libraries | `dopeiptv-wg`: WireGuard in the server | MIT; Apache-2.0; BSD-3-Clause | every package |
| **flag-icons** (Panayiotis Lipiridis) | The flags beside category names | MIT | every package |
| **AppImage's runtime** (type2-runtime) | What runs first in the AppImage: unpacks and starts the app | MIT, with the libraries built into it under their own terms | AppImage |
| **NSIS** | The Windows installer's own program | zlib/libpng | Windows installer |

The exact versions are in `packaging/requirements-release.txt`,
`packaging/build-inputs.json`, `packaging/wireguard/go.sum` and the Flatpak's
manifest.

What the player uses of the system it runs on is not in the packages: on Linux
OpenSSL, ALSA, PulseAudio's library, Vulkan, VA-API's library and D-Bus, on macOS and Windows
the system's own frameworks and libraries.

mpv, libmpv, python-mpv and FFmpeg, and the libraries they need, were in the
packages until 2.0.4. They are in none of them now.

## Runtime services and data

- **TMDB** — Metadata and artwork are fetched from The Movie Database. This
  product uses the TMDB API but is **not endorsed or certified by TMDB**.
  Official builds come with an API key; a copy run from source needs your own.
  Use is subject to the
  [TMDB Terms of Use](https://www.themoviedb.org/terms-of-use).
- **IPTV playlists / EPG** — dopeIPTV does not include, host, or distribute
  any media, playlists, or channel data. Users supply their own provider
  URLs and are responsible for the legality of the content they access.

## Bundling note for binary distributions

When handing out a package, the source code of dopeIPTV - with dopeplayer's in
`player/` - **and** of every GPL/LGPL library in the package must be made
available to those who get it, as the GPL requires. dopeIPTV's own source is
the tagged commit the package was built from; for PyQt6 and Qt, link to their
upstream source releases. Include this file and `LICENSE`.
