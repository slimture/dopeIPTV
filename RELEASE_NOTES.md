## dopeIPTV 2.0.1

**Every screen in the home now follows the home server: see what it plays and watch along from another computer, TV mode or a web browser - on the account's one connection. And your music keeps playing beside a video.**

### Added

- **Watch along with the home server:** a computer paired with the server sees what the server's own window plays - a live channel, a film or an episode - in a pill in the picture's corner and on a card like a player, with who is watching and **Join**. Joined, it plays from the server's own connection, follows when the server changes channel or title, and keeps its own pause and seek. A device allowed to control the server starts or changes what it plays from Play; one that may only watch can join what plays but never takes the account from it.
- **A web browser** among the ways to connect a device (Settings → Home server → Connect a device): the server's live channels, films, series, your files and recordings in any browser at home - or away through the server's WireGuard tunnel -, once you allow the browser that asks, or with a pairing code. It shows what the server plays with **Watch along** and **Follow the server**, dims the channels the account's one connection cannot open now instead of trying them, and offers the subtitles of your files and recordings.
- **Record now on the server:** the record menu's *Record on* chooses the server (the default), this computer or both - in the player, TV mode and on the phone remote.
- **Cast through the server:** a channel, film or episode watched through the home server goes to the TV on the server's one connection.
- **Paired devices** listed on the server's own computer under Settings → Home server - the dopeIPTV apps, the browsers and the logins for other apps - each removed there; whether a device may control what plays on the server computer is changed per device after pairing.
- **Other networks at home (VLANs)** under Settings → Home server, with Nerd on or off. A browser on a part of the network the server does not let in is told which network to add.
- **The server's music and recordings** as libraries of their own in Music and Recordings, and its files under Local files - always apart from this computer's own -, with who this computer is on the server choosing its playlists and stars. **Download** keeps a film, an episode or a video of the server's library on this computer.
- **Your files on the server** keep where each file got to and take their text subtitles along to the device that plays them.
- **Music apps** browse and play the server's shared songs through the Subsonic API, each with a key of its own made on the server's page; **a DLNA media server** lets a TV's or console's own media app play the shared folders - both off until you turn them on.
- **The server's name**, set on its page; **wake the server** from a paired computer with Wake-on-LAN, at home; a source's **multicast channels** joined by the server and served to the devices at home.
- **Watch on your phone away from home** now works in the Flatpak too.
- **Music beside a video:** a song keeps playing in a quiet strip while a video plays; the strip opens the song in Music, and the player is the music's again when the video stops.
- **Music:** playlists for each profile, sorting from the header, an artist opened from Now playing and any upcoming song chosen in the queue. Each list keeps where you were when you go back.
- **ListenBrainz:** tell your ListenBrainz what you listen to - Settings → Integrations, off until you turn it on.
- **Make subtitles from the sound** of your own video on this computer with whisper.cpp, with a translation into English if you want one. Nothing leaves the computer; the speech model is downloaded once you agree to its size.
- **Cast to this computer:** phones and computers at home send a video or a song to dopeIPTV with their own *Play to* or *Cast to* - asked about the first time each device sends something. Settings → Casting, off until you turn it on.
- **A DVB tuner stick** on this computer as a source of live TV (Linux, with the system's dvbv5 tools).
- **Add a network share** the system has mounted to Local files with a click.
- **TV mode:** a Library tab with this computer's and the home server's films, series, videos, music, recordings, downloads and radio; what the server plays on Home, joined with OK; and another source chosen from Options (#76).

### Changed

- The resume question has **Cancel** - in the player, TV mode, a cast and on the phone remote.
- **Left** and **Right** move between the posters while a film plays, instead of seeking.
- Watch together's strip has the same calm look as the music beside a video.
- Crash reports name the graphics driver and say what played in technical words.
- Settings name no other IPTV apps.
- Newer parts in every package: Windows' mpv and FFmpeg, the Vulkan loader, Qt 6.12.1 and the Python packages' newest releases, Kerberos in the Flatpak and the WireGuard part of the server - each the newest release at least two weeks old.

### Fixed

- Zapping from a paired device works while the server's window is covered by another window on GNOME's Wayland, leaves that window where it is, and goes on past a channel that is down.
- A seek in a film or an episode through the home server no longer stalls, and a film opened at its resume point on the server is joined from there.
- A film that played to its end is no longer shown as what the server plays.
- Record on the server works for a playlist added on each computer by itself.
- Now playing lands on what plays - an episode in Series, a song in its album, never the Queue -, and Back in a long list of Music lands where you were, the server's lists too.
- Settings never scroll sideways, and the downloaded speech model is said as downloaded.
- The fixes from the independent security review of 2.0.1, written down in `docs/SECURITY_REVIEWS.md`.

### Thanks

- @Snipzwolf for asking to switch sources from TV mode (#76).
