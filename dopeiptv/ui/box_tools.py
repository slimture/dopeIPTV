"""An Enigma2 box's own windows, from its channel menu: its info with the
tuner's signal (asked every 2 s while the window shows), a picture of what
its TV shows (the picture, the menus or both) with Save, and its remote
control. Every request to the box runs off the window's thread; an answer
that comes after the window closed is dropped."""

from __future__ import annotations

import time
from typing import Any, Callable

from PyQt6 import sip
from PyQt6.QtCore import QBuffer, QIODevice, Qt, QTimer
from PyQt6.QtGui import QImage, QImageReader, QPixmap
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QGridLayout, QHBoxLayout,
    QLabel, QPushButton, QSizePolicy, QVBoxLayout,
)

from ..core import picture_files
from ..core.log import log
from ..core.workers import OUTSIDE_PICTURE_MIB, ready, run_async
from ..i18n import tr
from ..providers.enigma2 import GRAB_MAX, signal_rows
from . import file_pick
from .theme import ACCENTS, P
from .widgets import mono_family

SIGNAL_MS = 2000

#: The formats the box's screenshot is read as, by its first bytes: no
#: other image reader of Qt's is handed what the box sent.
GRAB_FORMATS = ((b"\xff\xd8\xff", b"jpeg"), (b"\x89PNG\r\n\x1a\n", b"png"), (b"BM", b"bmp"))


def decode_grab(data: Any) -> QImage | None:
    """The box's screenshot as a picture, or None - on a worker:
    QImageReader.read lets go of the GIL while it decodes. At most GRAB_MAX
    bytes, a JPEG, PNG or BMP read only as what its first bytes say, and
    no larger decoded than OUTSIDE_PICTURE_MIB - its size read from its
    header, never asked of the reader (core/workers.py says why)."""
    if not isinstance(data, bytes) or not data or len(data) > GRAB_MAX:
        return None
    fmt = next((f for magic, f in GRAB_FORMATS if data.startswith(magic)), None)
    size = picture_files.picture_size(data) if fmt else None
    if size is None or size[0] * size[1] * 4 > OUTSIDE_PICTURE_MIB << 20:
        return None
    buf = QBuffer()
    buf.setData(data)
    if not buf.open(QIODevice.OpenModeFlag.ReadOnly):
        return None
    reader = QImageReader(buf, fmt)
    reader.setAutoDetectImageFormat(False)
    if not ready(reader):
        return None
    img = reader.read()
    return None if img.isNull() else img


def _grab(client: Any, mode: Any) -> tuple[bytes, QImage | None]:
    """The box's screenshot and its picture (None: none) - on a worker."""
    data = client.screenshot(mode)
    return data, decode_grab(data)


def why(err: Any) -> str:
    """What went wrong, as the user reads it."""
    msg = getattr(err, "localized", None)
    return msg() if callable(msg) else str(err or "")


def transcode_text(client: Any) -> str:
    """The box's transcoding as its source has it: off, absent, or the step
    with what is asked of the box."""
    step = client.transcode_step() if hasattr(client, "transcode_step") else ""
    if not step:
        return tr("nerd_src_no_transcode")
    if (getattr(client, "transcoder", None) or {}).get("present") is False:
        return tr("box_tc_absent")
    rate, width, height = client.transcode_params(step)
    bps = rate * 1000 if rate < 100_000 else rate
    return f"{tr('e2_tc_' + step)} · {bps / 1e6:g} Mbit/s · {width}×{height}"


class _BoxWindow(QDialog):
    """A window of the box's: its client, the pool its requests run on and
    a line that says how the last one went."""

    def __init__(self, parent: Any, client: Any, pool: Any, title: str) -> None:
        super().__init__(parent)
        self.client, self.pool = client, pool
        self.setWindowTitle(title)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setStyleSheet(f"color:{P['muted']}; font-size:12px;")

    def _ask(self, fn: Callable[..., Any], done: Callable[[Any], None], *args: Any) -> None:
        run_async(self.pool, fn, done, self._failed, *args)

    def _gone(self) -> bool:
        return sip.isdeleted(self)

    def _failed(self, err: Any = None) -> None:
        if self._gone():
            return
        self._busy = False
        self.status.setText(tr("box_failed", why=why(err)))


