#!/usr/bin/env python3
"""dopeIPTV - an elegant IPTV client for Xtream Codes with EPG.

Run with:  python3 dopeiptv.py
"""

import sys

# The guide parser, started by the app itself as a process of its own
# (providers/epg.py, _parse_elsewhere): no window, no allocator re-exec.
if sys.argv[1:2] == ["--epg-index"]:
    from dopeiptv.providers.epg import index_main
    sys.exit(index_main())

# The build asking a bundle what it holds (tools/build_manifest.py): its
# files as it reads them itself, written to a file - no window, no Qt.
if sys.argv[1:2] == ["--build-files"]:
    from dopeiptv.core.build_check import files_main
    sys.exit(files_main(sys.argv[2:]))

# A start by a dopeiptv:// link reads the link and nothing after it: what
# follows a link on the command line came with the link (a quote in it ends
# its argument on Windows) and must never be read as an option below - nor
# by Qt (dopeiptv/core/commands.py, own_arguments). No link starts server
# mode.
from dopeiptv.core.commands import ctl_arguments, own_arguments, without_window

sys.argv[1:] = own_arguments(sys.argv[1:])

# dopeiptvctl as the app's own command (dopeiptv/ctl.py): the home server's
# API from this computer's terminal - no window, no player, nothing heavy.
if ctl_arguments(sys.argv[1:]) is not None:
    from dopeiptv.ctl import main as ctl_main
    sys.exit(ctl_main(ctl_arguments(sys.argv[1:])))

# Optionally re-exec with a custom memory allocator (jemalloc/mimalloc)
# preloaded, before anything heavy is imported. Strict no-op unless a library
# is actually found for this platform, so it can never affect a normal start.
from dopeiptv.core._alloc import maybe_preload_allocator  # noqa: E402

maybe_preload_allocator()

# A frozen Linux build: VA-API's libraries from the host, before libmpv or
# the bundle's ffmpeg loads them (dopeiptv/core/host_libs.py, issue #56).
from dopeiptv.core.host_libs import own_library, settle  # noqa: E402

settle()
own_library()

# A stream in a window of its own (dopeiptv/ui/own_window.py): the app started
# this start itself, and hands it what to play through its standard input.
if sys.argv[1:] == ["--own-window"]:
    from dopeiptv.ui.own_window import main as window_main
    sys.exit(window_main())

# Server mode without a window (dopeiptv/headless.py): no widget, no mpv -
# and --pair / --restore from a terminal the same way (dopeiptv/terminal.py).
if without_window(sys.argv[1:]):
    from dopeiptv.headless import main as server_main
    sys.exit(server_main([a for a in sys.argv[1:] if a != "--server"]))

from dopeiptv.app import main  # noqa: E402  (after the optional re-exec)

if __name__ == "__main__":
    sys.exit(main())
