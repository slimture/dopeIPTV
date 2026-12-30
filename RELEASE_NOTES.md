## dopeIPTV 2.1.0

**dopeIPTV has a player of its own. mpv and FFmpeg are gone from the app.**

### Changed

- **A new player** plays, records, downloads and casts, the same on Linux, Mac and Windows. It is written for dopeIPTV and is open source like the rest of the app.
- **If you had mpv settings:** options you typed in the app are not used by themselves any more. With Nerd on, fetch them under Settings > Nerd > Player settings, or paste from your mpv.conf. The app translates those it can and tells you why the rest are left out. Shaders and an mpv config folder are not used any more.
- **Open in its own window** replaces opening in mpv or VLC. The picture goes on from the same place, in a window that stays when you close the app.
- **Smaller downloads:** about half the size on Windows, on Mac and as a .deb, and about a quarter less as an AppImage.
- **Less to set:** the network buffer setting is gone, since the player learns what each channel needs. Deinterlacing is automatic unless you chose otherwise.
- **Hardware decoding on Linux** needs a graphics driver with Vulkan Video or VA-API. Without one, the processor does the work.
- **A second subtitle language** is chosen in the Subtitles menu while a film plays. There is nothing to prepare in Settings.
- **Mac:** full screen is the app's own window grown over the screen, and pictures are shown with Apple's Metal. OpenGL can be chosen under Settings > Picture and sound.
- **Scheduled recordings** start by themselves while you watch another channel, when your account allows more than one connection. You can turn that off for each source.
- **Sleep:** the computer stays awake while it records or another device watches through it, but not in the Flatpak. The screen may go dark while the picture is paused.
- **Add another computer** asks whether your playlists and their logins should come along.
- **The search box over the TV list** also finds a channel by the programme on now.

### New

- **See what is on in the grid:** the programme on now and how far it has got, under each channel. It can be turned off under Settings > Appearance.
- **Download from more places:** films, episodes and series in Search and on Home, also from your other sources, and in TV mode with the red key.
- **Casting in one click:** the cast button lists your TVs, the last one used first.
- **Apple TV, from a Mac:** subtitles go with the picture, and you can change them while you watch.
- **More plays:** Dolby Vision films of profile 7 and 8 (HDR is shown as an ordinary picture for now), older Windows video and sound formats, TTML subtitles, and encrypted channels that say themselves where their key is.
- **Multiview** has a volume control of its own.
- **Player settings and scripts** (Settings > Nerd): your own values for a source, a channel or a kind of video, and small rules for what should happen when.
- **Slow computers** show a coarser picture for a while instead of stuttering.

### Fixed

- **Picture:** moving or resizing the window, the pop-out and full screen no longer cost pictures.
- **Channels:** a lost connection is mended almost without a stop, a channel that is gone for good says so, and one with sound but no picture plays on as sound.
- **Films:** Play at the end starts the film again, a film that has ended leaves Continue at once, and one that cannot start says why.
- **Subtitles:** they show at once when you turn them on, and a film without subtitles in your language shows the ones it marks as needed.
- **Archive:** a playlist's archive no longer plays the live channel instead, a programme plays on into the next one, one still on the air plays on where it had got to, and the arrow keys and the bar go where they should.
- **Casting:** a film with subtitles starts faster and keeps its own picture on a Chromecast, the seek bar can be dragged, and a Chromecast with a new address is found again.
- **Apple TV:** films start without standing still or stuttering, channels change faster and no longer stop when the stream comes unevenly.
- **Recordings:** saving as MP4 keeps all the sound and picture, watching something else or switching profile no longer ends a recording, and the home server goes on with one after a restart.
- **Portals (Stalker):** you stay logged in when the portal moves, and lists no longer take ages to load.
- **Parental lock:** the PIN is asked for in a window of its own, in Multiview and for other sources' channels too.
- **TV mode:** the mouse brings up the right controls, and the picture stays when you turn it on.
- **Equaliser:** it is heard on every channel and film.
- **The app** no longer closes by itself when some menus open.
- **Linux:** sound works on computers where it was silent because a sound plugin was missing.

### Good to know

- A few rare formats no longer play: Windows Media Audio Voice, AC-4, H.266, MPEG-H and AVS2/AVS3. The same goes for files in WavPack, TTA, Monkey's Audio, Musepack, DSD, Speex, AMR and bare DTS.

### Thanks

- @ruddur for the idea to show what is on in the grid (#85), @lmerega for Download in more places (#84), and @donchi40 for trying the test builds on Windows (#86).
