## dopeIPTV 1.7.2

**Load only what you watch, hardware decoding that works on far more Linux systems, much less memory with a large source - and posters and logos that stay.**

### Added

- **Load only what you watch:** on an Xtream or Stalker source's own page (Settings → Sources → the source → Connection → Load), turn off TV, Movies or Series. What is off is never fetched and shows nowhere; turn it on again and it is all back - nothing is deleted (#57).
- **TV mode on a game controller:** holding the D-pad or the left stick keeps moving through a list, faster the longer you hold it. Over the picture a held direction changes the channel once, so no stream after stream is opened by itself (#59).
- **When the processor cannot keep up** - frames dropped while it is busy - the app suggests hardware decoding once. Turn on chooses "On - safe".
- **Search for people:** type an actor's or director's name on the Search page and pick **People** - their titles in your source open as a page. Only then is what you typed sent to TMDB, and nothing is kept.
- **Seek with the mouse wheel** over the picture - up forward, down back - in a film, an episode or a channel you rewound. How far each notch and each arrow key goes is yours: Settings → Playback → Seek step, 10 seconds by default (#64).
- **Connections at once, your number:** on an Xtream, M3U or Stalker source's own page (Connection), Automatic - what your provider says -, a number from 1 to 10, or No limit. Thanks to Luca Merega (#61).
- **Recordings may use another connection:** on that same page, shown when the account allows more than one. Off - the default - a scheduled recording waits rather than open a second connection while dopeIPTV already uses one, and a note offers to record anyway. Thanks to Luca Merega (#65).
- `DOPEIPTV_LIBMPV=system` plays with your system's own libmpv in the AppImage and the .deb; if it will not load, the bundled one plays and the log says why (#56).

### Changed

- **A new column under the video.** A film, a series or an episode: its poster, one rating (TMDB's, else your provider's), an IMDb link, how far you got, and one row - Play, Continue or Pause, Download, Favorite, Watch later, Cast and More. The cast once, as small photos with their parts - or names only, or nothing (Settings → Posters and info → Cast under a title); click someone and their titles in your source open as a page, where a click only picks. While the film plays, its Pause is in the row, so the poster has no second one. A live channel: what is on now with the minutes left, Record, From the start, Favorite and the guide, then the programmes under Later today, Tomorrow and the weekday - Record and Remind me right on the row.
- **One header on TV, Movies and Series:** the filter, the sort, a size, Grid / List and the buttons that hide the categories and give the player the room. The new **size button** has four steps - Small, Medium, Large, Extra large; Medium is how it looked before. Movies and Series share one size, TV has its own (Compact / Airy became Medium / Large).
- **◀ ▶ go to the episode before and after** while an episode plays - in the player, full screen and TV mode, as the media keys and the phone remote already did.
- **Full screen has one bar:** Pause and Stop, the timeline, its time and one button that opens the rest - channels, the next episode, the sound, recording and leaving full screen at the top of its menu.
- **TV mode:** Options → Poster size (Smaller, Normal, Larger), with the remote or the phone.
- **Kids profiles:** the window that picks what "Only what a grown-up allows" lets through has a filter, so the kids' categories are quick to find among hundreds - any part of the name, in any case - and **Show only chosen** with the number ticked. How many are chosen also shows under Choose categories… and on the Profiles page, with a clear warning when the mode is on and nothing is chosen.
- **Calmer lists:** resting the pointer on a channel, film or series no longer brings up a box repeating what the row already says - only the whole name when it was cut short with "…".
- **The video's menu in groups:** sound, subtitles, picture, watching elsewhere (Cast, multiview, Watch together), the sleep timer and the technical, with Settings last - the right click and the options button are the same menu.
- **Right-click menus in one order** everywhere: Play, then favourite, Watch later and Download, then recording or watched marks, then the guide, multiview, Cast and other players - and Edit, the box and Nerd gathered in their own submenus at the end.
- Settings' sidebar groups stand apart, and the category column has more air.
- **Hardware decoding on Linux:** the AppImage and the .deb use your system's VA-API library and graphics driver, with mpv 0.42 and FFmpeg 9.0 of their own built for them - before, they carried a VA-API library that found the driver only where Ubuntu keeps it (#56). "On - direct" now draws the picture where the graphics card decoded it, never copied (the least power, above all for 4K), and falls back to "On - safe", never to the processor. Settings → Picture and sound says what decodes the picture right now.
- **Rewinding live TV is dopeIPTV's own buffer for everyone:** it goes on downloading through a pause, LIVE never reconnects, and a recording records on while you pause. The switch for it is gone; Nerd → Player → Rewind in the player's memory is the way back for a provider whose streams it does not suit.
- **Much less memory with a large source:** the rows of a category you hid are not kept in memory, the guide keeps only your source's own channels, and big lists are let go when nothing uses them - read back from the copy on your disk, never asked of your provider again (#57).
- **Connections:** dopeIPTV counts only its own connections against your account's limit and says it in one sentence everywhere - "dopeIPTV uses 1 of 1 connections". What your provider says is in use is no longer shown: providers say it wrong too often. A channel that cannot start because the connection is busy still says so.
- The first-run guide no longer warns that every connection is in use - it read as if the app refused your source.
- "Draw the picture on its own thread" moved to Nerd → Player: it is on by default and a way out for troubleshooting. A choice already made still holds.
- TV mode: LB and RB go round the tabs, from the last to the first and back (#58).
- Nerd → Diagnostics says where the memory goes.

### Fixed

- **From the start** of the programme on now plays from its start on the timeline, with LIVE beside it - it played a few seconds and went back to live. A programme from the archive has a clear **LIVE** button too.
- The time under the pointer on the player's scrubber no longer hides behind the picture.
- **GNOME:** the pointer no longer spins for a long while when a film starts or is picked.
- Pause in full screen turns the button to Play straight away - it could keep showing Pause, the big one in the middle too.
- **The time under the pointer** on the player's bar for films, episodes and programmes from the archive, as live TV's timeline has.
- While a film plays, the column under the video leaves out how far it got: the player's timeline shows it.
- An episode under the video has the same buttons as a film: **Favorite** and **Watch later** for its series, and **Cast**.
- **Linux:** choosing a folder or a file can no longer close the app (Add folder in Local files did on some desktops), and every file dialog in the app is the same one.
- The filter in the Series header no longer shows an ✕ while it is empty, as Movies' does not.
- **Linux:** the dock shows the icon you pick on Settings → Appearance - GNOME kept showing the old one.
- **Linux (AppImage):** after an update the dock no longer shows a second dopeIPTV beside the one you pinned.
- **TV mode's guide** shows the programmes of the channels you see under Channels - it could open on the whole line-up from your provider's info channels, with no guide at all. Channels opens on your favourites, else on the category you last watched.
- A download's question when your connection is busy has **Cancel**, and its ✕ cancels too - it started the download anyway.
- The cast under a film fills a wider column with more photos instead of wider gaps.
- **Subtitles:** the language you pick counts with "On (player default)" too - Swedish chosen there now turns Swedish subtitles on. A track named only "swe" counts as Swedish, and subtitles that appear a moment after the picture are no longer missed.
- **Hide the list** is in the View menu (and still Ctrl+Shift+M) instead of a button in every header; the categories' button has a clearer sidebar icon.
- Series' filter is as wide as TV's and Movies'.
- **Posters and channel logos no longer go blank** in a long list: what is on screen now comes first and stays.
- The player's controls come back on every move of the mouse over the picture; the "Next episode" card no longer covers the scrubber; TV mode's info bar no longer opens squeezed to the left.
- Casting from the pop-out no longer hides the picture behind the main window.
- **Windows:** installing or updating while dopeIPTV is open no longer stops on "Error opening file for writing" dopeiptv.exe. The installer now finds a dopeIPTV that is open - it could not see the 64-bit app before - asks to close it when you install by hand and closes it during an update; the app also ends the helper that reads the TV guide as it closes. If something still holds the program - even on a computer where PowerShell is blocked - the installer waits, then says so plainly with Retry and Cancel, and never leaves a half-removed install behind: Cancel keeps the version you have.
- A catch-up channel's DVR row and timeshift timeline can be switched between in full screen too.
- **Steam's Gaming Mode (gamescope):** the mouse pointer lands where it points in every window, Settings too - it missed by hundreds of pixels there (#60, thanks to janvitos).
- Casting from the player's cast button works for an episode, and for whatever plays when another place is open.
- A channel with nothing on the guide has the whole row for its name in the TV list.
- On a narrow TV list the channel that plays says Playing beside its name (#54); Recently watched's heading is the size of the other headings (#55).
- Home's History lines up row under row, and the first click in a list picks the row clicked even when the page is scrolled.
- A crash report says that its log is from the next start, and reports name the Qt that really runs.
- Security: a web page open in a browser at home can no longer slow the phone remote or the remote API - its requests are turned away before they are counted.
- **A TV guide that arrives cut short** no longer replaces the one you have: it is kept only once it reads whole, so the guide stays as it was until a whole one comes.
- The new and edit profile window grows when you turn on Kids profile or Only what a grown-up allows - the Choose categories… button was squeezed into an empty bar.
- The column under the video no longer says "Details and pictures from TMDB" under every title; TMDB's credit is in About.
- **Channels, films and series with no category can be hidden:** they gather under **Uncategorized** at the end of the category list and in Manage categories, and Hide all others hides them too. Before, they stayed in All, Recently added, the guide and search whatever you hid (#62).
