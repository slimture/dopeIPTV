"""HDR in a real Qt window in Wayland, in an invisible mutter that says that the screen is in HDR. Run by hand:

    DOPEPLAYER_LIB=.../libdopeplayer.so QT_QPA_PLATFORM=wayland WAYLAND_DEBUG=client \\
        dbus-run-session -- mutter --debug-control --headless --wayland --no-x11 --virtual-monitor 800x600 \\
        -- python3 tests/visning_hdr.py HDRFILM NORMALFILM

The films must be at least ten seconds. Prints how evenly they ran in each mode, and `wp_color` in what
WAYLAND_DEBUG prints shows what the server was told. How it looks can only be seen on a real screen.
"""
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "python"))
import dopeplayer
from PyQt6.QtGui import QSurface, QWindow
from PyQt6.QtWidgets import QApplication

app = QApplication([])
window = QWindow()
window.setSurfaceType(QSurface.SurfaceType.OpenGLSurface)
window.resize(640, 360)
window.show()


def screen(hdr):
    """Mutter starts or stops saying that the screen is in HDR."""
    subprocess.run(["gdbus", "call", "--session", "--dest", "org.gnome.Mutter.DebugControl", "--object-path", "/org/gnome/Mutter/DebugControl",
                    "--method", "org.freedesktop.DBus.Properties.Set", "org.gnome.Mutter.DebugControl", "ForceHDR", f"<{str(hdr).lower()}>"],
                   check=True, stdout=subprocess.DEVNULL)


def pump(seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.002)


def step(what, seconds=1.5):
    print(f"== {what}", file=sys.stderr, flush=True)
    begun, before = time.monotonic(), show.numbers
    pump(seconds)
    n = show.numbers
    print(f"{what}: {(n.shown - before.shown) / (time.monotonic() - begun):.1f} bilder/s, ritat {n.drawn - before.drawn}, "
          f"längst {n.longest_ms:.0f} ms, sen {n.late_ms:.1f}, rita {n.draw_ms:.1f}, byte {n.swap_ms:.1f}, i gång {n.running}, HDR {n.hdr}", flush=True)


pump(0.5)
show = dopeplayer.Show(int(window.winId()), True)
player = dopeplayer.Player()
show.size(640, 360)
show.player(player)
player.open(sys.argv[1])
pump(1)
step("HDR-film, inget sagt")
show.size(500, 300)
step("mindre, inget sagt")
show.size(640, 360)
step("större, inget sagt")
show.hdr(True)
step("sagt, vanlig skärm")
screen(True)
step("skärmen blir HDR")
step("HDR")
show.size(500, 300)
step("mindre")
show.size(640, 360)
step("större")
player.open(sys.argv[2])
step("vanlig film")
player.open(sys.argv[1])
step("HDR-film igen")
show.window(None)
show.window(int(window.winId()))
step("släppt och tillbaka")
screen(False)
step("skärmen blir vanlig")
screen(True)
pump(3)
show.hdr(False)
pump(0.5)
player.pause()
pump(0.3)
show.hdr(True)
step("sagt medan filmen står still")
show.hdr(False)
step("och tillbaka")
show.close()
player.close()
