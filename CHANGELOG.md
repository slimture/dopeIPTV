# Changelog

All notable changes to dopeIPTV, newest first. This project loosely follows
[Keep a Changelog](https://keepachangelog.com/) and
[Semantic Versioning](https://semver.org/). Each release is also published, with
downloads, on the [GitHub releases page](https://github.com/slimture/dopeIPTV/releases).

## [Unreleased]

### Added

- **Sync: your devices.** Settings › Sync lists the devices that sync with each other,
  what each is and when it last synced. You can give this computer a name, and take a
  device you no longer have off the list.
- **Sync: the series you follow.** Follow a series on one computer and it is followed on
  the others too, for each profile. It goes along with your favorites.
- **Home server: watch without the network.** A paired phone or tablet can keep films,
  episodes, recordings and music from your server, once its app can download. Where you
  stopped is told to the server afterwards. *May download* turns it off for a device, and
  it is off for a child's.
- **Home server: more about your films and series.** Genre, director, cast, rating, length
  and a wide picture, from the NFO file beside the film or from TMDB. Series TMDB does not
  have are looked up at TVmaze, and you can turn that off.
- **Home server: recordings.** Seeing them is now a right of its own for each device. You
  can hide a recording from the others, and each has a picture. Devices you have already
  paired keep seeing them.
- **Home server: your downloads** can be shared as a folder of their own. It is off until
  you turn it on.
- **Home server: who is watching.** The app says so with a green mark and a short notice,
  also for your own films, songs and recordings.
- **Built from source on Linux** (the AUR's package, for one), the app says once when
  something is missing on the computer, such as `yt-dlp` or the graphics card's decoding.
  Settings › General lists what each is for, with one command to copy that installs it all
  on Arch, Debian, Ubuntu and Fedora.

### Changed

- **Pairing a device** asks plainly what it may do.
- **Home server: films and music are listed as soon as the server starts.** What each folder
  held is remembered, and read again in the background.
- **Home server without a window** (`--server`, Docker): files go out faster to your devices
  while the server is busy with something else, such as the guide.

### Fixed

- Subtitle files beside a video are in its Subtitles menu by themselves, and *Load subtitle
  file* opens in the video's own folder (#95).
- A subtitle file with only the film's title in its name, such as `Film.Thai.ssa` beside
  `Film (2004).mkv`, is in the Subtitles menu too. It shows when you pick it, as it may be
  made for another cut of the film (#95).
- An older subtitle file with its language written out in its name, such as
  `Film.Thai.ssa`, shows the right letters when you load it (#95).
- The buttons beside Pause go 15 seconds back and forward in a YouTube live stream too.
  In 2.1.1 they changed to another channel.
- On a network that turns slow, a channel, film or series with several picture qualities
  changes to a lower one sooner, so that the picture stands still less. With the rewind
  buffer on too.
- **Mac:** after full screen, the dividers in the window can be dragged at once.
- The timeline over the picture is its whole length again when you are back at LIVE.
- **Home server:** a folder that does not answer for a moment no longer empties the list of
  films or music on your devices.
- **Home server:** a poster that could not be fetched is asked for again.
- **Home server:** a film you have finished does not go back to an older place when a device
  that was offline comes home.
- **Built from source** (the AUR's package, for one), the app says at once that yt-dlp is
  installed from your system's packages. It offered a download it could not do.

The whole app was read through for faults and security, and this was found and mended:

*Security and privacy*

- **Linux:** a script or player settings from somebody else can no longer start a program or
  write a file through the name of the sound output, nor hide a command in what looks like
  a comment.
- **Server mode follows your choice under Settings › Sync.** With *Playlists* switched off it
  still sent your sources and their logins to the copy on dopeiptv.org, locked with your
  code so that only your own devices can read them. It no longer does. If this was you: stop sync and choose to delete the copy, then start it again.
- **Home server:** a recording you hide from your devices is gone from their lists at once,
  cannot be played over DLNA, with a TV login or in the browser, and stops if it is playing.
  It stays hidden when it is renamed or has a long description.
- **Home server:** a film or a song that is playing stops when you remove the device or stop
  sharing the folder with it, and turning sharing off holds at once.
- New episodes of a series in a locked category are no longer named in notifications, on Home
  or in the count on Series.
- A film watched privately no longer leaves a copy of its subtitles behind when it is stopped
  early, and what a device plays in private viewing is not named afterwards.
- Channel lists, pictures and subtitle links from the internet have fewer ways to lead the
  app to devices at home or to this computer.
- Saving a backup without a password says what can still be read in it.
- *In use* names no channel while the parental lock is shut, and a category you lock or hide
  goes from a phone page that is already open.
- A setting that asks first is not in force while the question stands.

*Playing*

- Seeking with a held arrow key stops when the key is let go.
- The equaliser, even loudness and the visualiser are on from the first title after the app
  starts. The equaliser also works in a window of its own.
- When the app has to change how the picture is drawn, a film goes on where it was with its
  tracks and subtitles, and a channel keeps its own settings and volume.
- A rare crash when changing channel after choosing another sound output.
- An audio delay set in private viewing holds if the stream has to be opened again.
- The seek bar no longer gets stuck if the next title begins while you drag it.
- A multiview window that could not play keeps its channel's name.
- After a change to another source, what plays goes on from its own: the next episode, the
  archive and back to live. A title with the same number in the new source is no longer
  marked as the one playing.
- The window no longer stands still while a portal is asked for an address, or while a disk
  that sleeps wakes up.
- Subtitle files: `Film.2.sv.srt` is no longer taken for `Film.mkv` when `Film.2.mkv` is
  there, your first language comes before the second, and *Only forced* finds files marked
  forced.

*Recording and downloads*

- A scheduled recording on a full account asks again after a restart or a new time, instead
  of stopping what you watch without asking.
- A full disk or a share that disappears no longer wipes a recording's title, its *Keep* mark
  or that it is hidden.
- A recording you put off no longer holds a connection, and one on a disk that was not
  connected at start is saved as MP4 once it is back.
- A download you cancel or pause while it is saved as MP4 is really cancelled or paused, and
  downloads on a drive you connect later are found.
- Live rewind keeps its history when the computer's clock is changed.
- Hiding many recordings at once no longer stops the window.

*Lists, library and sync*

- Favorites, history, sources, category locks and watched marks are no longer lost when sync
  or a second window has saved something in the meantime. Nor is a series recording you add
  from your phone.
- A network drive or USB disk that goes away for a while no longer empties your library.
- A film you have finished no longer comes back under Continue watching from a phone that was
  offline.
- A channel whose guide id is a number shows its programmes, and one channel with a broken
  address no longer hides the whole list of an HDHomeRun or a VDR.
- The guide from a VDR, DVBViewer or NextPVR that is turned off halfway no longer keeps the
  app waiting, and a guide packed in very many small parts no longer stops it for minutes.
- Film ratings from Jellyfin, Emby and Plex are right.
- A YouTube or Twitch page that hangs is given up in time.
- If you follow many series, all of them are checked, also when the provider does not answer
  about some.
- Choosing the right film by hand twice in a row keeps your last choice, and a changed poster
  or NFO file shows after a rescan.
- History on Home: several rows are picked with Ctrl or Shift and removed together, and the
  Delete key works in the lists on Home.
- A search, a film's details or a guide asked for before you changed source or profile no
  longer shows up after it.

*Casting, devices and the web player*

- Casting works with a VPN on: TVs are looked for on your home network too, and get an
  address they can reach.
- When you move in a paused film on the TV, the pause button shows what the TV really does.
- A TV you have cast to before that does not answer is said to be missing, and never replaced
  by another of the same name. Casting to the same Kodi or TV again no longer stops at once.
- Channels with names in Cyrillic, Arabic, Greek and other scripts are found by name.
- Trakt: a film you left quickly is no longer marked as watched in place of the next one,
  favorites keep working after the list was deleted there, and a whole show marked as watched
  is sent again if it did not get through.
- **Windows and Mac:** if a downloaded update is gone or changed, the app says so and offers
  it again.
- **Windows:** your Discord status comes back after Discord has been restarted.
- Web player: the film you picked last is the one that plays, and a list no longer gets stuck
  on "Loading".
- Two TVs playing over DLNA are counted as two.
- A DLNA TV that is switched off or unplugged ends the cast here too.

*Settings and languages*

- Opening a page in Settings no longer changes anything by itself. It could replace your
  choice of poster source.
- Settings › General says when the TMDB key is missing.
- Arabic and Hebrew names, paths and titles stand on the right side.
- The first-run guide opened again is in the language and theme you use now.
- What a guide, a channel or a device calls itself is always shown as plain words.

### For packagers

- [`docs/PACKAGING.md`](docs/PACKAGING.md) says what a distribution's package needs to
  run and to build, with the names in Arch, Debian and Fedora, and
  `packaging/arch/PKGBUILD` is a recipe to copy. Since 2.1.0 `mpv`, `python-mpv`,
  `ffmpeg`, `vlc` and `pychromecast` are not used; `cryptography` and Qt's SVG plugin are.
- The app tells the person itself which optional packages are missing.

## [2.1.1]

### Added

- **Windows: signed by Solecraft AB.** The installer and the app's own files now say who
  made them. Windows or your browser may still ask about a new file that few people have
  downloaded.
- **YouTube live in 1440p and 4K**, when you choose it under Highest picture quality.
  You can also go back in a live stream: the bar shows up about twenty seconds after it
  starts, and **LIVE** takes you back.
- **HDR on HDR screens:** on from the start on a Mac. On Windows, and on Linux with
  Wayland, you turn it on under Settings > Picture and sound. It is new there, so tell
  us how it looks.
- **With catch-up:** a category with only the channels that have an archive.
- **Download from the player's own menu** while a film or an episode plays.
- **Review channels** also finds channels whose names only look alike. You choose which
  belong together.

### Changed

- **Windows:** the picture is drawn with Direct3D 11. If that does not work, the app
  uses OpenGL as before.
- **Local files:** a series is one row with its extras, and names are sorted so that 2
  comes before 10.
- **Faster seeking** in films sent in pieces and in MKV files without an index.
- **Less work for computers without a graphics card.**

### Fixed

- **Captions on American channels (CC1)** are shown when you have asked for subtitles in
  English.
- **Covers and thumbnails on Windows** show in Local files, also when a network drive
  does not answer.
- **Mac:** the dividers between the lists can be dragged right after full screen.
- **Your account seems to be playing on another device** no longer shows when the
  provider says there is room on the account and hangs up by itself, nor for an unsteady
  network while the rewind buffer is on.
- *Queue* and *Lyrics* under a song stand in the middle again.
- The player no longer crashes as decoding on an NVIDIA card ends, and uses less memory.

### For the home server's apps

- *May record on the server* is a switch for each paired device, off until the owner
  turns it on, and a recording made on the server plays on a device that takes no .ts.

## [2.1.0]

### Changed

- While a folder is read for the first time, Music and Settings > Home server count the
  folders and songs found so far. The words stood still, for minutes on a large share.
- Music shows a folder's songs while it is still being read, and keeps what it has read
  for the next start. A large share showed nothing until all of it was read, and began
  from nothing if the app was closed before. An MP3's cover is no longer fetched only to
  read its title.
  Songs and folders are read sixteen at a time, on the home server too.
- *Watch only here* while the home server's computer holds the only connection has a
  third answer: play it on the server computer, and follow it here.
- **The app has a player of its own.** Playing, recording, downloading,
  converting and casting are all done by dopeplayer, written for dopeIPTV in
  Rust with nothing but Rust's standard library. Its source is in `player/`,
  under the GPL-3 like the app. mpv, FFmpeg and pychromecast are no longer in
  any package, nor used where they are installed.
- The Chromecast protocol and the search for devices are the app's own. A
  picture a Chromecast does not take is made H.264 on the way.
- "Open externally" in mpv or VLC is now "Open in its own window": the app's
  player in a window that lives on when the app is closed, over the same one
  connection.
- Deinterlacing is Automatic unless you chose otherwise.
- "Draw the picture on its own thread" is gone from Settings: it always is.
- A channel cast to an Apple TV no longer stands still when the provider's stream
  comes in lumps: the TV reads it from the app's rewind buffer, about 20 seconds
  behind live, over the same one connection to the provider.
- On a Mac, pictures nobody saw because the window was wholly hidden are no longer
  counted as dropped in the player's statistics.
- The downloads are smaller: about half the size on Windows and Mac and as a .deb,
  about a quarter less as an AppImage.
- The network buffer setting is gone. The player measures how evenly each
  channel arrives, keeps the reserve that channel needs, and remembers it.
- On a Mac, *On - direct* shows VideoToolbox's picture straight from the graphics
  card, never through the computer's memory. Where that cannot be done the player
  goes back to copying by itself. Every other picture reaches the card faster too.
- The box over the TV list finds a channel by the programme it sends now too, not
  only by its name.
- On a Mac the picture is shown with Metal, which puts every picture on the
  screen at its exact moment. OpenGL is still there: Settings → Picture and
  sound → *Picture on this Mac*. The app goes over to it by itself where Metal
  cannot be used, without the stream starting over.
- On a Mac full screen is the window itself growing over the screen, with the same
  controls over the picture as on Linux and Windows. It was a second window the
  picture was moved to and back from.
- On a Mac the picture is there at once when a window that was covered is seen
  again; it could stand still for seconds.
- On a Mac the app is no longer slowed down by the system while its window is
  hidden: the home server, recordings and the phone remote go on as ever.
- The computer no longer goes to sleep by itself while a device plays through the
  home server, or while something is recorded. The screen may still go dark, and
  the computer sleeps as it is set to five minutes after the last. (Not in the
  Flatpak.)
- **Add another computer** (Settings → Sync) asks whether your playlists go along
  with their logins, where they do not sync yet, and makes the code once they are
  in the encrypted copy. Left out, it says that the provider is added on the new
  device by hand.
- A film, an episode or a channel in History that came by sync without its address
  plays: the address is made from what played.
- An archive programme that ends goes on with the next one in the archive, not live.
- A scheduled recording starts by itself while another channel plays where the
  account's limit is known and leaves room. *Recordings may use another connection*
  on the source's page turns that off. With one connection, or a limit nobody
  knows, it asks as before.
- The screen may sleep while the picture is paused.
- Local files no longer lists WavPack, TTA, Monkey's Audio, Musepack, DSD, Speex,
  AMR and bare DTS files: the new player does not play them.
- *Prepare a second subtitle track* is gone from Settings: a second language is
  chosen in the Subtitles menu while a film plays, with nothing to prepare.
- Nerd's network timeout and longest wait between reconnects are locked: the
  player decides both by itself.
- Hardware decoding on Linux goes through Vulkan Video, or VA-API where the
  graphics driver lacks that, no longer NVDEC or VDPAU. With neither, the
  processor decodes. On
  Windows it goes through Direct3D 11, or Vulkan Video where that is missing.
- When a channel's connection is lost and the server answers again, the picture
  goes on almost without a stop: the player takes up where the stream was cut
  instead of waiting for the next whole picture.
- A piece missing from a channel is skipped sooner, a jump works in a film whose
  server only sends the whole file, and a programme still being recorded plays on
  as the file grows.

### Added

- Dolby Vision profiles 7 and 8 play from their HDR10 layer, with Dolby Vision's own
  values for each scene used where they can be; Stats for nerds says the profile, and
  Atmos where the sound has it. Atmos' objects are only heard when the sound goes
  untouched to an amplifier.
- Encrypted channels whose stream itself names a ClearKey key server play: the player
  asks that server for the keys. A channel only Widevine, PlayReady or FairPlay opens
  says so by name, and a key server that gives no keys is told too.
- TTML subtitles, in a stream and as a file of their own.
- Old Windows formats play: Windows Media Video 8, the first MS-MPEG4, and Windows
  Media Audio Pro and Lossless.
- A computer that cannot keep up with H.264 or HEVC shows a coarser picture for a
  while instead of stuttering.
- A stream whose sound has a format the player cannot decode (AC-4 is one) says so;
  the picture plays on, or another sound track is taken where there is one.
- The grid says what is on: the programme now and how far it has got, under each
  channel in TV's grid and in Home's favorite folders. Settings → Appearance →
  *Show what is on in the grid* turns it off. Thanks to ruddur for the idea (#85).
- Multiview follows the app's volume and has a control of its own for it: a slider
  and a speaker in the corner, and the Up and Down keys.
- Settings > Nerd > Player settings and Scripts, in place of mpv.conf and mpv
  scripts. Options from an mpv.conf can be pasted and are translated.
- Download is on films, episodes and series in Search and on Home too, another
  source's titles as well. Thanks to @lmerega (#84).
- TV mode downloads too: the red key on a film, a series or an episode, and
  Library → Downloaded shows how the downloads go, to pause, cancel or start now.
- AirPlay: subtitles go with the picture to an Apple TV. Choose, change or turn
  them off while casting, as for a Chromecast; the one remembered for a film
  goes along by itself. One that is a picture (DVB, PGS, VobSub) is drawn in.

### Fixed

- On a busy computer a stream read through the app's own bridge could be opened a
  moment before the one left was closed at the provider: two connections at once.
- A YouTube video whose address opens a few seconds after it was given plays: the
  app waits for it instead of asking too early and being refused (#86).
- With the stats shown on Windows, a tooltip over them had dark corners: it was drawn
  as the stats' own half transparent box (#86).
- A window closed in the very moment the app started left the app running
  without one. The Windows installer also asks an open dopeIPTV to close again
  where the first asking did not reach its window.
- A film or episode cast to a Chromecast or an Apple TV while watching privately
  plays to its end, however large it is. It could stop partway, and the next
  episode start.
- An episode whose stream broke off while it was cast goes on from where it
  stopped, instead of the next one starting - also when its server no longer had
  the rest of it, or hung up in the middle of an MP4 or an MKV without a word.
- Settings says when it is another dopeIPTV that holds the home server's port,
  instead of "another program".
- A stream's own headers go to a key server only where that is the stream's own
  server.
- Subtitles on a Chromecast no longer disappear partway through a film from a
  provider that sends little faster than the film plays.
- Stop while a cast to an Apple TV is being made ready no longer opens Apple's list
  of TVs afterwards.
- A Chromecast that asks for the same stream twice at once no longer opens two
  connections to the provider.
- A long cast of a channel no longer leaves old files on the disk each time the TV
  connects again, and stops before the disk is full.
- A film closed on the TV itself, or by another app there, ends the cast in the app.
- The room for a pause on the TV (Settings, Casting) counts from the start of a cast,
  for an Apple TV too, and a change to it at once.
- A film without subtitles in the language you chose shows the ones the file
  itself marks to be shown, such as those for signs and foreign speech.
- **Stalker portals:** a portal that has moved to https or another port on the
  same server keeps you logged in; a link with a box's options after it plays; a
  login that ran out is noticed where the portal says so inside its answer; a
  phone number is no longer read as the account's end date. The rows of popular
  titles, an actor's other titles and TV mode's search no longer read a portal's
  whole catalogue page by page.
- Chromecast: a film with a subtitle keeps its own picture, 4K too - nothing is drawn
  into it -, and subtitles are turned on, changed or turned off while it plays on.
- A film cast to a TV begins with the subtitle in your language: the one last picked on a
  TV, else the languages under Settings → Playback.
- A film cast with a subtitle, or with another sound, plays on a TV that refuses the
  form these are sent in: it is sent one MP4 by itself, the subtitle drawn in.
- AirPlay: Apple's list of Apple TVs opens by itself, and a film no longer stands still
  as the Apple TV takes it, nor stutters in its first seconds. One that does not get
  going there is handed over anew, and Cast pressed twice no longer takes it away.
- AirPlay: the next film or episode begins with the subtitle and sound in your
  language too, not only the one the cast began with.
- AirPlay: after a long jump in a film the Apple TV shows the film's own time, and a
  short one is made on the TV at once.
- AirPlay: a 4K film in HDR plays with its subtitle.
- A film that has to be made over for the TV is read by the graphics card where it can.
- AirPlay: a jump in a film no longer looks the whole film over first and needs seconds
  of it read rather than half a minute, so it is on the
  Apple TV sooner.
- The cast card's button for sound and subtitles has a clearer icon.
- Casting in one click: the cast button lists your TVs, the last one used on top, over
  the button. A new search and a device added by its address are in the list too; "Audio,
  subtitles and more…" opens the cast window.
- AirPlay: no window of the app's any more, Apple's list of Apple TVs alone, at the player,
  gone by itself once you have picked one.
- AirPlay: a channel whose picture comes in long pieces (some HEVC channels) no longer
  hangs when you change to it, and changing channels takes about two seconds less.
- AirPlay: another channel in HEVC is on the Apple TV with 6 seconds of it read instead of
  18, and a 4K film no longer stands at 0:00.
- The seek bar of a cast can be dragged: it no longer springs back, and a jump lands
  where it was let go, also before the point the cast began at.
- A cast with a subtitle begins in about half the time, and a Mac no longer pauses the
  TV by itself as it begins.
- The options icon in the cast window and the player is clear at its small size.
- A film from a server that answers with a web page for a moment, or whose address
  works once only, plays on; going back in an archive that still grows is instant.
- A recording saved as MP4 or MKV keeps its sound and picture where the channel
  changes language, codec or format on the way, and decoding without a graphics
  card takes less of the processor.
- A programme on the air, watched from its start, plays on where it had got to. It
  skipped to live once what had been sent as you began was over.
- Left and Right in an archive programme go ten seconds, not up to a minute.
- Clicking past now on the bar of a programme on the air goes as near now as the
  archive reaches, not to the live channel.
- Playing a file, or the recording itself, no longer ends the recording of a channel.
- An M3U channel that says only how many days its archive holds is asked for it the
  common way first.
- A saved Multiview set asks once about a recording, before the grid there is closes.
- A recording of a channel that is mostly padding is saved as MP4 too.
- The home server stopped or restarted while it records goes on with the rest when
  it runs again, in a second file.
- A download the provider refuses for a moment (busy, or the account still counted as
  in use) waits and goes on, and a full disk is said to be one.
- Multiview asks before it ends a recording of what plays.
- A channel whose address answers with an HLS list plays through the home server.
- The app could close when a menu with submenus opened.
- The player: an archive programme still growing plays on past where it ended when it
  was opened, a scrambled channel is told as one, subtitle files in Central European
  letters read right, and short gaps in the sound no longer upset the picture.
- The parental lock's PIN is asked for a window of its own, Multiview and another
  source's channels too, and before the home server opens anything.
- With a replay delay set, Left in an archive programme goes back.
- An audio delay set by hand holds for the title it was set for, not for what plays
  after it.
- A channel picked in the favourites' guide plays, and the guide stays the favourites'.
- A recording picked in Recordings says its name, channel, day, length and size in
  the column on the right, where there was an empty box.
- The picture no longer waits for the window. It is drawn by a thread in the
  player itself, on Linux, macOS and Windows: resizing, dragging, the pop-out
  and full screen no longer cost pictures.
- Mac: the picture stood still for about half a second on its way into full
  screen. macOS calls the window unseen meanwhile, and the app stopped drawing.
- Mac: the mini player and the pop-out go straight to full screen. macOS's own
  animation stretched the picture on the way, the mini player's from a small
  window opened first. The picture plays on where it is until the window is up.
- The computer may sleep again when a film, an episode, a recording or a
  podcast has ended and nothing follows: it was kept awake until Stop.
- A film on a network share or a disk that sleeps no longer freezes the window
  while it wakes.
- A recording saved as MP4 keeps its .ts when the MP4 came out shorter, and a
  sound the channel lists but never sends no longer stops it.
- A Chromecast that gets another address from the router is found again.
- A downloaded film says when parts of it were missing on the server, and a
  recording of a format that cannot be written says so instead of "stream error".
- A channel whose provider is gone for good is said and connected to again. The
  picture stood still with no word of it.
- A channel with sound whose picture never comes plays on as sound. It was
  opened anew every few seconds. Where the picture's format is why, it is said.
- At the end of a film the picture is paused for real: going back shows it there,
  and the time shown stands still.
- Play at the end of a film starts it over, in multiview too. It looked as if it
  played, and nothing did.
- A film that has ended is marked watched and leaves Continue at once, not only when
  Stop is pressed.
- Leaving full screen keeps the list at the channel changed to there. It went back
  to the one before, and with previews on it played that one.
- "Last channel" after a change of source goes back to the channel of the source it
  was watched from, not to another with the same number.
- Going from a channel played without the rewind buffer to one with it closes the
  first connection before the next opens. They overlapped by a few milliseconds.
- Subtitles turned on in a film with a low bitrate show at once. It took up to
  twenty seconds.
- A channel whose provider hangs up again and again after some seconds is connected
  to again at once, with no wait each time.
- Linux: sound on a computer whose ALSA has no plugin for the sound server.
- A film that ends before anything of it came says why. It looked as if it had
  played to its end, and an episode could go on to the next one.
- A programme from the archive: the arrow keys and the wheel seek in it also when
  its stream has no length, several steps with one opening of the archive, and the bar shows the minute that really plays.
- M3U: a programme from the archive could play the live channel under the
  programme's title. The channel's own way to its archive is tried first, every
  usual placeholder in `catchup-source` is filled in, and an archive that turns out
  to be the live channel is said not to be there.
- The equaliser, when it is on, is heard on every channel and film. Before, only
  once music or a radio station had played.
- "Save as MP4" keeps the recording as it is when the channel changed its sound or
  picture on the way and the MP4 would not have all of it.
- A Chromecast added by its address is found again after a break in the network;
  Stop and the volume did nothing from then on.
- Home server: a quick channel change on an account with one connection waits for
  the last channel to close, instead of an error.
- Parental lock: a locked channel shown before the lock was shut, or before a
  profile switch, could still be played and recorded from the column beside the list.
- Stop, or a profile switch, no longer ends a scheduled recording, or one with an end
  time, of the channel that was watched. It goes on, and the app says so.
- The guide opened from Home was empty with no favourite channels.
- After TV mode the list is at the channel zapped to.
- Play after Stop keeps an episode in its series, so the next one follows it.
- Saving a clip from the rewind buffer worked only once something had been recorded.
- The connection test and the error under a channel say so when the provider sends
  a web page, and the test when the stream is encrypted, rather than calling it fine.
- A `file://` address in a playlist opens also with spaces in its name, and on
  Windows.
- Multiview: a cell whose channel stops coming shows its spinner while the player
  tries again, and a track picked in a cell no longer follows to its next channel.
- Nerd's A–B loop begins at once when B is set.
- With the stats shown, frames came late while the picture was made larger or
  smaller: the text was fitted anew at every step.
- TV mode: the mouse over the picture brings up TV mode's own bar, no longer
  the player's controls on top of it, and the rewind rows go above it. Turned
  on while something plays, it no longer hides the picture on the way.
- The cast window: an error when it was reached with the keyboard. On a Mac it
  opens before Apple's AirPlay parts are loaded, not after.
- Another category begins at the top of its list, no longer as far down as the last
  one was scrolled.
- A film in its own window whose connection drops is tried again for up to 15
  minutes, as in the app, not just once. Play goes on where it stopped.
- Moving a channel you are recording to its own window no longer ends the recording:
  it goes on in the background, over the same one connection.
- A shortcut you choose works at once also when one of your scripts used the same key,
  and the script's log says the key is taken. Neither worked until a restart.
- Phone remote: a question that comes a moment after you press *Live* is answered for
  that press. It could step to another channel instead.
- A provider that turns dopeIPTV's user agent away and lets VLC's in can be recorded
  and downloaded from again: the recorder asks once more as VLC, as the player does.
- A recording being saved as MP4 as the app closes is stopped cleanly and done again
  at the next start. What such a stop left half-made is removed, and no longer takes
  the room the next try needs.
- A film downloaded to its end is not fetched all over again when the app closes while
  it is being saved as MP4: that alone is done at the next start.
- A recording of a programme from the archive ends when its stream does. Some servers
  made the player ask for it again until the recording's time was up, or record it
  from its beginning once more.
- An encrypted live channel whose key does not fit says so. It played its sound with
  no picture and no reason.
- The menu line *Teletext page…*, which did nothing, is gone: each page with subtitles
  is in the menu by itself.

### Removed

- Formats the player cannot decode: Windows Media Audio Voice, AC-4, VVC (H.266), MPEG-H and AVS2/AVS3.

## [2.0.4]

### Changed

- The app starts a little faster and uses about 17 MB less memory: only your
  language is read.
- Every translation has been read through line by line: texts that had fallen
  behind the English are right again, and one thing has one name.

### Fixed

#### Sync

**Update every computer that syncs, and do it before you add a source on any of
them.** A computer still on 2.0.3 that gets a source the others already have can
take its favorites and history away on all of them.

- Adding a source by hand on a second computer no longer removes its favorites
  and history on the others.
- Updating one computer no longer removes settings chosen on another that was
  updated earlier.
- Opening the app on a computer where only the server had synced no longer
  replaces your profile's name and looks everywhere.
- A source you remove no longer comes back because another computer was using
  it.
- What you remove no longer comes back when the network dropped in the middle of
  a sync, and a change made offline no longer beats a later one from another
  computer.
- Trying a new sync code that does not work no longer turns off the sync you
  had.
- Favorite folders of a kind only a newer version knows are left alone.

#### The window and Settings

- Clear recent history also clears stream health and where you left your
  podcasts.
- Feedback opens at once, also with very many channels and a log file.
- No more spinning pointer on GNOME while a window with choices is being made.
- Settings: a value that arrives from another computer while Settings is open
  is shown and no longer overwritten. This includes a source's login.
- Settings: a size changed and changed back is kept, and a udpxy address or
  picon folder typed just before Close takes effect at once.
- Media keys and desktop controls: every volume and seek step counts, and the
  desktop shows the right playback speed.
- Changing language updates all the places and categories at once.
- Opening dopeIPTV twice no longer takes remote commands away from the first
  window.
- Logging out of the computer, or stopping dopeIPTV or `dopeiptv --server` from
  outside, deletes the rewind buffer's files at once instead of at the next start.
- Settings: "Posters & info" is written with one &, and a few texts point to
  the page the setting is on now.
- Screen readers hear everything a row shows, in TV mode and the command palette
  too, and the guide says when a programme is being recorded or has a reminder.
- Search: the filter buttons wrap on to a new line on a narrow window instead of
  being cut off. By Luca Merega (#82).
- Tab moves through the window in the order it reads. The guide's menu opens
  with the Menu key, and Shift+F10 does the same everywhere in the main window.
- The keyboard's place shows in every window, page and dialog, Tab follows the
  way each is read, and colored and gray text is easier to read in every theme.
- Questions about removing or deleting something answer No to Enter.
- The box's remote, teletext, the pairing window, the home server's page, the
  phone remote and the browser player work by keyboard and with a screen reader.
- Opening the page of a source with its own DNS server no longer flashes an
  empty window.
- A dropped connection is no longer offered as a crash report.
- Cancel in the activity panel always works while a job is progressing.
- Copy buttons get their own text back when pressed twice.
- Changing the theme no longer freezes the window for seconds after Settings
  has been opened and closed.
- TV mode's Library shows or hides your home server's content at once when you
  pair, unpair or change its rights.

#### Playback

- The picture is smooth without a graphics card, as in a virtual machine: the
  processor scaled it as carefully as a graphics card would and lost more than
  half the frames of a channel with 50 a second. Such a computer now scales it
  the easy way from the start. Elsewhere it is tried where frames are lost for
  a while, and kept only if it helps.
- HLS channels that stayed on "Still loading" with some versions of FFmpeg, 9.1
  among them, start again: FFmpeg asked their server for the same list
  thousands of times. This also goes for recording and casting them (#83).
- A film paused while its connection is being opened again stays paused; before,
  it could start by itself when a try failed.
- A cast is no longer cut off when another dopeIPTV window, or AirPlay on a Mac,
  starts a cast of its own.
- When the app ends because of an error while a video plays, the error is said
  instead of a crash.
- A channel from a portal that drops while the portal is briefly away now comes
  back by itself; before, it stayed blank.
- Mac, and wherever the picture is drawn on the window's own thread: the last
  picture no longer stays where the video should have turned black.
- With "Switch source if live TV stops" on, a channel that only one source has
  is reconnected as usual when its stream fails.
- TV mode: going back to the picture after a channel ended behind the menu
  opens it again.
- Your own TV channels start from a slow network disk too.
- A title sent to the TV right after another has ended is no longer skipped or
  stopped.
- Browser player: a film the computer converts slower than it arrives plays to
  its end.
- The text over the picture no longer names a programme that has ended.
- AirPlay from a Mac: a send replaced by a newer one is no longer called failed,
  and nothing of a private viewing stays on the disk after it was full.
- Two channels started at the same moment right after the app opens no longer
  leave the wrong one playing.
- With "play as you select" on, a protected channel says why it cannot play,
  and one that needs its keys waits for them.
- A recording or a cast of a channel that keeps moving between servers no
  longer stops after some hours.
- Multiview: a channel watched behind live no longer freezes after about half
  an hour.
- Multiview: a new channel in a window whose stream had ended starts playing at
  once instead of paused.
- TV channels made of your own videos no longer freeze the window when a
  network share is away.
- Test connection no longer lets another device open a channel beside it on an
  account that allows one connection: the device waits until the test has
  ended.

#### Casting and TV mode

- A search for devices no longer cuts off a cast that is just starting.
- TV mode: Channels, Movies and Series load when opened again if the source
  did not answer the first time.
- TV mode: the next episode plays on instead of stopping after a couple of
  seconds.
- TV mode: Stop and Pause on the remote control a running cast.
- Stop works while a cast is starting, and moving to another TV stops the first
  one.
- Opening the cast window and closing it again leaves the running cast alone.
- The next episode follows on the TV when you cast from the cast window, on a
  Kodi too.
- Trakt, Simkl and your media server get the right position from the TV.
- If the TV is switched off, dopeIPTV lets go of the stream after a few
  minutes, and a cast never fills the disk.
- Starting something here while a cast is still connecting no longer puts two
  streams on your account; it waits a few seconds at most for the TV.
- Cast to this computer: Stop on the phone works while the video is loading.

#### Channels and the guide

- Posters on screen come first when you scroll a long list, and show as they
  arrive.
- Holding an arrow key through the channels no longer keeps the programme guide
  waiting.
- Full screen no longer shows the name of a channel you only selected in the
  list.
- Very large film and series lists can be scrolled to the end at every poster
  size.
- Page Down moves one page in the poster lists, and the arrow keys go the right
  way in right-to-left languages.
- A film whose name is only a number no longer breaks the filter and A–Z
  sorting.
- Jumping to what plays works on a slow provider even right after another jump.
- With several sources, watched marks and Watch later no longer mix up titles
  that happen to share a number.
- A title you take off your Trakt or Simkl list is no longer put back there.
- Posters you matched by hand are kept, however much you browse.
- A cast member TMDB does not know is said so every time, not just the first.
- Recently added no longer shows locked titles after Lock now, and Refresh
  updates it.
- Watch later no longer shows titles of a category locked with the parental
  lock, neither on Home nor in its count.
- Long Trakt lists are read to the end, and one odd entry from Trakt or Simkl
  no longer stops the sync of what you have watched.
- A title from another source can be taken off the Watched list again, and
  marking one from Home no longer marks a different film.
- What you marked as watched before the update stays marked, and Watch later
  keeps the order you gave it.
- A programme that has ended is no longer shown as on now beside the video, and
  the next one appears as it begins.
- A source at an address under dopeiptv.org, as the demo provider's, loads and
  can be tested again; the app refused to send it its own login.
- M3U: a channel whose name holds an unusual control character gets its own
  address again, and no false channel beside it.
- HDHomeRun: no more missing hours in the guide.
- Several guide addresses: one broken guide, or one in an older text format,
  no longer empties the whole guide.
- A guide that could not be loaded at the start is tried again by itself.
- Guides without end times are shown.
- Schedules Direct keeps updating for sources without a guide of their own,
  and leaves no gaps while it prepares new days.
- Movies and Series open with fewer downloads from your provider.
- Playlist channels that say they have no archive are no longer offered one.
- Boxes and media servers: hiding "All channels" no longer hides every
  channel, and locked groups stay locked in All.
- Enigma2: no long wait for the guide when the box is off, and large channel
  lists load faster.
- The guide marks scheduled recordings for every kind of source.
- Films with a year in their title, such as "Blade Runner 2049" and "1917", get
  the right poster and are matched correctly in Trakt, Simkl and Watch
  together.

#### Recordings and downloads

- A download steps aside at once when you start something of your own while a
  device watches through server mode.
- A recording started with "Record now – until stopped" that was still waiting
  when dopeIPTV closed no longer starts by itself later.
- Stop recording now also saves the recording as MP4 and runs what you chose
  to happen after a recording.
- Deleting all recordings no longer takes the one being recorded, and it can't
  be renamed or moved until it is done.
- A recording keeps your place when it is renamed, moved or saved as MP4, and
  an MP4 keeps its Watched mark.
- Changing a recording's times in the hour the clocks go back no longer moves
  its start.
- The server keeps recording when a channel's name holds a broken character.
- Downloads in progress no longer show titles a kids profile or the parental
  lock hides.

#### Music, podcasts and local files

- Music: a song that is in the queue twice no longer makes the queue start
  over.
- Local files: the next episode plays after an episode, even if you listened
  to an album before.
- Music: Cancel in "Play both at the same time?" leaves the queue as it was.
- Music: artists and albums named only with signs, such as ¥$ or ÷, are shown
  on their own and can be searched for.
- Music: songs with several artists show them apart, and more M4A, Ogg and
  Opus files show their title, artist and cover.
- Music: Clear queue also works for music playing beside a video, and pressing
  Stop on the video no longer moves you to another page.
- Music: much faster with very large libraries.
- Local files: films with a year in their title, such as Blade Runner 2049,
  get the right name and poster.
- Podcasts: long feeds show their newest episodes, and episodes with spaces in
  their file name are no longer missing.
- Music beside a video keeps playing when you cast the video or send it to
  multiview.
- The next episode starts by itself again while music plays beside.
- Music beside a video follows your sound output, night mode and equaliser.
- A muted song waits, paused, when you start a video over it.
- A song or station started in private viewing stays private when it comes back
  after a video.
- Play after Stop goes on from the right place when a home server song is in
  the queue twice.

#### The home server

- Paired devices get posters and logos also when the source's user name or
  password happens to be a word in its own address.
- A poster or a logo that could not be fetched because the provider was busy for
  a moment is asked for again, instead of being away for an hour on paired devices.
- Turning server mode off and on again no longer freezes the window for a few
  seconds or says its own port is taken.
- Stopping what plays on the server computer and then quickly playing something
  else no longer leaves the window unable to follow the server until Stop is
  pressed.
- After pairing with another home server, its films and videos show up in Local
  files right away.
- The server says so when WireGuard's port is taken, instead of using another
  one that nobody was told of.
- Home server: pairing with another server no longer reads the previous
  server's connection counts for a few minutes.
- Home server: a paired app is no longer told that a channel is "the server's
  own" while the server computer watches it privately.
- Home server: a device that is removed stops reading a recording or a song at
  once, not at the file's end.
- Home server: replacing a device's token also ends what that device was
  playing from the shared folders.
- Home server: a conversion for a device that stopped watching is always
  cleaned up.
- A download no longer runs beside a channel that another device watches
  through this computer's server when the account allows only one connection.
  It waits, and goes on by itself afterwards.
- Web player: a film or channel no longer starts with a piece missing, or fails
  to start, when the provider sends faster than the server gets going.
- If the server was stopped while you watched through it and the channel played
  on this computer instead, the server learns of that when it is back.
- A channel goes on from this computer also when the server ends more than a
  minute into it.
- Away from home, another device on the network is no longer mistaken for a
  server that has been stopped.
- A cast that is starting is counted, so another device is not given the
  connection the TV is about to use.

#### Network and updates

- Mac: an update you leave for later is now installed when you quit, however
  long the app has been running.
- Sync, feedback and Watch together work again when a source's user name is
  "dopeiptv".
- The home server, its DLNA sharing and Cast to this computer are found again
  after a network cable or dock is unplugged and put back.
- An IPTV app that loads many pictures right after the server starts is no
  longer locked out.
- Adding or removing a WireGuard device no longer interrupts the others.
- A broken or hostile channel logo can no longer hold up the loading of other
  pictures.
- Sync, updates and feedback also work when a source's user name happens to be
  a word in dopeiptv.org's addresses.

## [2.0.3]

### Added

- **Playing on another device?** When the stream keeps being cut off or refused because your account seems to be in use somewhere else, the app says so over the picture - for channels, films and series, in TV mode too - with **Continue here** and **Stop here**. A calm strip while the picture runs, a card when there is none. It never opens a stream of its own to find out.
- **Radio beside television, films and series:** start a station while a video plays, or a video while the radio plays, and both go on - as music already could. Under the video you see the station and what it says is on, with pause, volume and stop of its own.
- **Both, or only one?** The app asks when you start music or radio over a video, or the other way round, and can remember your answer. Change it under Settings → Picture & sound → Music.
- **Optional tools for each profile** (Settings → Appearance → Tools), so the app stays as simple as you want it: **Sport** (follow a team or a league in the guide, be reminded or record, hide the results), **Review channels** (duplicates gathered on one row, channels without a guide), **smart folders** for films and series, **Picks for me** worked out on this computer alone, and **My TV channels** - a channel of your own made of your videos and recordings, shared through the home server if you like.
- **Find a programme in the guide** by typing its name, and **Only channels with a guide** to hide the rest.
- **A guide file on this computer** (.xml or .gz) in place of a web address (#80).
- **Recording conflicts:** find another showing, or let the app move a recording by itself to a repeat, another source or catch-up.
- **Multiview in step:** line up the windows by hand or keep them in sync, from what each has in its buffer.
- **A second subtitle language** for films and episodes.
- **A portal address pasted with its MAC**, or a whole playlist link, fills in the form by itself (#79).

### Changed

- **Settings** are easier to read: long explanations show their first sentence with **More**, long pages are arranged by task, and one switch on Playback chooses another source when a live channel is cut off. What you had turned on stays on.
- Without a reachable home server a channel starts straight from your provider, with no wait.
- Everything in the window follows a new theme at once - the channel's card, its programmes and a film's page under the video kept the old one's colours -, and a see-through channel logo shows in macOS' Now Playing.
- **The volume is easier to set** (#81): the slider beside the picture is wider, the mouse wheel over it moves one step at a time, and the level is said while you change it.
- **Music and the radio keep a volume of their own** and never change television's, and the volume is set the same way everywhere: in the player, under the video, in full screen's menu and while casting.
- **A radio station remembers its volume**, as a channel does: turn the radio down just after switching to it and your channels stay where they were (#81).

### Fixed

- **One reason the picture could freeze in full screen on Linux with Wayland is gone.** It came with 2.0.1; the picture is drawn as in 2.0.0 again, and a test on a real compositor now plays in full screen before every release. If it still freezes, update your system and restart the computer - the graphics driver and the desktop can cause it too.
- A film, an episode or the archive whose connection drops goes on from where it was. A live channel that played is tried again for as long as you leave it on, and a multiview window whose stream drops opens its channel again by itself.
- A recording its provider refuses or drops is tried again until its end, one that is the first thing the app does no longer loses its first try, and turning automatic reconnect off no longer ends a recording.
- **Many devices, or one long channel list, no longer bring the home server to a standstill:** the list of logos was made again over and over while a phone showed the channels, and changing channel through the server took seconds or never came. Changing channel twice in quick succession no longer leaves a read waiting without a picture.
- **The home server works wherever its window is** on Linux with Wayland: with the window behind another one the whole app slowed down, and a channel changed from a phone came late or not at all.
- **The channel you pick last on a phone is the one that plays**, however fast you change and even when the phone goes from 5G to Wi-Fi in the middle: an earlier pick no longer holds the account's connection.
- **A film or an episode started on the home server comes up quickly on the phone that follows it:** the phone was told of it before the place it starts at had been read, and could wait half a minute for a part that never came.
- **Radio stations with an older kind of server, and sources with some logins or a proxy, play again** with the newest mpv and FFmpeg.
- The home server keeps to one connection in every case found, a paired computer finds a server that moved to another address at home, and a pairing that no longer holds says so.
- **Subtitles made from a file's own sound** are offered in the Windows packages and in Linux' for ARM too: the program that makes them was missing there.
- Search: a channel, a film or a series picked while the guide was still being read opens at the first press, and the row you picked stays picked.
- Closing Settings, refreshing a source or choosing a guide channel never starts the selected channel in place of what plays.
- An empty answer from a provider no longer wipes a good channel list, and an M3U playlist is downloaded once at start, not twice.
- Casting: something played here waits until the TV has let go of the stream, and stopping with the TV's own remote ends the cast instead of starting the next episode.
- A live HLS playlist sent under another name opens as HLS, and the log says what the player said when a stream never starts (#78).
- Test connection checks certificates the way the rest of the app does.
- The tabs on the Settings pages are no longer cut off at the bottom.

## [2.0.2]

### Added

- Rate dopeIPTV (Help menu): one to five stars, optional words and a name,
  sent to dopeiptv.org's `/reviews/send` with nothing that says who sends
  it, shown on the site only once the owner approved it. Asked once a few
  minutes into this version (a new install after two days), once more a
  month later if left unanswered, then never (`core/review.py`,
  `core/review_ask.py`, `ui/review_dialog.py`, `ui/mw_review.py`).
  Each review carries a little work - a number that, hashed with it,
  begins with 18 zero bits, found in under a second - so a robot pays
  for every one; the site refuses one without it or with one used before.
- The download queue's order: Download next, Move up and Move down on a
  waiting download; the running one is never interrupted.

### Fixed

- The home server's pill names its stream while a parental PIN's lock is
  shut (its name alone, the title and menu once the lock is open) and
  after a channel slow to start (its first moments again from the first
  picture).
- The home server's idle card shows the channel's logo, not its initials.
- A stream whose server answers 403 to dopeIPTV's user agent but plays for
  VLC (#77): asked once more as VLC, and once let in, that server gets
  VLC's for the rest of the run - the player, the rewind buffer,
  recordings, downloads and the home server - and what failed starts
  again by itself (`core/agent_fallback.py`). Your own user agent and a
  playlist's still win.

## [2.0.1]

### Fixed

- The desktop follows a joined provider film or episode when the server
  switches titles and keeps a separate resume point for a matching source.
  The shared player reads its loopback relay directly even with a proxy.
- The window's live status remains available while the player is covered.
  Approving a local browser session no longer activates Settings as its parent.
- Music starts songs from the beginning and hands the actual playing file
  to the cast dialog. Returning to Now playing closes unrelated details.
- Zapping from a paired device: a channel that is down on the server never
  ends it (the next is tried, `DOWN_RETRY_S`), the server's window is left
  where it is (`in_place`), and on GNOME's Wayland a window covered by
  another program is not drawn into while the compositor holds its frames
  (`media/video_thread.py`: `SLOW_SWAP_S`, `HOLD_S`) - its thread stalled
  and the zap answered late.
- A seek in a film or an episode through the home server no longer stalls
  (the server's read plays on; the client's user agent sent), and a film
  opened at its resume point says so, so a device joining starts there.
- A film that played to its end is no longer what the server plays; Stop
  from a paired computer takes the Stop button's path; a viewer the window
  took the account from is stopped and told, never retried; rights changed
  on the server reach a paired computer without pairing again
  (`docs/design/server-api.md` 9.4).
- Record on the server for a playlist added on each computer by itself:
  the source matched by its account.
- Now playing lands on what plays (an episode in Series, a song in its
  album, never the Queue); Music's lists keep their place going back, the
  server's too; Left and Right move between posters while a film plays.
- Settings never scroll sideways; the downloaded speech model is said as
  downloaded; the resume question has Cancel everywhere it is asked.
- The independent review of 2.0.1 (`docs/SECURITY_REVIEWS.md`): a count of
  the account's connections that cannot be read counts as full for a
  download; Local files' album covers through the music player's own
  search, never a lone folder name.

### Added

- See active clients and media traffic since startup on the server page.
  Set separate limits for local file conversions and remuxes.
- Join a compatible provider film or episode in its shared buffer. A paired
  client can also read library posters from the server.
- Music has per-profile playlists, sort options and a scrollable upcoming
  queue. Opt in to music on the paired server for direct files, AAC HLS,
  local covers and shared playlist edits (server API section 20).
- Your files on the home server keep where each file got to for the
  profile a device watches as - the app's own Local files point, so a film
  paused on the TV goes on from there on the computer and the other way
  round (`docs/design/server-api.md` 19.5): `resume` in a file's details, a
  series' episodes and a new play, `PUT library/play/<play>/position`,
  `GET` / `DELETE library/continue`, `library_resume` in `info`.
- Your files carry their text subtitles to a device (`docs/design/
  server-api.md` 19.6): the subtitle files beside a video (SRT, WebVTT,
  ASS, by their names' language and kind, a release's `Subs` folder) -
  each whole as WebVTT for a file played as it is -, and in HLS also the
  text tracks inside the file, read by an ffmpeg of their own beside the
  one making HLS: a master playlist names each track, one WebVTT segment
  for each of the picture's. A play with the picture copied says where it
  really begins (the key frame before the moment asked) as its `start`.
  `library_subtitles` in `info`.
- The web player (`docs/design/server-api.md` 22): `/web/` on server
  mode's port for browsers at home and through WireGuard, paired with a
  code or allowed when they ask (22.2, `dopeiptvctl web`); a browser on a
  network the server does not let in told which to add. What the server
  plays and what the account's one connection can open now
  (`services/web_live.py`, `GET /web/api/live`, 22.8): Watch along and
  Follow the server join the window's own read (`follow` "host"), never a
  connection; the channels it cannot open dimmed. A shared file's and a
  recording's subtitles in a CC menu, their cues at `sN.json` (22.9).
- Record now on the paired server, this computer or both (the record
  menu's *Record on*); a channel, film or episode watched through the
  server cast on its one connection.
- Paired devices seen and removed on the server computer itself; the
  control right changed per device after pairing; other networks at home
  (VLANs) under Settings > Home server with Nerd on or off; the server's
  own name; Wake-on-LAN from a paired computer at home alone
  (`a38e6477`: never on another network with the same addresses).
- The server's music, recordings and files as libraries of their own in
  Music, Recordings and Local files, apart from this computer's; who this
  computer is on the server (its playlists and stars); a file of the
  server's library downloaded here.
- The server answers OpenSubsonic's API under `/rest/` with a key per app,
  serves the shared folders as a UPnP MediaServer (off by default, with
  posters and covers), and joins a source's multicast channels itself
  (`core/multicast.py`) for the devices at home.
- Music beside a video (#93): a song plays on in a strip while a video
  plays, marked in Music, told to ListenBrainz, the player handed back as
  the video goes.
- ListenBrainz (Settings > Integrations, off until turned on, a profile's
  own); subtitles made from a file's own sound with whisper.cpp
  (whisper-cli built from a pinned release, the model hashed before every
  use); cast to this computer as a UPnP renderer (Settings > Casting, off
  by default, asked per device); a DVB tuner stick as a source (Linux,
  dvbv5-scan and dvbv5-zap); a network share the system mounted added to
  Local files with a click.
- TV mode: a Library tab (this computer's and the server's), what the
  server plays on Home, and a source chosen from Options (#76).
- WireGuard in the server in the Flatpak, `dopeiptv-wg` built from source.
- Crash reports name the graphics driver and what played, in technical
  words.

### Changed

- Settings name no other IPTV apps; Watch together's strip has the music
  strip's calm look.
- Newer parts in every package: Windows' mpv and FFmpeg from
  mpv-winbuild's 1 December build and the Vulkan loader 1.4.369; Qt
  6.12.1 and the Python packages' newest releases (the same in the
  Flatpak); Kerberos 1.22.4 in the Flatpak; WireGuard in the server with
  Go's newest crypto, net and sys modules. Each is the newest release at
  least two weeks old; the build actions moved the same way.

## [2.0.0]

### Added

- The home server, out of Nerd: Settings > Home server > This computer as
  the server (`services/home_server.py`; the switch moved from Nerd >
  Remote and automation, its finer settings stay there). The page starts
  with two ways in - make this computer the server, or use a server you
  already have -; once it serves, its head says how it stands (on, who
  watches and the account's connections; starting; could not start) and
  Connect a device offers three tiles, each a window of its own: the
  dopeIPTV app (a pairing code with its QR, ended as the window closes),
  other IPTV apps (a login shown once, the Xtream output turned on with
  it) and Plex / Jellyfin / Emby (what to type, the token never on
  screen). Away from home under it, the rest folded under More settings
  (`ui/home_tiles.py`, `ui/home_connect.py`).
- The server's API on port 3676, https only, for paired apps
  (`docs/design/server-api.md`): the server's identity (an id, a P-256 key
  and its certificate, pinned by the devices), pairing by a one-time code
  or its QR code, a token per device (256 bits, kept as its hash, revoked
  alone) with scopes - watch, record, control, admin; a kids device
  belongs to a kids profile and takes its allowed list. Info, devices,
  status, channels, the guide in half days (gzip, now and next), logos
  with ETags, recordings, scheduled jobs and series rules, films and
  series with their details and pictures, resume points per viewer
  (`/viewers`, `/viewer`, `/continue`), the window's own channel
  (`/host`, host/play, host/stop), the server's settings and the sync
  join, Server-Sent Events (`/api/v1/events`) and `/metrics`.
  `dopeiptvctl` drives it from the server's own computer; the server is
  found by name (DNS-SD over mDNS, this computer's home networks alone)
  and by a UDP 3676 broadcast answered only to home addresses.
- Watching through the server: sessions on the channel the server
  already streams, so devices on one channel share its one connection;
  plain MPEG-TS over the pinned TLS with the device's token or the
  session's own key; direct holds for what is no session; a session goes
  on where it left off after a drop; private sessions kept in memory.
- An Xtream-compatible output on 3675 for other IPTV
  players: a login per player (its name and a short password,
  `dopeiptvctl xtream new`, or made on the page), live channels, and now
  films and series - their lists, details, posters and playing - and the
  folders Your files shares, each folder its categories under My files
  at the top of the list,
  played from the folder itself (`services/server_xtream_lib.py`).
- The desktop app as the remote of a paired server: Settings > Home
  server pairs (Find, address, code), records on the server, watches its
  live channels through its sessions (`ui/mw_home_watch.py`), plays the
  folders it shares (a row *On <server>* in Local files), and as admin
  revokes devices and changes the server's settings
  (`ui/mw_home_admin.py`, `core/server_admin.py`).
- Your files on the server (`docs/design/server-api.md` 19): folders
  shared with the paired devices, sorted as Local files sorts them, *Also
  for kids* per folder, HLS made by the app's own ffmpeg for a device
  that needs it; `dopeiptv --server --library DIR` for one run.
- Reach from away (way A of `docs/design/remote-access.md`): the API alone
  answers paired devices from the internet, only under a device's hidden
  name in the TLS handshake; the router asked by PCP, NAT-PMP or UPnP to
  forward the port (`--router`); dopeiptv.org's meeting point keeps each
  device's addresses sealed for that device (`/meet/`); the desktop app
  reaches its paired server from away the same way; `--remote` for one run.
- WireGuard in the server (way B): `dopeiptv-wg` (wireguard-go with its
  user-space network stack, built by release.yml and bundled beside
  ffmpeg - not yet in the Flatpak), devices added as a QR code or a file
  shown once, the tunnel reaching the API and port 3675 alone, the
  router asked to let its UDP port in. Watch on your phone away from home
  (`services/away_guide.py`, `ui/away_guide.py`): one question turns on
  what is needed and says whether a phone outside reaches this computer.
- The server starts with the computer (a systemd user unit on Linux, a
  LaunchAgent on macOS, the Run key on Windows, the XDG Background portal
  in the Flatpak), a throwaway demo server (`--server --demo`), the
  server's page opened by a one-time link, `--pair`, `--restore`,
  `--sync-review`, `--other-networks` and `--api-port` for a run without a
  window, and a Docker image of the official .deb
  (`ghcr.io/slimture/dopeiptv`, `docs/DOCKER.md`).
- Music, a place of its own (`ui/mw_music.py`, `ui/music_place.py`,
  `core/music.py`): albums, artists, songs and the queue from the Local
  files folders' tags (`core/audiotags.py`: FLAC, MP3, MP4/M4A, Ogg Vorbis
  and Opus), gapless (`media/gapless.py`), ReplayGain
  (`music_replaygain`); Now playing in the picture's place for whatever is
  only sound (`media/now_playing.py`, `ui/mw_now_playing.py`), with lyrics
  from an .lrc file or the tags (`core/lyrics.py`, `music_cover`); the old
  queue window replaced by Music's Queue.
- Podcasts under Radio: Apple's directory and any RSS feed, read as
  hostile XML, on the phone remote too; a radio station casts.
- The player: playback speed, chapters, Skip intro / recap / credits from
  Jellyfin's media segments, Plex's markers or a file's chapters, pictures
  on the timeline (Jellyfin's trickplay, Plex's previews, a recording's
  or a file's own frames), Save a picture (`S`), Save the last 30 seconds
  (`C`), sound output, each channel's volume kept by itself,
  deinterlacing (Off, Automatic, Always), and in Nerd the refresh rate
  following the video, an A-B loop and frame steps; hardware decoding
  falls back to the processor after three failed frames.
- The guide: categories and episodes read from XMLTV
  (`providers/epg_meta.py`, index version 6), colours by genre, a Sport
  view, Schedules Direct with the person's own account, Match channels to
  the guide for everyone.
- Recordings: a priority per series rule and scheduled job, a rule's
  retention (the latest N or N days), Only new episodes, wake the
  computer for the next recording, comskip's advert breaks with Skip ad,
  a recording cut off by a crash carried on at the next start.
- Multiview: one big and three or five small, saved sets.
- Local files: NFO files first for titles, plots and posters.
- A film's or a series' trailer (TMDB's YouTube key, through yt-dlp) in
  the detail form's More menu.
- Nerd: films and series exported as `.strm` files for Jellyfin, Emby and
  Kodi, served by the server on `/vod/` with a key of their own.
- `docs/SYNC_PROTOCOL.md`: sync's protocol written down with test vectors.

### Changed

- Every page of the middle pane takes the places' one inset
  (`media_cards.PlacePage.MARGIN_X`): the list page's body, TV's header,
  the Guide page (which gives it up only on a pane too narrow for its
  bar) and the Search page.
- Home's favourite folders: sorted by name again, channels as TV's square
  tiles, the column under the video following the pick (#75).
- A provider's own refusal (HTTP 455, 458, 512 and the like) ends the
  reconnect at once and is said as such.
- An address opened by hand that does not load is tried through yt-dlp;
  a web page through yt-dlp plays its picture and sound apart, best
  quality first, in the player and multiview.
- Music never shows the "Next episode" card near a song's end, and full
  screen's menu calls its next a song (`player_overlays._update_nextup`).
- A Settings page keeps no room for a section that is hidden as things
  stand (`SettingsCard.gap`).

### Security

- The bridge reads every request on a kept connection, what an alias's
  playlist names in full, a DASH manifest's absolute addresses, and a
  pinned certificate on the connection the stream comes over - behind the
  person's proxy too.
- Plain http: a login said for every source; Jellyfin and Emby asked over
  https first; Plex's plain http to a plex.direct name from the internet
  refused.
- Backups without logins keep no login in any address and put a login
  back only into the same account; a playlist file's network share only
  on a host at home; the cache's lists this user's alone.
- A kids profile asked before any external player or web page; a second
  start hands its command only to this user's own copy; webhooks follow
  no redirect; the phone remote names nothing that plays privately.
- Every review round of this release in `docs/SECURITY_REVIEWS.md`.

## [1.7.3]

### Added

- Show flags in the categories (Settings › Appearance › Lists, on as
  before): turned off, no flag stands before a category named after a
  country, in the category column, TV's header or the channel card, and
  each is named exactly as the provider writes it. Radio's countries keep
  their flags.
- Sort categories by (Settings › Appearance › Lists, and the category
  column's right-click menu): a playlist's categories in the provider's
  order, A to Z or Z to A by the name they are shown with. "Sort lists by"
  orders only the list in the middle, so a long list of groups in a
  random order had no way to be sorted (#72). The app's own rows stay on
  top and Uncategorized last; TV mode and the phone remote follow it.
- A source you add starts with no favourites of its own; when another of
  your sources has favourite channels, dopeIPTV now offers them once, a
  little after the new source's first login: "Nordic has 31 of your 34
  favorite channels from Pirat. Copy them, in the same folders?". Copy
  files the matching channels - found by their guide id, else their name -
  into the same folders, with each folder's icon, colour and lock. Only
  channels the new source's lists show are copied, nothing is asked of the
  provider for it, and you are never asked twice for one source; never in
  a kids profile or the demo.
- Windows ships its own ffmpeg (FFmpeg 9.1, pinned by its checksum), as
  the other builds do: recordings saved as MP4, ClearKey channels that
  rewind, record and cast, a Chromecast's conversions - before, those
  waited for an ffmpeg you installed yourself. Windows on ARM runs the
  same program.

- Favorites you arrange yourself. Each folder can have an icon - one of
  twenty drawn ones, or an emoji - and a color, set with its name and
  lock in one Edit folder… window. The folders keep the order you give
  them, dragged on Home or with Move up and Move down, and that order is
  the same in every list. TV, Movies and Series show ★ Favorites at the
  top of the categories with the folders under it - a right click on a
  folder there is its own menu, with Edit folder…, and "+ New folder…"
  ends the list of folders. The arrow at the end of ★ Favorites folds the
  folders away when the list grows long (Left and Right on it too) -
  folded, the row says how many folders it holds; each place remembers
  its own. A Favorites row over the list can be turned
  on too (Settings › Appearance › What the places show; off at first,
  since the categories have them). While a folder is shown, a pen in the
  header (and Edit folder… on Home's folder) opens the same window. A
  favourite in a folder with an icon shows that icon, in the folder's
  color, where the lists showed a star - on the phone remote too. Home's
  folders can be a grid or a list, the posters at the size Movies and
  Series use. TV mode and the phone remote list the channel folders with
  their icons and colors.
- Playlists made for Kodi, VLC and other players are read more
  fully. A channel's own headers (#EXTVLCOPT, #KODIPROP, #EXTHTTP, Kodi's
  address|headers) are sent with that channel wherever it is opened; your
  own Nerd headers still win. tvg-chno numbers the channels, #EXTGRP and
  tvg-shift are read, and every guide the playlist names is used. Channels
  with ClearKey keys - given in the playlist or asked of a key server as
  the channel starts - play and record; the keys are kept in memory only.
- Encrypted (ClearKey) channels rewind and cast. With ffmpeg 5 or later
  the app decrypts such a channel itself into the rewind buffer - its
  address and keys handed to ffmpeg privately, never in its command line,
  on the one connection - so it can be wound back, recorded from the
  buffer and cast to a Chromecast once it plays here. Only one picture
  quality is fetched (the one the player would choose); before, a DASH
  channel's every quality was downloaded at once while recording. An HLS
  channel with its keys given apart from the playlist now plays and
  records too.
  A channel only Widevine, PlayReady, FairPlay or WisePlay can open is
  shown with a lock, or hidden (Settings › Appearance), and never opened.
- On a full account a scheduled recording wins after 30 seconds (#52,
  part 3, by Luca Merega). When every connection to the account is in use
  and what plays here holds the one the recording needs, the app asks:
  Record now or Keep watching. With no answer in 30 seconds what plays
  stops as Stop stops it and the recording takes the connection it let
  go - never one more. Keep watching skips the recording and its row says
  why. TV mode asks in its own large question and the phone remote can
  answer too. Every other case waits as before, with Record anyway.
- Close and keep recording (standby), and Power off when the recordings
  are done (#52, part 4, by Luca Merega). File › Close and keep recording
  closes the window and starts dopeIPTV's server in the background in its
  place, so what is scheduled is still recorded. It listens on this
  computer alone unless server mode is on, and ends by itself once the
  window is opened again and it records nothing. Closing the window while
  something records offers it too, where it can carry on everything at
  stake. File › Power off when the recordings are done turns the computer
  off once every recording listed then has ended and nothing plays, after
  a 60-second notice with Cancel. It is a choice for this run only, never
  kept, never for a kids profile, and neither is offered in the Flatpak.
  On macOS, macOS asks whether dopeIPTV may control System Events as you
  choose it.

- Add another computer (Settings › Sync, while sync is on): a short code
  of ten characters, shown as two groups of five, to type on the next
  computer in place of the 52-character sync code - under Join with a
  code… or in the first-run guide's Bring step. It works once, for ten
  minutes; the window counts down and says when the other computer has
  taken it, and closed before, the code is taken back. The short code
  never leaves the computer: stretched (PBKDF2, 600 000 rounds) and split
  by HKDF, it gives the key that seals the sync code (ChaCha20-Poly1305)
  and where dopeiptv.org keeps that sealed package - in its memory alone,
  given once, gone after ten minutes. While it waits, the sync code in it
  is guarded by the short code and the stretching rather than its own
  256 bits (docs/SECURITY.md).

### Changed

- Popular right now names the category it shows: "Popular right now in
  Drama" in a category, the plain heading on All. Movies now shows a
  category's own popular films there, as Series already did - before it
  showed the whole source's under any category.
- Flatpak: the freedesktop 26.08 runtime. Its FFmpeg 8.1 opens a ClearKey
  channel that needs several keys (25.08's FFmpeg 7.1 took one), on
  Python 3.14, with Kerberos 1.22.3 and the same Python packages as the
  other builds (PyQt6 6.12).
- The tip heart's right-click menu hides it for two months, not three,
  and "I've left a tip" puts it away for six months, not a year. A heart
  already put away keeps the end it was given.
- Local files' folders are listed A-Z, the folders you added and the
  shares and discs the system mounts together, with Add folder last
  (#71). They were in the order they were added. The phone remote and
  Settings › Local files list them the same way.
- The categories of TV, Movies and Series line up. Every row's words
  begin on one line, with an icon's place before them - empty where a row
  has none - and the app's own rows have drawn icons instead of emoji:
  layers for Every source, a sparkle for Recently added, a play mark for
  Continue watching, a bell for Following and a gold star for Favorites,
  readable on light themes too. A folder's icon stands right under
  Favorites' words. The order is All, Every source, Continue watching,
  Recently added, Following, then ★ Favorites and its folders, and a thin
  line sets them apart from the provider's categories.

### Fixed

- Record now on a channel that is not on screen, while a recording
  already holds the account's one connection, said "Recording …" although
  the new recording was waiting for a free connection - as it should: its
  own note says it waits, with Record anyway. Now only that note is said,
  and "Recording …" only once a recording really started. And since you
  just asked for it, that note is a card you see at once - "“Film” is
  waiting …" with Record anyway - gone once it records or ends, instead of
  a count on the bell; a scheduled recording that comes due keeps the
  bell's message (#73, by Luca Merega).
- A ClearKey stream that is a finished file - a clip, a film - plays
  straight from its server with its keys: it seeks and shows its length.
  It went through the rewind buffer as a channel does, and when the clip
  ended the app opened it again from the start and the picture stood
  still. The stream's manifest says which it is, read once before it
  plays (a channel whose keys come from a key server has it read anyway).
- A ClearKey key that does not fit - the right key id, the wrong key -
  no longer plays as a mess of blocks: the picture's and sound's decoders
  say so for nearly every frame, and the app stops the stream after a
  few seconds and says the channel's keys don't fit its stream.
- A series' page no longer says "No episodes yet" for ten minutes after a
  provider's server answered with something else - an error, or the
  account's details, as some do while they are busy. Such an answer is
  the page's error with Try again, and is never kept: the next look asks
  again (so did Refresh playlist, the one way out before). The column
  under the video keeps no empty answer either, and the log names what
  the server sent instead of a list (its field names, never a value).
- DASH channels (.mpd) play on Apple Silicon Macs. That build took its
  ffmpeg and player from Homebrew, whose FFmpeg has no DASH reader, so no
  .mpd channel played there - ClearKey's included - and the app said only
  "unsupported format". It is built like the Intel Mac now, with
  conda-forge's FFmpeg, and runs on macOS 14 again. Every build now checks
  that its player and ffmpeg read DASH, HLS, MP4 and MPEG-TS, and stops if
  one does not; a player without a DASH reader says so in plain words.
- Two channels of one playlist at the same address with other ClearKey
  keys no longer take each other's keys, and the keys a key server gives
  belong to that server. When ffmpeg cannot read an encrypted channel, the
  log says what ffmpeg said, and an ffmpeg without the stream's reader is
  not tried at all.

- Local files shows the covers of a big folder quickly (#67; thanks to
  donchi40). Folders view read every subfolder again for its picture each
  time a folder was opened - with 2,500 to 3,000 film folders on a share
  that was 5 to 12 seconds of nothing, then every cover at once, again on
  every visit. Now what each folder has is remembered, also between
  starts, so going back to a folder shows its covers at once; it is looked
  at again in the background once a run, and at once with Rescan. What is
  not known yet is read six folders at a time and shown as it is found,
  from the top of the list. A folder with a video in it is no longer
  searched as a music album, which cost a round trip per file and a read
  of every subfolder. And a cover on a share is read once and kept as a
  small copy, so scrolling back and the next start do not read it whole
  off the share again; a cover replaced since is copied anew.
- A recording of an adaptive (HLS or DASH) channel over its own
  connection, and server mode's copy of one, fetch one picture quality -
  the best - and nothing more. An HLS channel whose qualities each carry
  their own sound was fetched twice over for a recording (the best
  picture's quality and the first sound's), and server mode fetched every
  quality and copied each picture into what it served. A plain TS channel
  comes as quickly as before.
- Home's categories lead into Home. A folder, Channels or All picked on
  the left on Home showed the old list in Home's place, and the overview
  came back only by picking Home again. Now All opens the overview,
  Channels, Movies or Series your favourites of that kind on the Favorite
  folders tab, and a folder that folder - with its folder tiles and New
  folder above it. What you pick on the page is lit on the left too. A
  locked folder opened with the PIN is the one shown, here and in TV,
  Movies and Series.
- A category's list that was slow to come no longer replaces the list of
  a category picked after it - picking ★ Favorites right after All could
  show All's channels under ★ Favorites.
- Local files on Windows show the pictures on a drive letter (#67). A
  cover beside a film or a show on `M:\` or `T:\` - `poster.jpg`,
  `folder.jpg` and the rest -, an album's art and a frame from a video
  were taken for a web address and never read; only a share written as
  `//host/...` worked. A drive's path and a `\\host\share` path are
  files there now, read from Local files' folders alone, as before.
- The player's channel and episode arrows are skip arrows (⏮ ⏭), so
  the next one no longer looks like Play beside it (#66). The separate
  next-episode button is gone: ▶ already goes to the next episode, or to
  the next queued file, and the two showed as one arrow twice. Full
  screen's menu and the "Next episode" card near the end stay.
- Local files no longer gives TV shows and films music album covers
  (#67). A folder with no music in it was looked up on the iTunes search
  by its name ("Season 1", "30 Rock (2006)"), and the first album that
  matched became every episode's picture, ahead of its poster or a frame.
  Only music is looked up now: an album, a music file's folder, a folder
  a track is found in (an album in disc folders too), never a video or a
  folder of videos. So no show's or film's folder name goes to Apple
  either: the transparency page said music alone, and now that holds. A
  library kept on disk with such a cover on a film loses it at the next
  start. A show's theme tune (`theme.mp3`) and the `tvshow.nfo` or
  `movie.nfo` that media managers put in a folder make it a video's folder
  too, so a show's folder is not taken for an album either.
- Episodes in Local files' Folders view are named by their show, season,
  number and title ("30 Rock · S1 E1 · Pilot"). A file name with a year
  before its episode tag was cut at the year, so every episode read
  "30 Rock (2006)" (#67). An episode is no longer looked up on TMDB or
  scrobbled as a film under its show's name: it gets a frame of its own,
  and the column under the video shows its show's details.
- Local files shows the pictures that are already beside your videos
  before it asks anyone (#67). Sonarr, Radarr, Kodi, Plex and Jellyfin
  leave a `poster.jpg` or `folder.jpg` in a show's or a film's folder, a
  season's poster in the show's folder (`season01-poster.jpg`), and a
  `-thumb.jpg` beside each episode. Only `folder.jpg` and `cover.jpg`
  were read, so a library Sonarr had named Kodi's way showed letters, or
  a film's poster TMDB had guessed for a show's folder ("Ben 10 (2016)"
  as a 2009 film). Now a folder shows its own poster, a season folder its
  season's (else the show's), an episode its thumb instead of a frame
  grabbed from the video, and a film alone in its folder that folder's
  poster, in the Folders view and the library alike, with nothing sent
  anywhere. What has no picture of its own is asked of TMDB as before,
  but better: a show's folder as a show, its year used to choose among
  the hits rather than as a search word, and no poster rather than one of
  another year's title. A title TMDB did not know is asked again after a
  month instead of never. The posters TMDB gave before are asked for
  again once. Nothing is asked while offline, nor about a title playing
  privately.
- On some Windows computers the right-click menu and the tooltips did
  not show over the picture in full screen (#68). With the picture drawn
  on its own thread, the graphics driver showed the picture straight on
  the screen, as games in exclusive full screen are shown, and nothing
  the app opened over it was seen. On Windows the picture's own window is
  now a pixel taller than the screen in full screen, and the extra row
  falls outside the screen. The driver no longer takes it for one it can
  put straight on the screen, and nothing changes that you can see: no
  border or line round the picture. Linux and macOS are unchanged.
- The channel card's buttons under the video are one height: Record this
  programme and From the start were a little lower than Favorite and
  Show in the guide beside them.

## [1.7.2]

### Fixed

- Releases: no job that builds, installs a build tool or starts the app
  may write to a release any more - they hand their files on, and one
  publish job that runs nothing of theirs attaches them (an outside review
  of 1.7.1). A .dmg rebuilt for a release is checked in its own job and
  replaced by the publish job.
- A guide cut short on its way - a provider's answer that stopped at
  64 KiB - no longer takes the place of the guide on disk. It was kept
  before it was read, so the next start had a broken copy and the parse
  fell back to the app's own process; now a guide is kept only once it
  reads whole, a failed one is said in the log, and the copy there is
  stays. Server mode's guide refresh checks the same (its gzip stream
  complete, its `</tv>` at its end).
- No "Populating font family aliases ... Monospace" warning on macOS, and
  the 150 ms it cost: fixed-width text (error reports, certificates, the
  stream stats, Nerd's boxes) is in the system's own fixed font, never a
  family named "monospace", which only Linux has.
- The new and edit profile window grows when Kids profile or Only what a
  grown-up allows is turned on: it was sized only as it opened, so the
  rows that came in were squeezed - the Choose categories… button an empty
  grey bar. Its width stays as you left it.
- From the start of the programme on the air (the channel card, the
  timeshift menu) played a few seconds and was back at live: it asked the
  provider's archive for the programme to its end, a while from now. It now
  asks from the programme's start up to now, as a step back does, and plays
  on the live timeline - the overlay shows the timeline, with its LIVE.
- A programme played from the archive has LIVE on its bar - the scrubber
  over the picture and full screen's bar; it was only in the timeshift menu.
- The time under the pointer on the scrubber over the picture went behind
  the picture on Linux and Windows: the picture drawn on its own thread is
  a window of its own there too. A small window of its own on top, as on
  macOS, was no answer there - the desktop places and draws such a window
  as it likes: on GNOME it never showed, and elsewhere it lost its dark
  background. The time is now drawn into the picture with the bar it
  belongs to (the scrubber, full screen's bar, the DVR row, the timeline,
  a multiview cell), and by the window where it lies below the picture.
- TV mode's guide showed channels and no programmes: opened before
  Channels - which TV mode makes only once it is first opened - and without
  favourites, it covered the whole line-up from the top, a provider's
  headings and info channels that have no guide. It now covers what Channels
  shows, read first when Channels was never opened, and Channels opens on
  the favourites, else on the category the window's TV list was last on -
  no longer on the provider's first.
- GNOME (Wayland): the pointer no longer spins for a long while when a film
  starts or is picked. Each cast member's part, under their photo, was
  shown for a moment as a window of its own before it had its place in the
  tile, and GNOME waited for the activation token it asked for.
- Pause in full screen turns full screen's button and the big one in the
  middle to Play at once. With the picture drawn on its own thread, what
  floats over it is drawn into the picture, and a change was noticed only
  from the widget's own repaint - which, in a window the picture covers
  whole, never came on some desktops (GNOME): both kept their Pause. Pause
  and Play are now told to the picture straight away, in full screen what
  floats is looked at itself a few times a second while it shows, and a
  paused picture is drawn again for the change.
- The player's bar names the time under the pointer for a film, an episode
  and a programme from the archive ("52:10") - it named nothing there, only
  on a live channel's timelines.
- The column under the video no longer shows how far a film got while that
  film plays: the player's own timeline says it, and moves - the bar under
  the poster stood still. Once it stops, how far it got now.
- An episode's form under the video has a film's row: Favorite and Watch
  later - its series', the form names the series - and Cast, as its menu
  does. It had Play, Download and More alone; a series' page's own buttons
  and the column's follow each other.
- Linux: picking a folder or a file could end the app (Add folder in
  Local files did, on a GTK desktop under X11): Qt built the desktop's own
  GTK file chooser first even for a dialog asked for as Qt's own, and Qt's
  GTK theme asked GIO for every file's icon - both reach GLib, which gives
  up the whole process where a bundle and the system disagree. No dialog
  of the desktop's is built now, the dialog's icons are the app's own, and
  every file and folder picker in the app goes the same way (half of them
  still opened the desktop's dialog on Linux).
- The filter in Series' header no longer keeps its ✕ while it is empty -
  Movies' had none. The list's filter, emptied elsewhere, was put in the
  header's field with its signals held, and Qt's clear button follows only
  them; TV, Movies and Series now mirror it in one way, and the ✕ goes
  with the text.
- Linux: the dock shows the icon picked on Settings > Appearance. GNOME's
  shell draws an icon again only once its icon theme says it changed, and
  it looks only when asked for an icon - so the dock kept the old picture
  until the overview was opened. The app's own menu entry is now told of
  the picture in a key of its own (`X-dopeIPTV-Icon`): the shell reads the
  changed entry and looks at its icon theme again. The entry's Icon= stays
  `dopeiptv`.
- Linux (AppImage): after an update the dock no longer shows a second
  dopeIPTV beside the pinned one. GNOME's shell takes an open window for
  another app's when its entry's Exec or Icon changes, and every update
  pointed the entry at the new file while the old window was open - the
  new one, opening a few seconds later, could land beside the pin too. The
  entry now starts a link of the app's own,
  `~/.local/share/dopeiptv/dopeIPTV.AppImage`, that an update points at
  the new file; the entry itself changes only as the app closes, its window
  gone (once, onto the link; and the dopeiptv:// links an old entry lacked,
  added at start before). The first update from an older version is made
  by that version, so it can still show the second icon once. An entry
  another tool wrote is left as it is; turning the entry off takes the link
  away too. The link is made only in a folder of your own, 0700, under
  folders no other account may write to, and the entry is written through
  a file made for it alone, so a link put there cannot be written through
  (an outside review of 1.7.2).
- A download's question when the account is busy had no Cancel, and its ✕
  answered "When the connection is free": the download came anyway. Cancel
  and the ✕ now take it back - a download just asked for is cancelled, one
  resumed stays paused.
- Subtitles: a language chosen under "On (the player's default)" was not
  used - only a track the file flags showed, though the language row is
  there to pick - so Swedish subtitles chosen there never came on. It now
  turns on a track in that language first, else the one the file flags. A
  track named only by its language code ("swe" as its title, no language
  tag) counts as that language, and subtitle tracks that appear a few
  seconds after the picture and sound are waited for: the choice was made
  at the first look and never again.
- Hide the list moved from the places' headers to View → Hide the list
  (checked while on; Ctrl+Shift+M and the strip that brings the list back
  as before): a rare move, and its diagonal arrows read as full screen. The
  category column's button got a sidebar mark instead of three bars, which
  read as a menu.
- Series' filter was wider than TV's and Movies': all three are one field
  now, as wide in the same pane.
- The cast under a film stopped at six photos however wide the column was,
  the gaps growing; a wider column now holds more of them in its row. The
  row no longer holds the column at its widest once it narrows again.
- Windows: installing or updating over a dopeIPTV that was open stopped on
  "Error opening file for writing" dopeiptv.exe. The installer is 32-bit and
  so is the PowerShell it starts, which reads no path of a 64-bit process:
  its look for a running copy found nothing and closed nothing (and an
  install by hand never looked). It now asks WMI (`packaging/windows/
  running.ps1`): by hand the folder's page asks to close dopeIPTV - as its
  close button would - and an update or a silent install closes it at once,
  the uninstaller too. A file in use can no longer be skipped (Ignore left
  an old dopeiptv.exe beside new files). The app also ends its TV guide
  parser - a process of its own program - as it closes, so none holds the
  file after the window is gone. And whatever still holds dopeiptv.exe -
  a copy PowerShell could not see or end, on a computer whose policy stops
  it - nothing is removed before Windows itself says the file is free: the
  installer waits up to 20 seconds, then says so with Retry and Cancel,
  and Cancel leaves the installed version whole (an update opens it again)
  where the old version's folder used to be half emptied first. An app
  whose own close is stuck is ended after two minutes by the handle to
  that very process. The uninstaller removes nothing while the file is
  held either.
- The TV mode info bar lay squeezed to the left for up to a second as TV
  mode opened: it was placed while the picture was still small. It now
  follows the picture as it grows.
- The "Next episode" card sat over a film's or an episode's scrubber; it
  is now above it.
- Moving the mouse over the picture did not always bring the controls back
  - the timeline came, the buttons only after a click (on macOS above all).
  Every move over the picture now brings up everything a move brings up,
  whatever is under the pointer.
- Casting from the pop-out hid the picture behind the main window, and the
  pop-out stood empty until the window was switched to. The player now
  comes home to the main window before the cast window opens.
- A catch-up channel's DVR row and timeshift timeline could not be switched
  between in full screen; the switch is there too now.

- Under Steam's Gaming Mode (gamescope) the mouse pointer missed what it
  pointed at in the regular window - a little in the main window, by
  hundreds of pixels in Settings (#60). Gamescope shows the focused window
  as if it stood at the screen's corner, and the pointer landed shifted by
  where the window really was. Every window is now kept at the corner
  there, and one that may be as large as the screen - Settings among them -
  is given the screen's size: one smaller was scaled up and centred, and the
  pointer missed by that too. A small one - About, a question - keeps its own
  size in the middle of the screen. The sizes given there are not kept, so
  the windows open as before on the desktop. Nothing changes on other
  desktops.
- A crash report said "Recent log" over the lines of the start that sent
  it, which read as what led up to the crash; it now says they are the next
  start's. Reports and Nerd > Diagnostics name the Qt that runs - a Flatpak
  said the version PyQt was built for instead.
- Posters and channel logos went blank and stayed so: scrolled to the
  bottom of a long category, every picture scrolled past was still
  fetched first, and each one that came in pushed a picture on screen out
  of memory - the posters at the top, and the logos of every list, then
  waited behind all the others. What shows now comes first and stays: the
  newest ask is answered first, a picture wanted again moves up, asks for
  what was scrolled past long ago are let go, and a picture on screen is
  never let go to make room.
- A channel the guide says nothing of had its name cut at the name's
  column in a wide TV list, beside empty space ("01:05 Pittsburgh - C...");
  it now has the whole row for its name. A channel with a programme keeps
  its columns.

- Casting an episode from the player's cast button opened nothing: the
  episode's address is built with its series, which a series' page sets
  only for the moment it starts the episode. The series it plays with now
  comes along, and an episode with nothing to build from (History's) goes
  by the address it plays from.
- Casting what plays opened nothing when another place was open: a TV
  channel playing on while Series was shown was taken for an episode, no
  address came of it, and the cast window never appeared. A film playing
  while TV was shown was given a channel's address. What plays now decides
  how it goes to the TV, whatever place is shown.
- Hardware decoding never started from the AppImage or the .deb on many
  distributions: they carried the build machine's VA-API library, which
  looks for the GPU driver only where Ubuntu keeps it and is older than
  current drivers. They now use your system's, with their own copy only
  for a system that has none (#56).
- Recently watched's heading over the TV list is the size of the line
  above it and of Every source's headings (#55).
- On a narrow TV list the channel that plays says Playing again, beside
  its name: only the bar at the row's edge said so, and it was easy to
  miss (#54).
- Home's History lines up row under row: every button (Play, Continue,
  Play again) is as wide as the widest of them in your language, and every
  kind (Channel, Movie, Radio, Episode) as wide as the widest of those -
  they were each as wide as their own word.
- The first click in Home's History - and in a place's grid of posters,
  Local files, Recordings and Radio - picked another row than the one
  clicked when the page was scrolled down: the list's focus came first,
  chose its first row and scrolled the page to it, moving the row clicked
  from under the pointer. The page now stays put and the row clicked is
  the one chosen; Tab still starts at the first row.
- A web page open in a browser at home could slow the phone remote and the
  remote API: they refused its requests, but counted each one against their
  budget first. Such a request is now turned away before it is counted; the
  phone remote's page opened from a link elsewhere still shows (an outside
  review of 1.7.1).
- Channels, films and series a provider lists under no category could not
  be hidden: they stayed in All, Recently added, the guide and search after
  "Hide all other categories" (every filter read their category as "None",
  which no hidden category was). They now have a category of their own,
  Uncategorized. Manage categories offers it always for an Xtream or
  Stalker source, so Hide all others hides those rows from the first start;
  the category column has it at its end once the source has any (a whole
  list read once - All, Recently added, search - and remembered). Hidden,
  locked and renamed like any other, its rows are read from the whole list,
  never asked of the provider by an id it does not have. Its rows go
  wherever a hidden or locked category's go: All, Recently added, the
  guide, search, Every source, failover, the phone remote, TV mode and
  server mode. A kids profile never sees it, as it never saw those rows
  (#62).

### Changed

- While an episode plays, the player's ◀ ▶ go to the episode before and
  after - in full screen's menu too, and the channel keys over the picture
  in TV mode and on the phone remote's TV remote - as the media keys and
  the phone already did. Each is there only with an episode to go to, and
  the separate ⏭ steps aside while ▶ is the next episode. An episode
  started from Continue watching, Home or the column under the video knows
  its series' episodes too - from the series page's answer while it is
  kept, else asked of the source once - so ◀ ▶, the next-episode card and
  autoplay work there as on the series page.

- The column under the video no longer says "Details and pictures from
  TMDB" under each film and series: TMDB's credit is About's, with its
  logo, as TMDB's attribution asks.
- No box of words when the pointer rests on a channel, a film or a series
  that says again what its row or card shows - only its whole name where
  the row or card cut it with "…" (the cards of Movies, Series, Mine and
  the places, the TV list, Every source's rows).
- Right-click menus in one order, in the lists, Mine and a series page
  alike: Play first (and the row off Continue watching or History), then
  what to keep - the favourite, Watch later, Download -, a channel's Record,
  Remind me and archive or a title's watched marks, where it can go - Show
  in the guide, multiview, Cast, the external players -, and last Edit
  channel ▸ (rename, match on TMDB, colours, hide, put back), the box's own
  ▸, Nerd ▸ and the address. "Play in mpv" is Play; Refresh EPG left the
  channel menu (the category menu keeps it).
- The video's right-click menu and the player's options button are one
  menu, in groups by what they are about with a line between them: the
  sound (its track, delay, night mode, equaliser, visualiser), subtitles and
  teletext, the picture (aspect, video), watching it elsewhere (Cast, Add to
  multiview, Watch together), the sleep timer, the technical (network
  buffer, stats for nerds, Nerd's stream analysis), and Settings › Picture
  & sound last. The right click has Pause, Stop and full screen above it;
  Add to multiview is now on the options button too.
- A kids profile's "Only what a grown-up allows": the window that picks its
  categories has a filter, as Manage categories has - any part of the name,
  in any case, so "kids" finds "EN| KIDS" among a provider's hundreds of
  categories. A heading with nothing under it goes, a category the filter
  hides stays ticked, and Esc empties the filter before it closes (#63).
  It says how many of the source's categories are ticked and can show only
  those (a row unticked meanwhile stays in sight, to be ticked back, until
  the filter is used again); how many are chosen is said under Choose
  categories… and on Settings → Profiles, and plainly when the mode is on
  with nothing chosen - the profile then sees nothing.
- The column under the video, new: a film, a series or an episode shows its
  poster, title, one line of what it is, one rating - TMDB's, else the
  provider's, its tooltip saying whose (the provider's and TMDB's side by
  side said two different things) - an IMDb link that opens the browser,
  the director and how far you got, then one row: Play, Continue from where
  you stopped or Pause while it plays (Episodes for a series), Download with
  its own state drawn, Favorite, Watch later, Cast to TV and More - the
  list's own menu. The plot in three lines with More; the cast once, as
  small photos with the part each plays (TMDB's; else the provider's names)
  - it was there twice, as photos and as names. Settings → Posters and info
  → Cast under a title: Photos, Names only - a line under the director, each
  name a click away from their titles - or Off. The poster's round button
  steps aside while that title plays or waits paused: Pause is the form's
  own button and the player's. A cast member's titles at the
  source open as a page where the list is instead of a window on top: a
  click picks one, a double click or Enter plays or opens it, nothing
  starts by itself, Back goes to where you were. A live channel shows a
  card: its line (number where the lists show numbers, category, how far
  back its archive goes), what is on now with the minutes left and its
  description, Record this programme, From the start (with an archive),
  Favorite and Show in the guide on the channel's row; the programmes after
  it under Later today, Tomorrow and the weekday, earlier today's under the
  archive with Watch, Record and Remind me on a programme to come while the
  pointer or the keys are on it, a booked one marked REC or with the bell.
  A station, a track or a recording shows as before.

  sort, a size, Grid / List, and the buttons that hide the categories and
  give the player the room, at its end. The title is the place's own name
  while All is picked. On a narrow pane the size steps aside first, then
  Grid / List, and the category and focus buttons stay longest.
- One size button with four steps - Small, Medium, Large and Extra large -
  on TV, Movies and Series; Medium is what each looked like before. Movies
  and Series share one size, TV has its own; TV's Compact / Airy became
  Medium / Large. Each profile keeps its own, and sync carries them.
- TV mode: Options has a Poster size (Smaller, Normal, Larger) for Movies
  and Series there, chosen with the remote or the phone's TV remote.
- Full screen has one bar: Pause and Stop, the timeline, its time and one
  button that opens the rest - the channel before and after, the next
  episode, the sound and its level, recording, going back and leaving full
  screen at the top of its menu. The row of small buttons beside the
  timeline was missed, and on some systems never drawn.
- Settings' sidebar: each group stands apart, with room and a thin line
  above its heading. The category column has a little more air between
  its rows, and the line that says what decodes the picture is in the
  hints' type.

- dopeIPTV no longer goes by what your provider says is in use on your
  account: providers say it wrong too often - 0 while another device plays,
  a stream closed long ago still counted (#56). It counts only its own
  connections against the account's limit and says it in the same words
  everywhere (Settings > Sources, Nerd > Diagnostics, Test connection):
  "dopeIPTV uses 1 of 1 connections". Nothing is asked of the provider for
  it. A channel that cannot start because the account's connection is
  busy still says so when you play it.
- A source's account line in Settings reads calmly: one dot between its
  facts, and a line that wraps does so between them, never in the middle
  of one.
- TV mode: LB and RB go round the tabs - RB on the last tab to the first,
  LB on the first to the last (#58).
- Teletext and stream analysis say so when rewinding live channels is off
  (Settings > Playback), with where to turn it on, rather than naming a
  Nerd setting that was not the reason.
- Adding a source no longer shows how many of your account's connections
  your provider counts in use. The first-run guide said "All 1/1
  connections are in use" in a warning's colour, which read as the app
  refusing the source - it never stopped anything, and reading the lists
  takes no connection. A channel that cannot start because the account's
  connection is busy still says so when you play it.
- Rewinding live TV is dopeIPTV's own buffer on disk for everyone - no
  longer an experiment to turn on. It goes on downloading through a pause,
  LIVE never reconnects, a recording records on while you pause, and
  teletext, stream analysis and going back while casting read from it.
  The switch for it, and the one that kept the player's buffer on disk,
  are gone from Settings > Playback; the card says in plain words how it
  works, and how far back is set there as before. A channel in the HLS
  format is kept in the player's memory, at most 10 minutes. For a
  provider whose streams the app's own buffer does not suit, Nerd >
  Player > Rewind in the player's memory goes back to the player's way;
  the player's own rewind is in memory whatever is chosen, never in a
  file on disk.
- Less memory for a large source, and not one request more to its
  provider. The rows of a category you hid are left out of memory as the
  lists arrive (the copy on disk keeps them, so showing the category again
  reads it from there); a locked category's stay, for the lock. The window's
  guide keeps only the programmes of the source's own channels - those of
  hidden categories and the ones you chose by hand (Nerd) included - not
  every channel in the provider's guide; one wanted later is read back from
  the guide on disk. The provider is asked exactly as before: one list per
  kind, one guide (#57).
- Big lists are let go from memory when nothing uses them. A list the app
  fetched used to stay in memory for the rest of the session: one actor
  looked up in the detail pane fetched the whole film and series catalogue
  and kept it, about 390 MB on a provider of 216,000 films. Now a list only a
  provider that does not answer would be served (fetched more than five
  minutes ago, so the next look fetches it again anyway) is let go while its
  copy on disk holds the same and nothing else in the app holds it; if the
  provider is down, the copy on disk serves it. The actor lookup lets go of
  its catalogue five minutes after the last lookup, and TV mode's search of
  its index five minutes after the last search while it is not on screen;
  each reads it back from the copy on disk when it is wanted again - about a
  second for 200,000 titles, on a worker - not from the provider. The
  Search page does the same with every source's films and series five
  minutes after you leave it, as it already did with the guide; the
  channels stay, for Every source (#57).
- The AppImage and the .deb play with mpv 0.42 and FFmpeg 9.0, built for
  them from the projects' own sources, instead of Ubuntu 22.04's mpv 0.34
  and FFmpeg 4.4. They still run on Ubuntu 22.04, Debian 12 and everything
  newer, and their FFmpeg is built against the oldest VA-API library they
  meet, so your system's own library and GPU driver always load under it:
  hardware decoding (Settings → Picture and sound, "On - safe") through
  VA-API, NVDEC or VDPAU (#56).
- The Flatpak plays with mpv 0.42 too (from 0.41), with the libplacebo it
  asks.
- Hardware decoding "On - direct" (zero-copy) works on Linux: the GPU's
  frame is drawn where it was decoded, never copied through memory - the
  least power and memory bandwidth, 4K above all. The app hands mpv the
  GPU's render node and, on X11, draws through EGL; it takes full effect
  once the app starts again. Where zero-copy cannot start, direct falls
  back to "On - safe", never to the CPU - on every system. "On - safe"
  finds VA-API on Wayland with older drivers too.
- Settings → Picture and sound says what decodes the picture now, under
  the hardware decoding choice: the processor, the graphics card copying
  each picture back (`vaapi-copy`, `nvdec-copy`...) or the graphics card
  directly (`vaapi`, `nvdec`...) - so a choice is seen to take without
  Stats for nerds. Its section comes before Video, "Off" is no longer
  called recommended, and its explanation says what each choice does,
  plainly, in every language.
- Where the processor does not keep up - frames dropped for half a minute
  while the app keeps a processor core or more busy, with software
  decoding of a codec the graphics card could decode - the app suggests
  hardware decoding once: Turn on chooses "On - safe" from the next
  stream. Never said again on that computer, never to a kids profile, and
  nothing about what plays is in it. Frames dropped while the processor
  idles (a window nobody draws, a slow screen) say nothing.
- Nerd → Diagnostics → Show diagnostics says where the memory goes: the
  app's resident memory split into its own, the libraries and what is
  shared, its threads, mpv's cache and the most it may hold, the pictures
  held, the largest libraries by name (never a path), and on Linux what
  glibc's malloc only held and handed back.
- Less memory for pictures: the lists, rows, grids and pages share one
  budget of scaled pictures (48 MB) instead of 24 MB each - one place
  shows at a time, and each kept the pictures of places out of sight,
  filling as you clicked from category to category - and Qt's cache of
  scaled logos holds 32 MB (from 64). What is on screen is scaled once, as
  before.
- "Draw the picture on its own thread" moved from Settings → Picture and
  sound to Nerd → Player: it is on by default everywhere and the app falls
  back by itself when it cannot start, so it is a way out for
  troubleshooting rather than an everyday choice. A choice already made
  still holds, with Nerd on or off, and `DOPEIPTV_VIDEO_THREAD=0` still
  turns it off.

### Added

- People on the Search page: with TMDB in use, a fifth group finds actors
  and directors by name - their photo and what they are known for - and a
  person picked opens their titles at the source, as a click in the cast
  does; Back comes to the results. Only once its chip is picked are the
  words typed sent to TMDB (the row under All that offers it says so), the
  newest words winning; nothing else is sent, no adult entries asked for,
  nothing kept - and nothing at all with TMDB turned off or offline.
- The mouse wheel over the picture seeks a film, an episode, a programme
  from the archive or a live channel in its rewind buffer - up forward,
  down back, a seek step per notch, a quick turn gathered into one seek;
  never a live channel without its buffer, nor with a modifier held or a
  menu open (#64). The seek step is new under Settings → Playback - 5, 10,
  15 or 30 seconds, 10 by default - and the arrow keys go by it too: the
  right arrow was 30 s, now one step. The ◀ 10s / 30s ▶ buttons stay.
- Connections at once, set by hand on a source's own page (Connection, for
  an Xtream, M3U or Stalker account): Automatic - what the provider says, as
  before -, a number from 1 to 10 that wins over the provider's, or No
  limit, so nothing asks before one more connection (the provider may still
  cut a stream off, and the hint says so). It goes with the source's other
  connection settings: from another computer or a backup it waits to be
  looked at. By Luca Merega (#61, #52).
- Recordings may use another connection, a source's own switch on its page
  (Connection), shown while its account allows more than one: off - the
  default - a scheduled recording opens no connection of its own while
  dopeIPTV already holds one to the account, even when the count leaves
  room; it waits, and its note offers Record anyway with the reason. On,
  it opens one when the count leaves room. A recording whose channel plays
  still rides the player or its buffer; `dopeiptv --server` follows the
  same rule. Brought from another computer or a backup it waits to be
  looked at. By Luca Merega (#65, #52).
- TV mode: holding the D-pad or the left stick keeps moving through a list,
  as a held arrow key does - after a short wait, faster the longer it is
  held (#59). Over the picture a held direction changes the channel once
  per press, so no stream after stream is opened by itself.
- dopeiptv.org can count how many copies of dopeIPTV are in use - all
  copies ever, today, this week, this month and this year, and how many of
  a month's new ones are still in use months on - without an id: the
  update check says which periods it is this copy's first check of and the
  month it was first started, the same words from every copy alike (a
  header of its own, to dopeiptv.org alone, never GitHub). The copy keeps
  one line for it, which stays on the computer and through Reset all. The
  check also comes on each new day while the window stays open, so a copy
  used every day counts every day. With the update check off nothing is
  sent.
- `DOPEIPTV_LIBMPV=system` (or a path to a `libmpv.so.2`) plays with your
  system's libmpv in the AppImage and the .deb instead of the bundled one;
  one that will not load leaves the bundled one, and the log says why
  (#56).
- Load, on an Xtream or Stalker source's own page (Settings > Sources >
  the source > Connection): TV, Movies and Series, each on or off, one
  always on. What is off is never fetched from that source - its lists,
  its films' and series' details, and without TV its guide - and shows
  nowhere: not in the places, the guide, search, Every source, failover,
  History, Continue watching, favourites or Home. Turned on again, it is
  all back: nothing is deleted (#57).

## [1.7.1]

### Changed

- Mine is called Home - the place first in the sidebar, with Continue,
  your favourites, Watch later, new episodes and History, in every
  language (Hem, Start, Accueil, Inicio...). Its settings page and
  "Always on Home" under Settings → General follow; nothing else changes,
  and every setting stays where it was.
- Every place's header stays at the top while the place scrolls - Back,
  the filter, the sort and the switches at hand in a folder of a thousand
  files, with Home's search and a narrow pane's controls (#39).
- Manage categories… works on many at once: pick several (Ctrl or Shift
  click, Ctrl+A) and hide, lock or unlock them together, in groups -
  Hidden, Locked, Visible - that fold, with a filter for a long list. Hide
  all others keeps only what is picked and says first how many it hides,
  those the filter or a folded group keeps out of sight too; a hidden
  category that is also locked says so (#48; thanks to jcalado).
- A source's page says, under Auto-refresh, when the source in use was
  last refreshed and when it is next - "about 16:02", "at the next start",
  or only when you ask - with Refresh now beside it. Only the source in use
  is refreshed; another one's page says so. A source put in use counts its
  next refresh from then, not from the last source's (#46).
- Every source can show all your sources' channels in one list: turn off
  Group by source at the foot of the sort's menu and they are sorted by
  name - or the order picked - each row naming its source after the
  channel's name, so a channel's copies in each source come one after
  another and the next is right there when one does not play. On again,
  each source under its heading as before (#47).

### Fixed

- dopeIPTV's own rewind buffer no longer stalls for a few seconds and then
  jumps back some seconds when the provider drops the connection: some
  panels send the last seconds again on a reconnect with every packet's
  continuity counter renumbered, so the buffer never recognised them and
  played them a second time. It now finds them without that counter,
  carries on the packet the drop cut in two, and goes on seamlessly;
  providers that resend the same bytes are joined as before. A provider that
  takes a while to answer a reconnect is joined too (the time to look is
  counted from its first bytes, not from the call). And where a stretch
  really cannot be joined, the picture no longer stands still for good at
  its end: a channel started live knows which stretch it plays, goes on
  with the next, and after five seconds without one goes on at live.
- On Linux the window goes the moment you close it. What the app lets go
  of after that - recordings, servers, the player, its workers - can take a
  few seconds, and meanwhile the desktop heard nothing from the window: KDE
  took it for hung and offered to end it, which aborted dopeIPTV in the
  middle of closing and left a crash report. The window is now hidden first
  (and on Wayland the compositor told at once), so there is nothing left to
  wait for; the log says how long a slow close took, and in which part.
- A source that refreshes by itself (every two hours, say) no longer sends
  the channel list back to its top while a channel plays on: the category
  on screen and the channel picked stay, so the next channel is the one
  after it, not the first (#40). Local files, Radio and Recordings - nothing
  of the source in them - are not read again at all. Refresh under
  Settings → Sources and the File menu's Refresh playlist were no refresh at
  all - nothing read anew, the list back at its top - and are one now; with
  nothing picked, the next channel is the one after what plays.
- TV mode's first stream after the start fills the screen instead of a strip
  at its top (#41; thanks to janvitos for the fix, #42).
- With Start in TV mode on, Back on Home never leaves TV mode - a TV box run
  from a controller stays in it - and says where the way out is: Options →
  Leave TV mode, as ever, with its key and the View menu (#45).
- A game controller reaches favorites and search in TV mode: the left
  stick's click is the red key, the right one's the yellow - and while a
  controller is in use, the legend at the foot of TV mode and over the
  picture names its own buttons (LS, View, RS, Menu; L3, Share, R3, Options
  on a PlayStation pad) instead of colour dots. A remote, the keyboard or
  the phone bring the colour keys back (#44).
- On a game controller LB and RB move between TV mode's tabs (Home,
  Channels, Guide...), as in console apps, and the legend says so with the
  pad's own shoulders; over the picture they stay channel down and up. The
  triggers step a list by a page on the page - rewind and fast forward over
  the picture, as before. A remote's Ch+/− and Page Up/Down still page a
  list (#49).
- Under Steam's Gaming Mode (gamescope) Steam's menu shows up over TV mode
  at once instead of minutes later: gamescope sends the stream a new frame
  only when the app draws one, so TV mode's page draws its clock again once
  a second there, and nowhere else (#50). Over a paused picture too: there
  the picture's last frame is drawn again once a second while it is paused,
  under gamescope alone (#51). And whatever stands still - a dialog, the
  normal window - while Steam's menu is open: the menu takes the pointer
  from the window as it opens and gives it back as it closes, and in
  between the window draws again about thirty times a second, so moving
  around in the menu follows each step; for five minutes at most, and
  nothing while no menu is open (#53).
- The scrollbar's handle is twice as wide and plainly visible on every
  theme, brighter under the pointer and in the accent while it is held - it
  was hard to see on a TV and hard to grab (#43).
- On a Mac the app icon you pick under Settings → Appearance stays when
  dopeIPTV is closed: it is kept on the app itself, as Finder's Get Info
  does it, so the Dock and Finder show it too. Picking the blue one again
  gives the app its own icon back, and an icon you gave the app in Finder
  is left alone. Before, the Dock went back to the blue icon the moment the
  app quit.
- The demo plays all six channels again: Akamai's live test stream and
  Bitmovin's copy of Sintel stopped answering. The first live channel is now
  Unified Streaming's second live demo, and Sintel comes from the Shaka
  Player project's test copy on Google Cloud Storage
  (`storage.googleapis.com`).
- The check that keeps every login of yours from dopeiptv.org fails closed
  in more cases: settings whose keys cannot be listed, a list of sources or
  a Kodi list that is no JSON now send nothing to the site, as unreadable
  settings already did. From the third independent review of 1.7.0.
- A TMDB lookup asks before each of its requests - not only the first -
  whether its title began to play privately meanwhile; if it did, nothing
  more is asked.
- The poster, backdrop, cast photos and episode stills TMDB gave before for
  what plays privately are shown only from the copy on disk while it plays;
  one not there is not fetched from image.tmdb.org until the playback is
  over.
- On Python 3.14 and later - what a pipx or source install runs on in a
  newer distribution - a backup, a synced copy, a source's rewrite rules
  and the app's other readers of outside JSON refuse a document nested
  deeper than any real one, as they do on 3.12: Python's json stopped such
  a document by itself up to 3.13 and reads it all from 3.14. Found by the
  new CI job on 3.13-3.15.
- Private viewing turned on while only a device at home watches the same
  channel through server mode no longer shows a card whose Stop stops
  nothing: that buffer is the device's viewing, and it moves off the disk
  once the device lets go (said in the log).
- The check that keeps your logins from dopeiptv.org fails closed from the
  app's very start: before the sources are read - nothing to check a
  request against - nothing goes to the site (`site_out.require_settings`,
  asked by the window and `dopeiptv --server` first thing).
- TMDB's debug trace (`DOPEIPTV_LOG=debug`) names no title that plays
  privately, nor any while private viewing is on.
- A web page's answer through yt-dlp is read as it comes, no further than
  16 MB; past it yt-dlp is stopped and the answer refused.
- The release's own build no longer takes pip and the wheel's dependencies
  from PyPI unpinned for its smoke test. These four from the independent
  review of 1.7.1 (docs/SECURITY_REVIEWS.md).

## [1.7.0]

### Added

- Downloads to watch without the network: **Download** on a film's or an
  episode's menu, and **Download this season** / **Download all episodes**
  on a series' page and its row, keeps the title on this computer - one at
  a time, over one connection to the provider. A download that was cut
  carries on where it stopped; an HLS film is saved as MP4. Downloaded
  titles are marked **Downloaded** on their cards, a series' episodes and
  under the poster, and play their file as the same title (resume points,
  watched marks, History and Continue are the title's own). **Downloaded**
  in the sidebar lists what downloads and waits, then the films and the
  series. Settings → Recording → Downloads: the folder (your videos folder
  by default) and the space they may take (50 GB by default, never below
  1 GB free). A download gives way to the rest of the app on the account,
  and asks first when it would be one connection too many; nothing
  downloads while viewing privately; a kids profile downloads and sees only
  what its lists show. Downloads are never synced nor in a backup, and
  nothing on the disk names their address or a login.
- Downloads keep a calm pace: a download reads a few times as fast as the
  title plays (about 20 Mbit/s when its length is not known) and the next
  waits a few minutes, so to the provider it looks like someone watching.
  Settings → Recording → Downloads → Download at full speed (off by
  default) takes both away; **Start now** on the waiting notice starts the
  next at once. The notice says how much of how much, how fast and how long
  is left, and so do the Downloaded place and the column under the poster.
  History keeps a finished download as done and one cancelled as cancelled
  - never one paused or failed as done.
- A click on the activity line while it says a passing note opens the
  panel too (History keeps the note), not only the bell.
- Offline mode: on by itself when the network is gone, or by hand from File →
  Work offline and the command palette (for the session). A line over the
  middle pane says "Offline – only what is downloaded is shown" (Go online
  beside it; held while the video fills the screen, TV mode, the pop-out
  and the first-run guide; TV mode says it in its header). Movies, Series and
  a series' page show the source's downloads (providers/downloaded.py:
  `DownloadedClient` stands in for the source's client, so the parental lock,
  a kids profile and the phone remote's lists work on them as ever), the
  episodes not downloaded dimmed where the app kept the series' episodes
  before (core/downloads.keep_episodes); Mine shows what plays, Search the
  downloads of every source, TV, the guide and Radio a calm word. "Offline"
  by a downloaded title's name as it plays. Nothing to the internet:
  core/offline.py's guard, asked by the one requests adapter
  (`OfflineRefused`, a ConnectionError), dest_guard.check_peer, the bridge,
  webhooks, MQTT, Test connection, Nerd's checks, RTSP and radio's DNS;
  above it the update check, TMDB, sync, Trakt, Simkl, Discord, radio, the
  guide, the follow checks, Popular right now, feedback answers and Watch
  together ask nothing (tests/test_security_rules.py holds every way out).
  Detection reads Qt's QNetworkInformation, settled for a few seconds
  (`DOPEIPTV_NETWORK`: "0" none, a word to stand in for the system's), and a
  login that fails for want of a network; the network back, the source logs
  in and loads as at the start. Downloads wait offline, a recording due then
  fails with "No network", server mode opens no channel on the internet. The
  first-run guide's Connect says plainly there is no network; the demo
  needs it, and lists nothing offline.
- Start on the last channel (Settings → General → Start; off by default,
  each profile its own): as the app opens, the live channel you watched
  last on the source in use plays again, like a TV switched on. Only once
  who is watching is said ("Who's watching?", a profile's PIN, TV mode's
  picker), never over a command the app was opened with (`--play`,
  `--channel`, a `dopeiptv://` link) or one handed over meanwhile, never for
  a channel the lists would not show now (hidden, of a hidden or locked
  category, one a kids profile may not see) - then nothing plays, and no
  older channel instead. It plays as a click on the channel does: the
  account's connections, server mode's sharing and every question as ever.
- A recording carried on when the window closes: while a `dopeiptv --server`
  runs, closing the window as it records a scheduled recording hands the
  rest to the server - the window ends its own connection first, then lets
  the recording go, and the server opens its own and records the rest as a
  recording of its own beside the first part. A few seconds between the two
  may be missing, and both parts' info (their description) says so. The
  server is never started for it, and a recording started by hand ("until
  stopped") or one about to end stops as before.
- Closing the window with recordings due and no server to take them asks
  first: a recording running, or one due within the next 12 hours, records
  only while dopeIPTV is open - "Keep dopeIPTV open" (the default, and what
  Escape does) or "Quit anyway". Not asked when the app closes itself (Reset
  all, a restore, an update's restart, Ctrl+C in the terminal).
- A new first-run guide: one Get started (and the language, applied at
  once), then "What do you want to watch?" - an IPTV provider, a media
  server, a box at home or just your own files and radio - and the form for
  that kind, with a heading of its own. Connect tries the source off the
  window's thread and says what it is doing, then "Done!" with how many
  channels, movies and series came, or why not in plain words with what to
  do (a wrong login, an account expired or full, a server that does not
  answer, a web page or an empty list where a playlist should be, a
  certificate that does not check out). Back keeps what you typed; nothing
  is saved until it worked, and closing the guide meanwhile keeps nothing.
  It works with the keyboard alone (Enter on its buttons, Tab round its own
  controls), and no window shortcut, TV mode or the command palette opens
  under it. "Who's watching?" comes first: the guide waits behind it. A kids
  profile adds no source, brings no settings and turns no Nerd on without a
  grown-up's PIN. Nothing you typed stays in the guide once the source is
  kept. The Trakt step and the red "+ Add provider" button are gone: a calm
  strip under the list says when there is no source of your own yet - put
  away with its ✕ for the session - and a source added in Settings
  meanwhile is used at once.
- A new demo: Akamai's and Unified Streaming's live test streams, the
  Blender Foundation's open films on a loop and under Movies, and Apple's
  test pattern, with logos, posters and a guide made by the app. The films
  on a loop play over and over without a reconnect, their guide in blocks
  of the films' own length. Nothing of it is kept or named in the log, and
  leaving it - for your own source, or with Leave the demo for none -
  leaves nothing behind; your own History, resume points and files stay
  yours meanwhile.
  `tools/check_demo.py` asks every demo stream before a release.
- Playlists sent or saved gzipped, and lists of bare stream addresses, are
  read; an empty list, a web page and a list with no entries are told
  apart. A playlist file's path or `file:` address pasted where the server
  goes switches the form to M3U.
- The notices at the sidebar's foot fold away to a small bell beside
  Settings when nothing is happening, the unread messages counted on it;
  the line comes back only while something runs or is said. The bell
  (or View → Activity and messages…) opens the panel, now with a
  History tab: everything the app said and the work you started that
  finished or was cancelled since it started, filtered by errors,
  warnings, notes and done, with Copy (scrubbed of your logins) and
  Clear. Kept in memory only, and nothing while viewing privately. A ✕ in
  the panel's corner closes it, beside Esc and a click elsewhere.
  History's Copy list copies what the list shows (its filter too), its
  tooltip saying so; a right click on a row copies that one.
- **Every source in one channel list**: with two sources or more, TV's categories
  have **Every source** under All - the live channels of all your sources in one
  list, under each source's name, as each source's own lists show them (hidden,
  locked and adult categories, and channels hidden by hand, stay out; a kids
  profile sees only what it may). A channel of another source plays from it
  without switching to it, and the list stays where it is. What is on comes
  from the guides already on this computer; no guide is downloaded and nothing
  streams for it until you play a channel.
  A channel of another source picked shows what is on with its description
  too, at that source's own guide shift (Nerd) rather than the one in use's -
  read from that source's guide on this computer for the row picked alone;
  and its menu has **Switch to this source**, which makes it the source in
  use and picks the channel in its own list.
- **Mine's Favorite folders from every source**: the folders tab holds the
  favourites of all your sources, one folder of a name whatever source has it
  ("Sport" of two sources is one), each title saying which source it is of.
  A title plays as Mine's Overview plays it - another source's channel from
  that source without switching, its film or series once that source is
  switched to. Moving, ordering and removing a title act on its own source;
  renaming, removing, locking or colouring a folder does it in every source
  that has it - all of them or none: if one source's favourites cannot be
  changed, the others are put back as they were and a note says so. A folder
  locked in any source asks for the PIN; a kids profile sees the source in
  use alone and no locked folder. The parental lock on categories now holds
  for Mine's favourites of every source, as it does for History. Read on
  Mine's own worker, so thousands of favourites keep the window quick.

### Changed

- The check that keeps every login of yours from dopeiptv.org now fails
  closed: when the settings cannot be read to check a request for a login
  added since, nothing is sent to the site (the update check then asks
  GitHub). From an independent review of 1.7.0.
- An AppImage in a folder its group may write to takes an update only while
  no other account is in that group - a member of it, or an account whose
  own group it is (a user's own group, as most distributions make one per
  account, still takes it). Before, any folder of the user's own group
  did, even one shared with others; a group that cannot be looked up now
  counts as shared, and the update window says to move the app or download
  it by hand. From the second independent review of 1.7.0.
- With `DOPEIPTV_LOG=debug` the log says where the window's thread is when
  it has not answered for 3 seconds (the desktop's spinning pointer), and
  the cast window's search says how many Chromecasts it found, as it does
  for DLNA TVs and Kodi.
- Every message and question - Reset all, a delete, a wrong PIN, a name or a
  number asked for - is in the app's own look on every theme: the title as a
  heading, a small mark drawn in the theme's colours, the button Enter
  presses in the accent and a destructive one in red, mirrored right to left.
  Qt's stock boxes, with the desktop's icons and a plain grey layout, are
  gone (`ui/message_box.py`).
- Enter never stops a recording or deletes a download: in "Stop the
  recording?", another channel while one records and "Delete download?" it
  answers the safe choice (keep recording, keep watching, Cancel), the one
  TV mode's question opens on too. Stop and Delete take a click.
- Every source: moving from row to row of another source is quick on a
  very large guide. Each row picked read that source's whole guide from
  disk again for its descriptions - about a second a row with tens of
  thousands of channels. The guide is now read once per copy on disk and
  its programmes kept beside it a channel at a time (`<guide>.texts`,
  providers/epg_texts.py): a row reads its own channel's alone, in well
  under a millisecond, and a later session finds them there.

### Fixed

- The activity panel grew as tall as its messages and work, and with many
  long ones ran off a low window. It takes at most 40 % of the window now
  (at least 200 px, never more than the window), and what does not fit
  scrolls - on Now as on History - as the window is resized too.
- The strip under the list while there is no source of one's own (the
  demo's word) stood up to half the pane tall on the narrowest middle pane,
  where its buttons go under its words: the room between its words and its
  buttons, the list beside it squeezed. Its words' stretch, and the buttons'
  own turned upright as they stacked, made it grow with the pane; it is as
  tall as its words and buttons now, the wide form as it was.
- The first-run guide could lose the keyboard to the channel list behind it
  when the app's own start showed the TV place a moment after Get started
  was pressed (on a slower computer): Enter then went to the list. A place
  shown under the guide or "Who's watching?" leaves the keys with them.
- Offline mode no longer turns itself on, nor stops what plays, on the
  system's "limited" / "No Internet" word alone (Qt's Site and Local):
  NetworkManager and Windows say it whenever their own check of the
  internet fails - behind a DNS blocker, a VPN or a privacy tool with the
  internet working too. By itself offline mode now comes on only when the
  system says there is no network, or when the source's login fails for
  want of one - and the start asks the source's login as ever on that word.
  It never stops a stream that plays: while something plays from the
  internet (the player, a multiview cell, a cast) it waits, and comes on
  once that has ended. Go online holds until the system says something new
  and definite (online, or no network after online).
- Offline mode let web streams out: a YouTube or Twitch page played through
  mpv's ytdl:// (its host read as "https", a name without a dot), yt-dlp
  run by the app before any check where the libmpv has no hook, and an
  external mpv or VLC never asked. A web page is now refused before
  anything, yt-dlp refuses to run on it, an external player is not started
  on the internet, every address written inside another (ytdl://, lavf://,
  edl://, concat:) is judged, and a playlist or stream manifest on this
  computer that names the internet does not play offline.
- A wrong login when offline mode ended was never said (it looked for the
  old English words): it is told by the error's key, as at the start.
- With server mode on in the window, a scheduled recording could take the
  connection of a channel a device (a TV, Plex, VLC) was watching through
  it and cut that device off. It now does as `dopeiptv --server` does: a
  channel nobody watches gives way, one a device watches is counted as
  taken and the recording waits for room (with Record anyway) - and a
  recording of the very channel a device watches is made from that
  channel's buffer, with no connection of its own.
- `dopeiptv --server` on Python 3.12.3 could fail to start a recording
  ("name 'sys' is not defined"): a module imported for the first time on
  two threads at once. The import machinery is now made whole on the main
  thread before any other starts.
- A source added without a name was named after its address with the login
  written into it ("user:password@host" - the quick form, a list of
  sources imported): it is named by the server's host and port now, or by a
  playlist file's own name.
- The status line said "1 channels", "1 movies": one is said in the
  singular, in every language.
- A kids profile can play a channel of another source found by the search
  across sources: it was shown, but refused when played.
- An Xtream link pasted in its path form (`/live/user/pass/1.ts`) with a
  space or another character percent-encoded in the login kept the
  encoding, and the login failed.
- With the activity panel open, Esc closed the welcome or left full screen
  and left the panel open; it closes the panel first, and only that.
- While the welcome shows, the notices wait behind it: a question, a
  message or the activity panel no longer drew over the welcome (with the
  sidebar folded to its icons); they show as it closes.
- Server mode: a device let in by its address was refused when it came
  over IPv6 on Python 3.12.3 and older (Ubuntu 24.04's own).
- Watching a series, the window's title said the series' name over and
  over ("Show · Show · Show · S2 * E3 - Show - S02E03"): Continue watching
  put the series in front of the episode, and each time it was played from
  there and kept, one more came. An episode is now "Show · S2 E3 · Title"
  in the window's title, over the picture, in the status line, the media
  controls and History; names are kept once, and a title whose parts
  repeat - a channel's, a film's, a local file's, an older History row's -
  is said once everywhere.
- With Python 3.12 (what the released builds run) an answer nested
  thousands deep came through to the readers - 3.11's own json had stopped
  it - and a Plex tune answer's reader could go over Python's recursion
  limit. Every answer is now held to one depth (200) whatever Python
  reads, and that reader walks without recursion. An XML document's
  declared encoding is judged by the app itself, the same on every expat.
- Idle, the app woke less: the media controls look at what plays every
  4 s while nothing does (the window tells them at once when a stream
  starts), and the downloads' beat runs only while something is queued.
- Muting a video made the picture stall for a moment: the player swapped
  its sound output there and then and reloaded it, and the picture, kept
  in time by the sound, waited. Muting now only mutes; the quiet output
  that keeps another program's sound (Spotify) from crackling at every
  channel change is used from the next stream on, as before.
- "Settings › Picture & sound…" in the player's right-click menu (and
  every such link) showed as "Picture_sound": Qt read the "&" as a
  shortcut's mark.
- After an AppImage update the restarted window could come up beside
  its pinned dock icon, and the icon then started a second copy. The
  window now also finds the menu entry that starts the AppImage (or the
  one the update came from) when the desktop did not say which entry
  launched it, and the log says at every start which entry it took.
- An error from the provider (a 502 Bad Gateway while it was having
  trouble) showed in Messages with the whole address it failed on - the
  user name and password in it - and its row was cut off at the top and the
  foot. Every notice now shows an address as its server alone, never a
  login, token or path, and keeps nothing more in what was said; and a long
  run with no space in a message breaks, so the row is as tall as its lines.
- A crash at start - Qt finding no display to connect to, or no platform
  plugin - sent a report that said only "Fatal Python error: Aborted": the
  reason Qt gave went to a terminal nobody had open. The report now has
  Qt's last words, and the warning lines just before them, masked.
- A series marked watched as a whole (its own Mark as watched) left its
  episodes unmarked on its page, in the list, in TV mode and on the phone
  remote. Every episode of it now shows as watched; unmarking one episode
  leaves the others watched, and unmarking the series unmarks them all.
- With no source yet, "Who's watching?" asked at start and "Start in TV
  mode" on, the welcome came up over TV mode, where no key reached it: Enter
  and Esc did nothing in it, and the remote's Back left TV mode underneath.
  TV mode now waits at a start the welcome comes to, is not turned on while
  the welcome waits behind "Who's watching?", and the welcome shown while TV
  mode is on leaves it first - its keys are always the welcome's.
- Closing the welcome (Esc, Back to the choice, Just my files and radio)
  while it signed in to Jellyfin, Emby or Plex left the sign-in running:
  when it ended - a Plex PIN approved in the browser minutes later - the
  server was tried, kept and switched to, replacing the demo. The sign-in now
  stops with the welcome and the form's Back, and its late answer connects
  nothing.
- A file, a link or `--play` opened at the very first start played under
  the welcome: sound, no picture. What a command plays now closes the
  welcome first, as Esc does (after a link's own question), and one waiting
  behind "Who's watching?" does not come back over it.
- A login typed for a try that failed stayed in the closed welcome's form
  for the session; it goes with the welcome now, however it is closed.
- Quitting while the welcome's Bring step still fetched the other
  computer's settings left sync turned on with the code kept, although
  nothing had come; it is left off, as Back leaves it.
- After a backup or a sync brought a source whose first login failed, the
  strip under the list said there was no source yet. It now says the source
  could not be reached, with Try again and Settings › Sources.
- One damaged or hand-edited download's file beside a video (`1e999`,
  `NaN` or a number of hundreds of digits where its time or size is) hid
  downloads: the Downloaded place was not drawn, offline mode's Series
  list was empty, and with the same title downloaded twice no download was
  listed at all. Such a number is now no number, and every download is
  listed; a hand-edited download queue can no longer stop the window
  opening. A title with no space in it, tens of kilobytes long, no longer
  takes minutes to clean, and one with an odd character from the provider
  is kept.
- A waiting download could start while a live channel waited a moment to
  reconnect - the account looked free - and take the one connection the
  channel needed. A channel coming back now holds the account as playing
  does, and every waiting download is held before the player opens a
  stream, not only the one running.
- With `dopeiptv --server` (or the app on another computer sharing the
  settings folder) stuck while it held the scheduled recordings' list - a
  suspended process, a slow network disk - the window froze for up to 5 s
  at every look and save. It waits a moment at most now and saves at its
  next look, with nothing lost or kept twice.
- A source an older release named after its address had the login in its
  name ("user:password@host"), and that name was written beside a
  download. Such a source is named by its host and port at the first
  start, an older release's export is read the same way, and a source's
  name that holds a login is never written beside a download (one a test
  build wrote is written again without it).
- Painting a downloaded title's pill looked at its file on the disk each
  time; with the downloads folder on a share that stopped answering that
  could hold the window. The pill, the menus and the column under the
  poster go by what the folder held when it was last read, and the file
  is looked at once, as it plays (one that is gone plays from the source).
- The activity panel's History could keep a note about a title that began
  playing in private viewing and played on after it was turned off (its
  reconnect, its recording). Nothing is kept until that playback ends.
- In a folder on Mine's Favorite folders that holds titles of several
  sources, a title dragged before or after one of another source went back
  among its own source's. It now stays where it was dropped among its
  kind's titles: its source keeps its own order, and the folder keeps how
  the sources' titles go between each other (for each profile). A place
  among another kind's titles is not offered.

## [1.6.12]

### Security

- Nothing that goes to dopeiptv.org can carry a login of yours: every
  request the app makes passes one check before a byte is sent, and one to
  dopeiptv.org that holds a source's user name, password, token or box
  MAC - or your Trakt, Simkl, OpenSubtitles, proxy or Kodi login, or the
  sync code - readable in its address, headers or body, in any encoded
  form, is not sent. What is end-to-end encrypted (a synced copy, a room's
  messages) is the only thing it does not read. Every source's login is
  known to the log's mask from the start, not only once the source is
  opened.
- The log fails closed in one more place: a fault while masking a line
  withholds it instead of writing it half-masked, and a logged exception
  keeps only its masked traceback.
- An update is checked again right before it starts or is put in place,
  and an AppImage in a folder other accounts may change is not updated
  there (move it to a folder of your own, or update by hand).
- **Watch together** takes messages only from 1.6.11 and later: an older
  app's only guard against an old message handed again was the relay's
  clock. Someone with an older app is told to update, as before for 1.6.8.
- **Private viewing** asks when a recording or a cast keeps the channel's
  rewind buffer on the disk as it is turned on: Stop it, or let it finish -
  nothing is stopped by itself.
- The macOS build's signing certificate and notary key are read by the
  macOS build alone, in an environment of their own.
- A settings file another account owns, or a link to nowhere, counts as
  not private; every settings file others may read is asked about, not the
  first alone, and a question that cannot be asked closes the window.

### Fixed

- A programme's description with HTML from the provider in it (a web
  page's time widget: `Matchen börjar: <span class="…">15:00.`) showed the
  code under the video; the tags are left out now and only the words show.
  The same for a film's plot. Each guide is read again from its copy on
  disk once after the update.

## [1.6.11]

### Security

- A backup made without a password holds no login any more: playlist
  passwords, tokens and box MACs, a login in their addresses, Trakt, Simkl,
  OpenSubtitles, the sync code and the rest stay out, and putting such a
  backup back keeps the logins already on that computer. With a password
  the whole backup is encrypted, as before.
- Every network address but a multicast group's goes to a program the app
  starts in a private file - not only one the app sees a login in - and a
  cast's converter and the Apple TV's now get it that way too; the
  external player's title is in its playlist file, no longer in its
  command line.
- Through Nerd's proxy, a name is looked up on this computer before the
  proxy is asked, so a public name that leads to this computer or the home
  network is refused there too.
- Casting an rtsp or udp stream to a Chromecast through the converter
  works: it was given HTTP options ffmpeg refused before it opened.
- A picture or guide address an internet source names can no longer reach
  the home network through a public name that resolves to a home address:
  the app's own requests to such a name are refused on the socket, after
  the name is looked up and before a byte is sent. The source's own server
  names (its server, list, guide, portal and backup addresses) and Plex's
  `*.plex.direct` are left alone (`core/dest_guard.note_outside`).
- Every https stream from the internet has its certificate checked, in the
  player and in recordings, whether Nerd is on or not. One that does not
  check out - expired, self-signed, made for another name - plays nothing,
  says why, and the app asks once whether that source may play without the
  check; the answer is the source's own, taken back on its page (Advanced),
  and sync never turns it on by itself. A server at home is checked as the
  player's own default does, unless Nerd > Network, "Check every stream's
  certificate", asks for it too.
- A recording over its own connection no longer puts the stream's address
  - an Xtream login in it - on the recorder's command line, which every
  account on a Linux computer can read: the app reads the stream itself and
  hands it to ffmpeg or mpv on their input, and ffmpeg may then open no
  network protocol at all. An external player gets an http(s) address in a
  private playlist file, or is not started, and Nerd's bridge key goes to
  the recorder in its environment.
- No program the app starts is handed a provider's address any more. A
  recording of an HLS playlist, a cast's converter and its probe, the
  pieces of a cast's archive or rewind buffer, AirPlay's converter and
  server mode's HLS copy read an alias that names nothing of it - not the
  host, the folders, the login or the query - and works only through the
  app's bridge, whose key is in their environment alone. An rtsp, srt or
  rtmp address with a login goes in a private file; a token header stays
  out of the command line. Without the bridge or the file, nothing starts
  and the app says why.
- Every connection the bridge opens is judged before a byte is sent - by
  its address as written and then on the connected socket, so a name that
  turns into this computer's address (DNS rebinding) is caught too. The
  in-app player (and each multiview cell, and a radio station) reads every
  stream of a source on the internet through it, Nerd on or off, and so do
  the programs above: an HLS playlist's segments, keys and redirects can no
  longer reach this computer, a link-local or cloud-metadata host or the
  home network. The stream's own server stays reachable; a home source is
  left as it was. Nerd's or the system's http proxy is chained behind it.
- A stream whose certificate must be checked is not opened when the player
  cannot check it, and the video says why; it is never handed to another
  player instead.
- The list of picture hosts an internet source named no longer forgets the
  oldest: past 8 192 names every public name is treated as an outsider's
  (it fails closed).
- An error report hides a login of one or two characters too, as a word of
  its own.
- Turning private viewing on stops a cast's converter writing to the disk
  at once, not at its next look a second later; a TMDB lookup that waited
  while its title began to play privately is not sent.
- The remote API holds back a device that asks too often, and shuts out
  one that tries ten wrong tokens in a minute for ten minutes; the phone
  remote and the remote API also have a budget for every device together.
  The remote API plays no address that leads to this computer or a
  link-local host.
- The app's own yt-dlp is hashed against its pinned SHA-256 before every
  run, and mpv's hook runs it through a wrapper that hashes it first.
- A login is masked in the log and in reports in its encoded forms too -
  percent-encoded, JSON-escaped and as HTTP Basic base64.
- The second-start socket fails closed: a folder that cannot be made this
  user's alone is never listened in.
- A computer joining sync is asked before it takes a copy last saved more
  than 30 days ago. A report sends exactly what its window shows. Updates
  are offered and installed only when strictly newer.
- A Kodi's login is never sent over plain http unasked: once per Kodi,
  "Send anyway" or "Use HTTPS" (tried first), Cancel the default.
- Server mode's tuner, kept open to every device from before 1.6.9, is
  said once, with "Close it"; `--server` logs it at every start. A
  `dopeiptv://channel` link is asked about first.
- Restoring a backup brings nothing that runs something, lets others in or
  sends connections elsewhere unless it is ticked.
- Kids profiles can see "Only what a grown-up allows": only the categories
  picked per source. Profile PINs can be 4 to 12 digits.
- Requests through a proxy are checked against this computer, link-local
  and the home network by name first; udpxy relays are accepted only in
  their own shape; an address with no host counts as this computer.
- Watch together: every request to the relay carries the room's
  credential, of which the relay keeps only a hash - a room's id alone no
  longer posts, takes a seat or reads; the relay limits messages per
  member, rooms per address and a room's life. A member since 1.6.11 is
  taken only from its first message that names this stay's own id, so
  nothing said before joining is replayed after a restart.
- A recording stops while a gibibyte is still free where it is written.
- The subtitle search opened while viewing privately waits for Search
  before it asks OpenSubtitles anything.
- The add-a-source form and a source's page say so under the address when
  an Xtream server or a portal on the internet is on plain http: the login
  travels unencrypted in every address.
- An error report hid one of your names - a channel's, a source's, a
  title - even inside another word, and the placeholder then told what it
  was: "not st<private>d yet" with a channel called Arte. A name is now
  hidden only where it stands as a word of its own, and a login wherever it
  stands with the whole word around it; the log does the same with a login
  (`report._own_value`, `log.redact`).

### Added

- The cast card says "Preparing for the TV…" while a channel is
  repackaged or converted on this computer before the TV can show it (an
  HEVC channel to an Apple TV, the converter for a Chromecast), instead of
  a silent wait with the last channel's Playing.
- A decision card's words show whole with a click on them.
- Settings > Appearance > Show channel numbers. The TV list shows no
  numbers by default now - calmer, with more room for the names; typing a
  number still zaps to its channel.
- Pick the app's icon under Settings > Appearance > App icon: the blue
  one, a heart, one in your accent colour (it follows the accent),
  midnight, paper, ocean, forest, sunset, grape, a round one or a retro
  TV. It shows in the Dock, the taskbar and the app switcher while the
  app runs; the installed program's own icon stays the blue one.

### Removed

- The supporter key, everywhere: its window, the menu entry, the row in
  Settings, the line in About, the mark on the logo, the
  `dopeiptv://supporter` link and the "supporter" word feedback carried.
  An older app's key and heart-icon switch are removed from the settings
  file at start. The heart icon is one of the icons to pick.

### Fixed

- A channel in HEVC cast to an Apple TV played its sound over a black
  picture: the Apple TV was handed the provider's HLS, whose MPEG-TS
  segments it plays HEVC in only as fMP4. HEVC now goes through the
  bridge, copied into fMP4 and tagged hvc1 - nothing is converted
  (`airplay_bridge.plan`). A stream nothing is known of - a zap during
  the cast, a cast from a list - is looked into before it goes to the TV:
  a quick look at its program map, a quarter of a megabyte, on a zap once
  the TV has paused the last channel (from the bridge, once ffmpeg has
  stopped and the provider had its moment), so a zap stays as quick as it
  was; what was found is remembered for the session by the address's
  hash, never while watching privately (`airplay_macos._look_into`,
  `airplay_bridge.QUICK_PROBE`).
- The app closed at start when it had been left on Radio: building the
  window filtered Radio's list before any of its rows was picked.
- Posters went blank after a while in Movies, Series, Mine, Search, a
  series' page and TV mode - the top of a long list first - and stayed so
  until the app was started again. The app keeps the pictures it used most
  recently in memory and lets the oldest go; a card asked for its picture
  only once, so one let go was never asked for again. It is now asked for
  again - from the disk cache, in a few milliseconds - and a picture that
  failed and rests for a moment is asked for again when the rest is over
  (`series_cards.ImageSource`, `LogoLoader.cooldown_left`).
- Updating to 1.6.10 could switch the app to the heart icon by itself; the
  icon is now the blue one until another is picked. A heart turned on by
  hand in 1.6.10 stays the heart.
- The app could crash as Settings opened, before anything had played, on a
  system whose language writes numbers with a decimal comma (Swedish,
  German...) and that sets `LC_ALL`: Nerd's check of the mpv options made
  its mpv core while the numeric locale was the system's, libmpv makes none
  then, and python-mpv crashed on the nothing it got. Every core is now made
  after the numeric locale is put back to "C", and the start puts it back
  as soon as Qt has set it (`players.numeric_c`).
- On Windows, an update whose installer Windows would not start - Smart
  App Control, an antivirus or a policy on the computer - was reported as a
  crash. The update window now says what stopped it, that nothing was
  changed and how to install it by hand (`winupdate.blocked_by_policy`).

## [1.6.10]

### Changed

- Supporting dopeIPTV is a tip and nothing else: once, any amount, and
  nothing given for it - the app is the same for everyone. The heart, the
  menu, About and Settings say "Leave a tip" in all 27 languages ("I've
  left a tip", "Ask for a tip now and then"), and Settings > General's card
  is Feedback and tips.
- The two themes and the app icon a supporter key opened are everyone's:
  Aurora and Dawn are picked like any theme, and the heart icon is a switch
  on Settings > General for anyone (off unless switched on; a supporter key
  from before keeps it on, as it was). A supporter key from a tip or
  monthly support before 22 November 2026 goes on working - the mark on
  the logo and in About, and no more asking.

### Security

- A log line that could not be masked - a message whose arguments do not
  fit it, a value whose text cannot be read, a fault in the masking
  itself - is no longer written as it was: a line saying one was withheld
  takes its place, and a traceback that could not be masked goes the same
  way (`core/log.py`, `WITHHELD`).
- A channel recorded or cast while it was watched privately kept its
  rewind buffer on the disk after the recording or cast ended, until the
  channel was left. The player now opens it again at that moment, its
  buffer in memory out of a disk's reach or none, as it does when private
  viewing is turned on (`core/dvr_pool.on_private_disk`).
- An update is installed only when its signed file names the release
  offered. A site or a mirror taken over could have offered an older
  release's signed file under a newer tag - a step back to a version with a
  known fault - since the signature covers the file, not the tag
  (`core/selfupdate.names_version`). A size beyond any release file is not
  fetched at all.
- An error report's cleaning missed an IPv6 address that ends in "::"
  (`2001:db8::`, `fe80::`) and left an IPv4's last three numbers after
  `::ffff:`; both go now, here and in the site's second cleaning.
- The report and feedback windows say what goes beside the text - the
  app's version, the system, what was picked, a supporter's mark, the hash
  of a code for answers - where they said "exactly what is sent" of the
  text alone.
- From a CodeQL scan: every TLS connection the app makes itself says
  TLS 1.2 as its least (Python's default already; now no build's OpenSSL
  settings can lower it), the app's own yt-dlp and its wrapper are this
  user's alone to run, and the ids and stamps kept in memory are SHA-256
  rather than SHA-1.

## [1.6.9]

### Fixed

- The window could stop for good while pictures loaded - a macOS hang
  report after an update, and the same on Linux. A poster or logo decoded
  on a worker held Qt's lock for its image plugins and waited for Python's,
  while the window's thread (an icon for a search field's clear button, any
  picture it loaded) held Python's and waited for Qt's. Each reader now
  finds its handler before it decodes, with Python's lock held
  (`core/workers.ready`); a test runs workers and the window's thread
  decoding at once.
- An episode playing shows its series' poster under the video, with the
  episode's name - the column followed only the list's pick, so it kept the
  last TV channel's logo, and its button would have started that channel.
  Every way an episode starts goes through it (the series' page, Continue,
  the next episode, TV mode, the phone, watch together).
- A series shows its poster under the video when it is clicked, as a
  channel or a film does: opening its page (from the Series place, a list,
  Mine, Search or Now playing) shows the series at once, and the episode
  picked on the page - one click, the arrows - follows there with the
  series' poster, plot and cast. The poster's button plays that episode
  (or the series' next one), never the list's row behind the page. The
  page's series_info answer is shared, so nothing is asked twice.
- Ctrl+C in the terminal the app was started from closes the window as its
  close button does (the player, recordings and settings let go in order);
  it was raised inside whatever Qt callback ran then and offered as a crash
  report. A second Ctrl+C ends the process at once.

### Security

- Private viewing writes nothing of what plays to a disk. A channel's
  rewind buffer, a cast's converted stream and a fetched subtitle go only
  to a folder in memory that swap cannot carry to a disk - no swap,
  encrypted swap or zram, or a tmpfs never swapped - or are not made at
  all: the channel plays with no rewind buffer, a cast that needs
  converting is refused with the reason, a subtitle reaches the player with
  no file. mpv's own rewind stays in memory too. Private viewing turned on
  while a channel plays from a disk buffer opens it again, and a cast
  converted on the disk is sent again under the same rule. A recording
  while watching privately is asked first.
- A cast's converter no longer waits for the window: each run - a cast, a
  seek, a recast, a reconnect - stops by itself within a second of private
  viewing beginning when its work is on the disk, and the cast is sent
  again in memory or not at all, also when it was on its way meanwhile. A
  private cast's work in memory is measured while it runs and the
  converter stops at its room, so a long film cannot fill the memory.
- The Apple TV's bridge serves this computer and the Apple TV alone: the
  first other address that asks for a run's stream, anyone else refused.
- A login of three characters or fewer is masked in the log as a word of
  its own.
- zram whose backing cannot be read no longer counts as swap that keeps
  nothing: private viewing then keeps no buffer in memory there.
- Trakt's browser sign-in takes an error only with the state it asked
  for, so another program cannot end a sign-in.
- TMDB can be turned off altogether: **Provider artwork, TMDB off** under
  Settings → Posters & info asks it nothing - no titles, no searches, no
  ids for Trakt or Simkl, no chart of the week, no picture moved onto
  TMDB's server. Provider artwork alone still asks TMDB for Trakt's ids,
  as before.
- The audit of the packages a release ships fails when it could not check
  them all, and a release is not signed until it passed.
- A channel watched privately from its start keeps its rewind buffer in
  memory only when the very folder it writes into is: no link, this user's
  own, 0700, on a file system in memory by the mount table - otherwise it
  has none, and no second connection is opened for the try.
- The phone remote refuses a Host that is no name of the home before it
  counts anything, so a web page pointing its own name at this computer
  cannot shut a phone out of its remote.

- The phone remote's key no longer crosses the network: the code's address
  carries it after its `#`, which a browser never sends, and the phone keeps
  it. Every request is signed with it (HMAC-SHA256 over the method, the
  address, the time, a nonce and the body; a minute's window, each nonce
  once), so someone reading the home network's traffic can neither use nor
  replay a request. A picture's address is signed for a quarter of an hour;
  an address of before, with the key in it, makes a new key at once (scan
  the code again); the calendar has a read-only key of its own. Phones that
  had the remote need the code scanned once more.
- A converted cast serves only the receiver it was started for.
- A channel watched privately from its start keeps its rewind buffer in
  memory on Linux (`$XDG_RUNTIME_DIR`, the user's own tmpfs, with a budget
  of its own), never on the disk; elsewhere as before, deleted as it is left.
- Watch together remembers, for the app's run, every message number taken in
  a room, so leaving and joining again takes no message twice; a member of
  an older app that cannot sign is said once.
- A profile's PIN is 4 to 8 digits, the parental PIN at least 4 characters.
- An answer read whole may be 32 MiB (was 256), a source's lists 512 MiB
  (was 1 GiB).
- core/dest_guard.py: the app's own requests - guides, pictures, the
  providers' and services' APIs, the rewind buffer, a cast's address - are
  checked where they land. A name that is not this computer's never reaches
  this computer, and one that is neither link-local nor a home name never
  a link-local host (a router's address, a cloud's metadata service):
  checked on the socket after it connects, before a byte is sent, so a DNS
  answer that changes (rebinding) is caught. A redirect goes on only over
  http(s), never from the internet into the home network, this computer or
  a link-local host - by its target as written and as it resolves - for
  requests' own redirects and the cast's by hand.
- core/ytdlp.py, core/ytdlp_pin.py, tools/ytdlp_pin.py: the yt-dlp the app
  may download is the release the build names. release.yml checks that
  release's `SHA2-256SUMS` with gpgv against yt-dlp's own signing key and
  writes its files' SHA-256s into the app; the app installs only those
  bytes and runs only a copy it marked itself. A checksum list downloaded
  beside the file is no longer trusted. A new yt-dlp comes with the app's
  next release or test build.
- tools/build_manifest.py, release.yml: the build jobs sign their file
  list with the build key alone (`DOPEIPTV_BUILD_KEY`, `BUILD_KEYS`) -
  never the update key, which now only the checksum step has. Without a
  build key a build calls itself modified and a tag's build stops.
- ui/mw_profiles.py: a kids profile is a boundary. Every playback goes
  through one check, whoever asks (a list, the phone, the remote API, Home
  Assistant, a link): never a file on this computer, a recording or an
  address opened by hand, never a row without a category or of one the
  source does not list. The phone remote lists no local files or
  recordings for it. A kids profile is made only once a grown-up's PIN
  exists, and is left for a grown-up's profile only with one; one made
  before, in a household with no grown-up's PIN, is never locked in.
- services/home_server.py: server mode's tuner needs its token, in the
  tuner's own address (`/t/<token>/`, every stream of its lineup under it) -
  Jellyfin, Emby and Channels take it. Devices are let in without the token
  only as the person says (Settings > Nerd > Remote and automation): the
  addresses listed, or every device on this computer's networks, which a
  server set up before keeps. The UDP search answers only those let in.
- providers/kodi.py: a Kodi typed as `https://` is asked over https, never
  over http with its login in the clear.
- core/stream_address.py, providers/client.py: a source on the internet
  never sends the app to a device of the home network - its streams, its
  pictures, its guide - unless the person lets that source in (its option
  "Addresses on my home network"); a multicast relay at home (udpxy) still
  plays.
- core/remote_api.py: a request under a Host that is not a home name, or
  from a page of another site, is refused whatever its token.
- core/net_bridge.py: at most 64 connections at once, and a request's head
  in ten seconds in all, before any work for it.
- core/recording.py: no link on the way into the recordings folder sends a
  recording elsewhere; a link where the file goes is a name taken.
- core/settings_files.py, ui/mw_settings.py, headless.py: a settings file
  that could not be made private is asked about before the app goes on
  (close is the default); server mode without a window does not start
  until `--settings-not-private` says so.
- core/events.py: turning private viewing on takes back the events still
  waiting that name what plays.
- core/report.py: a login told in words, a token without a name, another
  account's home folder and a phone number are cleaned out of a report too.
- ui/mw_sync.py: a new sync code from Settings > Sync - the old one's copy
  is deleted, the other computers join again with the new one.
- release.yml, nightly.yml: signing runs in the environments
  `release-signing` and `nightly-signing`, so the owner can require an
  approval and keep the update key there alone.
- services/home_server.py: server mode's page and `api/` take a token of
  their own (`nerd_server_admin_token`, never in a backup); the playlist's
  token, which every TV and player holds, opens the playlist, the guide and
  the streams and nothing else.
- Private viewing: the remote API's status and the events no longer carry
  the profile, the cast's device or a private playback's position and
  length; a private stream's address in the log is `<private>`.
- core/picture_files.py: a link inside a trusted picture folder is followed
  only while it stays inside (or leads to the person's own file); a file is
  looked at before it is opened, so a pipe or a device is never read, and
  opened without following a link swapped in since.
- Settings > General > Backup: a password has at least 10 characters, and a
  backup without one - it holds every login - is made only after a warning,
  Cancel the default.
- core/together.py: Watch together takes only signed members and only
  10-character codes. 1.6.7's codes of 8 and 1.6.8's unsigned members are
  refused; an old code is said to be one. Everyone in a room needs this
  version or later.
- core/report.py: an address that only begins as the version does
  (1.6.8.10) is scrubbed from a report; only exactly this build's own
  four-part version is kept.
- core/backup.py: a full backup may get a password (Settings > General >
  Backup, a field and its repeat). With one the file is encrypted -
  ChaCha20-Poly1305 under a key PBKDF2-HMAC-SHA256 makes of the password
  in 600 000 rounds, a new salt and nonce each time, the header covered by
  the tag - and a restore, from Settings or the welcome, asks for it: a
  wrong password or a changed file is one error, said and asked again.
  Key and file are worked on a thread of their own. Without a password the
  file is exactly as before, and old backups restore as they did. The
  design is in docs/SECURITY.md, "A backup's password".
- core/build_check.py: `secure` lets a service's address through only over
  https to dopeiptv.org itself (`SERVICE_HOST`; loopback for the tests) -
  an address on another host, or a name that only ends in it, is refused.
- core/report.py: `send` and `send_status` take the person's own values
  (`personal`) as a required argument, so the last scrub before anything
  leaves knows the source's names, logins and addresses as well as the
  patterns, whichever way a report was put together.
- core/selfupdate.py: an update's download follows its redirects by hand
  (`_get_https`): each address https, the build's kind sent to
  dopeiptv.org alone, five hops at most; it stops reading once more has
  come than the file is (`DOWNLOAD_MAX` when no size is given), and
  GitHub's checksum list stops at 1 MiB while it is read.
- core/sync.py: every sync request carries a credential from the code
  (`auth_of`, `X-Sync-Auth`, `Remote.of`) that the site keeps only a
  SHA-256 of; the first write with it binds the slot, and from then on a
  request without it - to read, write or delete - is turned down. A slot
  alone no longer lets anyone delete or replace a household's copy. An
  older app goes on syncing a slot until a computer with this version
  writes to it, then says the site turned it down until it is updated.
  The first round with this version puts the copy back even unchanged
  (`round_trip`'s *bind*, `State.bound`), so a household's slot is bound
  as soon as one of its computers has updated.
- core/together.py: each member of a room has an Ed25519 key of its own,
  its id the hash of the public key, and signs every message over the room
  and its exact bytes - nobody in a room can speak as another (1.6.8
  members' messages are taken as before, and protected once they update).
  A frame opens only at one of the padded sizes with zeros after its text;
  the relay's backlog at joining is not read and messages out of their time
  are ignored, so an old frame handed over again after a rejoin cannot move
  playback; what one member can cause is bounded (members listed, hellos
  answered, version jumps, seeks past a title's end). A room with an old
  8-character code says that it is easier to guess (`together_old_code`).
- core/together.py: members on 1.6.8, whose messages are not signed, are
  taken in this release only - 1.7.0 refuses them (`UNSIGNED_UNTIL`; a
  test fails once the version reaches it). An unsigned message never
  speaks for a member with a key, neither as its sender nor as who chose
  the state it passes on, and the log says once per room that an unsigned
  member is in it.
- Private viewing: for a playback that began private, nothing is kept or
  sent to its end even if private viewing is turned off meanwhile - stream
  health, stream details, the track and subtitle chosen for a title, a
  channel's audio delay and teletext page, the subtitle language, a
  series' season, the folder of a file opened by hand, radio-browser.info's
  click, Trakt's start after its lookup, a title cast again to a TV.
- Private viewing: a film, episode or recording watched privately is no
  longer marked watched (and sent to a media server, Trakt or Simkl) once
  it was stopped after private viewing had been turned off.
- Private viewing: TMDB is not asked about the title playing privately
  (`privacy.title_private`); the lists around it load their posters as
  before.
- Private viewing: a private channel's rewind buffer is deleted when
  another channel is watched, when private viewing ends and before the app
  has closed, and one left by a crash at the next start.
- Private viewing: the log no longer carries a subtitle file's name, a
  file's path or a stream's address for a private playback (the server's
  name only, `privacy.url_for_log`; a Chromecast's resolved address was
  logged unredacted), and the system is no longer told the title as the
  reason the screen stays awake.

- core/sync.py, ui/sync_review.py: sync can no longer reroute a playlist
  behind the person's back. Whoever held a household's sync code could
  change an existing playlist's proxy, extra headers, address rewrite,
  udpxy, catch-up address, backup addresses, own DNS server or trusted
  certificate in the synced copy, and the next round wrote it in without a
  word. These settings now never arrive by themselves: this computer keeps
  its own (a playlist new from sync comes without them), a card says which
  playlist and which settings wait, and Review shows each beside this
  computer's, with Apply and Keep mine. Nothing changes for anyone who
  never uses these settings. Found in a red-team review.
- media/players.py, core/recording.py: a playlist line that starts with a
  dash (`--log-file=`, `--include=`) is no longer read as an option by an
  external mpv or VLC or by the mpv recorder - it overwrote a file or
  loaded a configuration from another server; what is no stream's address
  or file's path is not handed to a player or the recorder at all.
- core/player_exec.py: ffmpeg and ffprobe, wherever the app starts them for
  a stream (recorder, casts, AirPlay, server mode), read only a stream's
  protocols - no `concat:`, `subfile:`, `unix:` or local files behind an
  address.
- core/net_bridge.py: the loopback proxy for a source's own DNS or pinned
  certificate asks for a key made for each run; another program on the
  computer cannot use it.
- core/rec_extras.py: the command after a recording, when it is a batch
  file on Windows, gets a programme's title as text only (`&`, `%VAR%`).
- core/recording.py: a recording's name leaves out control characters and
  Windows device names; a job's folder stays inside the recordings folder.
- core/backup.py: restoring a backup names server mode, adult channels
  through it and a sync code before anything is put back, and shows a
  command in full.
- The app's servers: a playlist's addresses are never written under a Host
  of the asker's choosing; at most 256 connections at once, 64 per
  address; server mode's answers time out when nobody reads them; the
  tuner's token-free endpoints are held to 10 requests a second per
  address; cast addresses carry 144-bit tokens compared in constant time.
- media/embedded.py, ui/cert_trust.py: the text over the picture (a
  station's title, a programme's or channel's name) and the "certificate
  changed" question show outside text as plain words, never rich text.
- core/selfupdate.py, core/winupdate.py: an installer takes no release that
  is not newer than the copy running; the download is a file of the
  updater's own; on Windows the installer waits in the user's local app
  data, not the shared temp folder.
- Builds: every binary the release downloads (libmpv for Windows, the
  AppImage runtime and tool, micromamba) is pinned by SHA-256
  (`packaging/build-inputs.json`, `tools/build_inputs.py`); Python packages
  come from a hashed lock; actions are pinned by commit and workflows are
  read-only by default; the update key is handed to one signing step in a
  job that builds nothing; CI fails on a known vulnerability in a shipped
  package (`tools/audit_deps.py`). The Flatpak ships urllib3 2.8.0 and
  certifi 2026.10.23 and no longer has logind access.
- core/stream_address.py: a channel's address from a provider or playlist
  is checked before it is played - only network media protocols from a
  network source, never an address that carries a filter graph, an edit
  list or an option. An `av://lavfi` address could make the player write a
  file of the provider's choosing (proven).
- providers/epg.py: the guide's index on disk is read by a restricted
  unpickler; a file planted in the cache can no longer run code.
- core/picture_files.py, core/svg_safe.py: a row's picture is read from
  disk only where the app's own pictures are - a logo naming `/dev/zero` or
  a network share (a Windows login hash) is never read; an SVG logo can no
  longer make Qt open files it names.
- core/_lazy_requests.py, core/workers.py: pictures, playlists, lists and
  API answers have a size ceiling far above any real one; an answer that
  never ends fails as a request does.
- services/notify.py: a notification shows a series' name as words.
- Private viewing: the system's media controls (MPRIS, macOS Now Playing,
  Windows) show "dopeIPTV" for a private playback - no title, programme,
  series or artwork, here or of a cast - and work as before; the remote
  API's status says `private: true` with no title or programme; a
  recording begun privately is not named in its events once private
  viewing is off.
- core/commands.py, app.py: a `dopeiptv://` link is read alone - nothing
  after it on the command line reaches the app or Qt, so a link cannot
  start server mode, play a file or load a Qt plugin; a link that asks to
  play an address is asked about first, with the server and the whole
  address shown (saved addresses, `--play`, `--channel` and channel links
  as before); what a second start hands over is size-limited and checked.
- ui/mw_queue.py: nothing dropped on the window plays while "Who's
  watching?" waits for a PIN; a kids profile adds a source by a drop only
  with a grown-up's PIN.
- core/pins.py: PINs are kept by PBKDF2 (600 000 rounds, a salt each); an
  old one still works and is written anew when next entered. After two
  wrong tries each further one waits, 5 s growing to 60 s, never a lock.
  An app up to 1.6.8 cannot read a PIN kept the new way.
- core/discord_rpc.py, core/tv_input.py: Discord status goes only to a
  Discord of the same user; lircd's socket is listened to only where
  another user could not have put it.
- services/media_session.py: an artwork address with a media server's
  token in it is no longer put on the session bus.
- Casting: what a device says about itself is bounded (SSDP, DLNA, mDNS,
  Kodi and Chromecast probes - no redirect, same host, capped sizes); a TV
  is remembered by its own id, so one that answers to a known name as
  another device is not cast to until picked, and each device's address is
  shown.
- Parental lock: a locked category's channel or film is no longer shown
  or played from History, Continue watching, Recently watched, the
  phone's Recent or Mine while the lock is shut; History keeps a title's
  category now, older rows are checked against the source's catalogue.
- Kids profile: a category for adults can no longer be reached by
  renaming it (the provider's own name counts too); Manage categories…
  lists only what the kids profile sees; About's seven taps turn Nerd on
  only from Settings, which already asks a grown-up's PIN.
- The sidebar search names a locked category without its channels.
- The phone remote forgets its play ids on a profile or source switch and
  checks Continue and History rows again when they play.
- Sidebar entry colours from sync or a backup are used only as `#rrggbb`:
  a crafted value can no longer inject style rules or stop the app from
  starting.
- core/xdg.py: only https addresses, or server mode's page on this
  computer, are opened in the browser - a service's answer cannot open
  `file:` or another program's scheme.
- providers/satip.py: a SAT>IP server can no longer make the app read a
  file of this computer, or a share on another host, as its channel list.
- core/safe_xml.py: no XML from a box, device or guide can declare
  entities, however it is encoded (UTF-16, UTF-7, a `]` inside a
  declaration).
- A provider's or device's text can no longer freeze the app with
  patterns that take quadratic time (M3U lines, titles, channel names,
  portal answers, guide fields).
- core/source_files.py: a source id from a backup or sync can no longer
  name files outside the cache folder.
- Find on my network follows no redirects and reads only short answers; a
  crafted HDHomeRun reply no longer ends the search, and discovery reads
  end on time.
- services/share.py: the shared guide no longer breaks on a guide that
  names a non-text encoding, and unpacks a cached guide a slice at a time.
- A number no real source sends no longer drops a whole source; a bouquet
  backup and `--port` are bounded.
- Words from a provider, guide, box, cast device or backup are shown as
  words everywhere - labels, tooltips, questions and messages; an
  `<img src="file:///...">` there could load a local file (on Windows a
  network path could leak the login hash).
- providers/enigma2.py, ui/box_tools.py: an Enigma2 box's screenshot is
  read up to 64 MB and decoded off the window's thread, only as the JPEG,
  PNG or BMP it says it is, refused before decoding when it claims a huge
  size.
- core/stream_address.py: yt-dlp never runs on a `ytdl://` address from a
  provider, box or web playlist; web streams opened by the person work as
  before.
- docs/SECURITY.md: the threat model - what is protected, who could attack
  and what stops each, the honest limits with their reasons, and how it is
  kept; SECURITY.md says how to report and what follows a report.
- core/log.py: logins outside an address are masked too - a query or an
  Xtream path without its address, a login header, a bearer token, a login
  written name=value, a box's MAC, a supporter key; control characters are
  shown, not acted on; log, crash and rewind-buffer files belong to this
  user alone.
- core/updates.py, core/ytdlp.py: dopeiptv.org is asked with no redirect
  followed; GitHub and the yt-dlp download follow redirects only over https.
- core/nerd.py: the VPN guard judges every spelling of an IPv4 address by
  where it goes; a file on a network share is not one's own file.
- core/num.py: numbers from outside are finite and range-checked and never
  raise.
- core/m3u_ids.py: many channels of one name no longer cost quadratic time.
- core/restream.py, core/rec_extras.py, core/rec_mp4.py: names in their log
  lines go through `for_log`.
- core/url_rewrite.py: rules nested past Python's limit are no rules.
- providers/oauth_loopback.py: Trakt's browser sign-in checks its state;
  stray and silent requests are ignored, Cancel and the time limit always
  work.
- services/share.py: no login reaches another device through a logo, a
  source's name or the guide's icons and links.
- core/mqtt.py, core/events.py: a broker that never stops sending holds
  nothing, and Home Assistant's commands are paced.
- core/instance.py: the command socket is never in a shared temporary
  folder.
- core/supporter.py: only a key exactly as it is written checks out.
- core/backup.py: the PIN's wrong tries stay on this computer; shaders,
  other networks, a log file and watch-history sign-ins are named before a
  restore.
- core/player_exec.py, core/platform_windows.py, the installer: Windows'
  own tools are started by their full path, and ffmpeg and mpv never come
  from the current folder or a batch file.
- core/stream_address.py, providers/client.py: a source on the internet
  hands out media streams only (http(s), rtsp, rtmp and its kin, rtp,
  srtp, udp, srt, rist, mms) and never a host on this computer or a
  link-local one, in any spelling - its pictures and its playlist's own
  guide address neither. Home sources, playlist files, the person's own
  rewrite rules and udpxy, and AceStream lists through the engine on this
  computer play as before.
- providers/epg.py: the guide's index is plain data with no code in it;
  an older app's pickled index is never read and is rebuilt from the guide.
- core/settings_files.py: a settings file that cannot be kept private (a
  drive without permissions) is logged by name and said once in the window.
## [1.6.8]

### Security

- core/report.py: `send_status` runs the pattern scrub on exactly what is
  sent, whichever caller built the text; `_KEYVAL` takes quoted and JSON
  values (`_hide_value` keeps the quotes), `_AUTH_LINE` an Authorization,
  Proxy-Authorization, Cookie or Set-Cookie line, `_BEARER` a bearer
  token, `_HOST_PATH` an address with a path and no scheme; reports and
  replies go over https only (`build_check.secure`, loopback for the
  tests) and follow no redirect.
- core/privacy.py: a playback's key compared as text (an int and a str
  key of one title were two playbacks); `private_key` for a store that has
  no kind at hand - services/resume.py keeps no resume point of a private
  playback going on, and `for_log` names no title while one goes on.
  ui/mw_trakt.py `_watch_accounts_start`: Trakt and Simkl are asked of the
  playback (`playback_private`), not of the switch alone.
- core/selfupdate.py: a build with no release key raises `upd_err_unsigned`
  in `signed_asset` instead of trusting the site's checksum.
- core/together.py: room codes of ten characters (`CODE_LEN`, about 50
  bits) stretched by 600 000 rounds (`STRETCH`); one of eight (`OLD_LEN`)
  still derives its room with `OLD_STRETCH`.
- core/sync.py: a counter sealed in every copy (`counter`, an entry of its
  own category `~` that an older app carries on), one more on each upload;
  a copy below the one this computer has seen is told (`RoundResult.older`,
  `sync_err_older` on the Sync page and as a message) and this computer's
  put back. HKDF refuses a length it cannot make.
- core/sync.py and core/together.py: https only (`build_check.secure`) and
  no redirect followed.

## [1.6.7]

### Fixed

- Settings -> Reset all: the follow file and a staged restore were left;
  the cache (pictures, guides and their indexes, the local library's
  index, frames, subtitle copies, the popular chart, rewind buffers), the
  logs and the app's own yt-dlp are now emptied too (core/reset.py) - on
  the window's way out once the player and workers have let go, and again
  at the next start before anything opens them (a `reset-pending` marker
  beside the settings files carries what to keep). Only a folder of the
  app's own is touched, links are never followed, and the recordings'
  folder is kept wherever it is.
- Posters: a card switching from the provider's picture to TMDB's showed
  the fallback for a moment, then the same picture again; it keeps the
  picture it shows until the new one is loaded (media_cards.card_picture).
- Settings: a card made again (Profiles after a removal, Nerd's lists, a
  source's page) left deleted controls in its page's column, and the next
  page built failed with "wrapped C/C++ object ... has been deleted" (an
  error report from 1.6.6).
- macOS: each .dmg's Info.plist names the oldest macOS it runs on (15.0
  Apple Silicon, 14.0 Intel) instead of 11.0, so Finder no longer opens it
  on a Mac where it then fails.

### Security

- core/settings_files.py: dopeiptv.conf and the resume, follow and cache
  files are narrowed to 0600 and the app's folder to 0700 at start (the
  window and `--server`), a missing file made empty at 0600 first; modes
  are only narrowed, never a macOS plist, nothing on Windows.
- core/instance.py: without $XDG_RUNTIME_DIR the single-instance socket
  lived in the shared /tmp under a guessable name, and a Windows pipe is
  the machine's - another account could take the name and hear a second
  start's command. Linux now uses a 0700 folder of the user's own in
  their cache (one another account owns is not listened in); Windows'
  pipe name carries a random word kept in the user's local app data.
- Server mode: `own_networks` leaves out tunnels (point-to-point, Ppp,
  Virtual; tun, tap, wg, ppp, utun, ipsec, tailscale, zt by name) and
  `LocalNetworks` keeps only the home's (RFC 1918, link-local, ULA, a /16
  or /48 at most), so a VPN's subnet, a public network or carrier NAT no
  longer reach the tokenless tuner; the tuner refuses an Origin or a
  cross-site/same-site Sec-Fetch-Site and is answered before the lock-out,
  which never counts this computer or a web page (the phone remote's too);
  `.fritz.box` and `.ts.net` join the home suffixes, a refused name logged
  once, and a refused address too (`refused_address`), with the way in:
  Nerd > Network > Other networks.
- services/share.py: the remote API's `/playlist.m3u` and `/stream/...`
  leave out hidden, locked and adult channels through one rule with server
  mode's lineup (`kept_out`); a source whose filters cannot be read is left
  out.
- Outside addresses (a `dopeiptv://` link, `--play`, the remote API's url,
  Open address…) are played and cast without the active source's Nerd
  headers, referer, user agent, proxy or route unless on its own server
  (`nerd.same_server`, play's `outside`, `set_cast_source`'s `outside`).
- providers/epg.py: a DOCTYPE with an internal subset is refused wherever
  it sits in the prolog (expat reads it up to the root), and a download
  or its gunzip is cut off past 2 GiB (`GUIDE_DOWNLOAD_MAX`,
  `GUIDE_UNPACKED_MAX`, `GuideTooLarge`).
- core/updates.py: the Releases channel refuses a test build from the
  site's releases.json (GitHub asked instead) and from anywhere in
  `fetch_update`.
- Labels showing a provider's, guide's, box's or server's words are
  `PlainText` (a title with markup could resize panels or show a picture
  from the disk); `widgets.plain_text` for what has no plain mode.
- AirPlay: a run's folder names its copy (`airplay-<pid>-...`) and the
  sweep ends only a gone copy's ffmpeg, never another running copy's cast.

### Added

- Server mode: Channels for adults (`nerd_server_adult`, off): on, the
  lineup, the page's categories and the remote API's share hand out
  channels and categories for adults too (`kept_out`'s *adult*, `Config.adult`,
  the page's `adult`); hidden and locked ones never.
- Send feedback and the error report window link to the privacy policy
  (`feedback_dialogs.privacy_link`).

### Changed

- Module splits, no behaviour change: the Settings pages' builders
  (ui/set_watch.py, set_content.py, set_services.py, set_system.py,
  ui/about.py), the lists, timeshift, the local library, the queue, the
  guide's loading, the pane following what plays, the cast window and its
  dialogs, going back during a cast, multiview's cell and window, the
  feedback and backup windows; dead code and 35 unused strings removed.
- The window's build: `_build_ui` calls its parts in their old order, made
  in ui/mw_build.py and ui/mw_build_detail.py (main_window.py 4818 -> 3656
  lines).
- The player: the pop-out mirror, the overlays over the picture, the
  visualiser, equaliser and night mode, the sleep timer and number entry,
  stats for nerds, and tracks and subtitles are mixins of their own
  (media/popout_mirror.py, player_overlays.py, control_icons.py,
  audio_effects.py, sleep_timer.py, stats_overlay.py, tracks.py;
  embedded.py 4628 -> 2638 lines).
- CI installs ffmpeg and desktop-file-utils, so the tests that need them
  run there too.

## [1.6.6]

### Fixed

- Flatpak: every start crashed from 1.5.0 on, importing PyQt6.QtNetwork -
  Qt's network library links Kerberos' GSSAPI library (libgssapi_krb5),
  which the freedesktop runtime does not carry (#36). The manifest builds
  MIT Kerberos before the app, and the build imports every Qt module the
  app uses (tests/test_flatpak_manifest.py keeps that list to the code's),
  so a missing library stops the build rather than every start.
- core/instance.py: a QtNetwork that cannot load no longer stops the app -
  the second start opens a window of its own instead of handing its
  command over (UNAVAILABLE), and says why in the log.
- providers/epg.py: with no provider (the first start's OfflineClient) the
  guide was downloaded from "/xmltv.php" - no address - and the log said it
  failed, the notices too when the pool was slow. `has_source` / `can_load`:
  the window loads no guide with nothing to load it from, and a download
  without a source raises `NoGuideSource`, said nowhere.

### Build

- The Flatpak leg is no longer experimental: the bundle is installed and
  run in its own runtime - `--self-check`, then a start on a virtual
  screen that must still run 15 s later - and a release whose Flatpak fails
  is red (a test build names it missing). The build's own import line runs
  in the SDK, which carries more than the runtime, so it could not have
  caught #36.
- `--self-check` loads every Qt module the app uses (`QT_MODULES`, QtDBus on
  Linux) in every package's CI.
- The Flatpak container's `/var/lib/flatpak` is a volume of its own: once
  Flathub had a newer SDK, updating the image's copy failed ("Invalid
  cross-device link") and 1.6.5 went out without a Flatpak.

## [1.6.5]

### Added

- Settings > Picture and sound: **Subtitles on live TV**. Off, live channels
  start without subtitles - a channel's DVB or teletext subtitles in the
  language asked for are no longer turned on by themselves - while films and
  series still get them; the player's menu turns them on when wanted. On by
  default, as before; each profile's own.

### Changed

- Supporting dopeIPTV is a tip or monthly support: the
  heart, the menu and Settings say so in all 27 languages ("I've supported",
  "Ask for support now and then"), and the heart opens the new support page
  on dopeiptv.org (a tip of your choice, fixed monthly support, GitHub
  Sponsors), where the supporter key comes after paying. The software
  catalogues' "Donate" link is gone.
- AirPlay: an Apple TV plays a channel live. Going back in it - the rewind
  buffer, the archive, the steps and the timeline, from the card, the phone
  remote or the media keys - is no longer offered there: each step was a
  new stream the Apple TV started over, slow and with its sound out of
  step. Pausing, films and episodes work as before; a Chromecast goes back
  as before.

### Fixed

- An Xtream provider that refuses the login no longer crashes the app as
  the categories load ("'str' object has no attribute 'get'"). The panel
  answers a list with its refusal instead of a list; that is now a failed
  load - the lists kept from before stay, else "Wrong username or password"
  - and never stored as the list.
- Settings sync: two computers that each had a playlist called "default"
  - the one a version before playlists made from its settings - of another
  provider on each no longer lose one of them when the second joins. Its
  playlist used to become the first computer's provider, with its own
  favourites under it. Now each keeps its own and gets the other's beside
  it; the playlist kept here under another id in the copy is noted in
  `sync_source_ids`, and the next round sends it at once.
- A source's Type changed in Settings no longer takes another kind's
  address and login with it. The Xtream address, user name and password
  stayed in the fields of every type picked after it (Jellyfin, Tvheadend,
  a box found on the network), and the page stored the source straight
  away as the new type with that login. Each type now keeps its own
  address and login (empty until filled in), the type picked back brings
  back what it had, and a source is stored as a new type only once that
  type's own fields are filled in. The same in Add source and the welcome.
  Only looking through the types, without filling any in, changes nothing
  and no longer ends in "This change was not saved".
- Mac: the app's text is in the system's own font (San Francisco). The
  style asked for "SF Pro Text", a name macOS does not list, so Qt searched
  every font at start (about 70 ms) and fell back to another face.
- Send feedback fits the screen: with answers to earlier feedback, "Something
  does not work" and the preview open it was taller than a laptop's screen,
  could not be made shorter and hid Send under the Dock. It is now at most
  nine tenths of the screen's height, what does not fit scrolls, and Cancel
  and Send stay at its foot. It opens centred over the window and wholly on
  the screen: over a window low on a Mac's screen it opened half under the
  Dock.
- M3U sources: a channel keeps its id when the provider adds, removes or
  reorders channels. Ids used to be the channel's place in the list, so one
  channel added at the top moved every favourite, hidden or renamed channel,
  own number and reminder onto the channel next to it. The first start after
  the update reads the list as before; the start after that moves everything
  stored for the source - in every profile - to the new ids (by the address
  or name kept with it, else its place, which is what it showed until then).
- Restoring an older backup on a computer that syncs no longer takes
  anything from the others: the restored computer joins sync again as a
  new one, so the other computers keep what they have and their newer
  changes come back to it. The restore window says so while sync is on.
- Server mode: the tuner's addresses (the HDHomeRun endpoints, which need no
  token) answer only when asked by an address or a home name - a web page
  can no longer reach them by DNS rebinding and read the lineup or start a
  stream. Plex, Jellyfin and Channels ask by address and are not affected.
- Casting: going back in a channel says so on the card - "Going back…" and
  where to, fetched from the archive - and "Back to live…" for live, until
  the TV plays it; no more Playing for the old stream meanwhile.
- Settings sync: the same playlist added by hand on two computers was sent
  to the site again every other round, for ever, and a new password on one
  never reached the other - they are one playlist now. A history list that
  is full on one computer no longer removes the oldest titles on the
  others, and what a round brought in is kept even when the window closes
  right after it. A second profile's theme that arrives by sync is shown
  at once.
- The decision card and the messages panel take a new theme's colours
  straight away.
- TV: the channel names' column is as wide as the category's longest names
  need, up to 40 % of the row - long names are no longer cut at a fixed
  width, and a category of short names leaves the room to what is on. A
  name that is still too long shows whole in its tooltip.
- TV: a channel's name in the list no longer loses its last letter ("BBC
  Eart") on a scaled screen - Windows at 125 or 150 % drew it a pixel or two
  wider than it measured and the rest was cut off (#35).
- AirPlay: a stream the Apple TV is still loading - a cast just begun - is
  no longer sent again after ten seconds of buffering: that only started it
  over (it went back a few seconds at the start). A new stream has 45
  seconds to start; once it has played, ten seconds stuck is a stall as
  before.

## [1.6.4]

### Changed

- Casting has a new look. While a cast runs, a card stands where the video
  was: the channel's logo or the film's poster, what is on or which episode,
  the TV it plays on, and how it goes there - Playing, Paused, Buffering…,
  Reconnecting… or Not playing with Try again. Big round buttons for
  play/pause, 30 seconds back and forward (on a channel where going back
  works) and Stop, the timeline with LIVE, the volume, and the tracks,
  timeshift and cast window as small buttons. It fits a narrow column and
  sits centred in a wide one, in every theme.
- The player has a cast button of its own, and the cast window opens with
  the TV used last on top and picked: one more click, or Enter, casts to it
  ("Cast to Living room TV").
- What plays on the TV is marked "On TV" in every list and place - TV,
  Movies, Series and a series' page, Local files, Recordings, Radio and
  Mine - and the sidebar logo's jump to what plays goes to it while a cast
  runs.
- AirPlay (macOS): the AirPlay window opens with Apple's button right under
  the pointer, ready to click, and lists Apple TVs first.

### Fixed

- Casting: the card says Playing as soon as the TV plays, also while a seek
  is still on its way (it stayed on Starting…); going live during a seek no
  longer says "Cast failed: Casting stopped." - the newer send simply takes
  its place. The tracks button shows only for a Chromecast: on an Apple TV,
  a DLNA TV or a Kodi its menu held only the cast window, which has its own
  button.
- AirPlay: going back in a channel while it is cast starts sooner - the
  moment gone back to is handed to the Apple TV once its first segment is
  ready, not three (there is no live edge to keep back from). "The Apple TV
  has not reached this Mac" no longer comes after every seek: the time the
  Apple TV has to reach a new stream starts with that stream. The AirPlay
  window opens at the top right of the cast card, and floats over the app
  only while it is in front - not over other programs.
- The messages panel was laid out before its new rows were shown: a long
  message was cut off at the top and the foot, and two were squeezed over
  each other. Each row is now shown as it is added and the panel is as tall
  as they are.
- macOS: the pointer hides again over the video after two seconds, in the
  window and in full screen. With the picture drawn on its own thread
  (1.6.3) macOS put the arrow back over it; it is now hidden the way a
  video player on the Mac hides it, until the mouse moves.
- A right click (or the menu key) on a result on the Search page opened no
  menu and sent an error report instead; the menu is back.
- A cast that gets stuck buffering recovers by itself: after ten seconds
  that nobody paused, the TV is sent the stream again from where it was -
  the channel at the live edge, or where the rewind buffer or archive had
  it, a film from its position - at most twice, then the card says so with
  Try again. It goes the way the cast's own controls go, so it never opens
  a second connection to the account, and it does not try by itself while
  something else uses the connection. Every stall and try is in the log.
- The phone remote while casting (Chromecast, a TV, Kodi or AirPlay) shows
  what plays on the TV, says "Casting to …" and drives the TV: play and
  pause, stop, seeking a film, channel up and down, and the TV's volume and
  mute (an Apple TV keeps its volume to its own remote, so the slider is not
  shown). It said "Nothing is playing" before - and Play started the player
  on this computer beside the cast, a second connection to the account. The
  system's media controls and keys, Home Assistant and the remote API follow
  the cast the same way.
- The sidebar logo's jump to what plays lands on it exactly: a recording is
  picked in Recordings (it picked the first one), and a local file deep in a
  long folder is scrolled into sight (it was picked far below the window).
- The rows over the lists - Recently watched, Continue, My stations, what
  records now - play on one click only with autoplay on (Settings ->
  Playback), as the lists do; otherwise a click picks and a double click
  plays. Popular right now in Series still opens a series' page on one.

## [1.6.3]

Room for the list, a guide that follows the category, and every place in the
same new look.

### Added

- Phone remote: a live channel in the rewind buffer can be gone back in
  from Now playing. Its bar runs from as far back as the buffer reaches to
  live; dragged, the place under the finger shows as how far behind live
  ("−4:12") and one seek goes when it is let go; the player's skip steps
  work in the buffer (forward no further than live), and Live - lit at the
  live edge, else showing how far behind - goes back to live. All of it
  through the DVR row's own paths in the player's buffer, never a second
  connection; with the buffer off, on an HLS channel or anything not live,
  nothing new shows. The state carries it small (`dvr`: behind live, how
  far back, at live, still filling, when), reckoned on by the clock on the
  phone and told again only when that would drift, so the poll's 304 holds
  while a channel plays behind live. Mirrored right to left; three new
  words in all 27 languages.
- Record in TV mode. Options has a Record tile: it records what plays
  through the player's record button's own path (from the rewind buffer or
  the player's stream, no connection of its own) - also while TV mode's
  page is in front of the picture - and while that recording runs it says
  "Stop recording · 12 min" and asks before it stops it; it cannot be
  pressed while nothing live plays. A REC mark (a red dot and REC) sits
  over the picture while a recording runs. The app's questions while TV
  mode is on - a recording's, a zap's - are TV mode's own: large, in a
  window over the full screen, answered with the remote's arrows, OK and
  Back (a game controller, LIRC and the phone's remote too). The phone's
  TV-mode remote has a Record pill in its More fold, asked first as Now
  playing's Record is (a long press asks anyway); while a recording runs,
  its red dot and time show it instead.
- Reply to an answer to your feedback. When dopeIPTV asks for more - an
  answer that lets you reply - a box shows under it in Answers to
  feedback; your reply goes with the same random code as the report and
  nothing else about you, cleaned the same way as feedback. One reply per
  answer: then it waits for the next answer, which the app asks for soon
  after, as after new feedback. The card reads as the conversation - what
  you wrote, each answer, your replies - and your own words stay on this
  computer. A conversation that is closed says so.
- Local files notices changes on disk by itself (#34): a file renamed,
  added or removed shows a moment later without Rescan, in place - the
  scroll and the row you were on stay where they were, and a folder that
  went away says so quietly. The folder shown and the library's folders
  are watched (up to 2000); a share over the network, where no word comes
  of what another computer did there, or a bigger library, is read again
  lightly every few minutes while Local files is on screen. Rescan and F5
  stay for "now".

- A recording you watched to its end says so in Recordings (Watched), and
  its menu marks one watched or not watched by hand - each profile its
  own, kept on this computer. A recording made from now on keeps its
  channel and when it began beside it, so Recordings can say them; its
  menu also opens the folder it is in.

- Room for the list. The places in the sidebar fold into a compact block
  of icons at its top - the small arrow under them, or Settings >
  Appearance - so a long list of categories has the room again; the entry
  you are on stays lit, a recording's dot and the other marks stay on
  their icons, and the arrow unfolds them. The icon rail is as it was.
- Guide, Search, Local files, Radio and Recordings can each be taken out
  of the sidebar; their places still open from their shortcuts, the
  command palette and the menus, and the app never opens on one you took
  out.
- A right click on a row's heading - Recently watched, Continue, Popular
  right now, Recording now and next, My stations - hides it at once, and
  a note says where it comes back (Popular right now keeps its one switch
  on Settings > Posters & info).
- Just the list, on Settings > Appearance: no rows over TV, Movies, Series
  and Local files, smaller headers with the count beside the name, Movies
  and Series as rows and TV compact - your own choices are kept, and
  everything is as you had it once it is off. "What the places show" on
  Settings > Appearance holds all of it, each profile its own.

### Changed

- A running recording stays on the activity line at the sidebar's foot
  for as long as it runs, instead of a note for a few seconds. A click on
  it asks "Stop recording ...? What has been recorded so far is kept." -
  Stop recording or Keep recording - and nothing stops without that
  answer; with several, the panel lists each with its own Stop recording.
- The sort's menu says what every category follows - "As in all
  categories (Provider's order)" - and the order picked is checked in it;
  "Default" is called Provider's order, here and in Settings; A→Z is the
  language's own (A→Ö in Swedish).
- Every place's header is one line at one height: the category's name
  small and calm at its start (cut with "…" to its room, never over
  anything), the way back before it where there is one (Local files,
  Recordings, Radio), then the filter, the sort - its mark alone, the
  order in its tooltip - and Grid / List. The big title is gone; the count
  is in the status line.
- The source's name over the categories is gone: the avatar at the
  sidebar's foot opens the same menu, and the status line names the
  source.
- Recordings: grouped by day, the newest first - Today, Yesterday,
  Earlier this week, Last week, then by month - under headings over the
  grid and the list alike. The sort's menu puts them oldest first, by
  name, under their channels, the longest or the largest first, and has
  Unwatched only at its foot; the choice is kept.
- Local files: a sort for every folder - by name A-Z (as before) or Z-A,
  the last changed or the oldest first, the largest first, by type -
  folders always first, the choice kept; in the library the last changed
  first is the newest added. A folder read bit by bit is put in order once
  it is all there, and what changes on disk keeps that order.
- Phone remote: More opens on an even row of three tiles - Subtitles and
  sound, Sleep timer, Record - each its icon over its words, the next
  programme under them; Record turns red with its time while a recording
  runs (a tap asks to stop it) and the sleep timer shows its minutes. TV
  mode's remote has the same three tiles in its fold.
- Movies: a film no longer opens a page of its own in the middle pane,
  which said again what the detail column says. A click picks the film
  and the detail column shows it - with Continue, how far it got and the
  time left for one under way; a double click or Enter plays it, as in the
  lists; a card in Continue goes on from where it stopped. Popular right
  now's cards are picked and played the same way.
- The Phone remote window closes by itself once a phone has connected,
  and a note says so - its job is done; open it again for another phone.
- When the Next episode card comes can be set in seconds too - 10, 20, 30
  or 45 s before the end, besides 1 to 10 minutes (Settings > Playback).

- macOS draws the picture on its own thread by default in a release too,
  as Linux and Windows do (a release there drew on the window's thread
  while the own thread was tried in test builds). Settings > Picture & sound and
  DOPEIPTV_VIDEO_THREAD=0 still turn it off.
- Closing multiview yourself (its window, or the Multiview entry again),
  the cell you were following - the one you hear - goes on in the window:
  a live channel as a zap, a film or an episode where the cell got to,
  every cell's connection let go first. Not when multiview made way for
  something you played in the window.

- The Guide follows the category you pick in the sidebar: with the guide
  open over TV, picking Movies, News or any other category (or arrowing
  through them) shows that category's channels in the guide, which stays
  open - before, it closed and the category's channel list came instead.
  A folder of favourite channels works the same.
- A double click on a TV category (or a folder of favourite channels)
  opens the guide on it, and its menu has Show in the guide: one click for
  the channels and what is on now, two for the whole guide. Double-clicked
  again, the category the guide shows goes back to its channel list.

- Local files is a place of the new look, like Mine, TV, Movies and
  Series: the folder's name ("Local files" at the top) with how many
  folders and files it holds, a way back to the folder above ("Back to
  Films" - and the mouse's back button, Backspace), the filter, Rescan and
  the Folders / Library switch in its header, then "Continue" - the files
  in progress under the folder, from where you stopped, without the resume
  question - and the folder's folders and files as rows with their
  pictures, size and, once played, length. The library shows its series,
  films, folders and music as posters or rows (Grid / List, remembered).
  Everything the list did stays: a file plays on through its folder, the
  menus and the queue, the search through the subfolders, a library's
  series page, the phone remote's Local files. On a narrow pane the
  controls take rows of their own under the title.

- Recordings is a place of the new look too: the folder's name with how
  many recordings and what they take on the disk, the filter, ⋯
  (Scheduled recordings, Series recordings - Settings > Recording -, a new
  folder, the folder itself, another recordings folder, clear the finished
  ones) and Grid / List in its header; "Recording now and next" at the top
  - what records, with its red mark and how long it has run, and what is
  to come, soonest first, each with its stop, edit and cancel in its menu;
  then the recordings as rows or 16:9 cards: a frame of each (found once,
  never of one still recording), else its channel's logo, with its
  channel, day, length and size and how far you watched it. A recording's
  name no longer repeats the date its file was named with. Active &
  scheduled and Upcoming show their recordings with their state (REC with
  its time, Scheduled, Done, Failed and why). Everything the list did
  stays: play, play in mpv or VLC, rename, edit info, move, delete, the
  scheduled recordings' own actions, the detail panel.

- Radio is a place of the new look as well: the list's name - Most voted,
  a country - with how many stations (or countries, languages, genres) it
  holds, a way back to the countries while one is open ("Back to
  Countries" - the mouse's back button, Backspace), the filter (under
  Search the whole directory's search, as before) and Grid / List in its
  header; "My stations" as a row of small cards over every list of
  stations, then the stations as rows or tiles with their logos, where
  each is from and what it plays, a star on your favourites, the one
  playing marked with what it says is on. The countries show their flags
  and how many stations each has. Everything the list did stays - the
  menus, favourites and their folders, the station's website, the detail
  panel - and nothing more is asked of radio-browser.info than before.

- macOS draws the picture on a thread of its own too, as Linux and Windows
  do: Qt cannot hand its OpenGL to another thread there (AppKit stops the
  app), so the render thread draws with an NSOpenGLContext of the app's own
  - attached to the window and kept up to date on the main thread, drawn and
  flushed on the render thread under its lock (media/video_macos.py). Any
  fault falls back to the window's thread as before; the release build's
  self-check draws through it on the macOS runners.

- Settings' group "Accounts and integrations" is "Services" - one word like
  the others, so it fits the sidebar in every language (it was cut off).
- Movies' and Series' cards show a favourite's star and Watch later's clock
  after the title, as the TV place's rows show a favourite channel's star -
  the same marks everywhere; a star given from the menu shows at once.

### Fixed

- The preferred subtitle language was chosen but not shown when the
  stream tagged its track another way than the setting keeps it - Swedish
  is kept as "swe", many streams say "sv" or "sv-SE". The app's own
  subtitle and audio languages now go to mpv every way a stream tags them,
  and a track counts as in the language whichever it uses, for every
  language the app knows (channel_prefs.all_spellings, same_language).
- macOS: the app could crash when a sound device came or went - an AirPlay
  device found nearby, headphones - inside libmpv: its CoreAudio output is
  handed the system's device change after it has gone. The player now asks
  mpv for its AVFoundation output first, which listens to no device change,
  and CoreAudio after it (a libmpv without it, or a Nerd mpv option of the
  person's own, as before).
- Local files with no folder added said another place's category ("1") as
  its folder, and offered no "Add folder": only a folder the sidebar has
  picked is its folder now.
- The phone remote's Radio was empty for anyone who had kept no station:
  it showed My stations alone. Now the most voted stations show under
  them (alone when none is kept), asked once and kept five minutes.
- macOS: the app hung for good going into or out of TV mode (from the
  window or the phone remote), and could going into or out of full screen,
  while something played. AppKit draws the picture's view itself during
  the full screen transition and takes its OpenGL context's lock there and
  then, on the main thread that held Python's lock as it asked; the
  picture's render thread, in a frame, held that lock and waited for
  Python's. Such window changes are now made with every picture's frame
  ended first and the next held back until the change is made
  (media/video_macos's `window_change`, `WindowChanges` on the main window,
  the pop-out and multiview).
- An answer to your feedback not yet read is said again as soon as the app
  starts: the message was kept only while the app ran, and after a restart
  it came back only once the site was asked again - for a report already
  answered, up to two hours later.
- Mine played a title, a channel or a station on one click whatever the
  autoplay setting said: its lists now follow Settings > Playback as the
  others do - with autoplay off one click picks and a double click or
  Enter plays (a double click always does); New episodes still open a
  series' page on one click.

- The jump to what plays (the sidebar's logo, Now playing) found a radio
  station only when it was in the list on screen: it now goes to Radio and
  the list it was played from - a country, language or genre opened again -
  or My stations, and picks the station there.

- Mine > History: several rows can be picked (Ctrl or Shift and a click -
  nothing plays then) and taken out at once with Delete (a Mac's delete
  key) or Remove in the menu of one of them; a click on its own plays as
  before.
- A series' page put Up next on E1 while E2 played, until a minute of it
  had played: what plays now is where you are (a started episode further
  on still comes first).

- macOS: hovering the timeline over the video, the time under the pointer
  went behind the bar while the picture had its own thread (the picture's
  own view is over the window's widgets there); the time is now a small
  window of its own, always on top. Linux and Windows are unchanged.

- An answer to your feedback could take hours to show: the app asked for
  answers every quarter of an hour on the first day and every six hours
  after. It now asks every five minutes on the first day, every two hours
  after, and whenever the app comes to the front - an answer written a
  moment ago shows when you switch back. An answer still unread when the
  app starts says so again in the activity panel (it stays there until
  read), not only by the count in the menu; read however the window was
  opened, the message goes.

- Recordings: the Delete key did nothing in Upcoming; it cancels and
  removes the recordings to come picked there, as in Active & scheduled.

- In a right-to-left language, the muted line under a Local files card
  that began with a Latin name (an artist, an album) was laid out left to
  right, its parts in the wrong order; it reads from the right now, each
  part whole.

- Local files: a folder holding only video files got no posters or frames
  (only one with subfolders did), and a clip shorter than two minutes never
  got its frame; Folders picked while the library was still being read
  could end up showing the library; the status line called a folder's
  files "recordings".

- Enter in a list (TV's channels, Movies' and Series' rows) plays the row
  picked, as a double click does; it did nothing unless a channel number
  was being typed.

- With the player muted, another program's sound (Spotify) crackled at
  every channel change: the player opened a new stream to the system's
  sound server for each channel, muted or not, and the sound server
  renegotiated. While muted it now opens none (mpv's null output keeps the
  time); unmuting brings the system's output back, or the one your mpv
  options name, with the sound track you had picked.
- Nerd > Diagnostics said "Window thread" before anything had played on a
  computer that draws the picture on its own thread: it now says the own
  thread starts with the first video.

### Removed

- The DOPEIPTV_VIDEO_THREAD=force test switch: forcing Qt's own drawing onto
  the render thread crashes on macOS (AppKit allows it only on the main
  thread), so macOS gets a drawing path of its own instead.

## [1.6.2]

A new look: the sidebar is the app's structure - Mine, TV, Movies and Series
as places of their own, each with the same header - and the app opens where
you left off.

### Fixed

- Going from a grid back to rows (Grid on and off, or Movies' posters and
  then TV) left an empty strip to the left of the channels until the app
  was started again.
- A place's header: the filter, the sort and the Grid / List switch are
  one height and in one line (the filter stood taller and higher on
  macOS); a long category name is cut with "…" and shown whole in its
  tooltip; on a narrow pane the sort shows its mark alone, so the posters
  never run past the edge. The TV place's header and Recently watched line
  up with the filter and the channels under them, and a row of small cards
  fades out at an end with more that way.

### Changed

- Phone remote: TV mode's remote fits the phone it is on. The d-pad takes the room left below Now playing - bigger on a tall phone, with the volume and channel rockers under it, beside it on a small one - and on its side the keys sit next to it; from 320 x 568 up nothing scrolls as it opens, the safe areas stay clear and every key is 44 px or more. Play/pause and mute sit with Back and Options, the touchpad switch with the number keys.
- Phone remote: Now playing stays compact. Subtitles and sound, the sleep timer, Record and the next programme fold behind More (TV mode's remote folds its sound and sleep timer the same way); the phone remembers whether it was open. While folded, a recording's red dot and time and the sleep timer's minutes stay on the card - a tap on the dot asks to stop the recording.
- The sidebar is the app's structure: Mine, TV, Movies, Series, Guide,
  Search, then - under a hairline - Local files, Radio and Recordings.
  Home is gone; Mine holds what were Favorites, Watch later and History
  (as tabs in its header for now), and every place has the same header:
  its name and how many it holds, with Mine's tabs beside it.
- The app opens where you left off - each profile its own place, the
  Guide or Search over the list you came from - or always on Mine
  (Settings > General > Start). "Open Home at startup" became "Always on
  Mine"; Home's other settings went with it, a popular shelf switched off
  stays off at the top of Movies or Series.
- Back and Esc from the Guide, Search and a series' page go back to the
  place you came from; a profile switch goes to that person's place.
- Popular right now becomes a row at the top of Movies and of Series,
  switched on or off in Settings > Posters & info. Followed series and
  their news are on Settings > Mine.
- The donate heart asks alone, one week a month as before; Home's card is
  gone with Home.
- Series is a place of the new look: the source's series categories in the
  left column as before, and where the list was the category's name with its
  count and order, a filter, the sort (recently updated first where the
  source says when, else its own order; each category keeps its own) and a
  Grid / List switch that is remembered. Over the series: "Popular right
  now" - this week's TMDB chart matched to the source's series, ranked, a
  category's own in a category; hidden when nothing matches or TMDB is off -
  and "Continue": each series under way with its next episode ("S2 E5 · 18
  min left") and how far it got; Enter or a click continues it from there
  without the resume question, as the series page's Continue does, and the
  place stays. Continue is worked out from what the app keeps (the resume
  points, the series page's episodes it holds) - never a request per series;
  a series whose next episode is not known shows its last watched one, and
  its page works out what is next. The series as posters (a followed series
  with news says "New episode") or as a list; a click opens the series' page,
  and Back comes to the grid exactly as it was. Everything the list did stays:
  its menu - for every card selected with Ctrl or Shift -, favourites and
  folders, Watch later, Follow, hidden and locked categories and the PIN, a
  kids profile, renamed and hidden series, posters from TMDB, the phone
  remote's Series, and the middle pane following what plays. A "Following"
  category lists the series followed, the ones with news first. Fast with
  tens of thousands of series: painted cards, pictures only for what is on
  screen.
- TV is a place of its own in the new look: over the channels a header
  with the category's name, how many channels and in which order ("48
  channels · by number"), the sort and a Compact / Airy switch (kept per
  profile); under it Recently watched, this source's channels played last
  as small cards with what is on now (hidden while there are none). The
  channels are rows: number, logo, name, what is on with the time it began
  and a bar of how far, and "Then 21:30 Debatten" - on the same line when
  compact (in a column of its own on a wide pane), under the bar when airy,
  with a bigger logo. The one playing, here or on a TV, sits on the
  accent's wash with its bar and Playing; a narrow pane puts the name over
  what is on. It is the same list as before: zapping, numbers typed,
  channel up and down, the channel's menu, favourites and their folders,
  stream health, a box's tuners, Nerd's numbers and technical line, the
  filter and multiselect all work on it as they did, and the guide is read
  from memory only. A "channel" that is only a heading in the provider's
  list ("-= Sweden =-") is painted as a heading, as in the guide. A card of
  Recently watched plays the channel - as its row when the list shows it -
  and its menu can take it off; a channel played in private viewing never
  gets there, nor one hidden or of a locked category, nor one for adults in
  a kids profile. A grid of channel tiles keeps working as before.
- Mine is a page of its own: what you were watching (films, episodes and
  local files, any source), your favourite channels live now - in the
  order you usually watch at this hour and weekday, "Usually watched now"
  on the top ones, a heart that takes one out and puts it back where it
  was -, your favourite films and series, Watch later as a queue you
  order yourself (move up, down or drag; how many and how long; a title
  you watched leaves it by itself), new episodes of the series you follow
  and History as a timeline by day with Play, Continue or Play again. One
  search and a row of chips (All, Channels, Movies, Series, Radio, Local
  files) filter all of it; your favourite folders are a tab of their own,
  dragged into order or from one folder to another. Another source's
  titles say so and play as the Search page plays them; a kids profile,
  locked folders and private viewing behave as the lists do.

### Added

- One set of painted cards for every place (`ui/media_cards.py`): posters,
  wide cards and list rows with the same pills (Live, New, Playing,
  Watched), channel rows with what is on and next, a sideways Continue
  row, the shared page header - one view per list, pictures only for what
  is on screen, mirrored right to left, named for screen readers.
- Movies is a place of its own, in the look every place now shares: the
  source's film categories in the left column as before, and beside them
  the category's name and count, a filter, the sort and Grid / List
  (remembered); "Popular right now" - this week's chart matched to the
  source's own films, ranked - and "Continue" with the
  films in progress; then the films as posters or rows with their year,
  length and rating, New for one added lately, Watched and how far it got.
  A category of 20,000 films opens at once: a card works out its picture
  and words only as it comes on screen.
- A film opens its own page, built as a series' page is: the backdrop,
  the poster, year · length · genres · rating, the plot with More, one
  button - Play, or Continue from where it stopped, with how far -
  Favorite, Watch later, the film's menu on ⋯, and the cast when the
  source or TMDB names it (a click finds their other films). Back, Esc or
  the mouse's back button go back to the grid exactly as it was. It plays
  as the list played it - resume points, watched marks, Trakt and Simkl,
  History, subtitles remembered - and opening it never starts anything.
  Everything the film list did stays: the right-click menu, several films
  at once with Ctrl or Shift, favourites and folders, Watch later, hidden
  and locked categories, kids profiles, private viewing, TMDB matches, and
  the middle pane following a film played from elsewhere.

## [1.6.1]

A calmer guide, a night mode that tames loud adverts and bangs without
raising anything, the visualiser for channels that are sound alone, settings brought over to a new computer from the
welcome, the same menu bar on every system, and fixes - above all to
how connections to the account are counted.

### Added

- The welcome brings your settings over from another computer: "Already use dopeIPTV on another computer? Bring your settings" on its first page takes the sync code from there (joined as Settings > Sync joins it, fetched off the window's thread) or restores a backup. Profiles, settings and favorites come along; sources and watch history too where the other computer syncs them, and then this one syncs them as well. With sources the welcome closes and loads them (and asks "Who's watching?" with two profiles or more); without, the connect step says why. A wrong code, nothing under it or no network is said plainly and leaves sync off; a modified build is refused as in Settings. A restored backup is staged for the next start, with Quit to get there.
- An audio-only stream from a source (an iHeart channel in an M3U, a DVB
  radio channel, a film that is only sound) shows the visualiser instead
  of a black picture, decided once mpv has listed its tracks - a stream
  with video is never touched; two more styles, Vectorscope and
  Frequencies, and Waveform no longer draws over a checkerboard.
- Local files can be read again on demand: Rescan, a small button in its
  bar beside the view switch, or F5 while Local files shows (a key of its
  own in Settings > Keyboard shortcuts). Folders view lists the folder
  again, the selected row kept; the library walks its folder again at
  once, the list as it is meanwhile and the progress as on a first visit.
  No watcher: only when asked.

### Changed

- The guide is calmer and denser: rows 44 px high instead of 60 (TV
  mode's guide keeps its large ones), flat cards with a small gap instead
  of borders and bevels, the programme on the air tinted with the accent
  and a thin strip of how far it got instead of a thick accent frame, the
  past dimmed, and one thin accent line at the current time through the
  board and its header. A wide card says when it starts under its title;
  a card too narrow for a readable title shows none ("Ny…" is gone), its
  tooltip has the title and times.
- The guide's channel column is narrower (160 px), its names in a quieter
  normal weight, the catch-up mark small and after the name. Its edge can
  be dragged wider or narrower (a double-click puts it back), remembered
  on this computer; a narrow guide shows the logos alone, the name in the
  tooltip and a short form of it where there is no logo.
- A guide row with no programmes is an empty field, why in its tooltip -
  said once over the board when no channel has a guide, not on every row.
  A "channel" that is only a heading in the provider's list ("-= Sweden
  =-", "#### SE ####") is drawn as a heading over the channels below it,
  with nothing to click.
- The guide's line at the time now runs behind the programmes and shows
  between them; Settings > Guide > "Now line over the programmes" puts
  it in front.
- The menu bar is the same on Windows, Linux and macOS: File, View,
  History and Help, with Settings and Quit in File and About last in
  Help, where people look for them, in place of the one "dopeIPTV" menu
  on Windows and Linux. macOS looks as before: Qt moves About, Settings,
  Quit and the supporter entries into the application menu.
- About and the version can be found in Settings: General ends with an
  "About dopeIPTV" row showing the version, which opens About over
  Settings, and the Settings search finds it by "about", "version" or
  "update" (issue #31 - it was only in the menu bar's first menu).
- Server mode, its port in use: the app says whose it is - dopeIPTV's own
  server (a `dopeiptv --server` started from a terminal or at login, or
  another window) or another program - and offers the next free port
  (past the remote API's and the phone remote's) in its note and on the
  Nerd page's line; one click stores it and starts the server there,
  nothing changes without it. `dopeiptv --server` logs the same, with the
  `--port` to start with. Any other reason a port does not open is said
  as before.
- About says what the app is today - IPTV and the TV at home: Xtream
  Codes, M3U, Stalker portals, Enigma2 and other boxes, Jellyfin, Emby
  and Plex, with a guide, recordings, TV mode and casting - not only
  "Xtream Codes and M3U playlists", in every language.
- The three search boxes say what they do (#32): the one over the list
  "Filter this list…" (in a folder of Local files "Search this folder
  and its subfolders…"), the one by Categories "Find categories by name
  or channel…" (or movie, or series), and the Search page "Search
  everything in all your sources".
- A click on the picture brings the controls up and pauses nothing; the
  centre button, the play/pause button and the keys pause. A click meant
  to bring the controls back or give the window focus stopped the picture.
- Home's back button stays at the top when the page scrolls, so going
  back is always one click away; it scrolled away with the featured strip.

### Fixed

- Local files no longer freezes the window on a big folder or a network
  share. A search in a folder held it while each match's folder was read
  for its album's name (1.5 s at a time on a share with 15 ms a round
  trip); "View: folders" held it while every subfolder was (5 s for 1,350
  folders, 3 ms each); the library held it for seconds at every slice of
  its walk while each music shelf's albums were listed for a cover (21 s
  for a thousand albums). All of that is read on the pool now, nothing on
  the window's thread over a few ms. A folder's rows come in as they are
  read - the first within a tenth of a second instead of after the whole
  folder (34 s for 5,300 entries) - the folders first and the files in
  order as before, and a file played meanwhile still plays on through
  the whole folder. A search's matches are added below the ones found
  (the selection and scroll stay) and no longer wait behind thumbnails
  and art lookups; the library's cache is read from disk once a session,
  written off the window's thread, and a walk that finds nothing new
  leaves the list as it is.
- The app's notices are in one place instead of four. What it is doing
  (a list or the guide loading, a folder read or searched, the network
  scanned, a sync, an update check, a download, a recording saved as MP4)
  was a strip at the top of the list that pushed it down and up, or words
  in the status line that stayed; what it told you was a dark note at the
  window's foot, or the status line in red. Now both live in one corner,
  away from the video: at the foot of the sidebar, just above the source
  avatar, one calm line - an icon for the kind of work, what you started
  first (else the oldest) and "+2" for the rest, an accent bar when the
  progress is known ("Loading programme guide… 45%"), a gentle spinner
  when not; guides loading together are one line ("Loading guide · 3
  sources"). A click opens every job with its progress and a Cancel where
  it can stop. Short work never flickers in (it shows after 0.4 s, then
  for at least 0.6 s), every job ends with its work, a newer one of the
  same kind or its own time limit. On the icon rail it is a ring with a
  count; on Home it sits at the same corner. Next to it, at the bottom of
  the list, small cards for errors, offers and notes: a title, a line, one
  action and a dismiss; three at most, the newest on top and "+N more"
  for the rest; an offer stays above the passing notes until answered, an
  error until dismissed, a passing note goes after 6 s (not while the
  pointer rests on it); the same note twice is one card with a count.
  Nothing is drawn while the video fills the screen, TV mode shows or the
  picture is popped out - cards wait until you are back. The status line
  keeps the list's count and what plays; what is about the picture
- The app's notices are in one calm place instead of four. What it is
  doing (a list or the guide loading, a folder read or searched, the
  network scanned, a sync, an update check, a download, a recording saved
  as MP4) was a strip at the top of the list that pushed it down and up,
  or words in the status line that stayed; what it told you was a dark
  note at the window's foot, or the status line in red. Now all of it
  lives at the foot of the sidebar, just above the source avatar, and
  nothing appears over the list or the video. One quiet line says the
  work - an icon for its kind, what you started first (else the oldest)
  and "+2" for the rest, an accent bar when the progress is known
  ("Loading programme guide… 45%"), a gentle spinner when not; guides
  loading together are one line ("Loading guide · 3 sources"). Short
  work never flickers in (it shows after 0.4 s, then for at least
  0.6 s), and every job ends with its work, a newer one of the same kind
  or its own time limit. Passing words ("EPG cache cleared", "Copied") are
  that line's for a few seconds and gone - no box. An error or a message
  only adds a small count to the line; a click opens "Working on" (every
  job with its progress and a Cancel where it can stop) and "Messages"
  (the newest first, with its action and a dismiss, the read ones faded,
  Clear all). A stream that fails says so on the video and nowhere else.
  Only what needs a decision now - the server's offer of a free port - is
  a small card of the sidebar's width right above the line (its words in
  two lines at most, one action, a dismiss); one at a time, more wait as
  a count. The line and the card are part of the sidebar: the categories
  above simply get shorter while the card shows, stay scrollable and keep
  the chosen one in view, and the avatar stays on screen at any window
  height. On the icon rail the line is a ring with the count and the card
  sits beside the rail; on Home they keep the same corner. Nothing is
  drawn while the video fills the screen, TV mode shows or the picture is
  popped out - messages and decisions wait until you are back. The status
  line keeps the list's count and what plays; what is about the picture
  (loading, reconnecting, a typed channel number) stays over the video,
  and real questions stay dialogs. Readable on every theme, mirrored right
  to left, read out by screen readers.
- "Loading programme guide…" no longer stays at the top of the list after
  the guide is in. The strip was shown by any guide download - also one a
  lookup started on its own (the detail panel, a past programme, TV mode),
  or the previous source's still going after a switch - and nothing of
  those ended it, so it stayed until a category change hid it. Now the
  window owns each guide load under a token of its own: only that load
  shows the strip and its end ends it (done, from the disk cache, failed
  or no guide at all), a late word from an older load changes nothing, a
  list loaded meanwhile leaves it alone, and a load that says nothing for a
  minute is let go with a calm note in the status line. TV mode's now and
  next no longer download and parse the guide on the window's thread.
- Night mode brings loud parts down and nothing up. In 1.6.0 its leveller
  (`dynaudnorm`) did little to a bang and lifted quiet passages, making
  plain speech louder and its level ride with every pause - "louder, and
  it wobbles" - and it held the sound back by 3.5 s at every start. Three
  compressors that only ever turn down now take its place: a slow one
  for a loud advert break, a loud scene or a channel mastered hot, one for
  an explosion or a shout, and a quick one for a shot or a door. Speech at
  broadcast level stays under all three, so the news sounds as without
  it (a channel mastered hotter comes down, steadily); measured, bangs over quiet dialogue end up 8 dB less loud,
  an advert 11 LU louder than the speech around it about 4 dB nearer it,
  and nothing is ever louder than with night mode off. Turning it on or
  off from the player's menu or Settings says so in the picture's corner
  as the N key does (the status line without a picture), once whichever
  way it was switched; a player whose FFmpeg cannot build the filter says
  "Night mode could not be turned on for this stream" instead of claiming
  it is on, and a stream's sound that did not start through it is brought
  back without it rather than left silent.
- TV mode: Stop pressed while a dropped channel waited for the app's
  reconnect - the Stop key over the page or the picture, the phone
  remote's or Home Assistant's - stopped nothing, and the reconnect then
  started the channel again and brought the picture back over the page.
  It now stops it as the Stop button does (1.6.0 fixed this for the
  button); the media keys' Stop, and the phone's and Home Assistant's
  outside TV mode, too.
- Trakt and Simkl: a quick switch to another profile and back while a
  sign-in was being renewed could leave the profile's new client with the
  refresh token Trakt had just retired, and its next renewal then signed
  the profile out of Trakt. A profile's sign-in is now kept once for every
  client made for it, renewed by one of them at a time, and a renewal's
  answer lands only on the sign-in it renewed: never over a newer one,
  and never after Sign out, which a renewal still on its way used to undo
  by storing the tokens again.
- Keyboard shortcuts did not sync between computers: sync still looked
  for the keys the editor kept before 1.5.0. They sync now, and only
  between computers of the same system - macOS with macOS, Linux with
  Linux, Windows with Windows - since ⌘ is not Ctrl and each system keeps
  keys of its own. A computer leaves another system's keys as they are,
  and its first sync after the update takes the keys the other computers
  of its system already share.
- A cast was counted against the source in use, whichever source it came
  from: a cast of what plays from another source (started before a
  switch, by failover or from the Search page) is now asked about and
  counted on that source's account, and server mode sees it there. Cast
  after a source switch, what plays went to the TV as the new source's
  channel of the same number; it now goes by the address it plays from.
- A live channel that dropped with reconnects off stayed counted as a
  connection until Stop, so a test asked for nothing and server mode
  refused devices for it; once the player gives up on it, it no longer
  counts (a stall, and the slow reconnect, still do).
- A rewind buffer kept streaming by a recording or a cast after the
  player moved on counted as a connection on every source; it now counts
  only on the source its channel is from, so server mode no longer
  refuses another source's devices for it.
- A web stream (YouTube, Twitch through yt-dlp) or a radio station
  counted as a connection of the source in use; it is no provider's and
  is no longer counted, so it brings no question and no refusal from
  server mode.
- A recording of what plays that went on over a new connection lost its
  source: it was counted on every source and lost that source's VPN rule
  and own network route. It now keeps the source of the channel it
  records - also when that channel was from failover, the Search page or
  a source switched away from, where it went on with the new source's
  channel of the same number; it now goes on at the address it played.
- The welcome's connect step on a low screen: the first time it showed, wrapped text (the box finder's note above all) was cut off and the card ran past the window. The step now scrolls inside the card, and what Find on my network says sits under the link at the field's width.
- A series' page played an episode on one click, whatever "Auto-play preview on selection" said. It now follows that setting as the lists do: off (the default), one click picks the episode and a double click or Enter plays it.
- The welcome's connect step showed the MAC address, the media server sign-in and Find on my network for Xtream until another kind or a language was picked.
- "Night mode could not be turned on for this stream" - and why a typed
  channel number did not play - wraps in the picture's corner instead of
  running off the edge of a narrow docked player.
- On macOS the command palette names About, Settings, Quit, the
  supporter key and Donate by the application menu they are in
  ("dopeIPTV"), not Help or File.
- After an upgrade from 1.5, a row removed from Recently viewed, a title
  removed from Continue watching or a series no longer followed in the
  first profile is gone from the copy the first start left for a
  downgrade too - before, it stayed there, and in every backup made
  after.
- Night mode (N) and teletext (T), new in 1.6, no longer stay without a
  key for good when an earlier version's shortcuts gave N or T to
  another action: nothing is stored for them, so once the key is free
  again they have it.
- The loading indicator: a playlist address (a .m3u or .pls station, a
  yt-dlp playlist) says "Connecting…" and then "Still loading…" until
  its entry plays, not "Buffering…" after a second; the second line of a
  wrapped note is no longer cut at the bottom (Chinese, Japanese, the
  ellipsis); the pop-out's own play/pause disc no longer sits under it
  taking clicks.

- A cast of what plays from another source than the one in use (started
  before a switch, by failover or from the Search page) checked the
  trusted certificate of the source in use, and a Kodi or an Apple TV got
  that source's user agent, headers and proxy. It now asks about the pin
  of the source the stream comes from, and the receiver gets that
  source's own options.
- A scheduled recording that came due while something played from the
  same account opened a second connection without a word. It is now
  counted as one started by hand: its channel playing, it is recorded from
  the player's rewind buffer (from its start, as far back as the buffer
  holds) or the player's stream, with no connection of its own; with room
  on the account it opens its own; over a full limit, or one the provider
  does not say while the app already holds a connection to it, it waits -
  nothing opened - with a note offering "Record anyway", starts by itself
  once there is room (Stop, or play its channel), and fails at its stop
  time saying no connection was free.
- The same provider account added twice (another name, other categories,
  or as Xtream and as its M3U) counted each source against a limit of its
  own. Sources with the same server and user name now share one count and
  one limit: questions, server mode's room and Nerd > Diagnostics' In use
  now (one line for the account).
- The phone remote follows what plays: when the channel changes - on the computer, from the page's channel up and down or from another remote - its row is marked and scrolled into view, smoothly and centred, once your own scrolling has rested a moment. A channel the list shown leaves out (Favourites, a search) gets a "Show in list" button under Now playing instead of the page switching lists by itself. A channel playing from another source no longer marks a row of the same number in this one's list.


- The phone remote fits small phones: from 320 px wide (iPhone SE 1st generation, small Androids) and on its side, the bar's tabs and search, the dock's volume and keys and the remote's d-pad and keys wrap or sit side by side as there is room, every button is at least 44 px, the remote's labels are never cut mid-word, and the notch, the home bar and the status bar are kept clear.
- Scrolling on the computer no longer stutters while the phone remote is on: a poll never loads the programme guide on the window's thread any more (a guide not yet in memory was downloaded and parsed there, freezing the window for seconds), now and next are looked up off it, the playing channel and the favourites are worked out again only when they change, the same state again costs the phone nothing (304), and the page asks every 3 s instead of 1.5 s once nothing has changed for a while (every second just after a tap).
- The phone remote when an episode plays: Now playing names the series with "S2 E5 · Title" under it, the dock's keys are the previous and next episode (as the media keys and autoplay go, where each got to without the resume question nobody at the computer would answer), and "Episodes" opens the series' seasons - Specials last - and their episodes with length, watched and how far, the playing one marked and scrolled to and followed to the next; a tap plays one as the series page does (resume, marks, Trakt and autoplay's queue). The episodes come from what the series page already holds, else are fetched once off the window's thread, from a cache built only when something changed (and a 304 for the same again). TV mode's remote on the phone is unchanged. The media keys' Previous now goes to the episode before, as Next goes to the one after.
- The phone remote seeks: in a film, an episode, a local file or a recording, drag the bar on Now playing (the time under your finger shows while you drag; it seeks once when you let go) or skip 10 s back and 30 s forward, as the player's own buttons do - through the player's seek, never past the end, and not in a live channel. A tap on a search box brings up the phone's keyboard at once, and TV mode's search on the TV can be typed on the phone's own keyboard instead of walking the one on screen with the arrows.
- The phone remote changes subtitles and sound and sets the sleep timer: "Subtitles and sound" on Now playing (and on TV mode's remote) lists what plays' audio tracks and subtitles as the player's own menu names them - teletext pages, forced and external ones (now named so in the player's menu too) - with the one on marked, and a pick goes through the player's own path, so a title's remembered tracks and a channel's teletext page are kept as on the computer. "Sleep timer" sets the player's own timer to TV mode's steps or turns it off, and Now playing shows the minutes left.
- The phone remote records: "Record" in a row of its own on Now playing, away from the playback keys, records the live channel that plays as the player's record button does - from the stream already playing, no second connection - after "Record …?" (its "Don't show this again" is kept in the app for every phone; a long press asks anyway), and turns into "Stop recording" with its time, which always asks first. The next programme can be recorded (with the recording padding, into the same list of recordings) or reminded, and Recordings shows what records now and what is to come at the top - a recording waiting for a free connection offers Record anyway. Whatever the app would ask the computer in something the phone asked for - a connection one too many, a box's tuners, a recording in the way of a channel - is now asked on the phone in the same words with the same choices, and nothing goes ahead without an answer there; it no longer waits on the computer's screen with "Answer on the computer" on the phone.
- The phone remote plays everything the app does, not only channels: Movies and Series by category, Recent (Continue watching and History), Local files by folder with the folder search, Radio (your stations and a search) and Recordings, in one row of sections that fits a 320 px phone; Back - the page's arrow or the phone's own gesture - goes up a level. Lists come a page at a time from caches built off the window's thread with small posters, show what the computer shows (no hidden or locked category, nothing for adults for a kids profile, a portal's lists only as already loaded) and play through the window's own paths, so resume points, marks, Trakt, the connection count and the one-connection rule hold.
- The middle pane follows what plays: a channel, episode, film, local file, station or recording started from outside it - the phone, the remote API and Home Assistant, the media keys, channel up and down, Home, the command palette - takes it there (TV and the channel's category, the series' page with the episode marked, Movies and the film's category, the file's folder, Radio, Recordings), never while you type in a field, with a dialog open, in TV mode or for a play from the pane itself. Channel up and down with Series or Movies on screen now go through the source's channels instead of doing nothing.

- A series' page scrolls smoothly: a scroll step moves what is drawn and
  paints only the strip that comes into view (it painted every card on
  screen again, each with its picture smooth-scaled anew, and the header's
  backdrop too), a card's picture is scaled to its size once, and a
  picture that comes in paints only its own card. Pictures everywhere -
  lists, Home, posters, Search, the series page - are decoded once, on the
  loaders' threads and without holding up the window, already at their
  size; the window only puts them up (each was decoded a second time there,
  about 5 ms for an episode's still). Nothing looks different.
- Local files: a search in a folder looks through all its subfolders
  too, not only the files in the folder itself (#33). Each match says
  which subfolder it is in, the nearest come first, and a match plays as
  it does from its own folder - an album plays on through that album,
  an episode on into the next. The walk runs in the background and
  starts over as you type or open another folder, so a slow network
  share never holds the window up; it stops at 500 matches or 30,000
  files and folders and says so. Hidden folders and links that loop
  back are left out; an emptied search shows the folder as before.
- The 🔍 by Categories in Local files filters the list shown, as it does
  in Favorites and History - it did nothing there. The box over the list
  no longer keeps saying "Search radio-browser.info…" after leaving
  Radio's Search.
- On a series' page, the poster under the video read "play" while one of
  its episodes played, and a click on it started the episode over
  instead of pausing it. It now pauses and resumes it, as for a channel.
- GNOME (Wayland): the pointer no longer spins for some 25 seconds after
  Settings opens. Each "This profile's" mark, Profiles' "In use" and a
  source's page's tabs were shown for a moment as windows of their own,
  each asking GNOME for an activation token it never used, and GNOME waited
  for them to time out.
- Settings opens about four times as fast (about 85 ms instead of 375 ms
  with Nerd on and five sources; on one of Nerd's pages about 205 ms) and
  the video beside it stands still far less: only the page it opens on is
  built, every other the first time it is shown or a search reaches it.
  What each page stores, and when, is unchanged; a page never opened
  stores nothing.
- Settings > Appearance: switching on "Follow the system" shows the light
  theme row at once; it stayed hidden until Settings was opened again.
- A click on the video's right-click menu where it hangs over a list or
  the guide no longer goes through to what is under it: the item did its
  work, then that row's own menu (Record…) opened on top, mostly on
  Wayland with Qt 6.9 and later. The same for the pop-out's, a multiview
  cell's and the guide's own right-click menus.

## [1.6.0]

Profiles for the household, TV mode with the phone as its remote, a page
for every series, Jellyfin, Emby and Plex, SAT>IP and four more home
backends as sources, the Enigma2 extras and its channel lists, server
mode, casting to Kodi and an Apple TV, teletext, the command palette,
radio and web streams, Watch together, and sync for everyone.

### Added

- Profiles, one per person in the household (Settings > Profiles, up to
  eight): favorites of every kind, history and resume points, Watch
  later, watched marks, followed series, reminders, statistics, Trakt and
  Simkl, Home's sections, theme and accent, audio and subtitle languages
  are a profile's own (declared in `core/profiles.py`); sources,
  recordings and their rules, the guide, devices, Nerd, playback and the
  parental lock are the household's. "Who's watching?" at start (and in
  TV mode), a four-digit PIN hashed as the parental PIN, kids profiles
  that never see a locked or adult category and open Settings only with
  a grown-up's PIN; switching stops what plays and needs no restart. The
  first start copies everything into the first profile and leaves the
  old keys for a downgrade. Sync and the full backup carry every profile
  (sync never a PIN); the phone remote, the remote API and Home Assistant
  show and switch it.
- TV mode (View menu, Ctrl+Shift+T, `--tv`, "Start in TV mode"): a
  10-foot page of its own - Home, Channels with now/next, the guide in
  large, Movies and Series in posters, Search with a keyboard on screen,
  Options (sound, subtitles, sleep timer, leave) - run with the arrows,
  OK, Back, Menu, the colour keys, channel up/down and digits from a
  remote that acts as a keyboard, an HDMI-CEC remote, a game controller
  (SDL2 through the optional pysdl2, else Linux evdev) or LIRC. The
  picture full screen with a big info bar, Now playing in a row above the
  tabs while a stream goes on behind the page, Back to the page and Stop
  to stop.
- Phone remote (View > Phone remote…, off until turned on): one page on
  the home network behind a long random token, its address as a QR code
  (`core/qr.py`) - the source's channels with search, favorites and
  logos, play, channel up/down, play/pause, stop, volume and mute, now
  and next. In TV mode a remote (d-pad or touchpad, colour keys, volume
  and channel rockers, number keys), the Now playing card back to the
  picture. On a phone's home screen as "dopeIPTV Remote" with the app's
  icon (web app manifest, apple-touch-icon, a maskable icon). New address
  shuts out every phone that had the old one; a client that keeps
  guessing is shut out for ten minutes, every client rate-limited. TV
  mode and its keys also from the remote API (`/api/tv`, `/api/tv_key`)
  and Home Assistant.
- Jellyfin and Emby (AuthenticateByName, Quick Connect, Live TV through
  PlaybackInfo, the file or the server's HLS, UDP 7359 discovery) and
  Plex (PIN sign-in in the browser, the best of a server's connections,
  direct play or the transcoder, Live TV from the server's DVR, GDM
  discovery) as sources: a token and never a password, the server's
  artwork, resume points and watched marks on the rows, playback reported
  back (start, every 10 s, pause, stop) and marks sent back, nothing in
  private viewing, the server's partly watched titles in Continue
  watching.
- VDR (restfulapi with streamdev-server, or streamdev's M3U alone),
  DVBViewer Media Server, NextPVR (v5+, PIN) and MythTV (Services API;
  its channels for the guide, no live TV over HTTP and said so) as source
  kinds, with groups, logos, guides, recordings as films and Record on
  the box; Find on my network asks their ports, every host's ports at
  once.
- Enigma2: the tuner signal (SNR, AGC, BER) in Stats for nerds and a box
  info window; a screenshot of the box's TV (`/grab`) with Save; its
  remote control; its recordings renamed, moved and deleted; a channel
  it cannot decrypt said so (diagnosis, stream health, failover,
  multiview, recordings); transcoding on port 8002 as a source's own Nerd
  option.
- Enigma2 tuners in the connections count: the box's tuners, running
  recordings and what its TV shows (`/web/about`, `/web/timerlist`,
  `/web/getcurrent`); a zap from any way in, a multiview cell, a cast or
  a recording over its own connection that would cut one off is asked
  about first (Go ahead anyway); a ring marks those channels; Nerd >
  Diagnostics shows what is in use. A box that does not answer never
  holds playback up.
- Enigma2 AutoTimer: the box's own rules beside the app's under
  Settings > Recording > Series recordings - new, edit, on/off, preview,
  Run now - each row saying who records it; "Record series…" offers a rule on the
  box; what the box records itself the series plan leaves to it.
- Kodi as a cast target: found by mDNS or added with its login, played
  over JSON-RPC with the source's user agent and headers (never a
  loopback address), pause, seek, volume and the strip's state.
- AirPlay to an Apple TV on macOS, the way Apple documents it: an
  AVPlayer with Apple's own AirPlay button in a small window of its own;
  HLS or MP4 the Apple TV decodes as it is, the rest repackaged by ffmpeg
  as fMP4 HLS on a LAN server under a token; the strip drives it.
- Casting: a channel, film or episode picked while a cast runs goes to
  the same receiver through the playback path's checks; the archive and
  the rewind buffer reach the TV as one growing playlist
  (`providers/cast_feed.py`); going back during a live cast uses the
  rewind buffer while it holds the moment, else the archive; "Keep the
  rewind buffer while casting" (Settings > Casting, off - one more
  connection, asked first over a full or unknown limit); "Add a device by
  address…" for a Chromecast, a DLNA TV or a Kodi on another part of the
  network, kept and listed after a restart.
- DVB subtitles and teletext subtitle pages in the subtitle menu by
  language and page, the page kept per channel and picked by the
  preferred language; a teletext viewer (View menu, the player's menu,
  T) decoded in plain Python from dopeIPTV's own rewind buffer, never a
  second connection; "Keep teletext and subtitles" leaves such a
  recording a .ts when saving as MP4.
- Command palette (Ctrl+K / Cmd+K): the menu's and the rebindable
  actions, every Settings row, the source's channels and the guide's
  programmes from one field.
- Internet radio from radio-browser.info (Radio, under Local files):
  directory lists, search, countries, languages, genres, favourite
  stations; a click reported only when turned on.
- YouTube Live, Twitch and similar sites through yt-dlp (Open address…,
  Ctrl+L, `--play`, `dopeiptv://`): mpv's ytdl hook or the address
  resolved by the app; the system's yt-dlp or the official release
  downloaded into the user's data folder, checked against SHA2-256SUMS
  and updated at most once a day while used - never in our packages.
- Watch together: a room's 8-character code, each person on their own
  source (TMDB id, else title and year), kept in step within about a
  second; messages sealed with a key from the code (PBKDF2, HKDF,
  ChaCha20-Poly1305), passed on by dopeiptv.org/together/; never during
  private viewing.
- Night mode for the sound (ffmpeg's dynaudnorm, one labelled filter; N,
  the player's menu, Settings > Playback).
- Recordings as MP4 (Settings > Recording, off by default): remuxed off
  the window's thread, the .ts deleted only once the MP4 is plausibly
  whole; a remux cut short is done at the next start.
- Series rules that remind instead of record, and "Remind me of every
  airing…" in the guide.
- Your statistics (History > Your statistics…): time watched by week,
  month, year, weekday and hour, top channels, movies and series, the
  longest streak; this computer only, never synced.
- Export to calendar… (File, the Reminders window): reminders and
  scheduled recordings as RFC 5545 iCalendar, and a subscription address
  from the remote API or the phone remote.
- Simkl beside Trakt (AUTH V2 device sign-in, the access token renewed,
  sign-out revokes), and Discord status (Settings > Integrations, off by
  default; nothing during private viewing).
- The system's media controls on macOS (Now Playing) and Windows (the
  System Media Transport Controls), as MPRIS on Linux.
- Stream information (Settings > Playback, off by default): resolution,
  frame rate and codec on a channel change and in the channel list, from
  what the player saw (#24, @lmerega).
- Connections to the account (for everyone): "1 of 2 connections in use"
  in the account details; the app's own counted (player, rewind buffers,
  recordings over their own connection, multiview cells, casts), and a
  plain warning with Go ahead anyway before one more would go over.
- Nerd: backup addresses per source (the next tried on no answer, TLS or
  5xx, never on 401/403/404); Test connection (DNS, TCP, TLS, the login,
  a live channel's first byte and speed); own DNS over HTTPS (Cloudflare,
  Quad9, Google or custom); low latency for live; an IP version per
  source; a trusted certificate per source (pinned by fingerprint, a
  question before casting it); stream analysis, a simple TR 101 290 read
  from the rewind buffer; Home Assistant's commands over MQTT (buttons,
  volume, favourites, play by name or number, TV mode); Other networks
  (VLANs) searched by unicast.
- A page for every series: opening a series - from its list, Favorites,
  Watch later, Home's shelves, Continue watching, New episodes, the
  command palette (series are found there now) or an actor's titles -
  shows its own page where the list is, as on Plex or Jellyfin: the
  backdrop (or poster), title, year, rating, genres and plot, one button
  that plays on (Continue S2 E5 with its progress, or Play S1 E1),
  Favorite, Follow and Watch later, the seasons in one row of chips
  (Specials last; the one picked kept per series, a profile's own) and
  the season's episodes as cards with their still, length, plot, watched
  check and progress, the next one marked. Back (the arrow, Esc, the
  mouse's back button) shows the list exactly as it was. Episodes from
  the source's own series info (Xtream, Stalker, Jellyfin/Emby/Plex) or a
  local library, off the window's thread; TMDB fills a missing backdrop
  and stills. TV mode's series screen gets season tabs the same way.
- SAT>IP servers as a source kind (Fritz!Box Cable, Octopus NET,
  Digibit, Kathrein EXIP, minisatip, Tvheadend's SAT>IP server): found by
  SSDP with Find on my network (the other networks by unicast), the
  tuners from `X_SATIPCAP`, the channels from the server's own list, a
  Fritz!Box's lists or an M3U given as a file or an address; stable ids
  from the tuning, RTSP over TCP by default (UDP, or HTTP where the
  server wants it), each stream counted as one of the server's tuners -
  a multiview cell, a recording or a cast that would need one more asks
  first. No guide from SAT>IP: the source's XMLTV address gives one.
- An Enigma2 box's channel lists edited from the app (the box's menu ->
  "Edit the box's channel lists…", through OpenWebif's bouquet editor):
  TV and radio bouquets made, renamed, moved and removed, channels
  dragged into order, renamed and removed, markers and spacers, channels
  added from all, a satellite's or a provider's, with a search. Each
  change goes to the box in the order made, off the window's thread; the
  box takes a backup of its lists first, offered to save, and Undo puts
  it back; the source reads its channels again when the window closes.
  Never for a kids profile, never touching what plays.
- Server mode (Nerd > Remote and automation, off by default, or
  `dopeiptv --server` without a window, for a NAS or a Raspberry Pi):
  dopeIPTV as the home's server - a playlist and the guide for VLC, Kodi
  and a TV's IPTV app, and an HDHomeRun tuner Plex, Jellyfin and Emby
  find by themselves (`discover.json`, `lineup.json`, UDP 65001), the
  guide under the tuner's channel numbers. Each channel is fetched once
  into a rewind buffer session and shared by everyone watching it, the
  app's own player included; never more channels at once than the
  account allows, the app's own viewing and recordings first, and a
  device that would need one more is told all tuners are in use. The
  guides it hands out are kept fresh: each served source's downloaded
  again once it is six hours old, with or without the window. Home
  addresses only, a token on all but the tuner's endpoints; a page in the
  browser shows who watches what and holds its settings (port, tuners,
  which sources and categories - never a hidden, locked or adult one).
- A loading indicator over the picture (issue #27): a stream that takes
  a moment shows a spinner, the channel's logo or the title's poster when
  the app holds it already, its name and "Connecting…" - "Still loading"
  after 8 s, "Reconnecting…" for the app's reconnect - from a third of a
  second after it was asked for until mpv's first picture
  (`playback-restart`), and "Buffering… 45%" when playback waits a second
  or more for its cache, a seek or the rewind buffer. Gone at once on a
  stop, an error and the next stream; docked, full screen, TV mode, the
  pop-out (over its mirror) and, as a small spinner, each multiview cell.
  It follows mpv's events on its own thread and only shows: no command to
  mpv, no connection, no download, clicks go through it
  (`media/loading_overlay.py`).
- Official builds: each package carries a signed manifest of its own
  files (`tools/build_manifest.py`, release.yml); a modified build leaves
  dopeiptv.org's services alone (Watch together, sync, the update check
  and self-update, reports - offered to copy instead) and About says so;
  requests to dopeiptv.org carry `X-dopeIPTV-Build`.
- One search across every source (issue #29): a Search page in the
  sidebar's places, on Ctrl+Shift+F (a key of your own for the old guide
  search carries over), the guide's Search button and the command
  palette's "Search everywhere for …". It finds channels, the guide's
  programmes from now to a week ahead, movies and series in all your
  sources, in four groups with a few rows each and Show all, every row
  naming its source; a programme on now has a Live mark and a progress
  bar. A hit plays in the docked player and the results stay; Back from
  a series' page comes to them as they were, Esc empties the field and
  then goes back. Another source's channel plays without switching to
  it (the status line says from where), its reminders fire whichever
  source is in use and a recording asks it for the address as it
  starts; its movies and series switch to it first. Each source's lists
  are read once a session off the window's thread - a portal's only as
  far as they were opened, said on the page - and its guide only from
  what this computer has; hidden, locked and, for a kids profile, adult
  categories are never searched, and nothing is kept past leaving the
  page while viewing privately. It replaces the Search the guide window.

### Changed

- Settings: the sidebar in groups - Watch, Content, Accounts and
  integrations, System, and Nerd in its colour - every setting in one
  place (`docs/SETTINGS_MAP.md`). Casting, Watch history (Trakt and Simkl
  together), Sync, Integrations, Keyboard shortcuts and Profiles are
  pages of their own; Nerd's pages are five beside Status, with one link
  row on each everyday page they belong beside.
- A page of its own for each source in Settings (Connection, Network,
  Streams, Guide, Advanced), each row marked own or shared and where;
  adding keeps the quick form, then opens the new source's page.
- The active source's name over the categories, with its kind in a chip
  when there are two sources or more, a click opening the source menu;
  the status line says the list's source, and what plays from another
  source says so.
- Settings opens in about half the time, and the video beside it
  stutters less: the app-wide event filters let what they do not handle
  through at once, hidden pages are not laid out, cache sizes are counted
  off the window's thread and Nerd's checks run after the window shows.
- Sync between computers is for everyone, not only supporters: no
  supporter key is needed or sent. The Sync page says in plain words what
  dopeiptv.org gets - bytes encrypted on the computer with a key from the
  sync code, under a random number, nothing that identifies anyone - and
  that a copy unused for 180 days is deleted. dopeiptv.org now limits
  writes per address and the space all copies take (a new copy waits while
  it is full; HTTP 507 reads "no room right now", 401/403 "turned down").
  The supporter's icon and two themes stay theirs.
- The app asks for a donation in a calmer rhythm: the heart on the logo
  shows one week a month, once the app is used for real (five hours watched
  in the last 30 days, two weeks after the first run) - in its colour the
  first day, muted after, never moving - and goes by itself after the week.
  Home's card takes its place on the first day while Home shows, never both.
  "Not right now" (and the right-click's Hide for three months) puts both
  away for three months, the new "I've donated" for a year; a supporter key
  is never asked. Nothing shows in full screen, TV mode, private viewing or
  a kids profile. Settings, General: "Ask for a donation now and then" turns
  it off altogether; Support dopeIPTV stays in the menu and in About.
- Settings' sidebar: "Sync" for Sync between computers, and shorter names
  where a page's name was cut off (Remote and automation in 17 languages,
  Greek's Boxes and lists, Russian's Parental lock).
- Every feature with the others: casts and multiview cells meet the VPN
  guard; a cast counts as one of the account's connections; a multiview
  cell plays with the source's Nerd options; a channel asked for by name
  is only one the lists show; the live preview ends what played before
  as a zap does; a playback that was private stays private to its end
  for every reporter.
- The remote API and the phone remote let in every private range and
  this computer's own address, never a public one.
- Open a video, folders and backups: the system's own file dialog on
  macOS and Windows; Qt's own stays on Linux.
- Web pages through yt-dlp play with mpv's own network defaults, not the
  ones tuned for IPTV.
- macOS: the player's core leaves out mpv's built-in scripts the app
  never uses.
- Windows: every server the app runs binds exclusively and without a
  reverse lookup of the computer's name.
- Requirements: PyObjC (macOS) and PyWinRT (Windows), with platform
  markers.

### Fixed

- "Cast to TV" was listed twice in the video's right-click menu and in
  the pop-out's.
- A channel previewed after music played with the visualiser in place of
  its picture.
- A reminder set from the guide lost its programme's end.
- With mpv 0.42 the highest quality for adaptive streams stayed on the
  smallest variant (variants shown as editions).
- macOS: libmpv could crash in its audio-device watch when a route came
  or went as a player closed.
- Windows: a cast could take seconds to start (the servers' reverse
  lookup); a server could share a port another program held; the rewind
  buffer could not delete a segment still open; `file:///C:/...` and a
  Windows path on `--play`.
- The guide's compact bar never switched with a large font.
- A table header's empty end was a light strip on dark themes.
- A Nerd check line could show as a window of its own for a moment and
  take the focus while Settings was built.
- A source's options all set back to their defaults kept the old ones.
- Text boxes of a source's Nerd options were light text on white.
- Open address with a web page in place of a stream asked for it twice
  a second through the rewind buffer: the buffer takes only a stream
  (a page, a playlist or a message ends at once), a few KB is a failed
  try, and a channel whose provider sent no stream is played without the
  buffer for a while.
- Test connection called a source with no live channel failed, and a
  media server not a server.
- Failover could pick a channel the other source's lists hide or lock.
- A source with a trusted certificate: another host the stream went to
  (a redirect, a segment elsewhere) is checked against the system's
  authorities.
- The stream played after a web page kept that page's options.
- Trakt and Simkl: a sign-in renewed on a worker was written to the
  settings from that thread.
- Sync: Start and Join one over the other cut each other short.

## [1.5.0]

Boxes on the home network as sources, Nerd for those who tinker, series
recording, a full backup, keyboard shortcuts of your own, private viewing,
feedback with answers in the app, and a supporter key.

### Added

- Enigma2 receivers (OpenWebif and the Dreambox WebInterface), Tvheadend
  servers and HDHomeRun tuners (and their emulators) as source types, with
  their bouquets or tags, guides and recordings; "Find on my network"
  (HDHomeRun broadcast and a probe of the local /24).
- Nerd: a Settings page, off until chosen, whose pages fold out under it in
  a colour of their own - Network, Boxes and servers, Channels and guide,
  Player, Recording, Remote and sharing. Each setting is tried for real
  (✓ / ! / ✕, Test, Details): user agent, headers, proxy and IP version
  per source, a VPN guard, mpv options and shaders, the box from the app
  (zap, wake, standby, record on the box), picon folders, udpxy, guides
  from several places and a channel's guide by hand, presets (Fritz!Box,
  Channels DVR, Threadfin, xTeVe, Dispatcharr, ErsatzTV).
- Failover: a live channel that will not play is played from another
  source (by guide id, else name).
- Stream health per channel (starts, failures, time to the first picture,
  drops, the last error), in Settings, the channel's menu and a dot.
- Channel numbers of one's own; digits typed over the picture zap too, a
  number not on screen is found in the whole source, `POST /api/play
  {"number": 12}`.
- A source's own catch-up address: Kodi's placeholders and modes (default,
  append, shift, flussonic), tried before the app's own guesses.
- A remote API and sharing: one small server with a token - play, the
  channel list, what is playing - and every source's channels as one M3U
  and their guides as one XMLTV.
- `--play`, `--channel` and `dopeiptv://` links; a single instance.
- Recording file names from a template (folders, never outside), and a
  command after a recording (no shell).
- Private viewing (nothing kept until the app closes) and Clear recent
  history by time range.
- Send feedback…: topic, where and how often for a problem, attachments
  one by one, only the part of the log that matters, "Show exactly what is
  sent"; an answer in the app through a random code kept on the computer
  (only its hash is sent). Error and crash reports offered, scrubbed of
  addresses, logins, sources, channels and titles. Limits against
  spamming in the app and on the site.
- Supporter keys: signed by dopeiptv.org, checked offline, nothing about
  the person in them; "Supporter key…" in the dopeIPTV menu and Settings,
  `dopeiptv://supporter?key=...` from the site's thank-you. A supporter's
  logo shades into the heart's colour with a heart on its middle bar, the
  app's icon can do the same, two themes are theirs (Aurora, Dawn), and
  their feedback is marked to be read first (a word, never the key).
- Sync between computers, for supporters (Settings, General): favorites
  with their folders, settings, and on request playlists and watch
  history, the same on every computer. End-to-end encrypted with a code
  only the person's computers know (ChaCha20-Poly1305 and HKDF in plain
  Python); dopeiptv.org keeps ciphertext under a slot it cannot tie to
  anyone and only checks that the supporter key is one. Last writer wins
  per entry, a removal travels; a change syncs half a minute later, never
  in a stream's first seconds.
- Series recording: "Record series…" on a programme - the exact title or
  a word, one channel or any - scheduled from the guide for the week
  ahead, nothing twice, a cancelled one not again; padding before and
  after every recording from the guide.
- Back up and restore everything in one file - settings, sources,
  favourites, history, recordings planned, Nerd - shown before it is
  restored; or only its playlists, as before.
- Keyboard shortcuts of your own, in Settings > Advanced: click a key and
  press the new one; a key moved from another action says so, keys the
  app needs are kept.
- Catch-up on Stalker / Ministra portals, from the portal's own archive,
  by programme.
- Nerd: a channel's own settings - audio and subtitle language,
  deinterlacing, aspect ratio, audio delay.
- Nerd: rewrite rules for a source's stream addresses (find -> replace,
  plain or regex, previewed and tested), and a highest quality for
  adaptive streams (1080p, 720p, 480p, lowest, or a bitrate).
- The sidebar in places and MINE: Home, TV, Guide, Movies, Series,
  Recordings and Local files at the top; Favorites, Watch later and
  History (with a Watched filter) below; a quiet status - a red dot while
  recording, new episodes, the watch-later count; the source as an avatar
  beside Settings at the foot. Multiview lives in the View menu and on a
  channel's right-click.
- The guide opens as a page in the middle, beside the player; Pop out
  gives it its own window as before. Its hours fit the room it has, or
  − / + (Ctrl + wheel, Ctrl + = / - / 0) pick how many.
- Answers to feedback in a window of their own (Help > Answers to
  feedback, Settings > General), asked for soon after a report; the menus
  grouped as each system has them (File, View, History, Help on a Mac).
- Nerd: events out to webhooks and MQTT - playing, paused, stopped,
  channel changed, recordings - with Home Assistant discovery; private
  viewing sends what happened, not what.

### Changed

- Stats for nerds are laid out for the room the picture has: larger in
  fullscreen, two columns when one is too tall, seven lines on a click.
- Serbian in Latin script throughout.
- Flatpak: freedesktop runtime 25.08 (24.08 reached end of life).
- Typed channel numbers wait 1.5 s (was 1.2 s); Enter zaps at once.
- An error report never interrupts a video: while one plays, or in
  fullscreen, it waits in a note and in the menu.
- "Supporter since" reads as a month in the app's language.
- `dopeiptv://` links play streams only, never a file on the computer;
  the remote API checks the address too, and lets an idle client go.
- Linux: the single-instance socket lives in the user's own runtime
  folder.
- The donate heart no longer beats, and sits on the logo's corner.

### Fixed

- macOS: a second dopeIPTV menu appeared beside the real one.
- The source dialog with Nerd on was too tall to use and did not scroll;
  Check now moved the focus away.
- The guide could take the app down after it had been closed, with the
  older PyQt the Flatpak uses: its timers kept calling into the closed
  dialog.
- Feedback and error reports never left the Mac app (no certificates for
  the secure connection); album art in Local files had the same problem.
  A long report with a log is no longer too big for the site.
- Stats for nerds disappeared in fullscreen on macOS, in the pop-out, and
  after leaving either.
- Turning Nerd on unfolds its pages and scrolls them into view.
- Failover could take over after the user had chosen another channel or
  pressed Stop.
- The VPN guard now holds auto-preview, external players, multiview and
  recordings too, and never the user's own recordings; on Windows it no
  longer flashes a console window.
- The rewind buffer sends a stream's login up front again (some servers
  refused it otherwise) and follows "Streams through the proxy too".
- Windows: the command after a recording broke on quoted arguments.
- Very long programme titles no longer make a recording's file name too
  long.
- Private viewing keeps titles out of the log too.
- The icon rail lost its logo.

## [1.4.5]

An installer for Windows, and updates that install themselves on Windows
and macOS, fetched from dopeiptv.org.

### Added

- Windows: an installer beside the portable zip - per user, no
  administrator, a Start menu entry and an entry under Settings -> Apps.
  A copy it installed updates itself: About and the update banner offer
  Update now, which downloads the next installer, checks it, closes the
  app, installs silently and opens the new version.
- macOS: the app updates itself. Update now downloads the next .dmg,
  takes the app in it only when its signature holds, it is Solecraft
  AB's and Apple has notarised it, puts it beside this one and swaps the
  two when dopeIPTV restarts (or quits). A copy run from the .dmg, or one
  macOS moved aside because it was opened from Downloads, is sent to the
  download page instead.
- One update window, in the app's own style, from the download to the
  restart: what is happening, a bar with the megabytes, then Restart now
  (Install now on Windows) or Later - or why nothing was installed.
- The welcome screen connects a Stalker / Ministra portal too (the
  portal's address and a MAC address), beside Xtream and M3U.

### Changed

- Updates come from dopeiptv.org: the app asks the site for the newest
  version and fetches it from there, as `dopeIPTV/<version>`, so the site
  can count updates made from the app (how many, by version and system,
  never who). GitHub answers when the site does not. Test builds are
  asked of the site too and fetched through it, though their files stay
  on GitHub.
- macOS: the .dmg files are signed with Solecraft AB's Developer ID and
  notarised by Apple, so the app opens like any other - no more Open
  Anyway under Privacy & Security. 1.4.4's own .dmg files were rebuilt
  this way on 13 November 2026 (the app inside is unchanged); test builds
  are signed but not notarised.

- Updates are signed: release.yml and nightly.yml sign each release's
  SHA256SUMS with dopeIPTV's own Ed25519 key (a GitHub Actions secret), and
  the app installs an update only when the file is on a list signed so -
  sent by the site with the release, else fetched from GitHub. Nothing is
  fetched over plain http, and nothing without a checksum.

### Fixed

- Home without a provider: its top bar was squeezed to a sliver - the
  back button cut off and no way out of Home.

## [1.4.4]

Playback that rides out a dropping connection, and a warning when
another device on the account is taking it.

### Fixed

- Linux (GNOME): "Support dopeIPTV…" chosen from the app menu, or from the
  heart's right-click menu, opens the page in front of the app like every
  other link. Qt asks for the activation token for the focused window, and
  from a menu that was the menu itself or, as it closed, none; the link now
  waits a moment for the window to have the focus back.
- The TV guide in Arabic, Persian, Hebrew and Urdu opened hours away from
  now, on an empty stretch of the board: Qt inverts a view's horizontal
  scrolling in a right-to-left layout, and the guide scrolls in
  left-to-right scene coordinates. The board itself (channels on the left,
  time running right) stays left to right in every language.
- Rewind buffer (dopeIPTV's own): a provider connection that kept dropping
  - typically another device or app on the same account taking the one
  connection the provider allows - made playback stutter, jump back a few
  seconds at every drop, and at last open the same short piece over and
  over. A reconnect now goes on where the stream left off when the provider
  repeats the last seconds (they are skipped, the player never sees the
  drop), reconnects at once, and an ended piece moves playback on to the
  next one instead of back to itself. The provider's small pieces go into
  the buffer in blocks, so the reading keeps up.

### Changed

- The website has its own address, dopeiptv.org; iptv.dope.rs sends every
  request on there. The app's links (About, the update banner, donating),
  the Trakt sign-in's return address and the package metadata (software
  centres, the Flatpak, the .deb, Python's project page) point to it, with
  the help and donating beside the homepage; GitHub stays as the source
  code and issue tracker.

### Added

- When a live channel keeps losing its connection, the app says why: the
  account's figures if the provider gives them ("all 1/1 connections are
  in use - close the stream on your other device or app"), else that
  another device or app on the account is the likely cause. With the
  rewind buffer on or off: without it, three drops within a minute of a
  stream that was playing tell it. Shown once per channel; reconnecting
  works as before.

## [1.4.3]

Fixes after 1.4.2: no spinning pointer on Home, the pop-out's bars above
its controls, the window back in its dock icon after an update, and a
tidier About.

### Fixed

- GNOME (Wayland): the pointer no longer spins for a while each time Home
  opens, or when Home is switched off in Settings. Home's donate heart was
  shown for a moment as a window of its own, which asked GNOME for an
  activation token it never used.
- Pop-out player: the DVR row and the timeshift timeline no longer lie over
  the control bar when it comes back after fading; they move up with the
  video as it shrinks.
- Home: the back and heart buttons at the top are round, filled circles; the
  edge was drawn in four arcs with gaps between them.
- Linux: after an AppImage update restarts the app, its window belongs to
  the dock or dash icon it was started from, not a second icon beside it.
  The window takes the name of the menu entry that launched it (Gear
  Lever's, AppImageLauncher's) and keeps it across the restart; the entries
  dopeIPTV ships also say `StartupWMClass=dopeiptv`.

### Changed

- About: "Made by" and the Solecraft logotype beside **Close**, a quiet
  link to solecraft.se.
- About: the release notes show only what is new to you - this version's
  own notes when you are up to date, the versions since yours when an
  update is waiting - not every version back to 1.2.15.

## [1.4.2]

Settings rebuilt and applied live, the guide with every channel, links in
front on Linux, and donating from the app.

### Added

- Donating from the app, never in the way: a small red heart beside the
  sidebar's logo (under it on the icon rail) and at the top right of Home,
  its words in the tooltip; "Support dopeIPTV…" in the app menu (in the one
  app menu on macOS) and in About; one card on Home after about ten hours
  of watching, with Donate (away for a year), Not now (three months) and
  I've already donated (for good), which also goes by itself after a week.
  The heart's right-click menu hides it for three months or for good, and
  Settings → General → Support dopeIPTV turns it back on. Links carry
  `?ref=app-heart|app-menu|app-home|app-about` for the site's statistics.
- Settings search across every page; a Picture & sound page; Home's
  shelves as chips; steppers for numbers, durations and sizes.

### Changed

- Settings apply as they change (debounced, and once more on Close) and
  write only what differs; one Close button instead of OK / Cancel.
  Sections are borderless surfaces with hairlines between rows, controls
  filled, not outlined.
- The app icon's triangle is centred by its centroid (38-74% of the tile
  instead of 40-76%); the committed Flatpak and Windows icons are drawn
  again from `make_app_icon`.
- Multiview's button toggles its window.
- On a Linux desktop session links go through Qt's opener first, which
  passes the compositor's activation token, so the browser is raised; in a
  frozen bundle the process carries the system's library paths for the
  moment of the launch. The cleaned xdg-open path stays as the fallback.

### Fixed

- The guide showed only the first 300 channels of "All".
- Category flags for countries named in words, not only flag emoji or
  "SE |" prefixes.
- The rewind buffer logged a traceback when mpv hung up before answering.

## [1.4.1]

Subtitles on at once in any language, themes with a colour of their own,
and readable text on light accents.

### Added

- Eight themes that differ by colour rather than by shade: Ocean, Forest,
  Bordeaux, Synthwave, Amber terminal and Espresso, and two light ones,
  Sand and Sky - 25 in all. Each has an accent of its own (Settings →
  Appearance → the theme's own colour) deep enough to carry the white text
  on buttons, and every one passes the readability test. Names in all 27
  languages.

### Fixed

- Turning subtitles on in a film was still slow when the language wanted
  was not the file's first subtitle track - with the default "Automatic",
  the usual case. The track a film opens with, hidden, is now chosen by the
  languages asked for in Settings, then the language turned on last, then
  the app's own language, so it is usually the one that gets turned on:
  0.10 s instead of a frozen picture for 15 s and more against a slow
  server (two-track MKV, English first, app in Swedish). A track the file
  flags default or forced still shows at the start in "Automatic".
- Text on the accent colour (buttons, the checked nav entry, selections,
  ticks) is near-black where white does not read - Nord, Dracula,
  Catppuccin, Rosé Pine, One Dark, Tokyo Night, Gruvbox, Kanagawa,
  Everforest and the light accents.

### Docs

- README, FEATURES, ARCHITECTURE, DEVELOPER_NOTES, SECURITY, CONTRIBUTING,
  the issue and PR templates and the AppStream description match 1.4.0.
- A donate link: `.github/FUNDING.yml` (the repository's Sponsor button)
  and a "Support dopeIPTV" section in the README, which says what a
  donation pays for: development, the website and the downloads.
- `docs/MAINTAINING.md`: the runbook for whoever takes over. `AGENTS.md`
  is for every AI assistant; `CLAUDE.md`, `GEMINI.md` and
  `.github/copilot-instructions.md` point to it.

## [1.4.0]

Rewind with dopeIPTV's own buffer - downloading on through a pause, back to
live without a reconnect - and a programme guide that keeps itself up to
date.

### Fixed

- **The programme guide no longer stays on yesterday.** The guide was
  loaded at start and then only by a playlist refresh: an app left open
  overnight - or a Mac that slept - showed yesterday's programmes, "The
  server's schedule times look wrong", and an empty guide. A guide counted
  as fresh for six hours after its download, too, also one that a
  provider sends a day at a time and that had run out. The guide is now
  looked at every 20 minutes and whenever the app comes back to the front,
  and fetched again when it is older than six hours or runs out within
  three (at most one try an hour, for guides that always end at midnight).
  The detail panel fills in from the new guide at once, and where the
  provider's guide simply ends before now it says so, instead of "The
  server's schedule times look wrong".

- **No "TIMESHIFT" badge for a pause in the rewind buffer.** Pausing a
  catch-up channel that has the DVR row stamped "⧗ TIMESHIFT" on the
  picture, as if the provider's archive were playing; the pause is the
  buffer's. The badge is now kept for the archive, and the timeshift
  timeline takes how far behind live it is from the buffer.

### Added

- **A new Home.** A featured strip at the top - this week's most popular
  titles the provider has, else what it added last - with the artwork
  big over a soft copy of itself, title, year, rating, Play and More info,
  turning every few seconds (held still under the pointer; Settings ->
  Home -> Featured at the top turns it off). Continue watching is a row of
  wide cards with the time left; a favourite channel's tile says LIVE,
  what is on and how far it has got, on a panel in the logo's colour; the
  popular rows carry their chart position big beside the poster; a
  movie's year and rating sit under its title. Rows page with arrows by
  their title instead of a scrollbar, and the rows of a section have "See
  all". The pictures stay one opaque pixmap per card, so scrolling a full
  page stays as smooth as before (ui/home_widgets.py).
- **Rewind with dopeIPTV's own buffer (experimental).** Settings ->
  Playback -> Rewind with dopeIPTV's own buffer: the app reads a live
  channel from the provider itself and keeps it on disk - in segments of a
  couple of seconds, as far back as the rewind setting says, within a space
  cap (1-20 GB, 2 by default) and never below 1 GB free - and mpv plays it
  from a local server (loopback, a token per session, no provider address
  in it). The download goes on while paused, so LIVE is a jump, never a
  reconnect, and nothing kept is lost; seeks inside what mpv holds are
  mpv's own, further back the local stream opens at another segment. A
  dropped provider connection is opened again by itself, and the gap is
  skipped, never played across; when it gives up, the app's reconnect
  takes over as before. One provider connection, as before - switching
  channels closes it before the next opens. Off by default, and with it
  off live channels play exactly as before; ts only, m3u8 plays as
  before. Measured: the window's event loop is no slower with it on.
  Designed with Luca Merega in the issue that followed pull request #22.
- **Each channel keeps its history (own buffer).** A channel you leave
  keeps what was kept of it - frozen, its provider connection closed at
  once - and coming back to it, the DVR row has that history again, with
  a tick where you were away (the pointer on the row shows the time, and
  "nothing kept here" in the gap, which is skipped, never played across).
  Opening the channel again after a reconnect keeps it too. One space cap
  for all of it: history older than the rewind setting goes, and over the
  cap - or with the disk running low - the channels left longest ago give
  way first, then the one watched; at most eight channels are kept. Only
  for this session: all of it is wiped when the app closes. Settings shows
  where it is and how much it takes, with a button to open the folder.
- **Record from the buffer.** With the own buffer, "Record" in the player
  records from it: no connection of its own, whole through a pause or a
  rewind (the buffer goes on downloading), and from what is on screen -
  rewound, that is the past. Changing channel while it records offers to
  let it go on in the background over a second connection, where the
  account allows more than one (an account that says it allows one is
  only offered to stop); coming back to that channel takes no other
  connection. Across a reconnect gap it goes on with what follows. The
  file begins on a key frame of the video, a few seconds before what was
  on screen, with the stream's tables first: one that began between two
  key frames showed nothing - black or grey in many players - until the
  next one. The question on changing channel now says why: the recording
  keeps its channel downloading, and that is the connection.
- **No popular rows without a TMDB key, now in the log.** The popular rows
  and the featured strip come from TMDB's chart of the week, fetched with
  the TMDB key; a build from source has no built-in one, so after a week
  the rows went away without a word. The log now says so once
  (set DOPEIPTV_TMDB_KEY, or a key of your own in Settings).
- **Turning subtitles on no longer freezes a film.** mpv answers a
  subtitle track chosen during playback with a refresh seek: it drops what
  it has buffered and asks the provider for the stream again from a little
  earlier - measured against a throttled server, 5 to 7 s of frozen
  picture each time subtitles went on, and again after each Off. A film or
  an episode now opens with a track chosen even when none is to show
  (the subtitle languages asked for first), hidden; On shows it and Off
  hides it - 0.1 s - and the track is only changed when another language
  is asked for, which still takes the provider's time. Whether a track
  shows at the start is decided as before (flagged default or forced, or
  in a language asked for), once the tracks are known. A Settings save no
  longer chooses a track mid-film either. A live channel cannot be sought,
  so it never froze, and opens as before.
- **A pause that stops a recording says so.** Without the own buffer, a
  recording in the player is mpv's own, and mpv stops reading the channel
  shortly into a pause - so the recording stood still without a word. The
  first pause of such a recording (or a recording started while paused)
  now says it, and names the setting that records through a pause. A
  recording from the buffer says nothing: it goes on.
- **Refresh the guide from the guide.** A ↻ button in the programme guide's
  window, and "Refresh guide now" in its right-click menu - on a channel
  without programmes and on an empty spot too - fetch the guide again and
  redraw the board when it is in, where it was scrolled to. (Refresh
  playlist fetches the guide again as well, as it did.) "Refresh guide
  now" is also in the right-click menus of a channel, a category in TV
  and TV in the sidebar.
- **tools/epg_check.py** tells the provider's guide from the app's copy
  of it: what the provider sends now - channels, programmes, how many
  have something on, where it ends - beside the copy on this computer,
  with a verdict. It uses the account the app is logged in with and
  prints nothing of it.
- **Stalker / Ministra portals.** A playlist can now be a MAC portal:
  Settings -> Playlists -> Add, "Stalker / Ministra portal", with the
  portal's address and the box's MAC address (written as portals expect
  it, 00:1A:79:12:34:56, from however it was typed). providers/stalker.py
  speaks the portal's API behind the Xtream client's interface: the API
  is found beside the address given (portal.php or server/load.php, with
  or without /stalker_portal), every call looks like a MAG250, an expired
  token is renewed once, and a box the portal does not know or has
  blocked gets the wrong-login message. Channels, films and series - in
  all three layouts portals use for series - and the guide's now and next
  from the portal (it has no XMLTV; a playlist's own guide address still
  works). A channel's or a film's address comes from create_link, fetched
  off the window's thread before it plays (the window never waits on the
  portal), within 8 s; a reconnect asks for a new one, and one the portal
  did not give is not asked for again for 5 s. Exported and imported with its
  MAC. Catch-up from a portal is not supported yet.
- **Test builds (nightly).** Settings -> General -> Update channel ->
  Test builds: the app also offers the test builds of the `testing`
  branch, built with every change by `.github/workflows/nightly.yml` - the
  release workflow called with a version of `<release>.<build>`
  (1.4.0.123: newer than 1.4.0, older than 1.4.1) - and published as GitHub
  pre-releases tagged `nightly-1.4.0.123` (the newest seven are kept).
  Pre-releases are never the latest release, so the Releases channel and
  the website never see them. The AppImage updates itself in place on
  either channel; it is checked every six hours on Test builds.
  A package that did not build for a test build (often a download that
  timed out) is left out and named in its notes, and the run stays green:
  no failure mail for a hiccup. A release still fails loud.

- **The Intel (x86_64) macOS `.dmg` is back (experimental).** Gone since
  1.2.11, because Homebrew stopped making packages for Intel Macs. It is
  now built on the Intel runner with ffmpeg and the libraries mpv needs
  from conda-forge, which still builds them; libmpv itself is built from
  mpv's source against those (conda-forge's own libmpv leaves two of
  mpv's macOS helpers to the mpv program and cannot be loaded by an app).
  packaging/macos_bundle_dylibs.py makes the bundle self-contained. The
  release checks it as it does the Apple Silicon one - with the conda
  environment moved out of reach first, so a library the bundle still
  looked for there fails the build and not on a Mac. If the Intel leg
  fails, the rest of the release still goes out.

### Known issues

- **Flicker around the video in fullscreen on Linux with variable refresh
  rate (VRR).** With VRR on, the display follows the video's frame rate
  (25 or 50 a second) and flickers around the picture on some screens -
  the flicker on GNOME with NVIDIA that 1.2.18 looked into. Turning VRR
  off (GNOME: Settings -> Displays -> Variable Refresh Rate) stops it.

### Changed

- **One bar for rewinding on a catch-up channel.** Watched live with the
  rewind buffer, a channel with the provider's archive had two bars over
  the video, one above the other: the DVR row and the timeshift timeline.
  They now take turns in one place, with **DVR | TIMESHIFT** at the left
  of the bar to switch; the choice is kept for the next channel. A seek
  in the buffer (the arrow keys, -10 s) shows the DVR row, a step into the
  archive (Shift+arrow) the timeline. The timeline has the DVR row's
  panel, and no longer a darker box behind its slider. Fullscreen is as
  before: the timeline alone.

## [1.3.0]

Rewind a live channel, a new look - eight more themes, accents, corners,
the desktop's light and dark mode, the size of everything - subtitles your
way, a docked video you can make taller and flags in the category list on
every system; and an app that keeps up with a big provider while its guide
and lists load.

### Added

- **Eight new themes, and a picker that shows them.** Tokyo Night, Rosé
  Pine, One Dark, Everforest, Kanagawa and High contrast, and two more
  light ones, Catppuccin (latte) and Solarized (light) - 17 in all.
  **Settings → Appearance** shows each as a small picture of the app in
  it, and the accent as a row of colours: three new ones (gold, indigo,
  mint), the theme's own (Nord's frost, Dracula's purple, Gruvbox's
  orange...) and any colour of your own. Every theme keeps its text at a
  contrast of 7:1 or more against its background (a test checks).
- **Follow the desktop's light and dark mode.** The theme you picked while
  the desktop is dark, a light one of your choice while it is light, and
  the switch as the desktop switches - where Qt can tell (KDE, GNOME,
  Windows, macOS); otherwise the picked theme stays.
- **Corners and size.** Sharp, rounded or extra rounded corners - on
  buttons, fields, menus and cards, and on what the app draws itself: the
  grid's tiles and channel logos, Home's cards, the guide's programmes (the
  window's own corners are the desktop's) - and the size of text and
  controls from 90 to 150 %: Qt scales the whole window, so everything
  keeps its proportions. The size applies at the next start;
  a QT_SCALE_FACTOR set in the environment wins.
- **How subtitles look.** Size (75-200 %), colour (white, yellow, light
  gray) and a dark box behind them, under **Settings → Audio & subtitles**
  and in the player's menu (right-click the video → Subtitles → How
  subtitles look), applied to what is playing at once; a subtitle track
  picked by hand stays picked. Subtitles with styling of their own
  keep their colours. The box works with mpv before 0.38 too.

The rest of this section is mostly a contribution by Luca Merega (pull
request #22).

- **Rewind a live channel (DVR).** A row over the bottom of the video shows
  how much of the channel is kept - "DVR −0:18 / 2:00" - with a slider to
  go back in it and a LIVE button to return. Arrow keys seek in it too, and
  a pause picks up where it stopped. Rewinding uses only what mpv actually
  holds and never seeks across a gap. The row floats over the video like a
  film's scrubber, so the mini player never changes height for it, and it
  shows only when the pointer moves over the video and fades after a few
  seconds. At live it says so - LIVE lit, and the time the buffer holds:
  mpv plays about 10 s behind the newest data (the network buffer), which
  is live, not rewound; the time back counts from there, and LIVE returns
  there with the buffer kept. **Settings → Playback → Rewind live
  channels** sets how far back: off, 1-10 minutes in memory (2 by
  default, about 60 MB a minute for an HD channel), or up to 6 hours with
  **Keep the rewind buffer on disk** - mpv's file only grows, 1-4 GB an
  hour while a channel plays, and is freed when the channel changes.
  Paused or rewound for longer than the network buffer, mpv stops reading
  and the channel runs on without it; the row then shows the real time
  behind live, and LIVE opens the channel again rather than landing at the
  end of what had arrived - except while recording, where it keeps the
  stream. LIVE says so first: it reads "↻ LIVE", and its tooltip that the
  rewind buffer starts over and that dragging the bar to its end stays in
  it. Catch-up from the provider's archive works as before.
- **Drag the height of the docked video.** A small handle under the video
  sets how tall it is, and the height is remembered. On Windows the
  detached player now resizes from its edges and corners, also with the
  title bar hidden.
- **Country flags in the category list on every system.** Windows shows a
  flag emoji as two letters; a category named with one ("🇸🇪 Sverige"), or
  with a country code before a separator ("SE | Sport", "DE: News"), now
  gets a small bundled flag (flag-icons, MIT). Codes that providers mostly
  use for something else - AR for Arabic, AF, LA, SA, TV - get none.

### Fixed

- **Lists, categories and the detail panel no longer wait for the
  programme guide.** Every channel list loaded while the guide was coming
  in started another guide load, which then sat on a background thread
  waiting for the first one's download and parse - as did the detail
  panel for every channel clicked. A few clicks took every background
  thread, and nothing else loaded until the guide was in: opening Movies
  took 21 s in a measurement, now 50 ms. One guide load runs at a time,
  and the detail panel fills in its programmes when the guide arrives.
- **"All" with tens of thousands of films, the search box and the switch
  between list and grid react at once.** Each of them asked every row
  whether it was hidden or renamed, also when nothing was (most lists):
  search went from 0.8 s to under 0.3 s, list/grid from 0.5 s to 0.2 s.
  A list without section headers is laid out from one row's height
  instead of asking each of its rows (80,000 films: 0.65 s to 0.1 s).
  The sidebar's category search builds its index off the GUI thread.
- **No more stalls every few seconds while browsing films and series.**
  The TMDB caches (posters, ids, cast) were kept in a settings file, and
  each save - two seconds after any batch of lookups - had Qt rewrite all
  of it on the GUI thread: 0.25 s with a full cache, and the playing video
  stuttered with it. They are files of their own now, written in the
  background; the existing cache moves over on the first start.
- **Video and the window keep up while the app loads in the background.**
  Measured against a big provider (20,000 channels, 80,000 films, 20,000
  series), a playlist refresh held the window - and a playing video - up
  for 6.3 s in all, up to 1.9 s at a time; now 0.2 s, never more than
  60 ms. Opening Home: 1.9 s, up to 0.6 s at a time; now 0.5 s. What did
  it:
  - Every call between Qt and Python waited out the 5 ms turn of any
    thread busy in Python; the turn is now 0.2 ms (1 ms on Windows).
    Home's cards took 9 s to build next to two busy threads; now 0.5 s.
  - The lists kept on disk for a provider that is down: every fetch,
    even of one category, wrote all of them again (tens of MB, several
    times at once), and every start and refresh read all of them back
    in, wanted or not. Each list now has a file of its own, the
    provider's reply as it came, read only when it is going to be used.
  - The provider's lists are parsed a row at a time as far as the
    window is concerned, instead of in one go that stopped it.
  - Home's newest films, series and channels, the guide search's and
    the guide's channel lists, and a cast member's other titles are
    picked out of the whole catalogue on a worker, not the GUI thread.
  - The guide download told the window its progress for every 64 KB -
    2,200 times for a big guide; now when the figure changes.
  - A full garbage collection walked every object in the app every five
    minutes, the whole catalogue included (~150 ms with a big one);
    what it leaves is now set aside until the hour comes round.

- **The app no longer crawls while the programme guide loads.** A big
  guide (hundreds of thousands of programmes) is parsed in a process of
  its own now: parsed in a thread, it held Python's interpreter for most
  of its 10-30 seconds, and the window had to share it - in a measurement
  with a 140 MB guide the window stalled for 1.4 s in all, up to half a
  second at a time, and a playing video stuttered with it; now about
  0.1 s in all, never more than 60 ms. That process also packs the new
  guide for the disk, the saved index is read a piece at a time, and a
  start with a guide on disk reads only its index instead of unpacking
  the whole guide too. A guide older than six hours comes from its saved
  index while the new one downloads, instead of being parsed again first
  (the start of every day); a playlist refresh keeps showing the old
  guide until the new one is in, instead of none for half a minute; and a
  guide already loaded answers at once while a refresh runs, instead of
  holding up the programme lists, logos and searches waiting behind it.
  Where the separate process cannot run, the guide is parsed in the app
  as before.
- **About dopeIPTV, with an update waiting:** on Linux (Wayland) the
  release notes lay over "Update now", "Check for updates", the links and
  the TMDB line, and the title read "About dopeIPTV dopeIPTV". The notes
  arrive after the dialog is up, and needed it to grow, which Wayland did
  not do; their room is now there from the start, so the dialog never
  changes size. When the app is up to date, the box shows what the newest
  version brought.
- **A quieter log on Wayland.** Qt's "QWaylandTextInputv3::disableSurface
  ... but 0x0 is focused" came on every focus change, dozens a minute, and
  buried what the log is for; it is left out like the other harmless
  Wayland lines.

## [1.2.18]

What is popular right now, on Home - and fixes for the AppImage and .deb
on a current Linux distro and for subtitles with the full stop in front.

### Added

- **Popular right now, on Home.** Two new shelves, "Popular movies right
  now" and "Popular series right now": this week's most popular titles on
  TMDB that your provider has, in the chart's order. A provider's API has
  no chart of its own, so TMDB's list of the week is fetched once a day,
  through the TMDB key the covers use, and matched against the provider's
  catalogue - by TMDB id where the provider gives one, else by title and
  year, in English or the app's language, with tags such as "EN - " or
  "|SE|" in front of a name ignored. A copy in a hidden or locked
  category gives way to a visible one. Each shelf can be switched off
  under Settings → Home, and a shelf switched on or off there now shows
  so at once, also while Home is open.

### Fixed

- **AppImage and .deb on a current distro (Arch, and others as they
  update):** every start printed a page of "Fontconfig error: ... invalid
  attribute 'xsi:nil'" and "did not find extension DRI_Mesa version 1".
  The package carried the build machine's older fontconfig, which cannot
  read a newer distro's font configuration, and its older libgbm, which
  the system's Mesa loaded and could not use. Both now come from the
  system, with freetype, harfbuzz and expat, as the AppImage project
  recommends; the .deb lists them as dependencies, and the release build
  starts the AppImage on Arch Linux and fails on either error.
- **Subtitles with the full stop in front (".Hej då").** A subtitle
  translated from an Arabic or Hebrew file can keep that language's
  right-to-left marks around every line, and mpv then laid a Swedish or
  English line out right to left. When a subtitle file is loaded - found
  on OpenSubtitles, picked from disk, or remembered for a title - those
  marks are taken out of every line without an Arabic or Hebrew letter;
  the file itself is left as it was.

## [1.2.17]

The series you follow get a place in Settings, and OpenSubtitles' daily
limit is explained.

### Added

- **Settings → Home → Followed series.** A switch for whether new
  episodes of a followed series are announced (the note in the app, and
  on Linux the desktop notification); the New episodes shelf and the
  dots on new episodes show them either way. Below it, the series this
  playlist follows, by name, with Stop following - no need to find a
  series again to stop following it.

### Changed

- **OpenSubtitles' daily limit is explained.** Settings → Audio &
  subtitles says how many subtitles a day OpenSubtitles allows: 5 per
  internet connection without an account, 20 with a free one. When the
  day's downloads are used up, the search says so in the app's language,
  with where a free account goes, instead of the site's English.

### Fixed

- **Settings → Local files:** the folder list stood at Qt's default
  height, so one folder floated above an empty well, under an empty band
  where the hidden "No folders yet" line still took its room. The list is
  now as tall as its folders (up to six, then it scrolls), each with a
  folder icon and its full path as a tooltip, and one is selected so
  Remove says what it would remove.

## [1.2.16]

A fix for subtitles from OpenSubtitles on macOS, Windows and the Flatpak.

### Fixed

- **Subtitles from OpenSubtitles** were downloaded and loaded, then
  reported as "OpenSubtitles did not send a usable subtitle file" on the
  macOS, Windows and Flatpak builds: their newer mpv (0.37 and later) calls
  the forced-subtitles option sub-forced-events-only, and setting the old
  name failed after the subtitle was already in. The same old name kept
  "On - forced subtitles only" from working there, and could leave a
  subtitle remembered for a title hidden. The player now sets whichever
  name its mpv has, and only the loading itself decides success.

## [1.2.15]

Casting to smart TVs, subtitles from OpenSubtitles, the desktop's media
controls, word when a followed series has a new episode - plus a redesigned
Settings window, the whole app in your own language, Trakt sign-in working
again, and an AppImage that updates itself.

### Added

- **Cast to DLNA / UPnP TVs.** The cast panel finds smart TVs (Samsung, LG,
  Sony, Philips, Panasonic), AV receivers and apps such as Kodi beside the
  Chromecasts, listed as "Name (DLNA)". The TV is handed the stream's own
  address and fetches it itself; a local file is served to it from here,
  with byte ranges so it can seek. Pause, seek, volume and mute work from
  the cast strip. Nothing to install - it works without pychromecast.
- **Subtitles from OpenSubtitles.com.** "Find subtitles online…" in the
  player's Subtitles menu searches for the film, episode or local file
  that is playing - by TMDB id, by the series with season and episode, or
  by the hash of a local file, falling back to the name - and loads the
  pick. A subtitle loaded for a title comes back with it next time. The
  API key goes in Settings → Audio & subtitles (release builds can ship one
  from a `DOPEIPTV_OPENSUBTITLES_KEY` secret); an account is optional and
  only raises the daily download limit. "Load subtitle file…" loads one
  from disk.
- **Desktop media controls (MPRIS, Linux).** GNOME's and KDE's media
  controls, the keyboard's media keys, headphone buttons and KDE Connect
  pause, play, skip and seek, and the desktop shows what is playing with
  its logo. The media keys also work inside the window on every system.
  A switch in Settings → General turns it off.
- **Follow a series.** "Follow series" in a series' right-click menu; the
  provider is asked every few hours what it lists, and new episodes land on
  Home's "New episodes" shelf, in a toast and - on Linux, with the window
  in the background - as a desktop notification. Opening the series selects
  the first new episode and marks the new ones with a dot.
- **Update in place (AppImage).** "Update now" in the new-version banner and
  in About downloads the new AppImage beside the running one, checks it
  against GitHub's SHA-256, and runs its `--self-check` before anything on
  disk changes; only then is it moved into place and our menu entry pointed
  at it, and the app offers to restart into it. The new version removes the
  old file once it has started. A file the user renamed is replaced under
  its own name. A failing self-check is accepted only where the running
  version fails it too (no 3D graphics): never worse than now. Other
  formats keep the "Download" button.
- **The menu entry follows a replaced AppImage.** If the file our menu entry
  launches is gone (an AppImage upgraded by hand), the running AppImage
  takes its place, so the dock icon keeps working.
- **Drop a playlist on the window.** An `.m3u`/`.m3u8` file or a provider
  link dropped anywhere on the window is added as a playlist, and the app
  offers to switch to it.
- **Reorder playlists** by dragging them in Settings → Playlists; the
  playlist menu follows the same order.

### Changed

- **A new Settings window.** A sidebar with fifteen pages and a search
  field replaces the row of tabs. Each page groups its settings in titled
  cards, with a short hint under the ones that need one, and every yes/no
  choice is a switch. Playlists show their server and an "In use" badge,
  Refresh appears only for the playlist in use, and "Reset all settings"
  moved to Advanced. Stored settings are unchanged.
- **Everything in your language.** About 200 texts that were still English
  are translated into all 27 languages: the recording dialogs and why a
  recording stopped, timeshift, list counts, empty lists, the detail panel,
  the player's badges, and the errors from the provider, Trakt,
  Chromecast, the updater and the video player. The log keeps them in
  English, so bug reports stay readable.
- Dates and weekdays follow the app's language instead of the system's
  English, and Qt's own buttons and dialogs (OK/Cancel/Yes/No, file
  dialogs) follow it too.
- Trakt signs in through auth.trakt.tv with PKCE, and a client secret is
  optional (Trakt apps created since October 2026 have none, dopeIPTV's
  own included). The browser sign-in of dopeIPTV's own app returns through
  https://iptv.dope.rs/trakt/callback, which hands it on to the app on
  127.0.0.1 - an app every Trakt account can use may only redirect to
  https://. The device-code sign-in opens Trakt's activation page itself,
  with the code filled in where Trakt offers that.
- "Cast to Chromecast…" is now "Cast to TV…", and the cast panel hides the
  audio, subtitle and picture-size choices for a TV (they belong to the
  Chromecast converter) and says so.

### Fixed

- **A crash under load.** Python's garbage collector ran on whichever
  thread happened to allocate - usually one fetching logos or the guide -
  and freeing a cycle that held Qt objects there could clear a timer's
  callback while the timer could still fire: the app segfaulted. The
  collector now runs on the GUI thread only, on a short timer, and the
  logo cache's prune timer no longer forms such a cycle.
- **Trakt sign-in** ended on Trakt's page with "invalid_client: client_id
  is required", and the device sign-in with HTTP 401: Trakt no longer
  knew the app dopeIPTV signed in through, so it has a new one. Trakt
  also moved its sign-in to a new host in 2026. A sign-in Trakt no longer
  accepts is dropped, so Settings offers Connect again instead of a
  "Connected" that silently fails.
- Trakt's device sign-in waits when Trakt asks it to slow down instead of
  giving up, disconnecting forgets the account's favorites list, and a
  failed watched-history sync no longer blocks every later one.
- Self-update: closing the progress window made every failure look like a
  cancel, so it was never shown.
- Favorites: renaming a folder onto another merged duplicate rows (and a
  later reorder crashed on them); a folder's colour now follows a rename
  and goes with a delete.
- The guide: a damaged cache or index is fetched or parsed again instead
  of failing the guide on every start, and both are written atomically.
- M3U playlists: å/ä/ö came out as "Ã¥" when a server named the wrong
  character set, a byte-order mark hid the header, and `file://` paths
  with spaces did not open. Export/import keeps M3U playlists, and
  removing the active playlist switches to the next one.
- Multiview keeps the screen awake, and Space, M and F act on the focused
  window while multiview is in front (Space restarted the channel behind
  it).
- A pop-out player saved on a monitor that is no longer there opens on
  this one.
- Windows: the detail pane's schedule list crashed.
- The Chromecast device picker and its note were in English in 25
  languages, and eight Serbian texts were in Cyrillic.
- Turkish headings in capitals read "DIL" instead of "DİL".
- About no longer says VLC is built in - the built-in player is mpv.
- macOS install steps (README, website): right-click → Open no longer gets
  past Gatekeeper since macOS 15, the oldest version the app runs on. They
  now go through System Settings → Privacy & Security → Open Anyway. The
  README and the website's help also explain how to update on every
  platform.

## [1.2.14]

Favorites in bulk: several at once, moved between folders by menu or by
drag, and no dialog over the window at startup.

### Added

- **Several favorites at once.** Ctrl/Shift-click gathers channels, movies or
  series in TV, Movies, Series and Favorites; "Add to favorites", "Add to
  folder" and "Remove from favorites" then act on all of them. Gathering rows
  never starts a channel's preview.
- **Move between folders.** In Favorites, "Move to" takes the selected rows
  out of the folder on screen and into another one, or out of every folder.
- **Drag and drop in Favorites.** Drag rows onto a folder in the sidebar to
  move them there, or within a folder to reorder it (when the list is in its
  own order, not sorted).

### Fixed

- Right-clicking a row in a multi-selection (Recordings, History) no longer
  drops the selection, so "Move"/"Delete" act on every selected row.
- A poster in the grid view can no longer be dragged loose of the grid.
- **Catalog metadata in the Linux downloads.** The AppImage and .deb now
  carry the AppStream metainfo (description, links, screenshots) the Flatpak
  already had, so AppImageHub and GNOME Software show them. Its release list
  had stopped at 0.7.2 and is current again; a test and `tools/release.sh`
  now refuse a release the metainfo does not name.
- **No dialog over the window at startup.** The once-only "Add to the
  application menu?" offer is now a link in the status row, opened when
  clicked; the startup dialog covered the app, and was all AppImageHub's
  screenshot of it showed.

## [1.2.13]

Linux packaging: the AppImage and .deb start where they could not, and a
release is now proven to start before it ships.

### Fixed

- **Host C++ runtime.** The bundle shipped libstdc++ and libgcc_s from the
  Ubuntu 22.04 build host (GLIBCXX 3.4.30). The GL driver is the host's,
  and newer Mesa's LLVM needs 3.4.32: with the older copy loaded first,
  Mesa failed to load, X11 was left without a GL config and Qt aborted.
  Both now come from the host; the bundle needs 3.4.29 at most.
- **Host Wayland libraries (#20, @lmerega).** The bundled libwayland-*
  (1.20) shadowed the host's, and Mesa built against Wayland 1.23+ needs
  `wl_display_create_queue_with_name`: on Debian 13 the window never
  appeared under Wayland. The whole client/cursor/EGL/server family is
  left on the host, both in the libmpv dependency staging and after
  PyInstaller's Analysis; the .deb depends on all four.
- **Qt's X11 platform plugin libraries.** libxkbcommon-x11, libxcb-icccm,
  libxcb-keysyms and libxcb-xkb were not installed on the build host, so
  PyInstaller left them out and the plugin could not load on a system
  without them. They are installed on the build host now.
- **No OpenGL, no crash.** On X11 without a usable GLX, Qt aborts the
  process when the video surface's window is created - and for a bare
  QOpenGLContext too. The X server is asked directly (GLX plus an RGBA
  window FBConfig) before the window is built; on a definite no the
  embedded player is left out and video opens externally. Multiview says
  so instead of opening.
- **Qt messages reach the log.** PyQt returns None for Qt's default
  handler, so the message filter dropped every Qt message, including the
  text of a fatal error.
- **`tools/release.sh` works from anywhere inside the clone.**

### Added

- Release checks start the app for real: X11 under Xvfb with the
  distro's own Mesa on Ubuntu 22.04/24.04 and Debian 12/13 (x86_64) and
  Ubuntu 24.04/Debian 13 (ARM), plus native Wayland under Weston on
  Debian 13, where a buffer must be committed to the titled main window.
  The bundle is audited for Wayland libraries and for an X11 plugin that
  cannot resolve.

## [1.2.12]

The Windows player, M3U links read as Xtream logins and a crash on
closing the resume prompt - plus everything a full review of the code
turned up: parental-control holes, refreshes that never refreshed, and a
list of smaller faults and dead code.

### Fixed

- **Windows: in-app video without a Vulkan driver (#19).** libmpv imports
  `vulkan-1.dll`, which only graphics drivers install. The release build
  now compiles the Khronos loader into the bundle, a self-check proves it
  is loaded from there, and `tools/win_dll_audit.py` fails the build on
  any DLL neither Windows nor the bundle provides. Settings > Playback
  names the missing file when in-app video is unavailable.
- **Windows: no console windows.** ffmpeg and ffprobe started by
  recording, the cast bridge and the thumbnailer each got a console of
  their own (for a recording, open the whole time - closing it killed
  the recording). They start with `CREATE_NO_WINDOW`.
- **M3U links stay M3U (#17).** The path fallback in `parse_xtream_url`
  required nothing of the last segment, so `/output/m3u` read as user
  `output`, password `m3u`. It now needs a numeric stream id.
- **Closing the resume prompt no longer crashes (macOS).** Home cards
  emitted `clicked` from `mousePressEvent`; the prompt's event loop and
  leaving Home ran under Qt's implicit grab, and a card deleted meanwhile
  crashed `QApplication::notify`. Cards act on release, deferred.
- **Parental control.** Home's shelves, the guide's whole-lineup
  fallback, the guide search and the cast filmography read the whole
  catalogue and showed locked and hidden categories; they go through one
  filter now, and Home re-filters its cached copies at paint time. Locked
  favorite folders are left off Home. Unlocking a category (menu or
  Manage categories), unlocking a favorite folder and removing a locked
  one ask for the PIN.
- **Switching playlists loads that playlist's rules.** The category and
  channel override stores were built once, so the previous playlist's
  hide/rename/lock rules applied and edits were saved under its key. The
  whole-catalogue caches are dropped on a switch and a refresh too.
- **M3U refresh.** `M3UClient` inherited a no-op `clear_list_cache`, so
  Refresh never re-downloaded; a failed first load was never retried.
  Refresh now re-downloads on the next list call (keeping the channels
  until the new copy parses), failures retry after a minute, and URL
  lookups never wait on a download. `#EXTINF` parsing keeps a comma
  inside a quoted attribute.
- **XMLTV times with `+0200` and no space** parsed as nothing, emptying
  such guides; `Z`/`GMT`/`UTC` read as UTC. A forced guide refresh that
  cannot download falls back to the copy on disk of any age.
- **Xtream: `get_short_epg` answering `[]`** no longer raises.
- **Trakt tokens are refreshed.** The refresh token and expiry were
  stored and never read. Calls now renew the token within ten minutes of
  expiry, under a lock, with a five-minute back-off after a refusal.
  Closing a sign-in dialog any way stops the loopback listener (which
  held its port for three minutes) and the device-code polling.
- **Recordings:** ffmpeg sends the player's User-Agent and reconnects on
  live URLs (not archive windows); the mpv fallback sends the User-Agent
  too. Renaming or moving a recording onto an existing name no longer
  overwrites that file. Recording an on-air programme from the guide
  takes the detail panel's path (in-player capture of the channel being
  watched) instead of a second connection.
- **Artwork:** a TMDB error was cached - persistently - as "no match";
  errors are session-only now. A failed filmography or person lookup left
  the cast panel waiting forever. The image loader wrote a non-image 200
  to its disk cache and refetched it on every paint; such a URL is marked
  dead. The shared dead-URL map is trimmed in place instead of rebound.
  The detail panel paints a poster only for the row still selected.
- **ID3 covers after a UTF-16 description** were cut at the wrong byte.
- **Local files:** leaving mid-scan left the scan marked active, so it
  never ran again that session; thumbnails use the bundled ffmpeg; "Add
  to multiview" lists every cell of the grid.
- **Multiview** reads a channel's archive flags defensively.
- **Stores:** `HistoryStore.remove` compares keys as strings like `add`;
  `FavoriteStore.remove` no longer creates a missing folder;
  `WatchedStore.clear` forgets whole-show marks; malformed watched and
  watch-later caches no longer raise at startup.
- **Crash tracebacks go through the logger**, so they reach
  `DOPEIPTV_LOG_FILE` and are masked.
- **Untranslated strings**: the wrong-credentials dialog, the PIN status
  line and the active-playlist mark.

### Removed

- Dead code: `timeshift_url`, the player's `_is_seekable`,
  `AUDIO_URL_EXTS` and archive-segment flag, the cast bridge's
  `_filter_escape`, `_remove_history`, `is_item_watched`, several
  write-only attributes, and 121 translation keys nothing used (from the
  English source and all 26 locales).

## [1.2.11]

Mostly Linux: the desktop icon, the links in the About window, and a set
of faults that all had the same shape - a list row and the player
disagreeing about what had been selected.

### Fixed

- **The app appears in the application menu, with its icon.** Wayland
  ignores what an app sets for its own window icon: GNOME and KDE read it
  from the .desktop entry matching the window, and an AppImage has never
  had one installed - so the taskbar showed a blank placeholder however
  right the icon inside the download was. The app offers once to add an
  entry (Settings > Playback holds the same switch, and unticking it
  removes the file); `Exec` points at `$APPIMAGE`, so it survives the file
  being moved or upgraded in place. A `.deb`, a Flatpak or a source
  checkout with no stable command is left alone.
- **The Linux icon is the size everyone else's is.** Drawn edge to edge
  while every icon beside it carries a margin - GNOME asks for about 80%
  of the canvas, the same proportion Apple asks for, so one constant now
  serves both. Applied to the runtime icon, the `.deb`, the AppImage and
  the Flatpak, whose committed icon was a single full-bleed 256 px file
  that nothing regenerated; a test now fails if those drift from the code
  that draws them.
- **An icon that will not appear has a readable cause.** Where a stale
  `icon-theme.cache` exists, GTK reads it instead of the directory and an
  icon added since is invisible - one four months old was hiding a set of
  perfectly good files. The app drops a cache older than its own icons,
  and logs one line naming which of the four possible causes applies.
  `install_icon` also replaces an icon whose bytes changed rather than
  skipping anything already present.
- **Links in the About window work again.** Website, download and the
  Trakt pages all did nothing from a packaged build: opening a link starts
  the browser as a child of this process, so it inherited the bundle's
  `LD_LIBRARY_PATH`, loaded our libraries instead of its own and died
  before drawing. Exactly the fault external mpv had; the cure it already
  had is now shared, and every link in the app goes through it.
- **A view toggle inside a series keeps the episodes.** It fell back to
  the series list, and a double-click there tried to play the series
  itself - an error, and playback stopped. Three faults of the same shape,
  plus the versions Favorites, Watchlist and Watched had of it.
- **Hiding a live channel no longer hides a film.** Provider ids are only
  unique within a type, so id 123 in live and id 123 in vod were the same
  row as far as the hidden list was concerned.
- **One scrollbar in the right-hand panel, not two nested ones.** The
  wheel, and a trackpad especially, went to whichever region the pointer
  was over, so the panel simply refused to move.
- **The "Next episode" card sits where the picture ends.** Its inset was
  sized for the floating fullscreen control bar and applied everywhere, so
  docked it hovered a bar's height above empty video.

### Security

- **Credentials are kept out of the log.** An Xtream stream URL carries
  the whole account (`/live/USER/PASS/1234.ts`), and these logs exist to
  be shared in bug reports. Two layers: `redact_url` understands the
  shapes a credential arrives in and is called where a URL is logged, and
  the account's own values are masked in every record by a filter, which
  covers the shapes not yet taught and any log line written later. CodeQL
  flagged three sites; four more had the same shape and are fixed too.
- **The cast bridge answers only for its own files.** It took the file
  name straight from the request and joined it onto our folder behind a
  blocklist that rejected `/` and a leading dot - which let a Windows
  backslash walk out of the folder. It is an allowlist now, with the
  joined path checked to be inside our own directory afterwards.

### Added

- **`DOPEIPTV_MAC_RASTER=1`** selects, on macOS, the fullscreen
  presentation path that cured this on Linux and Windows - opt-in, so both
  can be compared from a single build.

### Removed

- **The Intel (x86_64) macOS `.dmg`.** 1.2.10 is the last release that has
  one. Homebrew moved macOS x86_64 to Tier 3 in September 2026 — no CI, no
  new binary packages — so `brew install mpv` on the Intel runner now
  answers "no bottle available", and the same is coming for every
  dependency as its formula next updates. Building that chain from source
  on a Tier 3 machine takes hours per build and breaks constantly, and
  pinning an old mpv only holds until the next dependency loses its own
  package. Apple has said macOS Tahoe 26 is the last macOS for Intel and
  Homebrew stops running on Intel entirely in September 2027, so this was
  ending either way. Apple Silicon is unaffected.

## [1.2.10]

macOS fullscreen and Windows antivirus, plus a few things around watching
a series in a row.

### Fixed

- **Windows Defender no longer deletes dopeiptv.exe before it starts.** A
  false positive with two build-level causes. PyInstaller ships one
  prebuilt launcher used by every app built with it, and several engines
  hold signatures for those exact bytes, so the app was flagged for being
  a PyInstaller build; it is now compiled from source. The .exe also
  carried no VERSIONINFO resource at all, which weighs against a binary
  heuristically - it now has company, product, description and version,
  generated from `__version__` so it cannot drift. (onedir and no-UPX were
  already right.) The remaining SmartScreen warning needs an authenticode
  signature and a paid certificate; the shipped README covers what the
  warning means and how to report the false positive to Microsoft.

- **The picture no longer freezes on entering macOS fullscreen.** Audio
  carried on while the image stood still - a second or two at best, until
  you tabbed out and back at worst. Fullscreen moves the video into a new
  window, and on macOS a GL surface can keep presenting the frame it had
  in the old one while reporting success throughout. The remedy already
  existed for the pop-out path and had never been wired to this one.
- **Space pauses in fullscreen**, and so does every other shortcut. They
  were window-scoped, and in fullscreen the active window is the one
  showing the picture, so none of them fired there.
- **The pointer hides in fullscreen**, having been hidden on the window
  behind the picture rather than the one in front.
- **The Dock icon is the same size as its neighbours.** Apple insets an
  app icon within its canvas (824 of 1024) and ours was full-bleed. Fixed
  in both places it is set - the bundle's .icns and the icon the running
  app installs, which overrides it. It is also rendered above 256 px for
  the first time, so a retina Dock is no longer upscaling.
- **Subtitles carry to the next episode.** A track choice was filed under
  the episode alone, so autoplay lost it immediately. It is remembered for
  the series too.

### Added

- **A "Next episode" card** over the closing minutes of an episode, to
  skip the credits in one click. How early it appears is a setting
  (Settings > Playback: off, or one to ten minutes); it never advances on
  its own, because where the credits start is a property of the show and
  nothing in the file says where they are.

## [1.2.9]

Your own files, played like everything else - and autoplay works again.

### Added

- **A Local files section**, playing what is on disk and on any share the
  system has already mounted (a gvfs SMB mount on Linux, a `/Volumes` share
  on macOS - ordinary paths, so no in-app SMB client to go wrong).
- **Two views of a library**: plain folder browsing, or an Infuse-style view
  that reads file names and groups episodes into series and seasons, with
  films under Movies. The toggle sits in the middle column.
- **Artwork**: TMDB posters for what can be matched, an ffmpeg frame grab for
  what cannot, and embedded or folder cover art for music. A file with no
  year and no release tag in its name is never guessed at - it gets a
  thumbnail instead of some unrelated film's poster.
- **Music as music**: albums shelved together, artist/album/title read from
  the tags (FLAC, MP3, MP4 - dependency-free, header-only), a right-click
  play queue, a visualiser and a ten-band equaliser.
- **Local files behave like the rest of the app**: resume, a History category
  of their own, casting, multiview, and Trakt scrobbling where TMDB can name
  the file. A file on an unmounted share says so and offers to drop the row.
- **A settings section** for the watched folders and for clearing caches.
- **Live scan progress**, with results appearing as they are found rather
  than after the whole tree has been walked.
- **A native Windows ARM64 build.**

### Fixed

- **Autoplay, everywhere.** The music queue, local series and streamed
  episodes all hang off one signal, raised only from a poll of mpv's
  `eof-reached` - which is true only while `keep-open` is in force, and only
  if a poll catches it. End of playback now comes from mpv's `end-file`
  event, delivered exactly once whatever the options say; the poll stays as
  a backup.
- **The next episode no longer arrives paused.** `keep-open` pauses mpv at
  end of file, and that pause is player state, not file state, so it
  survived loading the next file.
- **Local series play through.** A local episode is not a provider episode
  and never reached the autoplay branch. Music always plays on; video only
  when it really is an episode, so one film ending never starts another.
- **An already-watched episode replays from History.** Those rows carry the
  series context but no provider episode id, and the URL was built from the
  missing id - a path that never existed.
- **Artwork is fetched for a whole shelf**, not only its first batch.
- **File work moved off the UI thread** - listing, tag reads and library
  walks are SMB round trips, and on the UI thread they were the macOS
  spinning beachball.
- **A frozen picture in macOS fullscreen heals itself** instead of waiting
  for the user to tab out and back.
- **A plot summary is never rendered as markup**: the music panel switches
  that label to rich text and did not switch it back.
- The Intel macOS build moved to `macos-15-intel`; its retired predecessor
  queued forever.

## [1.2.8]

### Fixed

- **The app no longer dies where the decimal separator is a comma.** On a
  German or French system it closed without a word as the video player
  initialised - on a fresh install, that was the wizard's "Try demo" button.
  libmpv requires the C numeric locale; Qt sets the locale from the system.
  It is now reset right before the player is created. (#18)
- **An M3U link is no longer mistaken for an Xtream URL** when its path has
  two or more segments; those were read as username and password.

### Added

- **An Intel (x86_64) macOS .dmg**, alongside the Apple Silicon one.

## [1.2.7]

### Fixed

- Casting: the stale-session check, a crash in the spool lead, the archive
  rewind, a 4K cap, and clicks on the seek bar landing where they were
  aimed. Chromecast setup now asks which device it is rather than whether
  it is old.

## [1.2.6]

Casting works.

### Added

- **A cast strip above the player**, naming the device and what was sent
  there, with a stop button, for as long as a cast runs. Casting stops local
  playback - the receiver pulls the stream itself - so the player pane went
  black with nothing anywhere saying why.
- **A local converter for channels the receiver cannot decode.** ffmpeg runs
  here and serves the result on the LAN, with the video copied through
  untouched and only the part the receiver could not take re-encoded (almost
  always just the audio; video only for HEVC, which is expensive and says so
  in the log). It is reached only after the device has refused the stream
  itself, so a receiver that decodes the channel never touches it, and what a
  device refuses is remembered for the session so the same twenty seconds of
  refusals are not spent again. ffmpeg is already required for recording, so
  this adds no dependency.
- **The log now says what a cast is doing** at every step: the address and
  MIME type handed over, the receiver's state and the sender's own connection
  for the whole life of the cast, the head of the playlist, the codecs inside
  the stream, and which of the two paths - the provider's own stream or the
  converted one - reached the TV.

### Fixed

- **Casting a live channel produced no picture.** The receiver was handed the
  panel's address and left to resolve the redirect itself. It now gets the
  address the stream really lives at, labelled with the Content-Type the
  server reports rather than a guess from a file extension - a resolved
  address usually has no extension at all, and the guess landed on
  `video/mp4`, so an HLS playlist was announced as an MP4 and refused.
- **Casting from History could never work.** It handed over the address the
  channel was played from - a raw MPEG transport stream, which the Cast
  platform does not support in any container. The rule is about the row, not
  the section it is shown in, so a live channel is cast as HLS from Channels,
  Favorites, History and Home alike.
- **A refused address gets a second attempt** at the panel URL, letting the
  receiver follow the redirect itself.
- **A cast that was only slow to start was killed by the retry meant to save
  it.** Loading media replaces whatever the receiver is doing, and silence was
  being read as refusal. Only an explicit IDLE with reason ERROR or CANCELLED
  starts another attempt now.
- **Casting took two presses.** The device list offers the devices you cast to
  last time before discovery has finished, so the first press could name a
  device this run had not met yet and failed with "not found - rescan". It
  discovers on demand instead, under a lock so a press during the opening scan
  waits for it rather than starting a second one.
- **Rescanning crashed inside pychromecast** with "Zeroconf instance loop must
  be running, was it already stopped?". Every device holds the browser's
  zeroconf instance and its socket thread reaches for it on reconnect, while
  `stop_discovery()` closes that instance - so the devices were left holding a
  closed one. Devices are disconnected first now, browser second, in both
  rescan and shutdown.
- **Playing something in the app now ends the cast**, which is the same
  handover casting performs in reverse. Otherwise the account held two
  connections at once and, on a tight limit, the new stream was refused - which
  looked like the app being unable to play anything after a cast.
- **Closing the app stops the cast** again. On close this runs in a daemon
  thread racing `os._exit`; tearing the bridge down first spent that budget
  waiting on ffmpeg and the HTTP server, and the stop never reached the
  receiver.
- **A stream the receiver has no decoder for is named** instead of failing
  silently: mpv is decoding the same channel and its codec list is used, with
  the transport stream's own PMT read as the fallback. Raw MPEG-TS and
  Matroska are refused up front rather than cast into the void.



The pop-out player works on Windows.

### Fixed

- **Windows pop-out rendered wrong, then not at all.** Upside down, then black
  on the GL mirror; a single frozen frame on the raster mirror. Both mirrors
  exist for defects Windows does not have - macOS leaves a stale layer behind
  after reparenting a QOpenGLWidget, and Qt/Mesa never presents GL in a second
  top-level window on Linux. 1.2.0 put Windows on the macOS mirror anyway, in
  the release that shipped calling Windows pop-out experimental and untested.
  Windows reparents the real player again, as it did before 1.2.0. Guarded by a
  test that fakes the platform, so it runs on any host.
- **Popping out stopped playback on Windows.** Detaching reparents the control
  bar while the originating click is still in flight; Windows delivers the
  release to whatever widget ends up under the pointer, which is the poster's
  play/stop button - stop, on a live channel. The overlay button now ignores a
  click within 400 ms of a pop-out toggle. Armed on win32 only, so macOS and
  Linux never reach the guard.
- **The pointer did not hide over the Windows pop-out video.** The idle-hide
  lived in the mirror path only; the reparent path arms the same timer now,
  driven by the player's own pointer-move signal, and restores the pointer when
  docking back.

### Internal

- The raster mirror logs a heartbeat (ticks per second, new frames, frames
  shown) instead of only logging state changes - a mirror that ticks without
  producing frames used to look identical to one that had stopped.

## [1.2.4]

Live streams stay up again - 1.2.2 broke them, and this reverts the cause.

### Fixed

- **Live streams dropped within seconds, repeatedly.** 1.2.2 began pushing the
  network-buffer setting (cache-secs, and a demuxer byte budget scaled from it)
  onto the stream already playing, so a changed setting applied immediately.
  It was reasoned to be safe - "a readahead target, no decoder reinit" - and it
  was not: cache-secs is a floor rather than a ceiling, nothing bounded the
  readahead, and reworking the demuxer's budget mid-stream is not free. The
  buffer is applied once per stream in play() again, as it was before 1.2.2; a
  change in Settings takes effect on the next stream. Playback stability
  outranks the convenience of a live-applied setting.
- **Auto-reconnect did nothing.** Recovering a dropped live stream clears the
  player's current URL to mark "nothing is playing" - which is also the guard
  that suppresses the failure diagnosis, so the drop being handled raced in and
  set the "already diagnosed" flag. The retry 300 ms later took its early exit
  and returned silently: the log read "live reconnect (eof) try 1/2" and the
  channel stayed dead, while playing it by hand worked instantly. The flag is
  reset when a reconnect is scheduled, and both silent exits now log why.
- **Trakt watched marks were never written to disk.** WatchedStore.replace()
  rebuilds the whole Trakt layer from a sync payload, and its _save() had
  drifted below the return of the method under it, where it could never run. A
  completed sync updated memory only: the marks were gone on the next start,
  and last_sync_at never stuck either, so the app re-synced on every launch.

### Internal

- The paint heartbeat reports paints per second and the demuxer cache time -
  the two numbers that identified the faults above.
- Dead code removed: two superseded dialogs (316 lines) and two unused
  methods, found by a dead-code scan over the package.

## [1.2.3]

Resizable video windows, sections that remember where you were, and a cast
panel that finally lists the right films.

### Video windows

- **The pop-out and the multiview grid can be resized without the title bar.**
  Both are title-bar-less by default, which left them with no resize grips at
  all - the only way to change their size was to turn the title bar back on.
  The video's own edges are the handles now, with the matching resize cursor
  when you hover one. A press on an edge resizes only; in multiview it does
  not move the audio to that cell.
- **The pointer no longer drags across a maximized video.** Moving it did real
  work per mouse report - hundreds a second - redrawing the centre play/pause
  glyph and re-placing the seek bar, timeshift timeline and sleep pill, each
  of which repaints the video underneath. Measured on 300 pointer events: 299
  surface repaints before, 1 after.

### Browsing

- **Each section remembers the sub-category you were in.** Jumping between TV,
  Movies, Series, Favorites and back dropped you at the top of the category
  list every time. Also for Watch Later, Watched, Recordings and History. A
  category that no longer exists falls back to the usual starting row, and
  explicit navigation - jumping to what's playing, drilling into a series -
  still wins.

### Cast

- **Fixed: a cast member was credited with films they are not in.** Titles were
  matched against your playlist with punctuation *and spaces* stripped, so the
  rule allowing a provider title to match when it merely starts with a credit
  had no word boundaries left - a credit like "America" claimed every
  "American ..." title. "The Wall" is not "The Wall Street Documentary" and
  "Frozen" is not "Frozen II"; genuine release junk ("Inception REPACK") still
  matches.
- **Fixed: picking a title there didn't land you on it.** It was navigated by a
  fixed delay that almost always fired before the category list had loaded, so
  it just played the film with nothing selected and an empty detail panel. It
  now starts playing at once and the middle column follows, in the title's own
  category. Shows drill into their episode list.
- **Fixed: missing posters in the panel.** Artwork is resolved through the same
  service and cache the middle list uses, so a title shows the poster it shows
  there - including the ones whose provider artwork is a dead proxy, where the
  list finds a TMDB poster embedded in that very URL.

### Playback

- **Fixed: unmuting a film that started muted stayed silent** until you replayed
  it. Muting moves the volume slider to 0 with its signals blocked, so mpv was
  handed that 0 as the stream's volume - and clearing the mute flag cannot undo
  a zero volume.

## [1.2.2]

The pop-out player works on Linux again, plus programme-guide, recording,
playlist-refresh, buffer and Continue-watching fixes.

### Pop-out on Linux (rewritten)

- **Fixed: the pop-out window was black.** On modern Qt/Mesa nothing OpenGL
  ever reaches the screen in a *second* top-level window - a reparented video
  surface (on X11 *and* Wayland), a second GL surface, and a native GL child
  window all reported successful rendering and showed black. The Linux pop-out
  no longer puts OpenGL in that window at all: each frame is rendered offscreen
  in the docked player's own (working) GL context and drawn into the pop-out as
  an image. The docked player's mpv instance and render context are never
  moved, freed or reparented, so playback cannot be disturbed by popping out,
  and docking back is instant.
- **Fixed: heavy stuttering in the pop-out.** mpv's render call blocks until
  each frame's target display time by default; called from the UI thread that
  stalled the interface for most of a frame interval (worst on 23.976 fps
  film). We present through a readback rather than a display swap, so mpv no
  longer paces the caller. Frames are also read one tick late (no GPU wait),
  rendered only when mpv actually has a new frame, and capped at 1080p.
- **Fixed: the docked mini player looked broken while popped out** - it still
  reserved height for the control bar that had moved into the pop-out, its
  responsive rules measured the wrong window (hiding the volume slider), and a
  frozen video frame could show through above the "playing in pop-out" panel.
- **Fixed: the control bar's menus (subtitles/options, record, timeshift) never
  opened over the pop-out** on Wayland, and docking back could leave the video
  paused.

### Playback

- **Fixed: "Refresh playlist" did nothing within five minutes of the last
  fetch** - it cleared the memory cache but then served the same lists back
  from the disk copy, so changes at the provider never appeared. Refresh now
  always re-fetches; the disk copy stays as the offline fallback.
- **The network-buffer setting applies to the stream you are watching**, not
  just the next one, and a larger buffer now also raises the demuxer's memory
  budget - so picking a bigger value genuinely cushions stuttery live channels.
- The record/reminder prompt for a broadcast that has not started appears
  immediately again on every channel.
- "Watch the recorded channel" starts playing even when picked the instant a
  recording began.

### Continue watching & History

- **Fixed: a film could not be resumed from Continue watching** (it failed with
  a stream error) and **appeared twice in History**, one copy unplayable. A
  title first played from History lost its identity when its resume point was
  saved; it now keeps both its key and its playable URL.
- **Fixed: Continue-watching cards on Home did nothing when clicked** for those
  same titles.
- **Fixed: a crash when clicking a card on Home.**

### Programme guide

- **Fixed: channel logos only appeared the second time the guide was opened.**
  They load in the background, and a logo arriving after the guide had scrolled
  to "now" was placed far to the left of the channel column instead of in its
  row. Only a logo already in the cache - i.e. one from a previous visit -
  landed correctly.
- **Fixed: clicking a programme's title did not select its box.** The title is
  drawn on top of the card so it can stay readable while the card scrolls, but
  it was answering clicks itself, which put the selection outline around the
  text. Only the box is clickable now.
- **Fixed: the buttons along the bottom were different sizes**, with the
  scheduled-recordings frame taller than the rest and its text out of line.
  Their symbols were emoji characters in the button text, rendered by whatever
  font the system substituted; they are drawn icons now, so the row is even on
  every platform.

### Recording

- **Fixed: a recording started behind the picture you were watching.** With a
  larger buffer the file began up to that much earlier than the frame on
  screen, because the whole buffer - including the part already played - was
  written out.

### Interface

- **The pop-out and volume buttons look right on Linux.** The pop-out symbol
  was a Unicode character that came out tiny outside macOS, and the speaker was
  drawn much smaller than the controls around it. Both are drawn to match their
  neighbours now.
- **The collapsed sidebar is remembered between sessions**, and the app mark at
  its top is no longer clipped on the narrow rail.
- **Multiview keeps your place.** Sending a film or an episode from the player
  to a multiview cell continues where you were instead of starting over
  (swapping two cells carries their positions across as well).

## [1.2.1]

Clearer update notices, a readable About dialog, and a calmer default startup.

- **A clear "new version available" banner.** When a newer release is found, a
  dismissible banner now appears across the top of the window - visible on every
  view, including the full-window Home page where the old sidebar badge was easy
  to miss. It shows once per version (and stays gone once dismissed).
- **Download goes to the website.** The banner's and the About dialog's
  **Download** buttons now open the website instead of the raw GitHub release.
- **Fixed: the About dialog's release notes were unreadable** - an unthemed
  white box with faint text. The notes panel now uses the app theme.
- **The app starts on TV by default.** Home is now opt-in: turn on "Open Home on
  startup" in Settings to land there instead. This applies to first run too.

## [1.2.0]

A dedicated place to manage upcoming recordings, a smoother maximize on macOS,
and a batch of pop-out and Home polish.

### Recordings

- **New "Scheduled recordings" panel.** A dedicated window lists every pending
  recording (recording now + scheduled), soonest first, with **Edit start/stop
  time** and **Cancel** right there. Open it from the player's REC menu or a new
  button in the EPG guide, so upcoming recordings are managed in one place
  instead of hopping between the sidebar and the middle column. It refreshes
  live as recordings start, finish or get cancelled.
- **Upcoming recordings surface on the default Recordings view.** The
  "All recordings" view now shows the pending recordings under an "Upcoming"
  header at the top (they were previously only under the "Active & scheduled" /
  "Upcoming" sub-categories). Folder views are unaffected.
- **Fixed: "Watch the recorded channel" did nothing when picked the instant a
  recording started.** ffmpeg creates the output file a beat after the job
  begins, so the option found no file and gave up silently. It now waits
  briefly for the file and starts playback automatically.
- Recording status and category labels are now translated in every language.

### Player & pop-out

- **macOS: maximizing the mini player is now as smooth as the pop-out.** It goes
  fullscreen through a frameless mirror window instead of the decorated main
  window, skipping the slow native fullscreen animation and the pane teardown -
  and you get the full control bar, auto-hiding controls and cursor-hide in
  maximized mode. Every way out (button, Escape, double-click) docks straight
  back to the mini player.
- **The pop-out control bar auto-hides** after a few idle seconds and returns on
  mouse movement, and **the mouse cursor now hides** over the video in the
  pop-out - windowed and fullscreen.
- **Sleep-timer countdown.** A top-right pill shows the time left before
  playback stops. It auto-hides with the other controls but pins on - and turns
  red - for the final 30 seconds, so the imminent stop is unmissable.
- **Fixed: a crash when opening the pop-out.** The seek bar's hover tooltip
  held a reference to a window that had been destroyed by the reparent; it is
  now rebuilt on demand.
- **Windows: the pop-out now uses the same mirror approach as macOS.** This is
  **experimental and not yet sufficiently tested on Windows** - treat Windows
  pop-out as unstable for now. Linux keeps its existing (unchanged) pop-out.

### Home

- **Resuming a movie from Home lands in its own category** with the movie
  selected, instead of leaving you in whatever category was last open.
- TV-channel logos on Home are centred in their tiles (and a touch larger).

### Settings

- **"Reset all settings" now really clears everything.** Watched, Watch Later
  and resume positions live in separate config files and used to survive a
  reset; all three are now cleared alongside the main settings.

## [1.1.0]

Video stability on macOS, smarter series navigation, a leaner Home, and a
faster app all around.

### Video

- **Fixed: pop-out froze or blanked the video (audio kept playing).** Docking
  the player in or out of the pop-out window reparents the video widget. On
  macOS (shared OpenGL contexts) Qt *preserves* the GL context across that
  reparent, so none of the usual rebuild hooks fire - the widget's backing
  framebuffer was still composed against the old window and the screen froze
  on the last frame while mpv kept playing. Only a window resize (e.g.
  fullscreen) recovered it. The player now does the equivalent automatically:
  after every dock/undock the video surface gets a 1-pixel resize nudge that
  rebuilds the backing framebuffer against the new window. Pure widget
  geometry - mpv and the stream are never touched. Where the GL context
  genuinely is recreated (Linux), the render context is rebuilt as before,
  plus a throttled self-heal in the paint path as a safety net.
- **Fixed: entering video fullscreen flashed a half-sized frame.** The window
  went fullscreen *after* painting had resumed, so one frame showed the video
  filling the still-normal-sized window. The whole transition is now painted
  as a single clean cut.

### Series navigation

- **"Now playing" jumps into the right episode.** Clicking the sidebar logo
  while an episode plays now lands inside that series' episode list with the
  playing episode selected - previously an async category reload could bounce
  the view back to "all series" before the drill finished.
- **Home's Continue watching opens the series too.** Clicking a partly-watched
  episode on Home plays it *and* drills the middle column into the series'
  episode list with that episode selected.
- **Back from an episode list lands in the series' own category.** Backing out
  now selects the category the series actually lives in (with the series row
  selected), instead of whatever category happened to be selected before.
- **Stable episode posters on Home.** Continue-watching episode cards resolve
  the series' poster (the same art the episode list shows) instead of
  title-searching the mangled episode name as a movie, which made the poster
  appear and disappear at random.
- **Recently viewed treats episodes as episodes.** History rows for episodes
  now carry their series: replaying one resumes where you left off (it used
  to restart from zero), drills into the series' episode list like Continue
  watching, resolves the series' poster, and reads "Series · S1 E2 - Title"
  instead of a bare "S01 E01". The duplicate rows the old context-less
  fallback created are gone (History also dedupes across int/str id types).

### Home

- **New: a Watch Later shelf.** Movies and shows from your Watch Later list,
  with the same play/drill behaviour as everywhere else; rows the provider
  can't act on are filtered out. Toggleable under Settings > Home.
- **Continue watching and Recently viewed no longer overlap.** A partly-
  watched title lives on Continue watching; Recently viewed shows the rest
  (turn Continue watching off and it shows everything again).
- **The TV guide from Home (or Movies/Series) covers your favorites.** It
  used to open over an arbitrary slice - whatever category the hidden TV
  view had auto-selected, or the first 300 channels of the provider's full
  dump. Now it guides your favorite channels (the lineup you actually
  curated) and falls back to the full lineup when you have none. Opened
  from TV or Favorites it is scoped to the current list, as before.
- **Removed the Featured row.** It was the top 12 of the same recently-added
  movies already shown directly below it - pure duplication, and its oversized
  posters were the slowest part of the page.

### Performance

- **Faster startup**: heavy modules load lazily (~40% off import time), and an
  optional custom allocator (jemalloc/mimalloc) can be enabled with the
  `DOPEIPTV_JEMALLOC` environment variable - off by default, a strict no-op
  unless the library exists.
- **Snappier UI**: fullscreen toggles batch their relayout into one paint,
  the Settings dialog builds ~30% faster, list scrolling and divider drags are
  smoother, and the image caches are bounded (2.5 GB disk budget with
  automatic pruning).
- **Sidebar and layout state survive fullscreen**: the sidebar's expanded/rail
  choice and the middle column's full form are kept across video fullscreen
  round-trips.

### Settings

- **A pasted provider link survives messy input.** Pasting an Xtream/M3U
  link into a server field that already held text (or copying it along with
  a text prefix) used to silently fail the auto-fill; the link is now found
  in the pasted text and the fields fill cleanly.
- **Removed the one-time 0.9.0 settings migration.** Every install that
  needed it has run it; it no longer lurks in the background re-pruning
  settings after a manual reset.
- **Fixed: the language dropdown wouldn't scroll in Settings.** The wheel
  guard that stops the mouse wheel from accidentally changing a setting was
  unknowingly installed on every *scrollbar* too (a scrollbar is a slider to
  Qt), including the one inside the language dropdown's popup - and Qt
  delivers wheel scrolling *through* the scrollbar, so the open list ignored
  the wheel entirely on every platform. Scrollbars are now exempt from the
  guard: the popup (capped at 14 rows, with a visible scrollbar) scrolls
  normally with wheel or trackpad, and every other box still swallows the
  wheel so scrolling the page can't nudge a setting. A restart hint under the
  picker says a language change needs a restart. Release builds also verify
  that all 27 languages load from each packaged artifact (.dmg, Windows zip,
  AppImage/.deb, wheel), so a packaging slip can never silently ship an
  English-only picker again.

## [1.0.1]

Packaging fix for the 1.0 release.

- **Fixed: only English available in the installed apps.** 1.0.0 was the first
  release to ship translations as external `dopeiptv/locale/*.json` files
  rather than inline in the code. In the frozen builds (macOS `.dmg`, Windows
  `.exe`, Linux AppImage/`.deb`) those files weren't located at runtime — on a
  macOS `.app` the code lives in `Contents/Frameworks` while the data lands in
  `Contents/Resources` — so the language picker silently collapsed to English
  only. The locale directory is now found across every packaging layout
  (source, wheel, PyInstaller bundle root, macOS `.app`), and the locale files
  are bundled explicitly in all three PyInstaller specs. The pip/pipx install
  was unaffected. A regression test covers the frozen-bundle lookup.

## [1.0.0]

The 1.0 milestone: dopeIPTV now speaks **27 languages**, sets up from a single
pasted link, scrolls large lineups without lag, and ships a strictly
type-checked logic core with a translator-contribution workflow.

- **27 interface languages** — the whole UI is now translated into 27
  languages (up from 8): added Português, Italiano, Nederlands, Polski,
  Hrvatski, Srpski, Ελληνικά, Türkçe, Українська, Bahasa Indonesia, Tiếng
  Việt, हिन्दी, 日本語, 한국어, Kiswahili, العربية, فارسی, עברית and اردو.
  The four right-to-left languages (Arabic, Persian, Hebrew, Urdu) mirror the
  layout. English is the inline source; every other language is a single
  reviewable `dopeiptv/locale/<code>.json` file, so a native speaker can
  correct one language in isolation.
- **Paste a whole Xtream link** — the onboarding wizard and the Add/Edit
  playlist dialog now accept a full Xtream URL (`get.php`, `player_api.php`,
  or a direct stream URL) pasted into the server field and split it into the
  server / username / password fields for you. Typing the three fields by
  hand still works exactly as before, and the language picker in the welcome
  screen now lists all 27 languages.
- **Smart provider detection** — a pasted link is recognised automatically as
  Xtream or M3U and the wizard/dialog switches mode for you. Xtream is always
  preferred (its API also serves movies, series and EPG), so even a `get.php`
  M3U-export link configures a full Xtream provider.
- **Snappier lists** — channel/movie/series logos and posters are now scaled
  once and cached instead of being re-scaled on every repaint, which removed
  the main source of scroll lag with large lineups. Lists also use smooth
  pixel-granular scrolling and lay huge lineups out in background batches.
  None of this touches the video pipeline.
- **Translator workflow** — a `docs/TRANSLATING.md` guide, a "Translation
  fix" issue template, and a `tools/i18n_status.py` health report (coverage,
  stray keys and placeholder mismatches per language) make it easy for native
  speakers to correct the machine-translated locales.
- **Stricter type gate & docs** (internal) — the mypy type-check now covers
  the whole pure-logic layer (13 modules across `providers/`, `core/` and
  `services/`, up from 3), a few latent type issues were fixed, and every
  module and class now carries a docstring.

## [0.9.0]

**Home** — a full-window start page with a Featured hero row and shelves — plus an
interactive EPG guide, reminders/recording for upcoming programmes, and a big
round of player, artwork and stability work.

- **Home** — a SwipTV-style start page (opens at launch, configurable): an
  oversized **Featured** hero row, and shelves for **Continue watching**,
  **Favourites now** (with the current programme), **favourite movies &
  series**, **Recently viewed** and **Recently added** movies, series *and TV
  channels*. Posters paint instantly on a cold start from a per-playlist disk
  cache and refresh in the background. Text-only rounded quick-nav (TV / EPG
  Guide / Movies / Series / Settings) in the accent colour. Right-click a
  channel tile to set a reminder or record without leaving Home. Clicking a
  channel lands the classic list in that channel's own category with the row
  selected, and the detail panel follows. Every shelf can be toggled in
  Settings.
- **EPG guide, interactive** — channel logos, programme descriptions, an info
  panel, progress on the on-air card, day-jump arrows, full arrow-key
  navigation, sticky programme titles while scrolling, playable rows even for
  channels without guide data, duplicate entries dropped, and the whole guide
  follows the theme's accent colour.
- **Upcoming programmes: reminders & recording** — when a stream hasn't
  started yet (the provider's 407), the app says so at once and offers a
  **reminder when it starts** or a **recording** (until the programme ends, or
  a custom length). The same actions live on right-click — in the channel
  list, in Home and in the detail pane's programme guide. A "don't show
  again" opt-out is resettable in Settings.
- **"Recently added"** — a 🆕 category under TV, Movies and Series (newest
  first, cached briefly so re-opening is instant).
- **Player** — click the video to pause/play with a centred play/pause disc
  (docked, fullscreen and pop-out); the right-click menu is complete
  everywhere (pause/stop, fullscreen, audio/subtitle tracks, delay, aspect,
  filters, sleep timer); hovering the timeshift timeline shows the time you'd
  jump to; the poster overlay tracks pause/play state correctly for
  timeshift and catch-up.
- **Artwork** — episode posters resolve through the show's TMDB artwork
  (providers rarely ship per-episode images), junk cover URLs ("n/A" & co.)
  are skipped, and recordings show their channel's logo.
- **Faster failure answers** — a parallel probe surfaces definitive stream
  errors (forbidden / not found / not started) in about a second instead of
  after the whole retry budget.
- **Onboarding & housekeeping** — clearer first-run flow (playlist name hint,
  Trakt confirmation, icon-only actions), Content Manager lists categories
  alphabetically, community health files (contributing, security policy,
  code of conduct, issue templates).
- **Stability** — many macOS repaint fixes (ghosted shelf titles, menus
  bleeding through the video, double-exposed programme lists), a robustness
  test suite (246 tests), fixed EPG-grid crash on rebuild, and the stuck
  "Loading channels…" indicators are gone for good.
- **Instant startup & outage resilience** — the app opens immediately (no
  more blocking "Connecting to…" splash; credentials verify in the
  background), channel/movie/series lists are cached in memory for 5
  minutes AND mirrored to disk per playlist, so a down or overloaded
  provider shows the last known lineup instead of empty lists. After a
  network failure the client fails fast for 30 s (no more minutes-long
  hangs), and any successful reply lifts the cooldown at once.
- **Timeshift trust** — only a proven provider response ("this is an error
  page, not a stream") may ever hide a channel's catch-up. Player-level
  noise (an mpv error right after the swap, a too-early "not seekable"
  reading) no longer silently strips timeshift off working channels, and
  the archive probe treats a network failure on any URL format as
  inconclusive. The TIMESHIFT badge no longer appears when pausing a
  channel without an archive (that pause rides mpv's local buffer).
- **Fewer wrong prompts** — the "upcoming broadcast" reminder/record dialog
  is no longer shown when an overloaded panel answers 407 for an ordinary
  live channel (the guide-on-air check and the network cooldown gate it).
- **One-time settings reset** — because so much changed, the first launch
  of 0.9.0 resets stored settings to the new defaults. Playlists,
  favorites, history, reminders, recordings, category customisations,
  parental PIN, language and the Trakt account are all kept.

## [0.8.1]

**Fix: working catch-up channels could silently lose their timeshift.**

- A momentary network failure during the archive check (timeout, DNS/TLS error, refused connection) was treated as proof that a channel serves no catch-up, hiding its whole timeshift UI for 14 days with no message. Only a real provider response (an error page instead of a stream) can hide a channel's catch-up now; network failures leave everything untouched and show a clear "couldn't reach the archive" status instead. Channels already hidden on 0.8.0 come back after one playlist refresh (↻).

## [0.8.0]

**Multiview** — watch up to nine live channels at once — plus a sharper,
truly cross-platform interface and a long list of fixes.

- **Multiview** — a separate grid window (2/4/6/9 windows, size under Settings → Multiview) where every window is an independent stream: mix channels from different playlists/accounts, click a window for audio focus (red border marks the audible one), right-click for mute, **audio/subtitle track choice**, **move/swap between windows** or remove. Catch-up channels get a **real timeshift timeline** — programme ticks from the EPG, hover names the programme, drag to any point in the provider archive, a LIVE pill jumps back to the edge. Each window shows its channel, current programme and source playlist; overlays, controls and the mouse cursor auto-hide; double-click maximizes; viewing is recorded in History. Send the currently playing video there via right-click, and starting playback in the main window offers to close multiview (configurable). A Settings → Multiview tab collects everything: grid size, title bar/always-on-top, remembered window geometry, auto-hide delay, seek step, audio behavior and the connection-conflict policy.
- **Identical icons on every OS** — the sidebar and control icons are now a hand-drawn vector set (no more emoji fonts that rendered differently on Linux/macOS/Windows), the playlist switcher is a compact icon chip that reveals the active playlist's name on hover, the logo (= jump to now playing) stays on the collapsed rail, and EPG Guide is reachable from right-click menus (TV entry, live categories, channels).
- **Settings overhaul** — a new Multiview tab; number fields with real stepper arrows and dropdowns with visible ▼ on every OS (drawn assets); checkboxes that are actually visible on the OLED pure-black theme; a custom-painted tab bar with identical packed spacing on every platform; the dialog sizes itself to fit.
- **Favorites everywhere** — add/remove favorites from History, Watch Later and Watched; the grouped "All favorites" view routes movies/series to the right store (remove used to silently miss) and no longer auto-plays a movie row as a live channel.
- **Fixes** — resume prompt now appears for movies/series played from Favorites; History entries mis-filed as TV channels are healed automatically and play again; a pending auto-preview can no longer stomp a just-started playback; switching playlists no longer forces a full EPG re-download; macOS: no duplicate app menu, no clipped sidebar icons, and Settings → Reset all settings no longer crashes on exit.
- **Remembered tracks on resume** — the audio/subtitle track you pick for a movie, episode or recording is remembered per title and re-applied when you replay or resume it (picking a subtitle track now also always makes it visible).
- **Performance** — dragging the column dividers is much smoother (icons are cached instead of re-drawn, redundant list relayouts are skipped); app startup is faster (Chromecast support now loads on first use instead of at launch); multiview uses far less memory when the grid mixes plain live channels with catch-up ones (the deep rewind buffer is only allocated where it can be used).

## [0.7.3]

**A real pop-out player, simpler playback, and stream errors that finally
tell you what's wrong.**

- **Pop-out player** — detach the video into its own window (the ⧉ button in the player bar, or `P`) and keep it on a second screen while you browse and zap in the main window. It's the *same* in-app player moved out, so the full control bar, seeking and channel-zapping all come with it. By default it's a clean, title-bar-less video window you move by dragging the video; right-click it for **Always on top**, **Show title bar** or **Auto-hide controls**, double-click for fullscreen, `Esc` to leave it. This replaces Picture-in-Picture, which it fully supersedes.
- **Simpler playback** — removed the confusing "Playback mode" setting. The embedded player is the player; "Open externally" (mpv/VLC) stays on the right-click menu. The two old modes ("reused mpv window" and "external") were buggy or redundant and are gone.
- **Stream errors in plain language** — when a channel won't play, the app now says *why* instead of "loading failed": expired subscription, all connections in use, provider blocked the stream (incl. the non-standard `458`), server unreachable/timeout, or a format it can't play. No debug mode needed.
- **Troubleshooting** — `DOPEIPTV_LOG=debug` now logs every provider call (auth state, connections, HTTP status) with credentials redacted, and `DOPEIPTV_LOG_FILE=/path` tees it to a file for bug reports.

## [0.7.2]

**Windows joins Linux and macOS** — a portable Windows x64 build (unzip and
run, no installer) — plus timeshift and UI fixes.

- **Windows (portable)** — unzip the folder and run `dopeiptv.exe`, no installer and no admin rights; an optional Start-menu/desktop shortcut under Settings → Interface → Maintenance, a bundled README, and a fix for a crash on exit in the windowed build.
- **Timeshift** — channels that advertise catch-up but don't actually serve it now hide the timeshift affordance (list marker, in-player rewind button and seek-bar overlay) instead of leaving it behind an "archive unavailable" message. Channels with a genuinely shorter archive are unaffected.
- The category-search magnifier now sits centred in its button.
- Website: grouped, plain-language download page (OS + CPU), a subtle per-file download counter, and macOS/Windows first-launch notes.

## [0.7.1]

A **UI/UX polish** release: a redesigned, responsive left panel and a calmer
timeshift player.

- **Redesigned left panel** — icons for every nav item, a Browse/Library split with a collapsible Library group, and Guide/Settings as a compact side-by-side pair. The sidebar auto-collapses to the icon rail when the window gets narrow.
- **Responsive layout** — the middle-column controls go compact on a narrow column, the player's control row never drops the volume, and everything below the video lives in one scroll column so the logo/programme info can't overlap the picture. A minimum window size prevents squeezing panes into overlap.
- **Timeshift timeline auto-hides** after a few idle seconds and reappears on interaction.
- Accent colours follow your chosen theme everywhere (EPG "now" progress bar, playing highlights); the sidebar collapses correctly in the Watched/Trakt lists; About → website link and better release-notes formatting.

## [0.7.0]

**Timeshift &amp; catch-up TV**: scrub back into a channel's archive on a live
timeline, pause live TV, or jump to a specific past programme — plus a
**reminders manager**, **search everywhere**, **customizable keyboard
shortcuts**, and **rock-solid video playback** by default.

<details>
<summary><b>Full notes</b></summary>

### Timeshift, catch-up &amp; DVR
- **Live timeline** on timeshift channels — scrub back into the provider's archive and watch what already aired.
- **DVR-style pause** — pause live TV and resume behind live; the player shows how far behind live you are and drops the LIVE tag the moment you pause.
- **Pick a specific past programme** from the guide and play just that show, with a seek bar clamped to the programme's own length.
- **Archive-depth learning** — the app learns how far back each channel really reaches, adapts the “go back” span to it, and recovers gracefully from over-deep requests instead of dropping the channel.
- **Catch-up from History** — resume timeshift straight from a channel in your History, with a catch-up marker on those rows.
- **Per-channel reset** — right-click a timeshift channel to clear its learned archive state.
- Amber timeshift markers, a **Go-live** button, and arrow-key scrubbing (fine-seek inside a segment, Shift+arrow for a coarse timeline step).

### Reminders &amp; guide
- **Reminders manager** — find, review and multi-delete programme reminders in one place; the store is crash-proof against decorated rows.
- **Programme search across the whole guide** — find a show by name anywhere in the EPG.
- **Configurable “upcoming programmes”** in the detail pane (default 5, adjustable).
- Guide polish: a **Close** button, centring over the main window, and deeper EPG fetches.

### Search everywhere
- **Category search** — match category names *and* the channels inside them, with smart ranking; collapsible on the sidebar.
- **Left-column search** in Favorites, Watch Later, Watched, Recordings and History.
- **Jump-to-now-playing** (sidebar logo) also selects the playing channel's category.

### Keyboard &amp; navigation
- **Customizable keyboard-shortcuts editor** with sensible per-OS defaults.

### Video &amp; playback
- **Software decoding is now the default** — like standalone mpv. Modern CPUs handle even 4K 10-bit HEVC/HDR comfortably, and it's immune to the GPU/driver render hazards that could black out hardware-decoded video with subtitles (e.g. the nvidia-open stack).
- **Hardware decoding is an opt-in** setting (Settings → Playback → Video) for those who want it, with mpv's `hwdec-software-fallback` as a safety net for genuine decoder failures.
- **Video filters** — optional deinterlace, sharpen and HDR tone-mapping, plus a **Video** menu in the in-player options.
- Faster channel switching via a light stream probe for live zapping (full analysis is kept for VOD).

### Recordings
- **Editable recording title &amp; description.**
- Recording **stops cleanly when you switch the channel** it's capturing.

### Settings &amp; interface
- Playback settings are **grouped and scrollable**, and **scrolling the page never changes a control** — you have to click into it.
- **Themed spin boxes** (fixes the white-on-white “upcoming count” box) and a tidy **Maintenance** row.

### Fixes
- **Fixed an exit segfault** on newer Python during teardown.
- **macOS:** arrow-key scrubbing works, and Picture-in-Picture stays floating.
- Audio no longer goes silent after switching a movie to a TV channel.
</details>

## [0.6.4]

Stability &amp; housekeeping: **4K plays smoothly**, the app **no longer bloats or
slows down over time**, and **live TV recovers from drops on its own** — plus
continue watching, EPG reminders, and a discreet update check.

<details>
<summary><b>Full notes</b></summary>

### Smooth 4K &amp; playback stability
- **Fixed the periodic 4K stutter.** The resume‑position save was rewriting the whole multi‑MB settings file every 12 s — it now lives in its own small file, so playback is never hitched by it.
- **Fixed the video stutter when dragging the volume slider** (and other quick settings): the big TMDB/Trakt caches shared that same file, so they've moved to a dedicated `cache.ini` and small writes are instant.
- **Hardware decoding on by default** (`hwdec=auto-copy-safe`) for smooth 4K across GPUs, with `DOPEIPTV_HWDEC` / `DOPEIPTV_DEMUX_MAX` / `DOPEIPTV_VIDEO_SYNC` escape hatches.
- Audio no longer goes silent after switching a movie to a TV channel.

### No bloat or slow‑down over time
- **TMDB caches are now capped** so months of browsing can't grow them without bound.
- **EPG guides are gzip‑compressed on disk** (hundreds of MB → tens) — raw guide and parsed index.
- **Orphaned EPG caches are cleaned up at startup** — guides for playlists you've removed no longer pile up (can reclaim gigabytes).
- New **Settings → Playback → “Refresh guide now”** and **“Clear EPG cache”**.

### Live TV
- **Live streams reconnect on drop** instead of freezing on the last frame.
- **“Auto‑reconnect live streams” toggle** — turn it off on a single‑connection/shared account so the app doesn't grab the connection back from another device.
- **Zap conveniences:** a “last channel” key and type‑a‑number to jump.
- **Double‑click to play a channel** by default (single‑click / arrow‑key zapping is now an opt‑in setting).
- **Account status panel:** expiry, days left, and connections for the selected provider.

### Continue watching &amp; Recently added
- **Continue watching** for partly‑watched movies **and** episodes, with the series' artwork + name on episode rows — under both Movies and Series.
- **Recently added** — newest Movies and Series first.

### EPG &amp; reminders
- **Programme reminders** — get notified when a show starts, then tune straight in.
- Clearer loading: a centred spinner and a label that names what's loading.

### Player extras
- **Next‑episode button** and **auto‑play the next episode** at the end.
- **Sleep timer** — stop playback after a chosen number of minutes (presets or custom).
- Stats‑for‑nerds fixes (no more blank rows).

### Trakt &amp; Settings
- Simpler Trakt connect (connect via browser).
- Watched rows are named from Trakt's own title when TMDB has no match.

### Polish &amp; fixes
- **Discreet update indicator** — a small “Update available” pill in the sidebar when a newer release is out (once‑a‑day background check; opt out in Settings → Interface).
- Sidebar rail collapses/expands smoothly within a single drag and snaps clean on release.
- Version numbers realigned, a latent startup crash fixed, and debug scaffolding removed.
</details>

## [0.6.3]

A stability‑and‑polish release: **keyboard shortcuts** across the player and EPG
guide, a **calmer progress indicator**, and a batch of **playback stability**
fixes — plus the app is now **Flathub‑ready** (fully offline build).

<details>
<summary><b>Full notes</b></summary>

### Keyboard shortcuts
- **Global:** `Ctrl+G` opens the EPG guide, `Ctrl+B` toggles the sidebar rail, `Ctrl+Shift+M` toggles focus mode.
- **While the player is up:** `M` mute, `P` Picture‑in‑Picture, `R` record, `I` stream stats, `←`/`→` zap channels, `↑`/`↓` nudge the volume.
- **In the EPG grid:** `N` jumps to now, `P` to the playing channel, `Enter` plays the selected programme.

### Progress indicator
- The loading strip is now a **steady indeterminate indicator** instead of a percentage bar that could stick at “100%”.
- A **watchdog** clears it automatically if a background job never reports back.

### Playback stability
- **Auto‑reconnect** — a live stream that drops on a network hiccup retries quietly instead of failing.
- **Stall recovery** — a watchdog notices a frozen picture and recovers it.
- **No drop on window move** — moving/reparenting the window no longer tears down and rebuilds the video.

### Packaging
- **Flathub‑ready** — the Flatpak manifest builds **fully offline** from pinned, vendored wheels, plus a submission guide.
- Fresh **store screenshots**.
</details>

## Earlier releases

Notes for **0.6.2** and earlier are on the
[GitHub releases page](https://github.com/slimture/dopeIPTV/releases).

[0.6.4]: https://github.com/slimture/dopeIPTV/compare/v0.6.3...v0.6.4
[0.6.3]: https://github.com/slimture/dopeIPTV/compare/v0.6.2...v0.6.3
