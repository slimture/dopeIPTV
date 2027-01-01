# dopeIPTV on Windows

Shipped since 0.7.2: a portable zip, and since 1.4.5 an installer that needs
no administrator rights and updates itself, both for x64 and ARM64. CI builds
them (`release.yml`, `windows-zip`) and attaches them to every release. This
page says what is Windows' own in the app and in its packages. (It was the
porting plan; that is in this file's history.)

## The player

- `dopeplayer.dll` is the same player as on every system (`player/`), built
  on Linux for both processors (`packaging/own_player.py`, the `player` job)
  with Rust's own linker and the C runtime inside. It asks Windows for
  nothing but Windows' own libraries: `tools/win_dll_audit.py` fails the
  build on any other import (issue #19 was one).
- The picture is drawn with Direct3D 11, or OpenGL where that does not work,
  the sound goes out through WASAPI, https is Schannel's.
- **Hardware decoding** goes through Direct3D 11, or Vulkan Video where that is
  missing (H.264, HEVC, VP9, AV1). It is off by default, and not tried on a real
  Windows computer yet.
- `python3 dopeiptv.py --self-check` says whether the player loads and reads
  what it must, `--video-check` draws a test picture. `player/plattformar.sh
  windows` runs the player's own tests under Wine.

## The rest

- `core/platform_windows.py`: desktop OpenGL asked for before the window is
  made, the screen kept awake while something plays, the shortcuts.
- `dopeiptv-win.spec`: a one-folder build; the player's library and
  whisper-cli and `dopeiptv-wg` beside the app.
- `packaging/windows/`: the installer. `core/winupdate.py`: the update of an
  installed app.
- The app's own files, the installer and the uninstaller are signed in
  Solecraft AB's name (`tools/win_sign.py`); SmartScreen may still ask about a
  file few have downloaded.
- A new Windows branch goes behind `sys.platform == "win32"` and does nothing
  elsewhere (`CONTRIBUTING.md`).
