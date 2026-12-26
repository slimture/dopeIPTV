## dopeIPTV 2.0.4

**A version of repairs: sync keeps what is yours, casting does as it is told, and a great many small faults are gone.**

**Update every computer that syncs, and do it before you add a source on any of them.** A computer still on 2.0.3 that gets a source the others already have can take its favorites and history away on all of them.

### Changed

- The app starts a little faster and uses about 17 MB less memory.
- Every translation has been read through line by line, and one thing has one name.

### Fixed

- **Sync:** adding a source by hand on a second computer no longer removes its favorites and history on the others, updating one computer no longer removes settings chosen on another, and what you remove stays removed.
- **Channels come back by themselves** in more cases: from a portal that was briefly away, and with "Switch source if live TV stops" on for a channel only one source has.
- **Smooth picture without a graphics card:** in a virtual machine, and on computers with weak graphics, the picture could lose more than half its frames, most of all in live sport. The app now notices and draws it in an easier way.
- **Channels that never started:** some HLS channels (addresses ending in .m3u8) kept loading for ever with a newer version of FFmpeg. They start now.
- **A paused film stays paused** when its connection is lost, instead of starting by itself.
- **Multiview:** a channel watched behind live no longer freezes after about half an hour.
- **TV mode:** the next episode plays on instead of stopping after a couple of seconds, lists load when opened again after a source did not answer, and Stop and Pause on the remote control a running cast.
- **Casting:** Stop works while a cast is starting, moving to another TV stops the first one, a search for devices no longer cuts off a cast, and the next episode follows on the TV, on a Kodi too.
- **Recordings:** Stop recording now also saves the recording as MP4, a recording keeps your place when it is renamed, moved or saved as MP4, and deleting all recordings no longer takes the one being recorded.
- **Home server:** posters and logos that were missing on some paired devices are shown, also after the provider was busy for a moment, and a download waits instead of running beside a channel on an account that allows one connection.
- **The guide:** no more missing hours from HDHomeRun, guides without end times are shown, and one broken guide address no longer empties the whole guide.
- **Films with a year in their title**, such as "Blade Runner 2049" and "1917", get the right poster.
- **Music and podcasts:** a song that is in the queue twice no longer makes it start over, large libraries are much faster, and long podcast feeds show their newest episodes.
- **Settings:** a value that arrives from another computer while Settings is open is no longer overwritten, and changing the theme no longer freezes the window for seconds.
- **Keyboard and screen reader:** the keyboard's place shows everywhere, and screen readers hear everything a row shows.
- **Mac:** an update you leave for later is installed when you quit, however long the app has been running.

### Thanks

- @fishingpvalues for the report on the channels that never started (#83), and Luca Merega for a contributed fix (#82).
- Everyone who wrote to us about what did not work.
