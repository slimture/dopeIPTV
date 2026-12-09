"""Full screen's one bar, and every move over the picture bringing up what
a move brings up (media/embedded.py, media/player_overlays.py).

- One bar: Pause and Stop, the timeline, its time (LIVE over a programme
  played from the archive) and the one button that opens the rest; what left the bar is at the top of that button's
  menu (the channel before and after, the next episode, the sound and its
  level, recording and going back where the stream has them, leaving full
  screen). The other buttons stay made, their state kept, in a box never
  shown. Full screen's Stop is the bar's own Stop, then out of full screen.
- A catch-up channel's DVR row and timeline take turns over that bar with
  their switch, as in the window - the choice was gone in full screen.
- A real move of the pointer over the picture, whatever widget is under
  it, brings up the full screen's controls (the video's own move events
  alone did, and macOS hands a GL surface those unreliably) - and a move
  Qt sends while the pointer rests brings up nothing.

Subprocess pattern (test_embedded): an EmbeddedPlayer owns a GL widget and
tearing it down offscreen can crash at exit after the assertions printed.
"""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

pytest.importorskip("PyQt6")

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QPoint
from PyQt6.QtWidgets import QApplication, QMenu, QWidgetAction

from dopeiptv.i18n import tr
from dopeiptv.media.embedded import EmbeddedPlayer

app = QApplication.instance() or QApplication([])
p = EmbeddedPlayer()
p.resize(960, 540)
p.show()
app.processEvents()

# 1. One bar: Pause and Stop, the timeline, its time and the options button.
lay = p.fs_controls.layout()
inside = [lay.itemAt(i).widget() for i in range(lay.count())]
assert inside == [p.fs_pause_btn, p.fs_stop_btn, p.fs_seek, p.fs_time_lbl,
                  p.fs_live_btn, p.fs_opts_btn], inside
# LIVE over a programme played from the archive alone - on full screen's bar
# and on the scrubber over the picture - and it asks for the channel as it airs.
assert p.fs_live_btn.isHidden() and p.prog_live_btn.isHidden()
p.set_seek_mode("program")
assert not p.fs_live_btn.isHidden() and not p.prog_live_btn.isHidden()
assert p.prog_live_btn.parentWidget() is p.seek_overlay
assert p.fs_live_btn.accessibleName() == tr("ts_go_live")
asked = []
p.timeshift_seek.connect(asked.append)
p.prog_live_btn.click()
p.fs_live_btn.click()
assert asked == [0, 0], asked
for mode in ("live", "timeline", "vod"):
    p.set_seek_mode(mode)
    assert p.fs_live_btn.isHidden() and p.prog_live_btn.isHidden(), mode
assert p.fs_stop_btn.accessibleName() == tr("tooltip_stop_playback")
assert p.fs_pause_btn.accessibleName() in (tr("btn_pause"), tr("btn_play"))
assert not p.fs_pause_btn.icon().isNull() and not p.fs_stop_btn.icon().isNull()
retired = (p.fs_prev_btn, p.fs_next_btn, p.fs_back_btn,
           p.fs_fwd_btn, p.fs_mute_btn, p.fs_vol, p.fs_ts_btn, p.fs_rec_btn, p.fs_exit_btn)
assert all(b.parentWidget() is p._fs_off for b in retired)
assert p._fs_off.isHidden() and not p._fs_off.isWindow()
# Their state is kept as ever - shown is never on screen.
p.set_next_available(True)
assert not p.fs_next_btn.isHidden() and not p.fs_next_btn.isVisible()
assert not any(b.isWindow() for b in retired)
# No ⏭ of its own beside ▶ (#66): ▶ goes to the next episode or queued file.
assert not hasattr(p, "nextep_btn") and not hasattr(p, "fs_nextep_btn")
# Every bar floating on the picture names the time under the pointer beside
# the picture, where the picture draws it (seek_slider.set_tip_host).
for bar in (p.seek, p.fs_seek, p.local_buffer_seek, p.ts_slider):
    assert bar._tip_host == p._seek_tip_host
    assert bar._tip_host() is p.video.parentWidget() is p

# 2. What left the bar, at the top of its menu.
def texts(menu):
    return [a.text() for a in menu.actions() if a.text()]

p.current_url = "http://x/live.ts"
p._seek_mode = "live"
p._paused = False
menu = QMenu()
p._fs_actions(menu)
got = texts(menu)
for words in (tr("tooltip_previous_channel"), tr("tooltip_next_channel"),
              tr("tooltip_next_episode"), tr("mv_mute"), tr("tooltip_exit_fullscreen")):
    assert words in got, (words, got)
