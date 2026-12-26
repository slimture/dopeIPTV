"""The ``dopeiptv`` command an installed package runs (pyproject's script):
the window, or - with ``--server`` - server mode without one, which must
not import a widget (dopeiptv/headless.py); ``--pair`` and ``--restore`` the
same way, from a terminal (dopeiptv/terminal.py); with ``--ctl`` first,
dopeiptvctl (dopeiptv/ctl.py); the app's own start of a window for one
stream (dopeiptv/ui/own_window.py). dopeiptv.py does the same for a checkout
and the frozen builds. A start by a dopeiptv:// link reads the link and
nothing after it (core/commands.own_arguments): no link starts server mode
or a terminal's command."""
from __future__ import annotations

import sys


def main() -> int:
    from .core.commands import ctl_arguments, own_arguments, without_window
    sys.argv[1:] = own_arguments(sys.argv[1:])
    ctl = ctl_arguments(sys.argv[1:])
    if ctl is not None:
        from .ctl import main as ctl_main
        return ctl_main(ctl)
    from .core.host_libs import own_library
    own_library()
    from .core.window_handoff import FLAG
    if sys.argv[1:] == [FLAG]:
        from .ui.own_window import main as window_main
        return window_main()
    if without_window(sys.argv[1:]):
        from .headless import main as server_main
        return server_main([a for a in sys.argv[1:] if a != "--server"])
    from .app import main as app_main
    return app_main()


if __name__ == "__main__":
    sys.exit(main())
