"""Showing on a thread of its own in real Qt windows, in X11 and Wayland. Run by hand:

    DOPEPLAYER_LIB=.../libdopeplayer.so QT_QPA_PLATFORM=xcb|wayland python3 tests/visning_qt.py FILM

The film must be at least ten seconds. Prints how evenly it ran in each mode.
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "python"))
import dopeplayer
from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QSurface, QWindow
from PyQt6.QtWidgets import QApplication, QWidget

app = QApplication([])
wayland = app.platformName() == "wayland"
show = shown_in = None


class Window(QWindow):
    def __init__(self):
        super().__init__()
        self.setSurfaceType(QSurface.SurfaceType.OpenGLSurface)

    def event(self, event):
        if event.type() == QEvent.Type.PlatformSurface and shown_in is self:
            if event.surfaceEventType() == event.SurfaceEventType.SurfaceAboutToBeDestroyed:
                print("fönstret försvinner, släppt:", put(None))
        return super().event(event)


def put(window):
    global shown_in
    shown_in = window
    return show.window(int(window.winId()) if window else None)


def make():
    top, window = QWidget(), Window()
    box = QWidget.createWindowContainer(window, top)
    resize(top, box, 400, 300)
    top.show()
    return top, window, box


def resize(top, box, width, height):
    top.resize(width, height)
    box.setGeometry(0, 0, width, height)
    if show:
        show.size(width, height)


def pump(seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)


def busy(seconds):
    """Python works all the time and only releases the lock when it has to."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        sum(n * n for n in range(20000))


def look(where):
    if os.environ.get("BILDER") and not wayland:
        app.primaryScreen().grabWindow(0).toImage().save(f"{os.environ['BILDER']}/{where}.png")


def step(what, wait=pump):
    begun, before = time.monotonic(), show.numbers.shown
    wait(1)
    n = show.numbers
    color = ""
    if not wayland:  # No program may read the screen there.
        picture = app.primaryScreen().grabWindow(int(shown_in.winId())).toImage()
        color = picture.pixelColor(picture.width() // 2, picture.height() // 2).name()
    print(f"{what}: {(n.shown - before) / (time.monotonic() - begun):.1f} bilder/s, längst {n.longest_ms:.0f} ms, "
          f"sen {n.late_ms:.1f}, rita {n.draw_ms:.1f}, byte {n.swap_ms:.1f}, upp {n.upload_ms:.1f}, i gång {n.running} {color}")
    look(what.replace(" ", "-"))


one, first, box = make()
pump(0.6)
begun = time.monotonic()
show, shown_in = dopeplayer.Show(int(first.winId()), wayland), first
print(f"start {(time.monotonic() - begun) * 1e3:.0f} ms")
player = dopeplayer.Player()
show.size(400, 300)
show.player(player)
player.open(sys.argv[1])
pump(0.7)
step("spelar")
step("upptagen Python", busy)
resize(one, box, 640, 480)
step("större")
two, second, other = make()
two.move(700, 0)
pump(0.4)
print("byter fönster:", put(second))
step("annat fönster")
print("släpper och tar tillbaka:", put(None), put(first))
show.size(640, 480)
step("tillbaka")
put(None)
one.hide()
pump(0.3)
one.show()
pump(0.3)
put(first)
step("dold och visad")
one.setWindowFlags(one.windowFlags() | Qt.WindowType.FramelessWindowHint)
one.show()
pump(0.3)
put(first)
step("utan ram")
cover = QWidget()
cover.setStyleSheet("background: black")
cover.showFullScreen()
pump(0.5)
step("täckt av ett annat fönster")
begun = time.monotonic()
show.size(641, 480)
show.redraw()
print(f"storlek och omritning tog {(time.monotonic() - begun) * 1e3:.2f} ms, skala {first.devicePixelRatio()}")
cover.close()
step("framme igen")
one.close()
two.close()
put(None)
show.close()
player.close()
print("slut")
