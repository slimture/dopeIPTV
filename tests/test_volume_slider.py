"""The player's volume slider (#81): a step a notch, a click where it points,
as wide as its bar allows."""
import os
import subprocess
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CODE = r"""
import os, sys, tempfile
from types import SimpleNamespace
from PyQt6.QtCore import QEvent, QPoint, QPointF, QSettings, Qt
from PyQt6.QtGui import QMouseEvent, QWheelEvent
from PyQt6.QtWidgets import QApplication
app = QApplication([])
from dopeiptv.i18n import tr
from dopeiptv.media import transport
from dopeiptv.media.embedded import EmbeddedPlayer
s = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
p = EmbeddedPlayer(settings=s)
p.resize(700, 460)
p.show()
app.processEvents()
NONE = Qt.MouseButton.NoButton


def turn(w, y):
    at = QPointF(w.rect().center())
    e = QWheelEvent(at, QPointF(w.mapToGlobal(at.toPoint())), QPoint(), QPoint(0, y), NONE,
                    Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
    app.sendEvent(w, e)
    return e.isAccepted()


for w in (p.vol, p.fs_vol):
    w.setValue(50)
    assert turn(w, 120) and w.value() == 51, w.value()
    assert w._hover_tip.text() == tr("tv_volume", n=51) and not w._hover_tip.isHidden()
    turn(w, -240)
    assert w.value() == 49
    for _ in range(4):                      # a touchpad's smaller steps add up
        turn(w, 30)
    assert w.value() == 50
    w.setValue(100)
    assert turn(w, 120) and w.value() == 100    # at the end: still its own
assert p.vol.value() == p.fs_vol.value() == 100 and int(s.value("volume")) == 100

# Over the picture the wheel seeks - but the volume there keeps its own turn.
seeks = []
p.wheel_can_seek = lambda: True
p.wheel_seek = seeks.append
f = p._mac_input_filter if hasattr(p, "_mac_input_filter") else None
if f is not None:
    e = QWheelEvent(QPointF(5, 5), QPointF(p.fs_vol.mapToGlobal(QPoint(5, 5))), QPoint(),
                    QPoint(0, 120), NONE, Qt.KeyboardModifier.NoModifier,
                    Qt.ScrollPhase.NoScrollPhase, False)
    assert not f._wheel(p.fs_vol, e)

# A click lands where it points; the level follows a drag as it goes.
p.vol.resize(110, 28)
heard = []
p.vol.valueChanged.connect(heard.append)


def mouse(kind, x, buttons):
    at = QPointF(x, 14)
    app.sendEvent(p.vol, QMouseEvent(kind, at, QPointF(p.vol.mapToGlobal(at.toPoint())),
                                     Qt.MouseButton.LeftButton, buttons,
                                     Qt.KeyboardModifier.NoModifier))


mouse(QEvent.Type.MouseButtonPress, 55, Qt.MouseButton.LeftButton)
assert 46 <= p.vol.value() <= 54, p.vol.value()
mouse(QEvent.Type.MouseMove, 80, Qt.MouseButton.LeftButton)
assert p.vol.value() > 65 and len(heard) == 2
mouse(QEvent.Type.MouseButtonRelease, 80, NONE)

# As wide as the bar has room for, pause still in the middle.
for live in (True, False):
    p.set_seek_mode("live" if live else "vod")
    for b in (p.ts_btn, p.rec_btn):
        b.setVisible(live)
    for width in (300, 338, 380, 440, 500, 620, 800):
        p.resize(width, 460)
        p._relayout_controls()
        app.processEvents()
        if p.vol.isHidden():
            continue
        assert transport.VOL_MIN <= p.vol.width() <= transport.VOL_MAX
        mid = p.pause_btn.mapTo(p.bar, p.pause_btn.rect().center()).x()
        if width >= 440:
            assert abs(mid - p.bar.width() / 2) <= 3, (live, width, mid, p.vol.width())
            assert p.vol.width() > transport.VOL_MIN, (live, width, p.vol.width())
print("OK", flush=True)
os._exit(0)
"""


def test_the_volume_is_set_finely():
    pytest.importorskip("PyQt6.QtWidgets")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", CODE], cwd=REPO, env=env,
                         capture_output=True, text=True, timeout=120)
    assert "OK" in out.stdout, out.stdout + out.stderr[-3000:]


def test_a_station_without_a_volume_of_its_own_starts_where_the_last_was_put():
    from dopeiptv.core.channel_volume import RADIO, ChannelVolume, parse, station_key

    class Kept(dict):
        def value(self, key, default=None):
            return self.get(key, default)

        def setValue(self, key, value):  # noqa: N802 - Qt's name
            self[key] = value

    store = ChannelVolume(Kept())
    store.put("radio:a", -20)
    assert store.offset("radio:b") == -20 and store.offset("src:1") == 0
    store.put("radio:b", 0)
    assert store.offset("radio:b") == 0 and store.offset("radio:a") == -20
    assert store.offset("radio:c") == 0
    assert station_key("radio:a") == "radio:a"
    assert station_key(RADIO) is station_key("live:1") is station_key(None) is None
    assert parse('{"radio:b": 0, "src:1": 0, "radio:c": "x"}') == {"radio:b": 0}
