# Installing dopeIPTV

Download, updating, running from source and the application menu.
[Back to the front page](../README.md)

## Download a ready-to-run build (easiest)

Grab the latest build for your system from the
[Releases page](https://github.com/slimture/dopeIPTV/releases) or
[dopeiptv.org](https://dopeiptv.org/?ref=github). Every packaged build bundles Python,
PyQt6 and the app's own player, so it plays out of the box —
nothing else to install.

**Linux** — a self-contained `dopeIPTV-*.AppImage`, a `.deb` for
Debian/Ubuntu (both for x86_64 and ARM64, e.g. a Raspberry Pi), or a
`.flatpak` (x86_64; the newest of the formats). The x86_64 builds run from
Ubuntu 22.04 and Debian 12, the ARM64 ones from Ubuntu 24.04 and Debian 13
(on a Raspberry Pi, the Raspberry Pi OS based on Debian 13). For the AppImage:

```bash
chmod +x dopeIPTV-*.AppImage
./dopeIPTV-*.AppImage
```

(The AppImage offers, on first run, to add itself to your application menu —
which is also where a Wayland desktop reads the window's icon and name from.
Say no and nothing is written; the same switch lives under **Settings →
General**. [Gear Lever](https://flathub.org/apps/it.mijorus.gearlever) and
AppImageLauncher do the same job if you prefer to manage it yourself.)

**macOS** — two `.dmg` files: `macOS-arm64` for Apple Silicon (M-series,
macOS 14 or later) and `macOS-x86_64` for Intel Macs (macOS 14 or later).
Not sure which Mac you have? Apple menu → About This Mac. The Intel build
has no home server API (device pairing, new Xtream logins and web player).

Open the `.dmg` and drag dopeIPTV to Applications. Stable releases are
signed by Solecraft AB and notarized by Apple.

**Windows** — choose `dopeIPTV-*-windows-x64-setup.exe` or
`-windows-arm64-setup.exe` for Snapdragon laptops. Installation is per
user, without admin rights. The app appears in the Start menu and
**Settings → Apps** and can update itself. For the portable edition,
extract the matching `.zip` and run `dopeiptv.exe`. **Settings → General →
Create shortcut** adds a shortcut. The ARM64 build has no home server API.

The installer and the app's own files are signed by Solecraft AB. Windows
or your browser may still ask about a new file that few people have
downloaded: check that the publisher is Solecraft AB, and stop if it is not.

Before uninstalling, disable server autostart and close the app and server.
Uninstall via **Settings → Apps** to remove the installed app and its main
settings. For the portable edition see the bundled `README.txt`. Separate
files, including playback positions and followed series, may remain in
your user profile. Recordings, downloads and saved pictures are yours to keep.

**Unexpected security warning?** Stop and leave protection enabled.
Check the download against the current release on dopeiptv.org or the
project's GitHub releases. Compare its SHA-256 checksum and check that
the publisher is Solecraft AB. If the warning persists, report the version,
filename and warning text to support.

**Docker** — the server alone, without a window: the home's tuner for Plex,
Jellyfin, Emby and Channels, its shared playlist and guide, and what is
scheduled recorded, on a NAS, a Raspberry Pi or any Linux machine that is
always on. The image is the official Linux build, for x86_64 and ARM64:

```bash
docker run -d --name dopeiptv --network host --restart unless-stopped \
  -v /srv/dopeiptv/config:/config \
  -v /srv/dopeiptv/cache:/cache \
  -v /srv/dopeiptv/recordings:/recordings \
  ghcr.io/slimture/dopeiptv:latest
```

On the computer with your sources, open **Settings → Sync**, enable sync
and select **Playlists** to include sources and logins. Wait for sync to
finish and choose **Add another computer**. Run
`docker exec -it dopeiptv /opt/dopeiptv/dopeiptv --pair`, enter the short
code and check the reported number of sources.
`:nightly` is the newest test build. The first start, the server's page,
Compose and updates: [docs/DOCKER.md](DOCKER.md).

> Linux is the primary target; macOS and Windows are a bonus.

> **Note — "Open in its own window"** (right-click) needs nothing installed:
> it is dopeIPTV's own player in a window and a process of its own, and it
> plays on when the app is closed. What you are watching goes on there from
> the same place, with everything you can rewind to, and you change channel or
> episode in the window itself.

## Install from source with pipx

```bash
git clone https://github.com/slimture/dopeIPTV.git
cd dopeIPTV
./install.sh
```

`install.sh` detects your package manager (apt / dnf / pacman / zypper), installs what
is needed from it, builds the app's own player (a few minutes, with a Rust it
fetches for that and checks by its SHA-256) and installs dopeIPTV with `pipx`.

To do it manually instead, install a C compiler and
[Rust](https://rustup.rs) (the packages are built with 1.98) as well:

```bash
# Debian/Ubuntu
sudo apt install python3 python3-pip pipx gcc libc6-dev
# Fedora
sudo dnf install python3 python3-pip pipx gcc
# Arch
sudo pacman -S python python-pipx gcc

pipx ensurepath
pipx install .
```

`pipx install .` builds the player with your own `cargo` and installs PyQt6,
requests and cryptography (for the home server's API).

## Updating

Your settings, playlists and favorites are kept whichever way you update.

- **AppImage** — it updates itself: when a new version is out, **Update
  now** in the banner (or in About) downloads it from dopeiptv.org, checks
  its signed SHA-256, test-starts it and swaps it in, then offers to
  restart.
- **.deb** — check `dpkg --print-architecture` and download the matching
  `_amd64.deb` or `_arm64.deb`. Run `sudo apt install ./filename.deb`
  with the full name of the downloaded file.
- **Flatpak** — install the new `.flatpak` the same way as the first one;
  it replaces the old version.
- **Windows** — installed with the installer, it updates
  itself: **Update now** downloads the next installer, checks it, closes
  the app, installs it and opens it again. The portable zip: close the
  app, delete the old `dopeiptv` folder and unzip the new one in its place
  (settings live in the registry, not the folder).
- **macOS** — it updates itself: **Update now** downloads the
  new version, checks that it is Solecraft AB's and notarised by Apple,
  and puts it in place when the app restarts. It needs to be in a folder
  you can write to, such as Applications; otherwise drag the new dopeIPTV
  to Applications and choose **Replace**.
- **From source** — `git pull` in your clone, then `./install.sh` again.

## Running

```bash
dopeiptv
```

The first time, a short guide asks **What do you want to watch?**: an
IPTV provider (an Xtream Codes server such as `http://server:8080` with
username and password, an M3U playlist, or a Stalker / Ministra portal with
a MAC address), a media server (Jellyfin, Emby or Plex, to sign in to), a
box at home (a receiver or TV server, which **Find on my network** looks
for - or on Linux a DVB tuner stick), or just your own files and radio. No
account yet? **Try it without an account (demo)** plays free public test
streams. Already use dopeIPTV on another computer? **Bring your settings**
takes them over with its sync code. More sources can be added later under
**Settings → Sources**.

## Add to the application menu (optional)

The app offers this itself the first time it starts somewhere no menu
entry exists — say yes and it writes one to `~/.local/share/applications`,
say no and nothing is written. The same switch lives under **Settings →
General**, and unticking it removes the entry again.

On **Wayland this is also where the icon comes from**: GNOME and KDE take
a window's icon and name from the .desktop file matching it and ignore
what the application itself sets, so without an entry the taskbar shows a
blank placeholder however good the icon inside the download is. Installed
from the `.deb` the entry is already there and nothing is asked.

To do it by hand instead:

```bash
mkdir -p ~/.local/share/applications
cp dopeiptv.desktop ~/.local/share/applications/
update-desktop-database ~/.local/share/applications
```

The icon itself is written to `~/.local/share/icons` at every start, at
five sizes, and refreshed whenever the drawing changes. If it still does
not appear, a stale `~/.local/share/icons/hicolor/icon-theme.cache` from
some earlier tool is the usual reason — GTK reads that instead of the
directory. The app deletes one older than its own icons; deleting it by
hand costs nothing either.

## Running from source: what it needs

Playing, recording, downloading and casting are all done by dopeIPTV's own
player, **dopeplayer**. It is written in Rust with nothing but Rust's standard
library, and its source is in [`player/`](../player). No other player or converter
is needed or used. Names of the packages per distribution, for whoever makes
one: [PACKAGING.md](PACKAGING.md).

| Component | Provides | Required |
|---|---|---|
| `python3` (≥ 3.11) | runtime | ✅ |
| Rust (`cargo`) and a C compiler | build the player, once; not needed to run it | ✅ |
| OpenSSL (`libssl`), on Linux | the player's https | ✅ |
| ALSA's library (`libasound`), on Linux | sound, through PipeWire or PulseAudio where they run | ✅ |
| PulseAudio's library (`libpulse`; PipeWire's too), on Linux | the sound outputs' names, and sound sent untouched to an amplifier | ⬜ |
| Vulkan with video decoding, or VA-API (`libva`, `libva-drm` and the card's driver), on Linux | hardware decoding | ⬜ |
| `yt-dlp` | YouTube, Twitch and similar sites (the released packages can download the official build into your data folder; a build from source uses the system's) | ⬜ |
| `pysdl2` | game controllers in TV mode (on Linux, pads are also read without it) | ⬜ |

The Python packages (`PyQt6`, `requests` and,
for the home server's API, `cryptography`) are installed automatically by pip/pipx from `requirements.txt` — on macOS and
Windows with the bridges to the system's media controls (and AirPlay on
macOS). macOS and Windows have what the player needs for https and sound
themselves; a Linux desktop nearly always has it too.
