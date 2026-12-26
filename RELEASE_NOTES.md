## dopeIPTV 2.1.0

**dopeIPTV has a player of its own. mpv and FFmpeg are gone.**

### Changed

- **A new player, dopeplayer,** plays, records, downloads and casts, on Linux, Mac and Windows alike. It is written for dopeIPTV and is open source like the rest of the app.
- **Chromecast** is the app's own too, and a picture your Chromecast cannot take is converted on the way.
- **Open in its own window** replaces opening in mpv or VLC: the picture goes on in a window that stays when you close the app.
- **Deinterlacing** is automatic unless you chose otherwise.
- **Hardware decoding on Linux** now needs a graphics driver with Vulkan Video. On Windows it goes through Direct3D 11.

### New

- **Player settings and scripts** (Settings > Nerd) replace mpv.conf and mpv scripts. Paste your old options and the app translates them.
- **AirPlay:** subtitles go with the picture to an Apple TV, and you can change them while you watch.

### Good to know

- Without a graphics card the new player uses more of the processor than before.
- A few rare formats no longer play: Windows Media Video 8, Windows Media Audio Pro, Lossless and Voice, AC-4, H.266, MPEG-H and AVS2/AVS3.
