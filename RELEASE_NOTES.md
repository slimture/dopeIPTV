## dopeIPTV 2.0.0

**dopeIPTV becomes the server for your whole home: your other computers, TVs and phones watch through it - away from home too, over its own WireGuard tunnel. And Music gets a place of its own, with Now playing for everything that is only sound.**

### Added

- **A server for the whole home:** Settings → Home server → This computer as the server. The other devices in the house watch your sources through this computer, and devices on the same channel share its one connection to your provider. The page offers three ways in - **dopeIPTV** on another computer, **other IPTV apps** such as TiviMate and IPTV Smarters, and **Plex, Jellyfin and Emby** - and says first what it costs. Off until you turn it on.
- **Other IPTV apps log in as to an Xtream provider:** each player gets a login of its own - its name and a short password - with the live channels, the films and the series, their posters and details, and the folders you share under *My files*.
- **dopeIPTV on another computer** pairs with the server by a code - Find looks for it on the network -, watches its live channels through it, records on it and plays the folders it shares. Paired as its admin, it also runs the server: its devices and its settings.
- **Watch on your phone away from home:** Settings → Home server → Set up… turns on what is needed, checks whether your router lets a phone in, and shows a code to scan in the WireGuard app and the login to type in your IPTV app. The tunnel is the server's own, with nothing to install on the computer, and it lets the phone reach the server and nothing else. Not in the Flatpak yet.
- **Your files on the server:** share the folders you choose with the devices paired with the server and the IPTV apps logged in to it - films, series and other videos, sorted as Local files sorts them, each folder under *My files* at the top of an IPTV app's lists. A kids device or login sees only the folders you mark for it.
- **Reach from away** (off until you turn it on): devices paired with the server reach it from the internet too. Nothing else of the server answers there, and only a paired device's hidden name opens it. When your address changes, the server leaves its new addresses at dopeiptv.org sealed for each device - the site cannot read them.
- **The server can start with the computer**, run without a window (`dopeiptv --server`) or in Docker on a NAS or a Raspberry Pi, and `dopeiptv --server --demo` starts a throwaway server of the demo channels to try it with. Its API is open and written down for apps of your own - pairing, the channels and the guide, films and series, resume points, recordings - with an event stream for automation.
- **Music:** a place of its own under Local files - the songs in your Local files folders as Albums, Artists, Songs and the Queue, from their own tags and covers. An album opens with Play and Shuffle, and the queue is dragged into order. Your songs play without a pause between them and at an even loudness from their ReplayGain tags.
- **Now playing:** whatever is only sound - a song, a radio station, a podcast, a channel with no picture - shows its cover, title, artist and what comes next where the picture would be, and a song's lyrics from an .lrc file beside it or from its tags, the line being sung lit. Settings → Picture & sound → Show the cover and lyrics.
- **Podcasts** under Radio: search Apple's podcast directory or add any RSS feed, subscribe, and play the episodes from where you stopped - on the phone remote too.
- **A radio station casts** to a TV or an amplifier.
- **Playback speed** for films, episodes, recordings and your own files: ⚙ → Speed, or `[`, `]` and `=`. Voices keep their pitch.
- **Chapters** in ⚙ → Chapters and with `Alt`+`←` / `Alt`+`→`, marked on the seek bar.
- **Skip intro**, a recap or the credits where Jellyfin, Plex or the file's own chapters mark them - one press, never by itself.
- **Pictures over the timeline** for films and episodes from Jellyfin and Plex, for recordings and for your own videos.
- **Save a picture** of what plays with `S`, and **the last 30 seconds** of a live channel as a clip among your recordings with `C`.
- **Sound output** in ⚙ - headphones, HDMI, a USB headset -, and **each channel's own volume** kept by itself, so a loud channel stays lower.
- **Deinterlacing** for channels sent interlaced: Settings → Picture & sound - Off, Automatic or Always.
- **The guide in colours by genre** (Settings → Guide), and a **Sport** view: what sport is on now, later today and tomorrow.
- **Schedules Direct** with your own account, beside a source's own guide, and **Match channels to the guide** for all of a source's channels at once - in the guide's menu, for everyone.
- **Recordings:** a priority - Low, Normal or High - decides which recording wins when two cannot both record; a series rule can record only new episodes and keep only the latest; the computer can wake from sleep for the next recording; where comskip is installed it finds the adverts and the player offers Skip ad; and a recording cut off by a crash or a power cut goes on at the next start.
- **Multiview:** one big and three or five small, and sets of channels saved by name.
- **Local files** takes titles, plots and posters from the NFO files beside your videos first.
- **A trailer** for a film or a series that TMDB knows one for, at the foot of its More menu.
- Nerd: films and series as .strm files for Jellyfin, Emby and Kodi; the screen's refresh rate following the video in full screen; an A-B loop and one frame at a time.

### Changed

- **The server moved out of Nerd** to Settings → Home server, and its page is new: two ways in - make this computer the server, or use one you already have -, how the server stands at the top, and **Connect a device**: the dopeIPTV app with a code, other IPTV apps with a login, Plex, Jellyfin and Emby with what to type - each in a window of its own.
- **Every page** - TV, the Guide, Search and the rest - keeps the same room from the pane's edge.
- **Music's Queue** replaces the old play queue window.
- **Home's favourite folders** sort by name again, show channels as TV's square tiles, and the column under the video follows what you pick there (#75).
- A login sent over plain http to the internet is said for every kind of source; Jellyfin and Emby ask first, and Plex never sends one that way.
- A backup without logins keeps no login in any address, and puts a login back only into the same account.
- A provider's own refusal - HTTP 455, 458, 512 and the like - ends the reconnect at once and is said as such.
- Hardware decoding gives way to the processor after three frames it could not decode.
- An address opened by hand that does not play is tried through yt-dlp.

### Fixed

- A web page played through yt-dlp gets its best picture with its sound, also in multiview.
- Music no longer shows "Next episode" near the end of a song.
- Skip intro takes one press, and Enter skips only while the button is on the picture.
- Multiview's entry brings a grid left behind the window forward, and a saved set over the connection limit asks once for the whole set.
- The phone remote's colour keys in TV mode fit their words in every language.
- The lists' logos are drawn sharp, at the screen's own pixels.
- `dopeiptv --server` stops when its terminal closes and goes on after an error nothing caught; its tuner's discovery goes on after a network error.

### Thanks

- @ruddur for the report behind Home's favourite folders: their sort by name, the column under the video and the channels' logos (#75).
