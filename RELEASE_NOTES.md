## dopeIPTV 2.1.1

**The Windows version is signed, YouTube's live streams play in up to 4K, and HDR can be shown as HDR.**

### New

- **Windows: signed by Solecraft AB.** The installer and the app's own files now say who made them. Windows or your browser may still ask about a new file that few people have downloaded.
- **YouTube live in 1440p and 4K**, when you choose it under Highest picture quality. You can also go back in a live stream: the bar shows up about twenty seconds after it starts, and **LIVE** takes you back.
- **HDR on HDR screens:** on from the start on a Mac. On Windows, and on Linux with Wayland, you turn it on under Settings > Picture and sound. It is new there, so tell us how it looks.
- **With catch-up:** a category with only the channels that have an archive.
- **Download from the player's own menu** while a film or an episode plays.
- **Review channels** also finds channels whose names only look alike. You choose which belong together.

### Changed

- **Windows:** the picture is drawn with Direct3D 11. If that does not work, the app uses OpenGL as before.
- **Local files:** a series is one row with its extras, and names are sorted so that 2 comes before 10.
- **Faster seeking** in films sent in pieces and in MKV files without an index.
- **Less work for computers without a graphics card.**

### Fixed

- **Captions on American channels (CC1)** are shown when you have asked for subtitles in English.
- **Covers and thumbnails on Windows** show in Local files, also when a network drive does not answer.
- **Mac:** the dividers between the lists can be dragged right after full screen.
- **The message that another device is playing** no longer shows when your account has room for more.

### Thanks

- @donchi40 for thorough testing on Windows (#89 to #93), @lmerega for the catch-up category and the download in the player's menu (#87, #88), and @Janoniem for the captions (#94).