class BoxInfoDialog(_BoxWindow):
    """The box: model, image, web interface, tuners, transcoding - and the
    signal of the tuner behind what it shows itself, kept up to date."""

    def __init__(self, parent: Any, client: Any, pool: Any) -> None:
        info = dict(getattr(client, "box_info", None) or {})
        super().__init__(parent, client, pool, tr("box_info_title"))
        self.setMinimumWidth(420)
        self._busy = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(12)
        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(6)
        rows = [(tr("box_info_model"), info.get("model") or "—"),
                (tr("box_info_image"), info.get("image") or "—"),
                (tr("box_info_webif"), info.get("webif") or "—"),
                (tr("box_info_tuners"), ", ".join(info.get("tuners") or []) or "—"),
                (tr("box_info_transcoding"), transcode_text(client))]
        for i, (name, value) in enumerate(rows):
            grid.addWidget(self._name(name), i, 0)
            v = QLabel(str(value))
            v.setTextFormat(Qt.TextFormat.PlainText)    # what the box says of itself
            v.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            v.setWordWrap(True)
            grid.addWidget(v, i, 1)
        lay.addLayout(grid)
        head = QLabel(tr("box_signal"))
        head.setStyleSheet("font-weight:700;")
        lay.addWidget(head)
        self.signal = QGridLayout()
        self.signal.setHorizontalSpacing(18)
        self.signal.setVerticalSpacing(4)
        lay.addLayout(self.signal)
        note = QLabel(tr("box_signal_note"))
        note.setWordWrap(True)
        note.setStyleSheet(f"color:{P['muted']}; font-size:12px;")
        lay.addWidget(note)
        lay.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self._shown_rows: list[tuple[str, str]] = []
        self._show_signal([(tr("box_signal"), "…")])
        self.timer = QTimer(self)
        self.timer.setInterval(SIGNAL_MS)
        self.timer.timeout.connect(self.poll)

    @staticmethod
    def _name(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setStyleSheet(f"color:{P['muted']};")
        return lbl

    def showEvent(self, event: Any) -> None:  # noqa: N802 - Qt's name
        super().showEvent(event)
        self.timer.start()
        self.poll()

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - Qt's name
        self.timer.stop()
        super().hideEvent(event)

    def poll(self) -> None:
        if self._busy:
            return
        self._busy = True
        self._ask(self.client.signal, self._came)

    def _came(self, sig: Any) -> None:
        if self._gone():
            return
        self._busy = False
        self.status.setText("")
        self._show_signal(signal_rows(sig if isinstance(sig, dict) else None))

    def _show_signal(self, rows: list[tuple[str, str]]) -> None:
        if rows == self._shown_rows:
            return
        self._shown_rows = rows
        while self.signal.count():
            item = self.signal.takeAt(0)
            if item is not None and item.widget() is not None:
                item.widget().deleteLater()
        for i, (name, value) in enumerate(rows):
            self.signal.addWidget(self._name(name), i, 0)
            v = QLabel(value)
            v.setTextFormat(Qt.TextFormat.PlainText)
            v.setStyleSheet(f"font-family:{mono_family()};")
            v.setWordWrap(True)
            self.signal.addWidget(v, i, 1)


class BoxScreenshotDialog(_BoxWindow):
    """What the box's TV shows, as the box grabs it, with Save."""

    MODES = (("all", "box_grab_all"), ("video", "box_grab_video"), ("osd", "box_grab_osd"))

    def __init__(self, parent: Any, client: Any, pool: Any) -> None:
        super().__init__(parent, client, pool, tr("box_screenshot_title"))
        self.resize(720, 500)
        self._busy = False
        self._data = b""
        self._pixmap: QPixmap | None = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 12)
        lay.setSpacing(10)
        bar = QHBoxLayout()
        self.mode = QComboBox()
        for value, key in self.MODES:
            self.mode.addItem(tr(key), value)
        self.again = QPushButton(tr("box_grab_again"))
        self.again.clicked.connect(self.take)
        self.mode.currentIndexChanged.connect(self.take)
        bar.addWidget(self.mode)
        bar.addWidget(self.again)
        bar.addStretch(1)
        lay.addLayout(bar)
        self.picture = QLabel("…")
        self.picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.picture.setMinimumSize(320, 180)
        self.picture.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.picture.setStyleSheet(f"background:{P['input']}; border-radius:8px;")
        lay.addWidget(self.picture, 1)
        lay.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save
                                   | QDialogButtonBox.StandardButton.Close)
        self.save_btn = buttons.button(QDialogButtonBox.StandardButton.Save)
        self.save_btn.setEnabled(False)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        QTimer.singleShot(0, self.take)

    def take(self, *_a: Any) -> None:
        if self._busy or self._gone():
            return
        self._busy = True
        self.again.setEnabled(False)
        self.status.setText(tr("box_grab_taking"))
        self._ask(_grab, self._came, self.client, self.mode.currentData())

    def _failed(self, err: Any = None) -> None:
        if self._gone():
            return
        super()._failed(err)
        self.again.setEnabled(True)

    def _came(self, got: Any) -> None:
        if self._gone():
            return
        self._busy = False
        self.again.setEnabled(True)
        data, img = got if isinstance(got, tuple) and len(got) == 2 else (b"", None)
        pix = QPixmap.fromImage(img) if isinstance(img, QImage) else QPixmap()
        if pix.isNull():
            self.status.setText(tr("err_box_no_grab"))
            return
        self._data, self._pixmap = data, pix
        self.status.setText(f"{pix.width()}×{pix.height()}")
        self.save_btn.setEnabled(True)
        self._fit()

    def _fit(self) -> None:
        if self._pixmap is None:
            return
        self.picture.setPixmap(self._pixmap.scaled(
            self.picture.size(), Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation))

    def resizeEvent(self, event: Any) -> None:  # noqa: N802 - Qt's name
        super().resizeEvent(event)
        self._fit()

    def save(self) -> None:
        if not self._data:
            return
        ext = "png" if self._data.startswith(b"\x89PNG") else (
            "bmp" if self._data.startswith(b"BM") else "jpg")
        name = time.strftime(f"box-%Y%m%d-%H%M%S.{ext}")
        path = file_pick.save_file(self, tr("box_screenshot_title"), name,
                                   f"{ext.upper()} (*.{ext})")
        if not path:
            return
        try:
            with open(path, "wb") as fh:
                fh.write(self._data)
        except OSError as e:
            log.warning("box screenshot not saved: %s", e)
            self.status.setText(tr("box_failed", why=str(e)))
            return
        self.status.setText(tr("box_grab_saved", path=path))


