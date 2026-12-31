"""Desktop TV review, from Sort through the real list, including late replies."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

_ROOT = Path(__file__).resolve().parents[1]
_CHILD = r"""
import os, time
from PyQt6.QtCore import Qt, QSettings, QTimer
from PyQt6.QtWidgets import QApplication, QMenu
from dopeiptv.core import channel_variants as variants, optional_tools, profiles
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window, mw_variants, theme
from dopeiptv.ui.channel_review import ChannelReview

app = QApplication([])
s = profiles.ProfileSettings(os.path.join(os.environ["HOME"], "settings.ini"),
                              QSettings.Format.IniFormat)
profiles.start(s, [], "Me")
s.setValue("autoplay_preview", "false")
s.setValue("home_enabled", "false")
store = PlaylistStore(s)
store.add({"id": "a", "name": "Nordic", "kind": "xtream", "server": "http://north.invalid",
           "username": "u", "password": "p"})
store.set_active("a")
theme.apply_theme(s)
app.setStyleSheet(theme.build_style())
opened = []

class Source(DemoClient):
    def live_categories(self):
        return [{"category_id": "1", "category_name": "Sweden"}]

    def live_streams(self, cat=None):
        names = ["News HD SE", "News FHD SE", "News +1 SE", "News HEVC SE"]
        return [{"stream_id": i, "category_id": "1", "name": n, "stream_icon": "",
                 "epg_channel_id": "news" if i != 3 else ""}
                for i, n in enumerate(names, 1)]

    def live_url(self, sid, fmt="ts"):
        opened.append(sid)
        return "http://127.0.0.1:9/none"

main_window.launch_window = lambda *a, **k: None
w = main_window.MainWindow(Source(), s, store)
w.cover.resolver = None
w._ensure_xmltv_loaded = lambda: None
w.player.play = lambda url, *a, **k: opened.append(url) or True
started = []
start = w._open_start_place
w._open_start_place = lambda: (start(), started.append(1))
w.resize(1300, 800)
w.show()
w.switch_mode("live")
model = w.list_model
end = time.monotonic() + 15
while not (started and model.rowCount() == 4 and model.variant_scope):
    app.processEvents()
    time.sleep(0.01)
    assert time.monotonic() < end, (started, model.rowCount(), model.variant_scope)
w.channel_ov.update("live", "4", hidden=True)
w._apply_filter()
w.xmltv.is_loaded = lambda: True
w.xmltv.tables = lambda: ({"news": ([1], [2], ("A",), ("",))}, {})
calls = []
def edit(d):
    calls.append(1)
    assert len(d._groups) == 1
    assert [r["stream_id"] for r in d._groups[0].rows] == [1, 2]
    assert [r["stream_id"] for r in d._missing] == [3]
    assert d._matches.setData(d._matches.index(0), Qt.CheckState.Checked,
                              Qt.ItemDataRole.CheckStateRole)
    d.members.setCurrentIndex(d._members.index(1))
    d.accept()
    return int(len(calls) > 1)
ChannelReview.exec = edit

def action():
    for _ in range(3):
        w._place_tv_header()
    acts = w._place_tv_top.header._sort_menu.actions()
    review = [a for a in acts if a.text() == tr("variants_review")]
    assert len(review) == 1, [a.text() for a in acts]
    return review[0]

def ids():
    return [r["stream_id"] for r in model.items()]

action().trigger()
assert not variants.load(s, "a") and ids() == [1, 2, 3]
action().trigger()
assert ids() == [2, 3], (ids(), variants.load(s, "a"))
assert not opened and len(w.all_items) == 4
assert tr("variants_count", count=2) in w.delegate.words_for(model.item_at(0), "live")
# The profile's visibility switch bypasses grouping without erasing any
# choices. An action made before it was hidden is inert too.
old = action()
saved = variants.load(s, "a")
optional_tools.set_enabled(s, "channels", False)
old.trigger()
assert len(calls) == 2
w._apply_filter()
w._place_tv_header()
assert ids() == [1, 2, 3] and model.variant_scope is None and not model.variants
assert not any(a.text() == tr("variants_review")
               for a in w._place_tv_top.header._sort_menu.actions())
assert variants.load(s, "a") == saved
optional_tools.set_enabled(s, "channels", True)
w._apply_filter()
assert ids() == [2, 3] and model.variant_scope is not None
w._autoplay_preview = lambda: True
w._preview_timer.start(10000)
assert w._try_select_key(1) and w.listw.currentIndex().row() == 0
assert not w._preview_timer.isActive()
assert w._pane_shows("live", "1", {})
w._autoplay_preview = lambda: False
w._playing_key, w._playing_group = 1, "live"
assert w._playing_row() == 0 and w.delegate._is_playing(model.item_at(0), "live")
w._playing_src = ("another", "Elsewhere")
assert w._playing_row() == -1 and not w.delegate._is_playing(model.item_at(0), "live")
w._playing_src = None
w._playing_key, w._playing_group = None, None
w.search.setText("news hd")
w._apply_filter()
assert ids() == [1] and not model.variants and model.variant_scope is None
w.search.clear()
w._apply_filter()
assert ids() == [2, 3]

