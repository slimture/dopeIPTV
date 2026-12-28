"""HDR i ett riktigt Qt-fönster i Wayland, i en osynlig mutter som säger att skärmen är i HDR. Körs för hand:

    DOPEPLAYER_LIB=.../libdopeplayer.so QT_QPA_PLATFORM=wayland WAYLAND_DEBUG=client \\
        dbus-run-session -- mutter --debug-control --headless --wayland --no-x11 --virtual-monitor 800x600 \\
        -- python3 tests/visning_hdr.py HDRFILM VANLIGFILM

Filmerna ska vara minst tio sekunder. Skriver hur jämnt de gick i varje läge, och `wp_color` i det som
WAYLAND_DEBUG skriver visar vad servern fick veta. Hur det ser ut syns bara på en riktig skärm.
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
    """Mutter börjar eller slutar säga att skärmen är i HDR."""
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
          f"längst {n.longest_ms:.0f} ms, sen {n.late_ms:.1f}, rita {n.draw_ms:.1f}, byte {n.swap_ms:.1f}, i gång {n.running}", flush=True)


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