# The remote's buttons: (key, label, tooltip key or "").
_PAD = [
    [("power", "⏻", "box_key_power"), ("tv", "TV", ""), ("radio", "RADIO", "")],
    [("1", "1", ""), ("2", "2", ""), ("3", "3", "")],
    [("4", "4", ""), ("5", "5", ""), ("6", "6", "")],
    [("7", "7", ""), ("8", "8", ""), ("9", "9", "")],
    [("text", "TEXT", "box_key_text"), ("0", "0", ""), ("audio", "AUDIO", "")],
    [("menu", "MENU", ""), ("up", "▲", ""), ("info", "INFO", "")],
    [("left", "◀", ""), ("ok", "OK", ""), ("right", "▶", "")],
    [("exit", "EXIT", "box_key_exit"), ("down", "▼", ""), ("epg", "EPG", "box_key_epg")],
    [("vol_up", "VOL +", ""), ("mute", "🔇", "box_key_mute"), ("ch_up", "CH +", "")],
    [("vol_down", "VOL −", ""), ("", "", ""), ("ch_down", "CH −", "")],
]
# The colour keys in the theme's named colours (ACCENTS): the box's own
# red, green, yellow and blue whatever theme or accent is chosen.
_COLOURS = (("red", "red"), ("green", "green"), ("yellow", "gold"), ("blue", "blue"))
# Keys typed in the window, as the box's.
_TYPED = {Qt.Key.Key_Up: "up", Qt.Key.Key_Down: "down", Qt.Key.Key_Left: "left",
          Qt.Key.Key_Right: "right", Qt.Key.Key_Return: "ok", Qt.Key.Key_Enter: "ok",
          Qt.Key.Key_Backspace: "exit", Qt.Key.Key_PageUp: "ch_up",
          Qt.Key.Key_PageDown: "ch_down", Qt.Key.Key_Plus: "vol_up", Qt.Key.Key_Minus: "vol_down"}


