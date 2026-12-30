"""Test: plays a file or address in a QOpenGLWidget, in the same way as
dopeIPTV shows mpv. Run like this:

    cargo build --release
    DOPEPLAYER_LIB=target/release/libdopeplayer.so python python/prov_qt.py FILE
"""
import sys
import threading

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtGui import QOpenGLContext, QSurfaceFormat
from PyQt6.QtOpenGLWidgets import QOpenGLWidget
from PyQt6.QtWidgets import QApplication

import dopeplayer


class Video(QOpenGLWidget):
    frame_ready = pyqtSignal()

    def __init__(self, device=None):
        super().__init__()
        self.player = dopeplayer.Player(device)
        self.painter = None
        self.drawn = 0
        self.frame_ready.connect(self.update)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._wait, daemon=True)
        self._thread.start()

    def _wait(self):
        while not self._stop.is_set():
            if self.player.wait_frame():
                self.frame_ready.emit()

    def initializeGL(self):
        context = QOpenGLContext.currentContext()
        self.painter = dopeplayer.Painter(context.getProcAddress)
        context.aboutToBeDestroyed.connect(self._free)

    def paintGL(self):
        ratio = self.devicePixelRatio()
        size = round(self.width() * ratio), round(self.height() * ratio)
        self.painter.draw(self.player, self.defaultFramebufferObject(), *size)
        self.drawn += 1

    def _free(self):
        if self.painter:
            self.makeCurrent()
            self.painter.close()
            self.painter = None
            self.doneCurrent()

    def shut(self):
        self._stop.set()
        self._thread.join()
        self._free()
        self.player.close()


def main():
    surface = QSurfaceFormat()
    surface.setVersion(3, 3)
    surface.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
    QSurfaceFormat.setDefaultFormat(surface)
    app = QApplication(sys.argv)
    video = Video()
    video.resize(1280, 720)
    video.show()
    video.player.open(sys.argv[1])
    app.aboutToQuit.connect(video.shut)
    app.exec()


if __name__ == "__main__":
    main()
