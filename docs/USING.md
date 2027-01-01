# Using dopeIPTV

[How to…](#how-to) · [Keyboard shortcuts](#keyboard-shortcuts) · [The home server](#the-home-server) · [Troubleshooting](#troubleshooting) · [Back to the front page](../README.md)

## How to…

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
| Try another source if live TV stops | Load the channel lists in **TV → Every source**. With **Auto-reconnect live streams** enabled, turn on **Settings → Playback → Streaming → Switch source if live TV stops** for this profile. [How the app chooses a match](FEATURES.md#switch-source-if-live-tv-stops) |

## Keyboard shortcuts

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

## The home server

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
[in Docker](DOCKER.md) on a NAS. **[How to get started →](https://dopeiptv.org/server/?ref=github)**

## Troubleshooting

- **Hardware decoding** — it is off by default: **Settings → Picture & sound → Hardware decoding**, where **On - safe** lets the graphics card decode and copies each picture back, and **On - direct** (zero-copy: the picture drawn from the card's own memory - the least work) goes the safe way where it cannot. On Linux it goes through Vulkan Video, or VA-API where the driver lacks that, on Windows through Direct3D 11, or Vulkan Video where that is missing (H.264, HEVC, VP9 and AV1, whichever the card and driver take), on a Mac through VideoToolbox (H.264, HEVC, and VP9 and AV1 where the Mac can). On - direct is tried on NVIDIA with Linux and on a Mac, not yet on AMD, Intel or Windows. The processor takes over by itself whenever the card cannot. Under the choice the app says what decodes the picture now, and where the processor cannot keep up with a video it suggests hardware decoding once.
- **Nothing plays from a checkout** — build the player first: `cargo build --release --lib --no-default-features` in `player/` (see [Running from source](INSTALL.md#install-from-source-with-pipx)). The packages and `pipx install .` have it already.
- **A stream or a file does not play** — the app says why. It cannot decode Windows Media Audio Voice, AC-4, VVC (H.266), MPEG-H or AVS2/AVS3, and Local files leaves out WavPack, TTA, Monkey's Audio, Musepack, DSD, Speex, AMR and bare DTS files.
- **Live stream won't start** — try switching **Live stream format** to `m3u8` under **Settings → Playback**.
- **No categories** — check the server URL (include the port, e.g. `:8080`).
- **No EPG for a channel** — the provider may not have a programme guide mapped to it; dopeIPTV tries three different sources (short EPG, full EPG table, XMLTV) before giving up.
- **A box, a Chromecast or a TV on another part of your network is not found** — a home network split into VLANs (a guest or gadget network) keeps searches on their own part unless the router passes them on: turn on its mDNS reflector (Avahi's reflector, "Multicast DNS" on UniFi), an SSDP relay or UPnP proxy for DLNA TVs, and an IGMP proxy for multicast TV. Or add the device by its address (the cast window's **Add a device by address…**, a box's address in **Add source**), or list the other networks under **Settings → Home server → Other networks (VLANs)**.
- **Black or wrong picture on a Mac** — choose OpenGL under **Settings → Picture & sound → Picture on this Mac**.
- **Fullscreen video flickers around its edges (Linux)** — that is variable refresh rate (VRR); turn it off in your display settings.
- **Anything else** — the [help page](https://dopeiptv.org/help/?ref=github) answers most questions; for a bug, include the app version, operating system and steps to reproduce it. [Share only relevant log lines](../CONTRIBUTING.md#reporting-bugs) after removing personal titles, paths, addresses, logins and codes. Never post a backup or pairing code.
