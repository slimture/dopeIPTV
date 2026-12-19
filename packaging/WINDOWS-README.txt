dopeIPTV - Windows (portable)
=============================

RUN
  Unzip this whole folder somewhere, then run dopeiptv.exe.
  Keep the _internal folder next to the exe - don't move the exe out alone.

IF SMARTSCREEN OR DEFENDER WARNS YOU
  Stop. Keep protection enabled and leave quarantined files in quarantine.
  Check the download against the latest release on https://dopeiptv.org/
  or https://github.com/slimture/dopeIPTV/releases. Compare the ZIP's
  SHA-256 checksum with the published one. Check the publisher for signed
  files. If the warning persists, send the version, filename and warning
  text to support.

NO VIDEO INSIDE THE APP - channels open in a separate mpv window, or
"mpv was not found" appears
  The built-in player is libmpv (mpv-2.dll in the _internal folder). When
  Windows cannot load it, the app falls back to an external mpv and says
  why under Settings -> Playback ("Embedded playback unavailable: ...").
  Two known causes:
    - An antivirus quarantined mpv-2.dll. Follow the warning steps above.
    - Earlier releases needed the Vulkan runtime (vulkan-1.dll), which
      graphics drivers install and which old drivers, virtual machines and
      the basic display adapter do not have. This release ships its own
      copy; on an older release, updating the graphics driver also fixes it.
  For a bug report, capture a log: open PowerShell in this folder and run
     $env:DOPEIPTV_LOG="debug"; $env:DOPEIPTV_LOG_FILE="$env:TEMP\dopeiptv.log"; .\dopeiptv.exe
  Review %TEMP%\dopeiptv.log. Share only relevant lines after removing
  personal titles, paths, addresses, logins and codes. Include the version,
  Windows version and steps to reproduce. Never post backups or pairing codes.

OPTIONAL - Start-menu / desktop shortcut
  In the app: Settings -> General -> Create shortcut.
  (Each shortcut is a single .lnk file you can delete anytime.)

REMOVING THE PORTABLE APP
  Turn off server autostart before removing the app. A server startup
  entry can otherwise remain in your Windows profile. Close the app and
  server, then remove the folder you unzipped and any shortcuts you made.

  Other copies can share the same data. Before removing any of it, check
  which copies still need it and back up anything you want to keep.
    %LOCALAPPDATA%\dopeiptv   Cache and local data
    %APPDATA%\dopeiptv        May include playback positions, followed
                              series and server identity files
    HKEY_CURRENT_USER\Software\dopeiptv   Settings and playlists (Registry)

  Your recordings, downloads and saved pictures are separate. Check your
  chosen folders, including Videos and Pictures.

More info: https://dopeiptv.org/?ref=windows-readme
