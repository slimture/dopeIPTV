"""Settings > Sync > Add another computer: a one-time pair code for the
computer that is to sync too (core/sync_pair.py makes it and hands its
package to the site), how long it still works, and whether the other
computer took it. The network on a thread of its own, never the window's;
closed before it was taken, the package is taken back. The person is asked
first whether the playlists go along (mw_sync's add_computer): on a Yes the
code is made once they are in the copy, or the new device came up empty."""

from __future__ import annotations

from collections.abc import Callable

from PyQt6 import sip
from PyQt6.QtCore import QThreadPool, QTimer, Qt
from PyQt6.QtWidgets import QApplication, QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from ..core import build_check, sync, sync_pair
from ..core.log import log
from ..core.workers import run_async
from ..i18n import tr
from .phone_remote import fit_height
from .theme import P
from .widgets import mono_family

_POOL: QThreadPool | None = None


def _pool() -> QThreadPool:
    """One thread for the pair code's requests, alive as long as the app:
    a window closed while one is out never waits for it."""
    global _POOL
    if _POOL is None or sip.isdeleted(_POOL):
        _POOL = QThreadPool()
        _POOL.setMaxThreadCount(1)
    return _POOL


def _call(fn, *args):
    """*fn* on the worker: its answer, or the SyncError it raised."""
    try:
        return fn(*args)
    except sync.SyncError as e:
        return e
    except Exception as e:  # noqa: BLE001 - said in the window, never a crash
        log.info("sync: the pair code's request failed (%s)", type(e).__name__)
        return sync.SyncError("fail")


def why(err: sync.SyncError) -> str:
    """A pair code that could not be made, in the person's words."""
    if err.kind == "modified":
        return build_check.notice("sync")
    if err.kind == "net":
        return tr("sync_pair_net")
    if err.kind in ("full", "refused", "newer", "read", "busy"):
        return tr(f"sync_err_{err.kind}")
    return tr("onb_sync_err_other")


def clock(secs: int) -> str:
    return f"{secs // 60}:{secs % 60:02d}"


