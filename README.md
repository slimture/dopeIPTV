<p align="center">
  <a href="https://dopeiptv.org/?ref=github"><img src="docs/screenshots/hero.png" width="100%" alt="dopeIPTV. Your TV, on every screen at home. The app with a channel playing, the channel list and what is on next."></a>
</p>

<p align="center">
  <a href="https://dopeiptv.org/?ref=github#download"><b>Download</b></a> &nbsp;·&nbsp;
  <a href="https://dopeiptv.org/features/?ref=github">Features</a> &nbsp;·&nbsp;
  <a href="https://dopeiptv.org/help/?ref=github">Help</a>
</p>

<p align="center">
  A free IPTV player and home TV server for Linux, macOS and Windows.<br>
  Xtream Codes, M3U, Stalker, Enigma2, Tvheadend, HDHomeRun, Plex, Jellyfin and Emby.
</p>

<table>
<tr>
<td width="50%" valign="top">

### One computer, every screen

Turn on the [home server](https://dopeiptv.org/server/?ref=github) and your channels, recordings and films reach every phone, Apple TV, computer and web browser in the house.

Two people on the same channel share one connection to your provider.

</td>
<td width="50%" valign="top">

### A player made for live TV

[dopeplayer](https://dopeiptv.org/player/?ref=github) is written from scratch for this app, for streams that stutter and connections that drop.

In [our tests](https://dopeiptv.org/player/tech/?ref=github) it needs less processor power than FFmpeg for H.264, HEVC and MPEG-2, the formats most TV is sent in.

</td>
</tr>
</table>

### Install

[Download it](https://dopeiptv.org/?ref=github#download) for Linux, macOS or Windows.

Or build it from source on Linux:

```bash
git clone https://github.com/slimture/dopeIPTV.git
cd dopeIPTV
./install.sh
```

Or run just the home server [in Docker](docs/DOCKER.md):

```bash
docker run -d --name dopeiptv --network host --restart unless-stopped \
  -v /srv/dopeiptv/config:/config \
  -v /srv/dopeiptv/cache:/cache \
  -v /srv/dopeiptv/recordings:/recordings \
  ghcr.io/slimture/dopeiptv:latest
```

<p align="center">
  Also for <a href="https://dopeiptv.org/apple/?ref=github">iPhone, iPad and Apple TV</a> and <a href="https://dopeiptv.org/android/?ref=github">Android (beta)</a>.<br>
  No channels are included, but there is a demo to try.
</p>

<p align="center">
  <a href="docs/USING.md">Using it</a> &nbsp;·&nbsp;
  <a href="docs/FEATURES.md">All features</a> &nbsp;·&nbsp;
  <a href="docs/INSTALL.md">Installing</a> &nbsp;·&nbsp;
  <a href="https://dopeiptv.org/transparency/?ref=github">Privacy and security</a> &nbsp;·&nbsp;
  <a href="CONTRIBUTING.md">Contributing</a>
</p>

<p align="center">
  <sub><a href="LICENSE">GPL-3.0-or-later</a> · <a href="docs/THIRD-PARTY-LICENSES.md">Third-party licenses</a> · This product uses the TMDB API but is not endorsed or certified by TMDB.</sub>
</p>