# A delayed result must not apply after the person starts filtering.
mw_variants._INLINE = 1
jobs = []
mw_variants.run_async = lambda pool, work, done, *args: jobs.append((work, done))
w._apply_filter()
work, done = jobs.pop()
w.search.setText("news +1")
w._apply_filter()
done(work())
assert ids() == [3] and not model.variants
w.search.clear()
w._apply_filter()
work, done = jobs.pop()
done(work())
assert ids() == [2, 3]
mw_variants._INLINE = 400

played = []
w.play_item = lambda item: played.append(item["stream_id"])
def variants_menu():
    m = QMenu(w)
    mw_variants.row_actions(w, m, model.item_at(0))
    sub = m.actions()[0].menu()
    assert sub.title() == tr("variants_play")
    return sub

# A menu dating from before a lock or a refresh cannot play the old channel.
sub = variants_menu()
w.channel_ov.update("live", "1", hidden=True)
sub.actions()[0].trigger()
w.channel_ov.update("live", "1", hidden=False)
w._apply_filter()
sub.actions()[0].trigger()
assert not played and not opened
sub = variants_menu()
sub.actions()[0].trigger()
assert played == [1] and ids() == [2, 3]
next(a for a in sub.actions() if a.text() == tr("variants_split")).trigger()
assert not variants.load(s, "a") and ids() == [1, 2, 3]
assert played == [1] and not opened
# Automatic grouping is a source-specific view. Checking the playlist
# never tunes, an untick survives a refresh, and no preference is invented.
def auto(d):
    d.tabs.setCurrentIndex(2)
    assert [r["stream_id"] for r in d._findings["logo_none"]] == [1, 2, 3]
    d.tabs.setCurrentIndex(0)
    d.priority.setCurrentIndex(d.priority.findData(variants.PICTURE))
    d.accept()
    return 1
ChannelReview.exec = auto
action().trigger()
assert ids() == [2, 3] and not variants.load(s, "a") and not opened
assert variants.load_mode(s, "a") == variants.PICTURE
sub = variants_menu()
next(a for a in sub.actions() if a.text() == tr("variants_split")).trigger()
w._apply_filter()
assert ids() == [1, 2, 3] and not opened and played == [1]
saved = variants.load(s, "a")
optional_tools.set_enabled(s, "channels", False)
w._apply_filter()
optional_tools.set_enabled(s, "channels", True)
w._apply_filter()
assert ids() == [1, 2, 3] and variants.load(s, "a") == saved
assert variants.load_mode(s, "a") == variants.PICTURE
variants.save_mode(s, "a", variants.MANUAL)
variants.save(s, "a", {})
w._apply_filter()
# Names alike in two categories are a suggestion: ticked, they are one row
# here and after a refresh, and a hidden category takes the group with it.
two = next(r for r in w.all_items if r["stream_id"] == 2)
before = dict(two)
two.update(name="FHD News (SE)", category_id="2")
w._raw_categories = [*w._raw_categories, {"category_id": "2", "category_name": "Extra"}]
w._apply_filter()
def approve(d):
    group, = d._groups
    assert group.loose and [r["stream_id"] for r in group.rows] == [1, 2]
    assert d._members.index(1).data() == "FHD News (SE) · #2 · Extra"
    d._matches.setData(d._matches.index(0), Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
    d.members.setCurrentIndex(d._members.index(1))
    d.accept()
    return 1
ChannelReview.exec = approve
action().trigger()
assert ids() == [2, 3] and not opened, ids()
w._apply_filter()
assert ids() == [2, 3]
excluded_ids = w.overrides.excluded_ids
w.overrides.excluded_ids = lambda *a, **k: {"2"}
w._apply_filter()
assert not model.variants and 1 in ids(), ids()
w.overrides.excluded_ids = excluded_ids
two.clear()
two.update(before)
variants.save(s, "a", {})
w._apply_filter()
assert ids() == [1, 2, 3]
# The modal review closes even when a profile is locked from outside
# the desktop's event loop without a new list having arrived yet.
del ChannelReview.exec
w._search_timer.stop()
clock = QTimer(w)
clock.setSingleShot(True)
def lock():
    modal = app.activeModalWidget()
    assert isinstance(modal, ChannelReview)
    w._profile_must_pick = True
clock.timeout.connect(lock)
clock.start(30)
def expired():
    raise AssertionError("review was left open over a locked profile")
watchdog = QTimer(w)
watchdog.timeout.connect(expired)
watchdog.start(4000)
action().trigger()
watchdog.stop()
assert w._profile_must_pick and not variants.load(s, "a")
w._profile_must_pick = False
# Borrowing the demo must not change any active source's settings.
w._demo_kept = object()
w._apply_filter()
assert model.variant_scope is None
w._demo_kept = None
w._apply_filter()
assert model.variant_scope is not None
# An old list cannot become reviewable under a new profile/source mid-load.
w._items_gen += 1
w._apply_filter()
assert model.variant_scope is None
w._place_tv_header()
assert not any(a.text() == tr("variants_review")
               for a in w._place_tv_top.header._sort_menu.actions())
print("REVIEW OK", flush=True)
os._exit(0)
"""


def test_review_channels_offscreen(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path), QT_QPA_PLATFORM="offscreen", PYTHONPATH=str(_ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""))
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        env[name] = str(tmp_path / name.lower())
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=_ROOT, env=env, timeout=90,
                         capture_output=True, text=True)
    assert out.returncode == 0 and "REVIEW OK" in out.stdout, out.stdout[-2000:] + out.stderr[-3500:]
