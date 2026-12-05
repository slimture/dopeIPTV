## dopeIPTV 1.7.3

**Favorites you arrange yourself, recordings that go on when you close the window, encrypted channels that rewind and record, a short code that adds another computer to sync - and Local files' covers at once.**

### Added

- **Favorites you arrange yourself:** each folder can have an icon - one of twenty, or an emoji - and a color, set with its name and lock in one Edit folder… window. The folders keep the order you give them, in every list. TV, Movies and Series show ★ Favorites at the top of the categories with its folders under it - the arrow folds them away - and "+ New folder…" at the end. A favorite in a folder with an icon shows that icon where the lists showed a star, on the phone remote and in TV mode too.
- **Your favorites on a new source:** add a source, and dopeIPTV offers once to copy the favorite channels it also has from another of your sources, into the same folders. Nothing is asked of your provider for it.
- **Add another computer to sync with a short code:** Settings → Sync → Add another computer shows ten characters to type on the new computer - in the first-run guide or under Join with a code… - instead of the long sync code. It works once, for ten minutes, and dopeiptv.org only ever holds your sync code locked with it, in memory.
- **Close and keep recording:** File → Close and keep recording closes the window and records what is scheduled in the background, and stops by itself once you open dopeIPTV again. **Power off when the recordings are done** turns the computer off once they have ended, after a minute's notice with Cancel - for this time only. Neither is in the Flatpak (#52).
- **A scheduled recording wins on a full account:** when what plays here holds the one connection the recording needs, you are asked - Record now or Keep watching - and with no answer in 30 seconds the recording takes over. TV mode and the phone remote ask too (#52).
- **Sort categories:** Settings → Appearance → Lists → Sort categories by - your provider's order, A to Z or Z to A; also on the category column's right-click menu (#72).
- **Show flags in the categories** can be turned off, on the same page.
- **Encrypted (ClearKey) channels** play, rewind, record and cast to a Chromecast. Their keys - in the playlist or from a key server - are kept in memory only, and a key that does not fit is said plainly instead of a picture of blocks. A channel only Widevine, PlayReady, FairPlay or WisePlay can open shows a lock, or is hidden.
- **Playlists made for Kodi, VLC, TiviMate or OTT Navigator** are read more fully: a channel's own headers, its number, its group, its guide shift, and every guide the playlist names.
- **Windows** has its own ffmpeg, as the other builds do: recordings saved as MP4, encrypted channels that rewind, and a Chromecast's conversions, with nothing more to install.

### Changed

- **The categories line up:** one column of drawn icons, the app's own rows in one order - All, Every source, Continue watching, Recently added, Following, ★ Favorites - and a thin line before your provider's.
- **Popular right now** names its category ("Popular right now in Drama"), and Movies shows that category's own popular films.
- Local files' folders are listed A to Z, your shares and discs among them (#71).
- The player's channel and episode arrows are skip arrows, and the separate next-episode button is gone: ▶ already goes to the next episode (#66).
- Flatpak: the freedesktop 26.08 runtime, whose FFmpeg opens encrypted channels with several keys.
- The tip heart's right-click hides it for two months, and "I've left a tip" for six.

### Fixed

- **Local files** shows a big folder's covers at once - remembered between starts, the rest read a few at a time from the top (#67). The posters and thumbs that Sonarr, Radarr, Kodi, Plex and Jellyfin put beside your videos are used before anything is asked of TMDB, TV shows and films no longer get music album covers, episodes are named "30 Rock · S1 E1 · Pilot", and on Windows the pictures on a drive letter show (#67).
- **Series:** a series' page no longer says "No episodes yet" for ten minutes after a busy provider answered with something else - it says what went wrong, with Try again.
- **Record now** on a channel that is not on screen, while a recording holds the account's one connection, no longer says "Recording…": a card says the recording is waiting, with Record anyway (#73).
- **Macs with Apple silicon** play DASH (.mpd) channels, and run on macOS 14 again.
- An encrypted clip or film plays straight with its keys: it seeks and shows its length.
- A recording of an HLS or DASH channel, and server mode's copy of one, fetch one picture quality - the best - instead of several.
- Home's categories lead into Home's own page, and a category slow to load no longer replaces the one you picked after it.
- **Windows:** the right-click menu and tooltips show over the picture in full screen (#68).
- The channel card's buttons under the video are one height.

### Thanks

- @lmerega for Close and keep recording, Power off when the recordings are done, the scheduled recording that wins on a full account, and the card for a recording that waits (#69, #70, #73).
- @donchi40 for the reports and the testing behind Local files' covers, the skip arrows, the menu over the picture in full screen on Windows and sorting categories (#66, #67, #68, #71, #72).