#: Keys drawn as a glyph alone, and their words.
_GLYPHS = {"power": "box_key_power", "mute": "box_key_mute", "up": "phone_tv_up",
           "down": "phone_tv_down", "left": "phone_tv_left", "right": "phone_tv_right"}


class _PadButton(QPushButton):
    """A key of the remote: Tab goes to it and Space presses it. The arrows
    and Enter stay the box's, whichever key has the focus."""

    def __init__(self, label: str) -> None:
        super().__init__(label)
        self.setAutoDefault(False)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def keyPressEvent(self, event: Any) -> None:  # noqa: N802 - Qt's name
        if event.key() in _TYPED:
            event.ignore()
        else:
            super().keyPressEvent(event)


class BoxRemoteDialog(_BoxWindow):
    """The box's remote: numbers, arrows, OK, exit, menu, info, guide, the
    colour keys, volume, channel up and down, power. Presses go to the box
    one after another, in the order made."""

    #: Left and Right are its own, never a seek of what plays
    #: (media/embedded.sideways_view).
    takes_sideways = True

    def __init__(self, parent: Any, client: Any, pool: Any, name: str = "") -> None:
        super().__init__(parent, client, pool, tr("box_remote_title", name=name or "Enigma2"))
        self._queue: list[str] = []
        self._sending = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 12)
        lay.setSpacing(8)
        grid = QGridLayout()
        grid.setSpacing(6)
        self.buttons: dict[str, QPushButton] = {}
        for r, row in enumerate(_PAD):
            for c, (key, label, tip) in enumerate(row):
                if not key:
                    continue
                b = self._button(key, label, tip)
                if key in _GLYPHS:
                    b.setAccessibleName(tr(_GLYPHS[key]))
                if key == "power":
                    b.setStyleSheet(f"color:{P['rec']}; font-weight:700;")
                grid.addWidget(b, r, c)
        lay.addLayout(grid)
        colours = QHBoxLayout()
        colours.setSpacing(6)
        for key, accent in _COLOURS:
            b = self._button(key, "", "")
            b.setAccessibleName(tr("option_sub_color_yellow" if key == "yellow" else f"accent_{key}"))
            b.setFixedHeight(14)
            b.setStyleSheet(f"background:{ACCENTS[accent][1]}; border-radius:7px;")
            colours.addWidget(b)
        lay.addLayout(colours)
        lay.addWidget(self.status)
        # The window has the keys as it opens; Tab goes on to the buttons.
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFocus()

    def _button(self, key: str, label: str, tip: str) -> QPushButton:
        b = _PadButton(label)
        b.setMinimumSize(56, 32)
        if tip:
            b.setToolTip(tr(tip))
        b.clicked.connect(lambda _c=False, k=key: self.press(k))
        self.buttons[key] = b
        return b

    def press(self, key: str) -> None:
        self._queue.append(key)
        self._next()

    def _next(self) -> None:
        if self._sending or not self._queue or self._gone():
            return
        self._sending = True
        self._ask(self.client.remote, self._sent, self._queue.pop(0))

    def _sent(self, ok: Any) -> None:
        if self._gone():
            return
        self._sending = False
        self.status.setText("" if ok else tr("box_failed", why=""))
        self._next()

    def _failed(self, err: Any = None) -> None:
        if self._gone():
            return
        self._sending = False
        self._queue.clear()
        self.status.setText(tr("box_failed", why=why(err)))

    def keyPressEvent(self, event: Any) -> None:  # noqa: N802 - Qt's name
        text = event.text()
        key = text if text.isdigit() and len(text) == 1 else _TYPED.get(event.key())
        if key:
            self.press(key)
            event.accept()
            return
        super().keyPressEvent(event)
