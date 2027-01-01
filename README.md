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

Watch live TV, films and series from the service you already have. It works with Xtream Codes, M3U and Stalker, and with receivers and media servers at home.

There is a full guide, recording, catch-up and multiview.

No channels are included. Try the demo if you just want to look around.

## One computer, every screen

Turn on the home server and your computer shares its channels, recordings and your own films with the rest of the house. Watch on a phone, an Apple TV, another computer or in a web browser. Other IPTV apps can sign in to it, and Plex, Jellyfin and Emby see it as a TV tuner.

Two people watching the same channel share one connection to your provider. The server also runs without a window, or in Docker on a NAS. [More about the home server](https://dopeiptv.org/server/?ref=github)

## Its own player

Most IPTV apps are built on mpv, VLC or FFmpeg. dopeIPTV has a player written for it from scratch, in Rust. It learns how much buffer each channel needs, and picks up again by itself when a connection drops. [More about dopeplayer](https://dopeiptv.org/player/?ref=github)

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
