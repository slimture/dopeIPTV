## dopeIPTV 1.7.1

**Mine is now Home, every place's header stays put, many categories managed at once, all your sources' channels sorted by name - and TV mode on a game controller, fixed and easier.**

### Changed

- **Mine is called Home** - the first place in the sidebar, with Continue, your favourites, Watch later, new episodes and History. Nothing else moves, and every setting stays where it was.
- **Every place's header stays at the top** while the place scrolls: Back, the filter, the sort and the switches stay at hand, even in a folder of a thousand files (#39).
- **Manage categories… works on many at once:** pick several with Ctrl or Shift (or Ctrl+A) and hide, lock or unlock them together. Hidden, Locked and Visible are groups that fold, with a filter for a long list, and *Hide all others* says first how many it hides (#48 - thanks to jcalado).
- **A source's page says when it was last refreshed** and when it is refreshed next, with *Refresh now* beside it (#46).
- **Every source, sorted by name:** turn off *Group by source* at the foot of the sort's menu and all your sources' channels come in one list, each row naming its source - so a channel's copies come one after another, and the next is right there when one does not play (#47).

### Fixed

- **dopeIPTV's own rewind buffer** no longer stalls for a few seconds and jumps back when the provider drops the connection - some providers send the last seconds again with their packets renumbered, and the buffer now recognises them and goes on seamlessly. Where a stretch really cannot be joined, the picture no longer stands still until you start the channel again.
- **On Linux the window goes the moment you close it.** Closing can take a few seconds while the app lets go of everything, and KDE could take the window for hung and offer to end it - which ended dopeIPTV with a crash report. Now the window leaves the screen first, so there is nothing to wait for.
- A source that refreshes by itself no longer sends the channel list back to its top while a channel plays: the category and the channel picked stay, and the next channel is the one after it. *Refresh* under Settings → Sources and File → *Refresh playlist* now really read the source again (#40).
- The demo plays all six channels again - two of its test streams had stopped answering.
- TV mode's first stream after the start fills the screen instead of a strip at its top (#41 - thanks to janvitos for the fix, #42).
- With *Start in TV mode* on, Back on Home never leaves TV mode; Options → Leave TV mode is the way out, as before (#45).
- A game controller in TV mode: the left stick's click is favourite, the right one's search, and the legend names the pad's own buttons (#44); LB and RB move between the tabs, as in console apps (#49).
- Under Steam's Gaming Mode (gamescope) Steam's menu shows over TV mode at once instead of minutes later - over a paused picture and any other still screen too, and follows each step while it is open (#50, #51, #53).
- The scrollbar's handle is wider and easy to see on every theme (#43).
- On a Mac the app icon you pick under Settings → Appearance stays when dopeIPTV is closed, in the Dock and in Finder.
- Privacy and security: nothing that could hold a login of yours goes to dopeiptv.org even when the settings are damaged; TMDB is asked nothing more about a title that began to play privately, and its pictures for it come only from the copy on your computer; on Python 3.14 the app refuses a file nested deeper than any real one, as it does on earlier Pythons; and a web page's answer through yt-dlp is read no further than 16 MB.
- Turning on private viewing while only a device at home watches through server mode no longer shows a Stop that stops nothing.