class PairDialog(QDialog):
    """The code, its time, its fate. *raw*: this computer's sync code;
    *endpoint*: the site's /sync/pair/ (the tests' stand-in); *first*: asked
    every FIRST_EVERY ms until what goes along is in the copy - None while
    it is on its way, "" once it is there, else a SyncError's kind;
    *without*: the playlists stay here, said beside the code."""

    WIDTH = 440
    FIRST_EVERY = 150

    def __init__(self, parent, raw: bytes, endpoint: str | None = None,
                 first: Callable[[], str | None] | None = None, without: bool = False) -> None:
        super().__init__(parent)
        self._raw = raw
        self._first = first
        self._endpoint = endpoint
        self._offer: sync_pair.Offer | None = None
        self._phase = "making"          # making, waiting, taken, gone, failed
        self._looking = False
        self._next_look = 0.0
        self._closed = False
        self.setWindowTitle(tr("sync_pair_row"))
        self.setMinimumWidth(self.WIDTH)
        col = QVBoxLayout(self)
        col.setContentsMargins(24, 22, 24, 20)
        col.setSpacing(10)
        head = QLabel(tr("sync_pair_row"))
        head.setStyleSheet(f"font-size:16px; font-weight:700; color:{P['text']};")
        col.addWidget(head)
        self.intro = QLabel(tr("sync_pair_intro", page=tr("sync_title"), join=tr("sync_join")))
        self.intro.setWordWrap(True)
        self.intro.setStyleSheet(f"font-size:13px; color:{P['text2']};")
        col.addWidget(self.intro)

        self.code = QLabel("")
        self.code.setTextFormat(Qt.TextFormat.PlainText)
        self.code.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.code.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.code.setStyleSheet(
            f"font-family:'{mono_family()}'; font-size:30px; font-weight:700; letter-spacing:3px;"
            f" color:{P['text']}; background:{P['input']}; border-radius:10px; padding:14px 10px;")
        self.code.setAccessibleName(tr("sync_pair_row"))
        col.addWidget(self.code)
        self.left = QLabel("")
        self.left.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.left.setStyleSheet(f"font-size:13px; color:{P['text2']};")
        col.addWidget(self.left)
        self.status = QLabel(tr("sync_pair_making"))
        self.status.setWordWrap(True)
        self.status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status.setStyleSheet(f"font-size:13px; color:{P['muted']};")
        col.addWidget(self.status)
        self.error = QLabel("")
        self.error.setWordWrap(True)
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        self.error.setStyleSheet(f"font-size:12px; color:{P['error']};")
        self.error.setVisible(False)
        col.addWidget(self.error)
        self.without = QLabel(tr("sync_pair_without"))
        self.without.setWordWrap(True)
        self.without.setStyleSheet(f"font-size:13px; color:{P['text2']};")
        self.without.setVisible(without)
        col.addWidget(self.without)
        self.private = QLabel(tr("sync_pair_private"))
        self.private.setWordWrap(True)
        self.private.setStyleSheet(f"font-size:12px; color:{P['muted']};")
        col.addWidget(self.private)

        buttons = QHBoxLayout()
        self.copy = QPushButton(tr("problem_copy"))
        self.copy.clicked.connect(self._copy)
        self.again = QPushButton(tr("sync_pair_again"))
        self.again.clicked.connect(self._make)
        self.close_btn = QPushButton(tr("common_close"))
        self.close_btn.clicked.connect(self.accept)
        buttons.addWidget(self.copy)
        buttons.addWidget(self.again)
        buttons.addStretch(1)
        buttons.addWidget(self.close_btn)
        col.addLayout(buttons)

        self._first_look = QTimer(self)
        self._first_look.setInterval(self.FIRST_EVERY)
        self._first_look.timeout.connect(self._look_first)
        self._tick = QTimer(self)
        self._tick.setInterval(1000)
        self._tick.timeout.connect(self._on_tick)
        self._copied = QTimer(self)
        self._copied.setSingleShot(True)
        self._copied.timeout.connect(lambda: self.copy.setText(tr("problem_copy")))
        self.finished.connect(self._finish)
        self._make()

    # -- what it shows ---------------------------------------------------------------

    def phase(self) -> str:
        return self._phase

    def offer(self) -> sync_pair.Offer | None:
        return self._offer

    def _show(self) -> None:
        phase = self._phase
        offer = self._offer
        live = phase == "waiting" and offer is not None
        self.code.setText(offer.code if offer is not None and phase in ("waiting", "taken") else "")
        self.code.setVisible(phase in ("waiting", "taken"))
        self.copy.setVisible(live)
        self.again.setVisible(phase in ("gone", "failed"))
        self.left.setVisible(live)
        if live and offer is not None:
            self.left.setText(tr("sync_pair_left", time=clock(offer.left())))
        words = {"making": tr("sync_pair_first" if self._first else "sync_pair_making"), "waiting": tr("sync_pair_waiting"),
                 "taken": tr("sync_pair_done"), "gone": tr("sync_pair_gone")}.get(phase, "")
        self.status.setText(words)
        self.status.setVisible(bool(words))
        self.status.setStyleSheet(
            f"font-size:13px; color:{P['text'] if phase == 'taken' else P['muted']};"
            + (" font-weight:600;" if phase == "taken" else ""))
        self.error.setVisible(phase == "failed")
        self.close_btn.setObjectName("Primary" if phase == "taken" else "")
        self.close_btn.style().unpolish(self.close_btn)
        self.close_btn.style().polish(self.close_btn)
        if self.isVisible():
            fit_height(self)

    def showEvent(self, event) -> None:         # noqa: N802 - Qt hook
        super().showEvent(event)
        fit_height(self)

    def _gone(self) -> bool:
        return self._closed or sip.isdeleted(self)

    # -- the code ---------------------------------------------------------------------

    def _make(self) -> None:
        if self._offer is not None and self._phase == "waiting":
            return
        self._phase = "making"
        self._offer = None
        self.error.setText("")
        self._show()
        if self._first is not None:
            self._first_look.start()
            return
        run_async(_pool(), _call, self._made, None, sync_pair.offer, self._raw, self._endpoint)

    def _look_first(self) -> None:
        """What goes along, there yet? Then the code; a round that failed
        is said, and New code tries both again."""
        if self._first is None or self._gone():
            self._first_look.stop()
            return
        kind = self._first()
        if kind is None:
            return
        self._first_look.stop()
        if kind:
            self._made(sync.SyncError(kind))
            return
        self._first = None
        self._make()

    def _made(self, got) -> None:
        if isinstance(got, sync_pair.Offer) and self._gone():
            # Closed while it was being made: taken back at once.
            run_async(_pool(), _call, lambda _r: None, None, sync_pair.cancel, got, self._endpoint)
            return
        if self._gone():
            return
        if isinstance(got, sync.SyncError) or not isinstance(got, sync_pair.Offer):
            self._phase = "failed"
            self.error.setText(why(got) if isinstance(got, sync.SyncError) else tr("onb_sync_err_other"))
            self._show()
            return
        self._offer = got
        self._phase = "waiting"
        self._next_look = got.left() - sync_pair.LOOK_EVERY
        self._tick.start()
        self._show()

    def _on_tick(self) -> None:
        offer = self._offer
        if self._phase != "waiting" or offer is None:
            self._tick.stop()
            return
        left = offer.left()
        if left <= 0:
            self._phase = "gone"
            self._tick.stop()
            self._show()
            return
        self.left.setText(tr("sync_pair_left", time=clock(left)))
        if not self._looking and left <= self._next_look:
            self._looking = True
            self._next_look = left - sync_pair.LOOK_EVERY
            run_async(_pool(), _call, self._looked, None, sync_pair.state, offer, self._endpoint)

    def _looked(self, got) -> None:
        self._looking = False
        if self._gone() or self._phase != "waiting":
            return
        if isinstance(got, sync.SyncError):
            return          # asked again at the next look
        if got == "taken":
            self._phase = "taken"
            self._tick.stop()
            log.info("sync: the pair code was taken - another computer joins")
            self._show()
        elif got == "gone":
            self._phase = "gone"
            self._tick.stop()
            self._show()

    def _copy(self) -> None:
        if self._offer is None:
            return
        QApplication.clipboard().setText(self._offer.code)
        self.copy.setText(tr("problem_copied"))
        self._copied.start(1500)

    def _finish(self, _result: int = 0) -> None:
        """Closed: a code not taken yet is taken back from the site."""
        if self._closed:
            return
        self._closed = True
        self._first_look.stop()
        self._tick.stop()
        offer = self._offer
        if offer is not None and self._phase == "waiting":
            run_async(_pool(), _call, lambda _r: None, None, sync_pair.cancel, offer, self._endpoint)
