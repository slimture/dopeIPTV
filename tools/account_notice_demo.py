#!/usr/bin/env python3
"""PROTOTYPE - see the "your account seems to be playing on another device"
message (dopeiptv/media/account_notice.py) in the real window, over a file
of this computer's. No provider, no account, nothing on the network.

    python tools/account_notice_demo.py film.mp4 [--form strip] [--lang sv]
        [--theme light] [--full] [--shot out.png]

--shot saves the screen of a headless weston started with --debug, then
ends. Settings and caches go to a folder of the demo's own."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("film")
ap.add_argument("--form", choices=("card", "strip"), default="card")
ap.add_argument("--lang", default="en")
ap.add_argument("--theme", default="graphite")
ap.add_argument("--full", action="store_true")
ap.add_argument("--popout", action="store_true")
ap.add_argument("--size", default="1440x880")
ap.add_argument("--shot")
args = ap.parse_args()
tmp = tempfile.mkdtemp(prefix="account-notice-")
os.environ.update({f"XDG_{k}_HOME": f"{tmp}/{k.lower()}" for k in ("CONFIG", "CACHE", "DATA")})
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PyQt6.QtCore import QEvent, QObject, QPoint, QRect, QSettings  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tmp)
app = QApplication(sys.argv[:1])

from dopeiptv import i18n  # noqa: E402
from dopeiptv.core.stores import PlaylistStore  # noqa: E402
from dopeiptv.media.account_notice import STRIP, AccountNotice  # noqa: E402
from dopeiptv.media.players import numeric_c  # noqa: E402
from dopeiptv.providers.client import DemoClient  # noqa: E402
from dopeiptv.ui import main_window as mw  # noqa: E402
from dopeiptv.ui.theme import apply_theme, build_style  # noqa: E402

SV = {
    "title": "Ditt konto verkar spela på en annan enhet",
    "body": "Det tillåter en ström åt gången, så de två avbryter varandra. "
            "Stoppa den där, eller stoppa här.",
    "go_on": "Fortsätt här",
    "stop": "Stoppa här",
    "close": "Stäng",
}


def spin(secs: float) -> None:
    end = time.monotonic() + secs
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)


class Keeper(QObject):
    """Keeps the message on the picture as that changes size or window."""

    def __init__(self, player, note: AccountNotice) -> None:
        super().__init__(player)
        self.player, self.note = player, note
        app.installEventFilter(self)
        self.sync()

    def eventFilter(self, obj, event) -> bool:        # noqa: N802 - Qt hook
        if event.type() == QEvent.Type.Resize and obj is self.player._ov_surface:
            self.sync()
        return False

    def sync(self) -> None:
        p, surf = self.player, self.player._ov_surface
        par = surf.parentWidget() or p
        if self.note.parentWidget() is not par:
            self.note.setParent(par)
        floor = p.fs_controls.sizeHint().height() + 12 if p._fs_ui else 0
        self.note.place(QRect(surf.mapTo(par, QPoint(0, 0)), surf.size()), floor)
        self.note.show()
        self.note.raise_()


numeric_c()
s = QSettings(f"{tmp}/s.ini", QSettings.Format.IniFormat)
for key, value in (("theme", args.theme), ("language", args.lang), ("check_updates", "false")):
    s.setValue(key, value)
i18n.set_language(args.lang)
apply_theme(s)
app.setStyleSheet(build_style())
win = mw.MainWindow(DemoClient(), s, PlaylistStore(s))
win.resize(*(int(n) for n in args.size.split("x")))
win.show()
spin(2)
film = str(Path(args.film).resolve())
win._show_place("tv")
spin(1)
win.listw.setCurrentIndex(win.list_model.index(0, 0))
spin(0.5)
win.player.show()
win.player.play(film, "Nature One")
if args.shot:                   # software GL draws mpv's better scalers black
    core = win.player.video.mpv
    for key in ("scale", "dscale", "cscale"):
        core[key] = "bilinear"
    for key in ("dither-depth", "correct-downscaling", "linear-downscaling", "sigmoid-upscaling"):
        core[key] = "no"
spin(6)
if args.popout:
    win._toggle_popout()
    spin(2)
if args.full:
    win._toggle_player_fullscreen()
    spin(2)
note = AccountNotice(win.player, args.form, SV if args.lang == "sv" else None)
keeper = Keeper(win.player, note)
note.go_on.connect(note.hide)
note.stop.connect(lambda: (note.hide(), win.player.stop()))
if not args.shot:
    sys.exit(app.exec())
if args.full:
    win.player._show_overlay()
    keeper.sync()
spin(3)
print("notice", note.geometry(), "picture", win.player._ov_surface.size(), app.platformName(),
      "strip" if args.form == STRIP else "card", flush=True)
shot = subprocess.Popen(["weston-screenshooter"], cwd=tmp)
until = time.monotonic() + 20
while shot.poll() is None and time.monotonic() < until:
    spin(0.05)
made = sorted(Path(tmp).glob("*.png"))
if made:
    Path(args.shot).write_bytes(made[-1].read_bytes())
os._exit(0 if made else 1)
