<p align="center">
  <img src="packaging/icons/io.github.slimture.dopeIPTV-128.png" width="80" height="80" alt="">
</p>

<h1 align="center">dopeIPTV</h1>

<p align="center">A free IPTV player and home TV server for Linux, macOS and Windows.</p>

<p align="center">
  <a href="https://dopeiptv.org/?ref=github#download"><b>Download</b></a> &nbsp;&nbsp;
  <a href="https://dopeiptv.org/features/?ref=github">Features</a> &nbsp;&nbsp;
  <a href="https://dopeiptv.org/help/?ref=github">Help</a>
</p>

<br>

<img src="docs/screenshots/live.png" alt="The channel list with what is on now, a channel playing and its programmes later today" width="100%">

<br>

Live TV, films and series in one app, with a full guide, recording, catch-up and multiview.

Works with Xtream Codes, M3U, Stalker, Enigma2, Tvheadend, HDHomeRun, Plex, Jellyfin and Emby. No channels are included, but there is a demo to try.

## One computer, every screen

Turn on the home server and your computer shares its channels, recordings and your own films with the rest of the house. Watch on a phone, an Apple TV, another computer or in a web browser. Other IPTV apps can sign in to it, and Plex, Jellyfin and Emby see it as a TV tuner.

Two people watching the same channel share one connection to your provider. The server also runs without a window, or in Docker on a NAS. [More about the home server](https://dopeiptv.org/server/?ref=github)

## A player made for TV

dopeIPTV does not use mpv, VLC or FFmpeg. It has its own player, dopeplayer, written from scratch for this app and for live TV: streams that arrive unevenly, connections that drop, and accounts that allow only one connection.

In our tests it needs less processor power than FFmpeg for H.264, HEVC and MPEG-2, the formats most TV is sent in. FFmpeg needs less for AV1 and VP9. When the server was gone for five seconds, an HLS channel played on in dopeplayer. In mpv the picture stood still for 14 seconds.

[More about dopeplayer](https://dopeiptv.org/player/?ref=github) and [how we measured](https://dopeiptv.org/player/tech/?ref=github)

## Install

Get it from [dopeiptv.org](https://dopeiptv.org/?ref=github#download) or the [latest release](https://github.com/slimture/dopeIPTV/releases/latest). It also runs [in Docker](docs/DOCKER.md) and [from source](docs/INSTALL.md#install-from-source-with-pipx).

There are apps for [iPhone, iPad and Apple TV](https://dopeiptv.org/apple/?ref=github), and a [beta for Android](https://dopeiptv.org/android/?ref=github).

## Documentation

- [Using dopeIPTV](docs/USING.md)
- [All features](docs/FEATURES.md)
- [Installing and updating](docs/INSTALL.md)
- [Privacy and security](https://dopeiptv.org/transparency/?ref=github)
- [Contributing](CONTRIBUTING.md)

## License

[GPL-3.0-or-later](LICENSE). [Third-party licenses](docs/THIRD-PARTY-LICENSES.md). This product uses the TMDB API but is not endorsed or certified by TMDB.