assert tr("btn_pause") not in got and tr("btn_play") not in got    # on the bar
assert any(isinstance(a, QWidgetAction) for a in menu.actions())      # the level
assert tr("tooltip_record") not in got and tr("tooltip_timeshift") not in got
p.fs_rec_btn.show()
p.fs_ts_btn.show()
menu = QMenu()
p._fs_actions(menu)
got = texts(menu)
assert tr("tooltip_record") in got and tr("tooltip_timeshift") in got
# A film: no channel before and after.
p._seek_mode = "vod"
p._paused = True
p.set_next_available(False)
menu = QMenu()
p._fs_actions(menu)
got = texts(menu)
assert tr("tooltip_next_channel") not in got
assert tr("tooltip_next_episode") not in got
# An episode: ◀ ▶ step the episodes - their words say so - and each is
# there only with an episode to go to; a channel's as ever after.
p.set_next_available(True)
p.set_zap_kind("episode", prev=True)
assert p.prev_btn.accessibleName() == tr("tooltip_previous_episode")
assert p.next_btn.accessibleName() == tr("tooltip_next_episode")
assert p.prev_btn.toolTip() == tr("tooltip_previous_episode") + " (Ctrl+Left)"
assert p.prev_btn.isEnabled() and p.next_btn.isEnabled()
menu = QMenu()
p._fs_actions(menu)
got = texts(menu)
assert tr("tooltip_previous_episode") in got and tr("tooltip_next_episode") in got
assert tr("tooltip_next_channel") not in got
p.set_zap_kind("episode", prev=False)
p.set_next_available(False)
assert not p.prev_btn.isEnabled() and not p.next_btn.isEnabled()
menu = QMenu()
p._fs_actions(menu)
assert tr("tooltip_previous_episode") not in texts(menu)
p.set_zap_kind("channel")
assert p.prev_btn.isEnabled() and p.next_btn.isEnabled()
assert p.next_btn.accessibleName() == tr("tooltip_next_channel")
# Music with a next song queued: its next is a song, never an episode.
p.set_next_available(True)
p._ao_now, p.current_url = True, "/music/song.flac"
menu = QMenu()
p._fs_actions(menu)
got = texts(menu)
assert tr("tooltip_next_song") in got and tr("tooltip_next_episode") not in got
p._ao_now, p.current_url = False, None
p.set_next_available(False)
# Leaving full screen from the menu is the button's own way.
left = []
p.exit_fullscreen.connect(lambda: left.append(1))
next(a for a in menu.actions() if a.text() == tr("tooltip_exit_fullscreen")).trigger()
assert left == [1]
# Full screen's Stop: the bar's own Stop button (what the window hangs the
# recording, the scrobble and the wake lock on), then out of full screen.
order = []
p.stop_btn.clicked.connect(lambda: order.append("stop"))
p.exit_fullscreen.connect(lambda: order.append("left"))
p.fs_stop_btn.click()
assert order == ["stop", "left"], order

# 3. A move over the picture brings the controls up, whatever is under it.
p._fs_ui = True
p.fs_controls.hide()
p._pointer_over_picture()
assert not p.fs_controls.isHidden()
assert p._overlay_timer.isActive()
# Up already: only its fade again (no re-placing on every move).
placed = []
p._place_overlay = lambda: placed.append(1)
p._pointer_over_picture()
assert not placed

# 4. The app-wide filter tells a real move over the picture - once.
told = []
p._pointer_over_picture = lambda: told.append(1)
filt = p._mac_input_filter
surf = p._ov_surface
inside_pt = surf.mapToGlobal(QPoint(surf.width() // 2, surf.height() // 2))
filt._last_at = None
filt._pointer_moved(inside_pt)
assert told == [1], told
filt._pointer_moved(inside_pt + QPoint(1, 1))          # Qt's move of a resting pointer
assert told == [1], told
filt._pointer_moved(inside_pt + QPoint(20, 0))
assert told == [1, 1], told
filt._pointer_moved(surf.mapToGlobal(QPoint(-50, -50)))  # off the picture
assert told == [1, 1], told
p.video.hide()                                          # no picture: nothing
filt._pointer_moved(inside_pt + QPoint(60, 0))
assert told == [1, 1], told
p.video.show()

# 5. A catch-up channel's DVR row and timeline take turns in full screen too.
p._seek_mode = "timeline"
p._local_buffer_enabled = True
p._local_buffer_ready = True
assert p._bars_shared()
p._sync_bar_switch()
assert not p._dvr_switch.isHidden() and not p._ts_switch.isHidden()
p._set_local_buffer_visible(True)
assert not p.local_buffer_bar.isHidden()
# Over the bar's zone, never under it.
bar_top = p.height() - 24 - p.fs_controls.sizeHint().height()
assert p.local_buffer_bar.geometry().bottom() < bar_top
# A live channel's DVR stays on the one bar itself.
p._set_local_buffer_visible(False)
p._seek_mode = "live"
p._set_local_buffer_visible(True)
assert p.local_buffer_bar.isHidden()
print("OK")
"""


def test_full_screens_one_bar_and_every_move_over_the_picture():
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=_REPO_ROOT)
    r = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                       capture_output=True, text=True, timeout=120)
    assert "OK" in r.stdout, r.stdout + r.stderr
