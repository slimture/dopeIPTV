"""The mouse wheel over the picture seeks (#64), by Settings > Playback's
seek step, which the arrow keys go by too (media/embedded.py: seek_step,
wheel_seek, _MacInputFilter._wheel).

- Up is forward, down back, a step per notch; a touchpad's small steps add
  up to a notch; a quick turn of several notches is one seek.
- Only what can be sought: never a live channel without its buffer - there
  the wheel does what it did. Nor with a modifier held, nor off the picture,
  nor over a widget that is not the player's.
- The ◀ 10s / 30s ▶ buttons keep their own steps.

Subprocess pattern (test_embedded): an EmbeddedPlayer owns a GL widget and
tearing it down offscreen can crash at exit after the assertions printed.
"""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QPoint, QPointF, QSettings, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtWidgets import QApplication, QWidget

from dopeiptv.media.embedded import EmbeddedPlayer

app = QApplication.instance() or QApplication([])
settings = QSettings("dopeiptv-test", "wheel-seek")
settings.clear()
p = EmbeddedPlayer(settings=settings)
p.resize(900, 540)
p.show()
app.processEvents()

# -- the seek step: 10 by default, one of 5/10/15/30, anything else the default
assert p.seek_step() == 10
for raw, want in (("15", 15), ("5", 5), ("30", 30), ("7", 10), ("x", 10), ("", 10)):
    settings.setValue("seek_step", raw)
    assert p.seek_step() == want, (raw, p.seek_step())
settings.setValue("seek_step", "15")

sought = []
p._relative_seek = lambda s: sought.append(s)
seekable = [True]
p._mpv_seekable = lambda: seekable[0]
p.current_url = "http://x/movie/1.mkv"

# -- the arrow keys go by it (the buttons keep theirs)
assert p.arrow_scrub(True) and p.arrow_scrub(False)
assert sought == [-15, 15], sought
assert (p.SEEK_BACK, p.SEEK_FWD) == (10, 30)
sought.clear()

f = p._mac_input_filter
surf = p._ov_surface or p.video
mid = surf.rect().center()

def wheel(dy, at=None, mods=Qt.KeyboardModifier.NoModifier, obj=None):
    at = mid if at is None else at
    glob = QPointF(surf.mapToGlobal(at))
    ev = QWheelEvent(QPointF(at), glob, QPoint(0, 0), QPoint(0, dy),
                     Qt.MouseButton.NoButton, mods, Qt.ScrollPhase.NoScrollPhase, False)
    return f.eventFilter(obj if obj is not None else surf, ev)

def flush():
    f._wheel_flush()

# -- a notch up forward, a notch down back
assert wheel(120) is True
flush()
assert sought == [15], sought
assert wheel(-120) is True
flush()
assert sought == [15, -15], sought
sought.clear()

# -- a quick turn of three notches: one seek of three steps
for _ in range(3):
    assert wheel(120)
assert f._wheel_timer.isActive(), "gathered for a moment"
flush()
assert sought == [45], sought
sought.clear()

# -- a touchpad's small steps add up to a notch
assert wheel(40) and wheel(40)
flush()
assert sought == [], "two thirds of a notch is no seek yet"
assert wheel(40)
flush()
assert sought == [15], sought
sought.clear()

# -- over the scrubber floating on the picture: the picture's wheel too
p._show_seek_overlay()
app.processEvents()
if p.seek.isVisible():
    at = p.seek.mapTo(surf, p.seek.rect().center()) if surf.isAncestorOf(p.seek) else None
    glob = p.seek.mapToGlobal(p.seek.rect().center())
    inside = surf.mapFromGlobal(glob)
    if surf.rect().contains(inside):
        assert wheel(120, at=inside, obj=p.seek)
        flush()
        assert sought == [15], sought
        sought.clear()

# -- never: a modifier held, off the picture, another widget's, nothing to seek
assert wheel(120, mods=Qt.KeyboardModifier.ControlModifier) is False
assert wheel(120, mods=Qt.KeyboardModifier.ShiftModifier) is False
below = QPoint(mid.x(), surf.height() + 20)
assert wheel(120, at=below) is False
stranger = QWidget()
assert wheel(120, obj=stranger) is False
seekable[0] = False                     # a live channel without its buffer
assert p.wheel_can_seek() is False
assert wheel(120) is False
flush()
assert sought == [], sought
p.local_buffer_window = lambda: object()  # ... and in its rewind buffer: sought
assert p.wheel_can_seek() is True
assert wheel(-120)
flush()
assert sought == [-15], sought
p.current_url = None                    # nothing plays
assert p.wheel_can_seek() is False and wheel(120) is False

print("WHEEL_SEEK_OK", flush=True)
os._exit(0)
"""


def test_the_wheel_over_the_picture_seeks_by_the_seek_step():
    pytest.importorskip("PyQt6")
    proc = subprocess.run(
        [sys.executable, "-c", _CHILD], capture_output=True, text=True,
        cwd=_REPO_ROOT, timeout=180,
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"))
    assert "WHEEL_SEEK_OK" in proc.stdout, (
        f"stdout={proc.stdout!r}\nstderr={proc.stderr[-2500:]!r}")


def test_the_seek_step_is_on_the_playback_page_and_synced():
    from pathlib import Path
    src = (Path(_REPO_ROOT) / "dopeiptv" / "ui" / "set_watch.py").read_text(encoding="utf-8")
    assert 'put("seek_step", seek_box.currentData())' in src
    assert 'tr("setting_seek_step")' in src
    from dopeiptv.core import sync
    text = (Path(_REPO_ROOT) / "dopeiptv" / "core" / "sync.py").read_text(encoding="utf-8")
    assert '"seek_step"' in text and sync is not None
    map_md = (Path(_REPO_ROOT) / "docs" / "SETTINGS_MAP.md").read_text(encoding="utf-8")
    assert "`seek_step`" in map_md
