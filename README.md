<p align="center">
  <a href="https://dopeiptv.org/?ref=github"><picture>
    <source media="(max-width: 600px)" srcset="docs/screenshots/hero-phone.png">
    <img src="docs/screenshots/hero.png" width="100%" alt="dopeIPTV. Your TV, on every screen at home. The app with a channel playing, the channel list and what is on next.">
  </picture></a>
</p>

<p align="center">A free IPTV player and home TV server for Linux, macOS and Windows.</p>

<p align="center">
  <a href="https://dopeiptv.org/?ref=github#download"><b>Download</b></a> &nbsp;·&nbsp;
  <a href="https://dopeiptv.org/features/?ref=github">Features</a> &nbsp;·&nbsp;
  <a href="https://dopeiptv.org/help/?ref=github">Help</a>
</p>

<hr>

<p align="center">
  <b>One computer, every screen</b><br>
  The <a href="https://dopeiptv.org/server/?ref=github">home server</a> sends your channels, recordings and films to every screen in the house.
</p>

<p align="center">
  <b>A player made for live TV</b><br>
  <a href="https://dopeiptv.org/player/?ref=github">dopeplayer</a> is written from scratch. In <a href="https://dopeiptv.org/player/tech/?ref=github">our tests</a> it uses less CPU than FFmpeg for H.264 and HEVC.
</p>

<p align="center">
  <b>Works with</b><br>
  Xtream Codes, M3U, Stalker, Enigma2, Tvheadend, HDHomeRun, Plex, Jellyfin and Emby.
</p>

<hr>

<div align="center">

<details>
<summary><b>Install from source on Linux</b></summary>

<div align="left">

```bash
git clone https://github.com/slimture/dopeIPTV.git
cd dopeIPTV
./install.sh
```

[More about installing](docs/INSTALL.md) · [Making a package for a distribution](docs/PACKAGING.md)

</div>

</details>

<details>
<summary><b>Run the home server in Docker</b></summary>

<div align="left">

```bash
docker run -d --name dopeiptv --network host --restart unless-stopped \
  -v /srv/dopeiptv/config:/config \
  -v /srv/dopeiptv/cache:/cache \
  -v /srv/dopeiptv/recordings:/recordings \
  ghcr.io/slimture/dopeiptv:latest
```

[The next steps](docs/DOCKER.md)

</div>

</details>

</div>

<br>

<p align="center">
  <a href="https://dopeiptv.org/apple/?ref=github">iPhone and Apple TV</a> &nbsp;·&nbsp;
  <a href="https://dopeiptv.org/android/?ref=github">Android (beta)</a><br>
  <a href="docs/USING.md">Guide</a> &nbsp;·&nbsp;
  <a href="https://dopeiptv.org/transparency/?ref=github">Privacy</a> &nbsp;·&nbsp;
  <a href="CONTRIBUTING.md">Contributing</a>
</p>

<p align="center">
  <sub>No channels are included. <a href="LICENSE">GPL-3.0-or-later</a> · <a href="docs/THIRD-PARTY-LICENSES.md">Third-party licenses</a><br>This product uses the TMDB API but is not endorsed or certified by TMDB.</sub>
</p>
