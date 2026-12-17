"""The server's card where the picture would be shows the channel's logo
the window hands it - never the channel's initials in its place -, only
for the channel it shows, and only where the picture's place has room for
it (ui/server_activity.py ``set_logo``; the window's ``_hs_card_logo``)."""
from __future__ import annotations

import inspect
import os
import subprocess
import sys

import pytest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CARD = r"""
import os
from PyQt6.QtGui import QColor, QPixmap
from PyQt6.QtWidgets import QApplication, QVBoxLayout, QWidget

app = QApplication([])
from dopeiptv.ui import server_activity as sa


def pump(n=5):
    for _ in range(n):
        app.processEvents()


def pixmap(colour="#e33"):
    pm = QPixmap(48, 32)
    pm.fill(QColor(colour))
    return pm


host = QWidget()
box = QVBoxLayout(host)
box.setContentsMargins(0, 0, 0, 0)
card = sa.ServerActivity(host)
card.set_icon(lambda _c="#fff": pixmap("#fff"))
box.addWidget(card)
box.addStretch(1)
host.resize(520, 700)
host.show()
pump()

card.show_channel("Home", "TV4 HD", "Nyheterna", "Kitchen", 0, 1, True, pixmap("#fff"), tall=320)
pump()
assert card.height() == 320 and card.art.isHidden() and card.art.pixmap is None
assert not hasattr(card, "_mark")
# Another channel's logo is not this one's.
card.set_logo("SVT1", pixmap())
pump()
assert card.art.isHidden() and card.art.pixmap is None
card.set_logo("TV4 HD", pixmap())
pump()
assert not card.art.isHidden() and card.art.pixmap is not None
assert card.height() == 320                      # it never made the card taller
art, live = card.art.geometry(), card.live.geometry()
assert art.bottom() < live.top() and abs(art.center().x() - card.width() // 2) <= 1
assert card.art.accessibleName() == "TV4 HD"
# The next refresh of the same channel keeps it.
card.show_channel("Home", "TV4 HD", "Nyheterna", "Kitchen", 0, 1, True, pixmap("#fff"), tall=320)
pump()
assert not card.art.isHidden()
# Another channel drops it until the window has that one's.
card.show_channel("Home", "SVT1", "Rapport", "Kitchen", 0, 1, True, pixmap("#fff"), tall=320)
pump()
assert card.art.isHidden() and card.art.pixmap is None
card.set_logo("SVT1", pixmap())
pump()
assert not card.art.isHidden()
# No room in a short picture: none, and the card no taller for it.
card.show_channel("Home", "SVT1", "Rapport", "Kitchen", 0, 1, True, pixmap("#fff"), tall=150)
pump()
short = card.height()
assert card.art.isHidden()
card.show_channel("Home", "SVT1", "Rapport", "Kitchen", 0, 1, True, pixmap("#fff"), tall=150)
pump()
assert card.height() == short
# One row over a playing player: none.
card.show_channel("Home", "SVT1", "Rapport", "Kitchen", 0, 1, True, pixmap("#fff"), row=True)
pump()
assert card.art.isHidden()
card.clear()
assert card.art.pixmap is None and card.art.isHidden()
print("LOGO_OK", flush=True)
os._exit(0)
"""


def test_the_card_shows_the_channels_logo_and_never_letters():
    pytest.importorskip("PyQt6.QtWidgets")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", _CARD], cwd=_REPO_ROOT, env=env,
                         capture_output=True, text=True, timeout=240)
    assert "LOGO_OK" in out.stdout, out.stdout[-2000:] + out.stderr[-4000:]


def test_the_window_asks_for_a_logo_once_a_broadcast_and_never_fetches_it():
    from dopeiptv.ui import mw_home_activity as mha
    src = inspect.getsource(mha._HomeActivityMixin._hs_card_logo)
    # Memory first, else a copy on this computer's disk - never a download.
    assert "loader.cache.get(url)" in src and "loader.disk_file(url)" in src
    assert src.index("disk_file") < src.index("loader.get(url")
    draw = inspect.getsource(mha._HomeActivityMixin._hs_activity_draw)
    assert "self._hs_card_logo(ch)" in draw and "self._hs_card_logo_key = None" in draw
