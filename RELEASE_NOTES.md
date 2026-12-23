## dopeIPTV 2.0.3

**Playback carries on through more trouble by itself, and you are told when your account seems to be playing on another device.**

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

### Thanks

- @donchi40 (#78, #80), @wamanubackup (#79) and @ruddur (#81) for the reports and the patient testing.
- Everyone who told us about the picture freezing.
