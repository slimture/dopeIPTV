# What dopeIPTV is verified with

Which boxes, servers, devices and features have been tried on real
hardware, and by whom. Everything dopeIPTV supports is built from the
maker's own documentation or protocol and checked by the test suite against
servers that stand in for the real thing - but a stand-in is not a box on a
shelf. This list says honestly which is which.

**Verified** means someone ran it on real hardware with a recent build and
it did what docs/FEATURES.md says. **Not verified yet** means it is built and
tested against stand-ins only: it may well work - tell us either way.

## Verified on real hardware

| What | Verified by | Notes |
|---|---|---|
| Jellyfin | the maintainer | |
| Kodi | the maintainer | |
| AirPlay to an Apple TV (macOS) | the maintainer | |
| Chromecast | the maintainer | |
| The VPN guard (Nerd), with WireGuard | the maintainer | |
| Hardware decoding with NVDEC (NVIDIA) | the maintainer | |
| Stream analysis (Nerd) | the maintainer | |
| TV mode with a game controller | a user | |

## Not verified yet

Built and tested against stand-ins; no one has reported a run on the real
thing yet.

| Area | What |
|---|---|
| Receivers | Enigma2 boxes (VU+, Dreambox, Zgemma...): the tuner count with FBC and mixed tuner types, transcoding on port 8002, AutoTimer, the bouquet editor |
| Servers at home | Emby, Plex (as a source, and Plex as a tuner client of server mode - it needs Plex Pass), Tvheadend, VDR, DVBViewer, NextPVR, MythTV, HDHomeRun tuners, SAT>IP servers (Octopus NET, Digibit, Kathrein EXIP, minisatip, Fritz!Box Cable) |
| Server mode as a tuner | Jellyfin, Emby, Plex and Channels DVR reading dopeIPTV as an HDHomeRun |
| Presets | Fritz!Box, Channels DVR, Threadfin, xTeVe, Dispatcharr, ErsatzTV |
| Portals | A Stalker / Ministra portal, and its archive |
| Casting | DLNA video to a TV (Samsung, LG, Sony, Philips, Panasonic); DLNA sound to an AV receiver |
| Remotes | HDMI-CEC through cec-client or a kernel CEC adapter; LIRC |
| Without a desktop | `dopeiptv --server` on a Raspberry Pi or a NAS; the Docker image (docs/DOCKER.md) |

## Help verify

Have one of these? A short report helps everyone who has the same:
open a **Tested on real hardware** issue on GitHub
(`.github/ISSUE_TEMPLATE/compatibility.yml`) with the device or server and
its version, dopeIPTV's version and system, what you tried and what
happened. A report that something does *not* work is just as welcome - it
is how it gets fixed. Nothing of your account, addresses or logins belongs
in it.

When a report confirms an entry, it moves up with who verified it (a GitHub
name only if that person is happy to be named, otherwise "a user").
