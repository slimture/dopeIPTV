<p align="center">
  <img src="packaging/icons/io.github.slimture.dopeIPTV-128.png" width="96" height="96" alt="">
</p>

<h1 align="center">dopeIPTV</h1>

<p align="center">
  <b>The IPTV player for Linux, macOS and Windows.</b><br>
  Instant channel changes, smooth playback and an interface that stays out of the way.<br>
  Plays with <b>dopeplayer</b>, its own player.
</p>

<p align="center">
  <a href="https://dopeiptv.org/?ref=github#download"><img src="docs/screenshots/download.png" width="300" alt="Download dopeIPTV at dopeiptv.org"></a>
</p>

<p align="center">
  Free &amp; open source · no channels included: bring your own TV service, or try the demo in the app
</p>

<p align="center">
  <a href="https://dopeiptv.org/features/?ref=github">Features</a> &nbsp;·&nbsp;
  <a href="https://dopeiptv.org/player/?ref=github">dopeplayer</a> &nbsp;·&nbsp;
  <a href="https://dopeiptv.org/server/?ref=github">Home server</a> &nbsp;·&nbsp;
  <a href="https://dopeiptv.org/apple/?ref=github">iPhone &amp; Apple TV</a> &nbsp;·&nbsp;
  <a href="https://dopeiptv.org/help/?ref=github">Help</a> &nbsp;·&nbsp;
  <a href="https://dopeiptv.org/transparency/?ref=github">Audit us</a> &nbsp;·&nbsp;
  <a href="https://dopeiptv.org/support/?ref=github">♥ Leave a tip</a>
</p>

<p align="center">
  <a href="https://github.com/slimture/dopeIPTV/releases/latest"><img src="https://img.shields.io/github/v/release/slimture/dopeIPTV?label=release&color=3b82f6" alt="Latest release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0-6b7280" alt="License: GPL-3.0"></a>
  <img src="https://img.shields.io/badge/languages-27-6b7280" alt="27 languages">
</p>

<p align="center">
  <img src="docs/screenshots/live.png" alt="dopeIPTV: the channel list with what is on now, a channel playing and the programmes later today" width="100%">
</p>

<p align="center">
  <b>No ads</b> &nbsp;·&nbsp; <b>Open source</b> &nbsp;·&nbsp; <b>27 languages</b> &nbsp;·&nbsp; <b>No account needed</b>
</p>

## Made for the sofa

<img src="docs/screenshots/tv-mode.png" alt="TV mode: Continue watching and favourite channels in big tiles, the phone remote beside it" width="100%">

**TV mode** fills the screen with big tiles you can read from across the room.

- **A remote or a game controller** – the arrows, OK and Back, and the four colour keys.
- **Your phone as the remote** – scan a code on the TV, with nothing to install.
- **Rewind, record and subtitles** – everything from the sofa.

## Your computer becomes the home's TV server

Turn on **Home server** to share the active source, guide and recordings.
Pick more sources under **Sources served**. SAT>IP sharing needs HTTP.
Stalker portals share live TV only.

