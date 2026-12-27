"""The player's own bar and its Pause, as the picture shows them.

- Pause turned to Play is told to the picture's overlays at once - in full
  screen the window's own repaint never came on some desktops and the bar
  kept its Pause (media/video_thread.py draws them into the picture).
- A film's, an episode's or a programme's bar names the time under the
  pointer ("30:00") - it said nothing at all; a live channel's full screen
  bar the buffer's own clock; a bar that seeks nothing nothing.
The real player in a child process (offscreen).
"""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

pytest.importorskip("PyQt6.QtWidgets")

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtWidgets import QApplication
from dopeiptv.media.embedded import EmbeddedPlayer

app = QApplication.instance() or QApplication([])
p = EmbeddedPlayer()
told = []
p.video.overlays_changed = lambda: told.append(1)
p._paused = False
p._sync_pause_label(True)
assert told == [1], told
p._sync_pause_label(True)                  # no change: nothing told
assert told == [1], told
p._sync_pause_label(False)
assert told == [1, 1], told

p._seekable, p._seek_mode = True, "vod"
p.seek.setRange(0, 3600)
p.fs_seek.setRange(0, 3600)
assert p.seek._time_for_frac(0.5) == "30:00"
assert p.fs_seek._time_for_frac(0.25) == "15:00"
assert p._bar_hover_time(p.seek, 1.5) == "1:00:00"
p._seek_mode = "program"
assert p.seek._time_for_frac(0.5) == "30:00"
p._seekable = False
assert p.seek._time_for_frac(0.5) is None
p._seekable, p._seek_mode = True, "live"
assert p.seek._time_for_frac(0.5) is None
p.local_buffer_seek.set_time_provider(lambda f: "21:15")
assert p.fs_seek._time_for_frac(0.5) == "21:15"
p.local_buffer_seek.set_time_provider(None)
assert p.fs_seek._time_for_frac(0.5) is None

# Play where a title ended: from its beginning; a channel is opened again.
class Ended:
    pause = eof_reached = True
    did = []
    def command(self, *a):
        self.did.append(a)

m, again = Ended(), []
p.video.mpv, p.current_url = m, "/film.mkv"
p._at_drop = False
p.resume_requested.connect(lambda: again.append(1))
p._seekable, p._seek_mode = True, "vod"
p.toggle_pause()
assert m.did == [("seek", 0, "absolute")] and m.pause is False and not again
m.pause, p._seek_mode = True, "live"
p.toggle_pause()
assert again == [1] and m.pause is True and len(m.did) == 1
p.video.mpv = p.current_url = None
print("OK", flush=True)
os._exit(0)
"""


def test_pause_is_told_to_the_picture_and_the_bar_names_the_time():
    proc = subprocess.run([sys.executable, "-c", _CHILD], capture_output=True,
                          text=True, cwd=_REPO_ROOT, timeout=120)
    assert proc.returncode == 0 and "OK" in proc.stdout, proc.stdout + proc.stderr