- **Every screen at home** – best with dopeIPTV for iPhone, iPad and Apple TV
  ([on the App Store](https://dopeiptv.org/apple/?ref=github)), made for the home
  server. Other phones and computers watch too, and two people watching the
  same channel from the same source share one provider connection. Allow
  for other viewing and recordings when setting connection limits.
- **Your other apps too** – other IPTV apps sign in as they would with any
  provider. Plex, Jellyfin and Emby see the server as a TV tuner.
- **Away from home too** – for dopeIPTV on iPhone or iPad over mobile
  data, select **Also from away** when creating the pairing code unless
  already enabled. The server must be reachable from outside your home.
  For other apps, scan the server's QR code with the WireGuard app.
- **Your own files on the TV** – share folders of films and series, and they
  show up in the apps on the TV and your phone.

Pairing devices, creating Xtream logins and enabling the web player need
the server API. Host it on Linux, a Mac with Apple Silicon or Windows x64.
The Intel Mac and Windows ARM64 builds still offer the tuner and admin page.

The server runs in the app's window, without a window (`dopeiptv --server`) or
[in Docker](docs/DOCKER.md) on a NAS. **[How to get started →](https://dopeiptv.org/server/?ref=github)**

## Built for how people actually watch TV

<table>
<tr>
<td width="50%" valign="top"><img src="docs/screenshots/player.png" alt="A live channel rewound, with the timeline over the picture and the channel's programmes under it"><br><b>Timeshift &amp; catch-up</b> – scrub back into a channel's archive on a live timeline, or jump straight to a past programme from the guide. Without your provider's catch-up, dopeIPTV's own buffer rewinds up to six hours.</td>
<td width="50%" valign="top"><img src="docs/screenshots/multiview.png" alt="Multiview: four live channels at once over the channel list"><br><b>Multiview</b> – up to nine live channels at once in a grid: mix different playlists, click any one for its sound.</td>
</tr>
<tr>
<td width="50%" valign="top"><img src="docs/screenshots/epg-grid.png" alt="The guide: every channel's programmes hour by hour, a channel playing beside it"><br><b>A full guide</b> – every channel hour by hour, following the category you pick. Record or get a reminder from any programme.</td>
<td width="50%" valign="top"><img src="docs/screenshots/movies.png" alt="The Movies place: posters, Continue, and a film's story, rating and cast beside the list"><br><b>Films and series</b> – posters, Continue watching and Watch later, a page for every series, and one search across all your sources.</td>
</tr>
</table>

Record, a full guide, casting to Chromecast, smart TVs and Kodi, local
files, private viewing and a lot more. **[See everything dopeIPTV does →](https://dopeiptv.org/features/?ref=github)**

**Works with** Xtream Codes · M3U / M3U8 · Stalker · XMLTV · Enigma2 · Tvheadend · HDHomeRun · SAT>IP · VDR · DVBViewer · NextPVR · MythTV · Plex · Jellyfin · Emby · Chromecast · DLNA – and the built-in demo channels, to look around with nothing set up.

## dopeplayer: a player of its own

The picture and the sound come from **dopeplayer**, the app's own player. It is
written in Rust with nothing but Rust's standard library, and has taken the
place of mpv and FFmpeg.

- **Keeps going** – it learns how evenly each channel arrives, keeps the reserve
  it needs and takes up a lost connection by itself. There is no buffer to set.
- **Plays what you have** – H.264, HEVC, AV1, VP9, MPEG-2 and more, with sound
  from AAC and MP3 to Dolby Digital Plus, DTS and TrueHD.
- **One player for everything** – it also records and downloads, on Linux,
  macOS and Windows alike.
- **Open like the rest** – the source is in [`player/`](player), under the GPL-3.

**[What it plays and how it was tested →](https://dopeiptv.org/player/?ref=github)** ·
**[How it works inside →](https://dopeiptv.org/player/tech/?ref=github)**

## Your music. Your queue.

<img src="docs/screenshots/music.png" alt="Music: an album's songs, and the song playing with its cover" width="100%">

Albums, artists, songs and a queue – without pauses, at an even loudness,
with lyrics. Your own folders and network shares, beside your TV service.
**[How to add your music →](https://dopeiptv.org/help/?ref=github#local-music)**

## Download

- **Linux** – AppImage or .deb (x86_64 and ARM64), or Flatpak (x86_64). Only the AppImage updates in the app.
- **macOS** – .dmg for Apple Silicon and Intel, signed and notarized by Apple. Drag to Applications – updates itself.
- **Windows** – Installer for x64 and ARM64, or a portable .zip. Only the installed app updates itself.
- **Docker** – The home server without a window – for a NAS or an always-on computer. [The Docker guide](docs/DOCKER.md)
- **iPhone, iPad, Apple TV** – dopeIPTV for Apple devices, [on the App Store](https://dopeiptv.org/apple/?ref=github)
- **Android phone, tablet and TV** – dopeIPTV for Android, in beta: [join the test](https://dopeiptv.org/android/?ref=github)

<a href="https://dopeiptv.org/?ref=github#download"><img src="docs/screenshots/download.png" width="260" alt="Download at dopeiptv.org"></a>

Or from [Releases](https://github.com/slimture/dopeIPTV/releases/latest) here on GitHub. Every build has everything it needs inside.

> **dopeIPTV is a player, not a content source.** You connect it to a service
> you already have – an Xtream Codes account, an M3U playlist or a Stalker
> portal – or to your own receiver or media server. It comes with no channels
> of its own; the demo plays a few free, public test streams.

## What dopeIPTV will not do

Written down so nobody has to ask:

- **No channels.** dopeIPTV plays what you bring - your provider, your
  boxes, your files. It ships no channel lists and recommends no provider;
  the demo plays a few free, legal test streams and nothing else.
- **No breaking of encryption.** No card sharing or softcam, and no way
  around Widevine, PlayReady or FairPlay: a channel protected that way is
  recognised and not played. ClearKey keys that your own source hands over
  are used as the source means them to be - that is no circumvention.
- **No plugins inside the app.** Code from elsewhere running in the app
  could do anything the app can. Automation is done from outside - webhooks,
  MQTT and Home Assistant, the remote API - and the server's API and event
  stream are made for that.
- **No server open to the internet.** dopeIPTV's servers answer the home
  network. Away from home your devices come in through the home server's
  own WireGuard tunnel - one UDP port that answers nothing but the devices
  you let in - or, with Reach from away, to its API alone, which answers
  nothing without a paired device's hidden name. Both are off until you
  turn them on.
- **No tracking.** No account, no ads, no analytics of what you watch -
  docs/SECURITY.md and the site's "Audit us" page say exactly what does
  leave your computer, and why.

## Everything else

<details>
<summary><b>Every feature</b></summary>

- **Embedded video** by the app's own player, dopeplayer, drawn with OpenGL (Metal on a Mac) — plays right inside the app on any compositor (GNOME, KDE, Hyprland, ...), with fullscreen, a pop-out window (detach to a second screen, optionally always-on-top), a hover scrubber and arrow-key seeking
- **In the player** — playback speed (`[` `]`), chapters (`Alt`+`←` `→`), **Skip intro**, the recap or the credits where your media server or the file's chapters mark them, pictures over the timeline, the picture on screen saved with `S` and a live channel's last 30 seconds as a clip with `C`, where the sound goes, and each channel's own volume kept by itself
- **Your provider, and the boxes and servers at home** — Xtream Codes logins, M3U playlists and Stalker / Ministra portals (portal address + MAC; *experimental*); Enigma2 receivers (VU+, Dreambox, Zgemma, ...), Tvheadend, HDHomeRun, SAT>IP servers (a Fritz!Box Cable, Octopus NET, minisatip, ...), VDR, DVBViewer, NextPVR and MythTV with their channels, guide and recordings; and Jellyfin, Emby and Plex with your own films and series, their resume points and watched marks; on Linux a DVB tuner stick in the computer itself. **Find on my network** looks for them, and each source has a page of its own in Settings
- **A server for the whole home** — under **Settings → Home server** this computer serves your sources to the rest of the house: dopeIPTV on another computer pairs with it by a code, watches its channels and your shared folders through it - or along with what the server plays - and records on the server, on itself or on both; a web browser watches through it with nothing to install (**Connect a device**); other IPTV apps log in to it as to an Xtream provider - live channels, films and series; music apps play your music through its Subsonic API, and TVs find your shared folders as a DLNA media server; Plex, Jellyfin and Emby see an HDHomeRun tuner, and VLC and Kodi take its playlist and guide. What you watch through it goes on to a TV on its one connection, a paired computer can wake it (Wake-on-LAN), and it joins a source's multicast channels for the devices at home. Devices watching the same channel from the same source share one provider connection. **Away from home** a phone comes in over the server's own WireGuard tunnel - **Watch on your phone away from home** sets it up in a few steps, with a code the WireGuard app scans. Autostart is a separate setting. The server can run without a window (`dopeiptv --server`) or [in Docker](docs/DOCKER.md), and has an open API for apps of your own ([server-api.md](docs/design/server-api.md))
- **Profiles** — one per person in the household, each with its own favorites, history, Continue watching, watched marks and theme; "Who's watching?" at start, a PIN if you like, and kids profiles that never see a locked or adult category
- **TV mode and a phone remote** — a full-screen layout for the sofa (`Ctrl`+`Shift`+`T`), run from a remote, a game controller or LIRC: Home, channels with what is on, the guide, movies and series in posters, search with an on-screen keyboard. And your phone as a remote over the home network: scan a code, and it plays channels, favorites, films, a series' episodes, your files, radio and recordings, shows what is on now and next, rewinds live TV, records, picks the sound track and subtitles and sets a sleep timer, and in TV mode turns into a d-pad or a touchpad — on its home screen as *dopeIPTV Remote*, with nothing to install
- **Optional tools** — [review channel variants, share a TV channel made from your files with paired devices, filter films and series, adjust multiview timing, show two subtitle languages and resolve recording conflicts](docs/FEATURES.md). Choose which tools this profile shows under **Settings → Appearance → Tools**. Automatic grouping and bookings start only when you choose them.
- **Multiview** — watch 2/4/6/9 live channels at once in a separate grid - or one big and three or five small, and sets saved by name -, each an independent stream (even from different playlists), with per-window audio/subtitles, click-to-focus audio and a real timeshift timeline on catch-up channels
- **Rewind live TV** — pause and go back in the channel you are watching, even without your provider's catch-up: up to 6 hours in **dopeIPTV's own buffer** on disk, which goes on downloading while you pause, comes back to live without reconnecting, keeps each channel's history for when you return and records from the buffer
- **Home, TV, Movies and Series** — the sidebar is the app, and it opens where you left off. Home holds what is yours: continue watching with the time left, your favourite channels live now in the order you usually watch them, favourite films and series in folders with an icon and a colour of their own, Watch later as a queue, new episodes of the series you follow (with a notification) and History by day; TV shows the channels with what is on and next - every source's in one list if you like; Movies and Series show this week's popular titles your provider has and Continue; every series has a page of its own (seasons in a row, episodes as cards with their progress, one button that plays on), and a film shows its plot, cast and a Continue button in the column beside the list. **One search across all your sources** finds channels, the guides, movies and series, and `Ctrl`+`K` (`⌘`+`K` on a Mac) finds an action, a setting, a channel or a programme from one field
- **Watch together** — start a room, share its code, and friends watch the same film, episode or channel in step, each from their own source; the messages are encrypted with a key made from the code, so dopeiptv.org only passes them on
- **27 languages** — from English, Svenska and Español to 中文, 日本語, हिन्दी and العربية, with full right-to-left support (Arabic, Persian, Hebrew, Urdu) — switchable live in Settings
- **Local files** — point it at a folder (or a network share, added with a click) and browse your own videos beside the provider's: a folder view and a library view that builds series with seasons out of the file names, the titles, plots and posters of the NFO files beside them (else TMDB's), resume, History, Trakt, casting and multiview
- **Music and podcasts** — **Music** is a place of its own: the songs in your Local files folders as albums, artists, songs and a queue, from their own tags and covers, without a pause between songs and at an even loudness (ReplayGain). **Now playing** fills the picture's place for whatever is only sound - a song with the lyrics of its .lrc file, the line being sung lit, a radio station, a podcast. Music plays on beside a video, each profile keeps its own playlists, and what you listen to can go to ListenBrainz. **Podcasts** under Radio: Apple's directory, or any RSS feed
- **Internet radio and web streams** — stations from radio-browser.info by country, language and genre, kept among your favorites; and YouTube Live, Twitch and similar sites through yt-dlp (**Open address…**, `Ctrl`+`L`), which the app can download for you
- **Full EPG** with now/next progress bars, a searchable guide, colours by genre, a **Sport** view with teams, leagues, spoiler hiding and optional match reminders or recordings, channels matched to the guide in one go, Schedules Direct with your own account, and a persistent disk cache that shows instantly on startup
- **TMDB metadata** — posters, ratings (linked to IMDb), and a clickable cast list that finds an actor's other titles in your playlist
- **Recording & Timeshift** — record on a timer/schedule (single-connection friendly) or a whole series by its title or a word (or a reminder for each airing instead), and watch catch-up archives from the EPG; recordings can be saved as MP4 (enable **Keep teletext and subtitles** to keep recordings with those tracks in TS), and reminders and recordings to come export to your calendar. A priority decides which recording wins, a series rule can keep only the latest, wake timers can wake a sleeping computer on Windows or Linux with the right permissions (keep the app or server running, and keep the computer awake on macOS, Flatpak and Snap), comskip (where installed) finds the adverts, **File → Close and keep recording (standby)** closes the window and records on in the background (not in the Flatpak or the Snap), and **Power off when recordings are done** turns the computer off after the last one
- **Downloads and offline** — download a film or an episode to watch without the network (**Downloaded** in the sidebar), one at a time and at a calm pace so your connection is left alone; when the network goes, offline mode shows what you have downloaded and your own files
- **Subtitles and teletext** — find subtitles on OpenSubtitles for the film or episode you are watching, remembered for next time, or load a file; a channel's DVB subtitles and teletext subtitle pages in the subtitle menu by language; and a teletext viewer (`T`) with the colour keys, subpages, hold and reveal, read from dopeIPTV's own rewind buffer
- **Cast to a Chromecast, a smart TV or Kodi** — Samsung, LG, Sony and other DLNA/UPnP TVs and Kodi show up beside the Chromecasts, and on macOS an Apple TV through AirPlay; a card in the video's place shows what plays and on which TV, with pause, seek and volume (on an Apple TV a channel plays live, up to about 20 seconds behind so that an uneven stream is not seen, and its own remote sets the volume), a TV stuck buffering is sent the stream again by itself, a channel picked while casting goes to the same TV, and a device on another part of the network can be added by its address. The other way round too: phones and computers at home can cast to dopeIPTV (**Settings → Casting → Cast to this computer**)
- **Enigma2 from the app** — the box's signal, a screenshot of its TV, its remote control and its recordings; its channel lists edited from the computer, with a backup first; its AutoTimer rules beside the app's series rules; and it asks first when a stream would cut off a recording or what the box's TV shows
- **System media controls** — the keyboard's media keys and the system's own controls pause, play and skip, and show what is playing: GNOME/KDE media controls, headphone buttons and KDE Connect on Linux (MPRIS), Control Center, the lock screen and AirPods on macOS (Now Playing), the media box by the volume and the lock screen on Windows
- **Trakt and Simkl** scrobbling, **Discord status** if you want it, **multiple playlists** (drag to reorder, export/import, or drop an M3U file or link on the window), parental control, content manager and editable channel lists
- **Night mode, statistics and private viewing** — night mode (`N`) brings loud adverts, bangs and scenes down towards speech, never louder; **Your statistics** shows what you watch, counted on this computer only; private viewing keeps nothing until the app closes
- **Sync and backup** — favorites and settings, and if you like playlists and watch history, the same on all your computers, encrypted on your computer with a code only your computers know; or everything in one backup file
- **Themes** — 27 themes picked from previews — dark and light, and some with a colour of their own (sea, forest, wine, neon, an amber terminal, coffee, sand, sky) — 10 accent colours or any colour you like, follow the desktop's light/dark mode, corner style and interface size — all applied live, but for the interface size, which takes effect at the next start
- **Nerd** — off until you turn it on, for those who like to tinker: Test connection, backup addresses, own DNS over HTTPS, a trusted certificate per source, low latency for live, player settings written as text and small scripts of your own ([how](docs/SCRIPTS.md); old mpv options can be translated there), stream analysis (a simple TR 101 290), failover to another source, stream health, picons, udpxy, the home server's finer settings, films and series as `.strm` files for Jellyfin, Emby and Kodi, a remote API, webhooks and MQTT for Home Assistant
- **Updates itself** — the AppImage, the installed Windows app and the Mac app download, verify and swap in a new release from the update banner; official builds carry a signed list of their own files, so a changed copy is told apart; **Settings → General → Update channel → Test builds** offers the next version's test builds early

See [FEATURES.md](docs/FEATURES.md) for the full feature list.

</details>

<details>
<summary><b>Installing, updating and running</b></summary>

### Download a ready-to-run build (easiest)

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

Before uninstalling, disable server autostart and close the app and server.
Uninstall via **Settings → Apps** to remove the installed app and its main
settings. For the portable edition see the bundled `README.txt`. Separate
files, including playback positions and followed series, may remain in
your user profile. Recordings, downloads and saved pictures are yours to keep.

**Unexpected security warning?** Stop and leave protection enabled.
Check the download against the current release on dopeiptv.org or the
project's GitHub releases. Compare its SHA-256 checksum and check the
publisher when signed. If the warning persists, report the version,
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
Compose and updates: [docs/DOCKER.md](docs/DOCKER.md).

> Linux is the primary target; macOS and Windows are a bonus.

> **Note — "Open in its own window"** (right-click) needs nothing installed:
> it is dopeIPTV's own player in a window and a process of its own, and it
> plays on when the app is closed. What you are watching goes on there from
> the same place, with everything you can rewind to, and you change channel or
> episode in the window itself.

### Install from source with pipx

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

### Updating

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

### Running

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

### Add to the application menu (optional)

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

</details>

<details>
<summary><b>How to…</b></summary>

| Action | How |
|---|---|
| Play | Double-click or `Enter`, or the **▶** on the picture in the detail panel |
| Pause / stop / volume | The player bar buttons + the volume slider & mute |
| Seek (movies/series/catch-up) | Hover the video for the scrubber, turn the mouse wheel over the picture (up = forward), or click the video and use ← / → (tap = one seek step, 10 s unless Settings → Playback says otherwise; hold = continuous) |
| Resume where you left off | Prompted automatically when you replay a movie/episode |
| Audio track / subtitles / aspect | The **⋯** button in the player bar, also in fullscreen - or right-click the video |
| Two subtitle languages at once | Choose the first subtitle, then **⋯** → Subtitles → Show a second language (a film, an episode or your own video with two or more text subtitles) |
| Stats for nerds | **⋯** → Stats for nerds (live overlay on the video), or `I` |
| Fullscreen | Double-click the video, or press `F` — `Esc` to leave |
| Pop the player out to its own window | The **⧉** button in the player bar (keep it on a second screen while you browse — click it again, or close the window, to dock it back). It's a clean title-bar-less video window by default — drag the video to move it. Right-click for **Always on top**, **Show title bar** or **Auto-hide controls**; double-click for fullscreen, `Esc` to leave it. |
| Zap to next/previous channel | Ctrl+Right / Ctrl+Left |
| Rename / hide a channel | Right-click it |
| Keep the picture when the app is closed | Right-click → Open in its own window |
| Record a channel | Right-click → Record (or the ● REC button in the player) |
| Stop a recording | Click the red ● REC indicator under the list |
| Change theme / accent color | Settings → Appearance → Colors and text |
| Pause / rewind a live channel | Hover the video for the rewind bar, or pause; **LIVE** brings you back (how far back: Settings → Playback) |
| Switch between rewind and catch-up | **DVR \| TIMESHIFT** at the left of the bar, on a channel with the provider's catch-up |
| Watch a programme from the start | **From the start** on the channel's card under the video, or right-click a ⏪ channel → Timeshift / catch-up → Watch … from the start |
| Browse the full guide | **Guide** in the sidebar (↻ in the guide refreshes it, **Pop out** gives it a window of its own) |
| Find a programme | Filter the current guide by channel name or programme title. Matches start with what's on now, then the next seven days, then earlier broadcasts. **Sport** has its own search. |
| Use a local TV guide (desktop only) | In **Settings → Sources**, open the source and go to **Guide → Guide file on this computer → Choose a file…**. Select an XMLTV file (`.xml`, `.xmltv` or `.gz`). **Clear** switches back to the guide URL. |
| Filter the list you are in | The filter field in the place's header |
| Find a category | The 🔍 over the categories in the sidebar (by its name, or a channel, film or series in it) |
| Search every source | **Search** in the sidebar, or `Ctrl`+`Shift`+`F`: channels, the guides, movies and series |
| Find an action, a setting, a channel or a programme | `Ctrl`+`K` (`⌘`+`K` on a Mac) |
| Cast to a TV | The cast button in the player bar, or right-click → Cast to TV… |
| Use your phone as a remote | View → Phone remote… and scan the code |
| Let your other computers, TVs and phones watch | Settings → Home server (and **Set up…** for a phone away from home) |
| Play your own music | **Music** in the sidebar (it finds the songs in your Local files folders) |
| Download a film or an episode | Right-click it → Download, or **Download** beside its poster; **Downloaded** in the sidebar has them |
| TV mode for the sofa | View → TV mode, or `Ctrl`+`Shift`+`T` |
| Keep Multiview windows in sync | Right-click a pane or press `Shift`+`F10` → **Synchronise windows**. Preserve your timing adjustments or match buffered live delays. Uncheck the selected option to stop. |
| Switch source (playlist, provider, box) | The button with your source's initials at the foot of the sidebar, or Settings → Sources |
| Try another source if live TV stops | Load the channel lists in **TV → Every source**. With **Auto-reconnect live streams** enabled, turn on **Settings → Playback → Streaming → Switch source if live TV stops** for this profile. [How the app chooses a match](docs/FEATURES.md#switch-source-if-live-tv-stops) |

</details>

<details>
<summary><b>Keyboard shortcuts</b></summary>

**Anywhere in the app**

| Key | Action |
|---|---|
| `Space` | Play / pause |
| `F` | Fullscreen (`Esc` to leave) |
| `Ctrl`+`←` / `Ctrl`+`→` | Previous / next channel (zap) |
| `Backspace` | Back to the last channel |
| `Ctrl`+`B` | Collapse / expand the sidebar (icon rail) |
| `Ctrl`+`Shift`+`M` | Hide the list - the player gets the room (also View → Hide the list) |
| `Ctrl`+`G` | Open the EPG guide |
| `Ctrl`+`Shift`+`F` | Search everywhere: every source's channels, guide, movies and series |
| `Ctrl`+`Shift`+`R` | Reminders |
| `Ctrl`+`K` | Command palette: find an action, a setting, a channel or a programme |
| `Ctrl`+`Shift`+`T` | TV mode |
| `Ctrl`+`O` | Open a video file |
| `Ctrl`+`L` | Open an address (a stream, or a page on YouTube, Twitch and the like) |
| `Ctrl`+`Shift`+`N` | Private viewing |
| `Ctrl`+`Shift`+`Del` | Clear recent history (`⌘`+`Shift`+`⌫` on a Mac) |
| `M` | Mute |
| `N` | Night mode for the sound |
| `P` | Pop the player out to its own window |
| `R` | Record |
| `I` | Stats for nerds |
| `T` | Teletext (while a live channel plays) |
| `[` / `]` / `=` | Slower / faster / normal speed (a film, an episode, a recording, your own file, a programme from the archive) |
| `S` | Save a picture of what plays (to Pictures/dopeIPTV) |
| `C` | Save the last 30 seconds of a live channel as a clip among your recordings (from its rewind buffer) |
| `Alt`+`←` / `Alt`+`→` | Previous / next chapter (where the title has chapters) |
| `,` / `.` | One frame back / forward while paused (Nerd) |
| `F5` | Rescan Local files (while it shows) |
| `Delete` | Remove the selected item (recordings / history) |
| `Esc` | Leave fullscreen / close a dialog |

Single keys (`M`, `N`, `P`, `R`, `I`, `T`, `S`, `C`, `[`, `]`, `=`, `,`, `.`) act on the
player and are ignored while you're typing in the search box. On a Mac, `Ctrl` is `⌘`. Every one of
these but `Ctrl`+`O`, `Ctrl`+`L`, `Ctrl`+`Shift`+`N`, `Ctrl`+`Shift`+`Del`,
`Delete` and `Esc` can be changed under **Settings → Keyboard shortcuts**
(a key does one thing: given to another action, the one that
had it is left without; digits, `Enter`, the arrows, `Tab` and the media
keys stay the app's).

**With the video focused** (click the video first)

| Key | Action |
|---|---|
| `←` / `→` | Seek back / forward by the seek step - 10 s, or 5, 15 or 30 under Settings → Playback (hold to scrub continuously); the mouse wheel over the picture does the same |
| `↑` / `↓` | Volume up / down |
| `Shift`+`←` / `Shift`+`→` | Step the timeline back / forward through the archive, on a channel with catch-up |
| `Enter` | Skip intro (or a recap, the credits) while the button for it is on the picture |
| Double-click | Fullscreen |

**In the EPG guide**

| Key | Action |
|---|---|
| `N` | Jump to *now* |
| `P` | Jump to the channel that's playing |
| `←` `→` `↑` `↓` | Move between programmes |
| `Enter` in the filter field | Jump to the next matching programme without starting playback. Press again to cycle through matches. |
| `Enter` in the grid | Play the selected programme |
| `Ctrl`+`=` / `Ctrl`+`-` / `Ctrl`+`0` | Zoom in / out / back (or `Ctrl` and the mouse wheel) |
| `Menu` | The selected programme's menu |
| `Esc` | Close the guide's window, or go back from the Guide page |

**In a window of its own** (Open in its own window)

| Key | Action |
|---|---|
| `Space` / `F` / `M` / `I` / `[` / `]` / `Ctrl`+`←` / `Ctrl`+`→` | As in the app, with the keys you chose there |
| `←` / `→` | Seek back / forward |
| `↑` / `↓` | Volume up / down |
| `Esc` | Leave fullscreen |

**In TV mode, with a keyboard** (a remote's own keys do the same)

| Key | Action |
|---|---|
| Arrows, `Enter` | Move, open |
| `Esc` or `Backspace` | Back |
| `F1` / `F2` / `F3` / `F4` | The red, green, yellow and blue keys: favorite or download, guide, search, options |
| `H` / `G` / `/` / `C` | Home, guide, search, options |
| `Space` or `P` / `X` | Play and pause / stop |
| `PgUp` / `PgDn` | Next / previous channel |
| `+` / `-` / `M` | Volume up / down / mute |
| `T` / `A` | Next subtitle / next sound track, over the picture |
| `I` / `L` | What is on / the last channel, over the picture |

</details>

<details>
<summary><b>Troubleshooting</b></summary>

- **Hardware decoding** — it is off by default: **Settings → Picture & sound → Hardware decoding**, where **On - safe** lets the graphics card decode and copies each picture back, and **On - direct** (zero-copy: the picture drawn from the card's own memory - the least work) goes the safe way where it cannot. On Linux it goes through Vulkan Video, or VA-API where the driver lacks that, on Windows through Direct3D 11, or Vulkan Video where that is missing (H.264, HEVC, VP9 and AV1, whichever the card and driver take), on a Mac through VideoToolbox (H.264, HEVC, and VP9 and AV1 where the Mac can). On - direct is tried on NVIDIA with Linux and on a Mac, not yet on AMD, Intel or Windows. The processor takes over by itself whenever the card cannot. Under the choice the app says what decodes the picture now, and where the processor cannot keep up with a video it suggests hardware decoding once.
- **Nothing plays from a checkout** — build the player first: `cargo build --release --lib --no-default-features` in `player/` (see [Running from source](#install-from-source-with-pipx)). The packages and `pipx install .` have it already.
- **A stream or a file does not play** — the app says why. It cannot decode Windows Media Audio Voice, AC-4, VVC (H.266), MPEG-H or AVS2/AVS3, and Local files leaves out WavPack, TTA, Monkey's Audio, Musepack, DSD, Speex, AMR and bare DTS files.
- **Live stream won't start** — try switching **Live stream format** to `m3u8` under **Settings → Playback**.
- **No categories** — check the server URL (include the port, e.g. `:8080`).
- **No EPG for a channel** — the provider may not have a programme guide mapped to it; dopeIPTV tries three different sources (short EPG, full EPG table, XMLTV) before giving up.
- **A box, a Chromecast or a TV on another part of your network is not found** — a home network split into VLANs (a guest or gadget network) keeps searches on their own part unless the router passes them on: turn on its mDNS reflector (Avahi's reflector, "Multicast DNS" on UniFi), an SSDP relay or UPnP proxy for DLNA TVs, and an IGMP proxy for multicast TV. Or add the device by its address (the cast window's **Add a device by address…**, a box's address in **Add source**), or list the other networks under **Settings → Home server → Other networks (VLANs)**.
- **Black or wrong picture on a Mac** — choose OpenGL under **Settings → Picture & sound → Picture on this Mac**.
- **Fullscreen video flickers around its edges (Linux)** — that is variable refresh rate (VRR); turn it off in your display settings.
- **Anything else** — the [help page](https://dopeiptv.org/help/?ref=github) answers most questions; for a bug, include the app version, operating system and steps to reproduce it. [Share only relevant log lines](CONTRIBUTING.md#reporting-bugs) after removing personal titles, paths, addresses, logins and codes. Never post a backup or pairing code.

</details>

<details>
<summary><b>Running from source: what it needs</b></summary>

Playing, recording, downloading and casting are all done by dopeIPTV's own
player, **dopeplayer**. It is written in Rust with nothing but Rust's standard
library, and its source is in [`player/`](player). No other player or converter
is needed or used.

| Component | Provides | Required |
|---|---|---|
| `python3` (≥ 3.11) | runtime | ✅ |
| Rust (`cargo`) and a C compiler | build the player, once; not needed to run it | ✅ |
| OpenSSL (`libssl`), on Linux | the player's https | ✅ |
| ALSA's library (`libasound`), on Linux | sound, through PipeWire or PulseAudio where they run | ✅ |
| PulseAudio's library (`libpulse`; PipeWire's too), on Linux | the sound outputs' names, and sound sent untouched to an amplifier | ⬜ |
| Vulkan with video decoding, or VA-API (`libva`, `libva-drm` and the card's driver), on Linux | hardware decoding | ⬜ |
| `yt-dlp` | YouTube, Twitch and similar sites (the app can download the official build into your data folder) | ⬜ |
| `pysdl2` | game controllers in TV mode (on Linux, pads are also read without it) | ⬜ |

The Python packages (`PyQt6`, `requests` and,
for the home server's API, `cryptography`) are installed automatically by pip/pipx from `requirements.txt` — on macOS and
Windows with the bridges to the system's media controls (and AirPlay on
macOS). macOS and Windows have what the player needs for https and sound
themselves; a Linux desktop nearly always has it too.

</details>

## 27 languages

dopeIPTV ships with translations for **27 languages**: English, Svenska,
Español, Deutsch, Français, 中文, Русский, ไทย, Português, Italiano,
Nederlands, Polski, Hrvatski, Srpski, Ελληνικά, Türkçe, Українська, Bahasa
Indonesia, Tiếng Việt, हिन्दी, 日本語, 한국어, Kiswahili, العربية, فارسی,
עברית and اردو. The four right-to-left languages (Arabic, Persian, Hebrew,
Urdu) mirror the whole layout. Pick your language under
**Settings → General → Language**. Menus, the sidebar, settings and
notifications switch immediately.

English is the source language, inline in `dopeiptv/i18n.py`; every other
language is a single reviewable file under `dopeiptv/locale/<code>.json`, so
a native speaker can correct one language in isolation. Many of the
non-English strings started as machine translation — **corrections in your
language are very welcome**; see [`docs/TRANSLATING.md`](docs/TRANSLATING.md)
(no coding required).

## Leave a tip

dopeIPTV is free, with no ads, no tracking and no paid version. If you use
it and like it, you can say thanks with
**[a tip](https://dopeiptv.org/support/?ref=github)** - any amount you
choose, never a subscription. It is voluntary and gives nothing in return: the app is the same for
everyone. Reporting bugs and fixing a translation in your language help just
as much.

## Contributing and maintaining

- [`CONTRIBUTING.md`](CONTRIBUTING.md) — setting up, the quality gate, ground rules for pull requests.
- [`docs/MAINTAINING.md`](docs/MAINTAINING.md) — everything needed to take the project over: branches, CI, releases, the website, keys and accounts, open work.
- [`AGENTS.md`](AGENTS.md) — the guide for AI coding assistants (any of them), and a quick map for humans too.
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) and [`docs/DEVELOPER_NOTES.md`](docs/DEVELOPER_NOTES.md) — how the code is laid out and why.
- [`SECURITY.md`](SECURITY.md) — how to report a security problem privately; [`docs/SECURITY.md`](docs/SECURITY.md) — the threat model: what is protected, from whom, and what is honestly left; [`docs/SECURITY_REVIEWS.md`](docs/SECURITY_REVIEWS.md) — every review round and what was done.

## License

dopeIPTV is free software, released under the **GNU General Public License
v3 or later (GPL-3.0-or-later)** — see [`LICENSE`](LICENSE).

So is its own player, **dopeplayer** ([`player/`](player)). The app's window is
made with **PyQt6**, which is under the GPLv3 too; see
[`THIRD-PARTY-LICENSES.md`](docs/THIRD-PARTY-LICENSES.md) for the licence of
every part.

This product uses the TMDB API but is not endorsed or certified by TMDB.
dopeIPTV does not include or distribute any media, playlists or channel
data — you supply your own provider.
