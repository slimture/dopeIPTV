"""The number fields of Settings: a stepper, spin boxes along a grid (a time
offset, a size) and a slider with its value beside it.
"""

from __future__ import annotations

import bisect
from collections.abc import Callable

from PyQt6.QtCore import QLocale, Qt
from PyQt6.QtWidgets import (
    QAbstractSpinBox, QFrame, QHBoxLayout, QLabel, QSlider, QSpinBox, QToolButton, QWidget,
)


class Stepper(QFrame):
    """A number between a minus and a plus, in one filled pill. The spin
    box's own arrows were two 8-pixel targets in a column at its edge, and
    a box beside a box when two numbers went together.

    The value is the spin box's (``value``/``setValue``/``valueChanged``);
    holding a button repeats, and the arrow keys and the wheel still step."""

    def __init__(self, spin: QSpinBox | None = None, lo: int = 0,
                 hi: int = 99, value: int = 0, width: int = 120) -> None:
        super().__init__()
        self.setObjectName("Stepper")
        self.spin = spin if spin is not None else QSpinBox()
        if spin is None:
            self.spin.setRange(lo, hi)
            self.spin.setValue(value)
        self.spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.spin.setFrame(False)
        self.valueChanged = self.spin.valueChanged
        h = QHBoxLayout(self)
        h.setContentsMargins(2, 2, 2, 2)
        h.setSpacing(0)
        self.minus = self._button("\u2212", -1)
        self.plus = self._button("+", 1)
        h.addWidget(self.minus)
        h.addWidget(self.spin, 1)
        h.addWidget(self.plus)
        self.setFixedWidth(width)
        self.spin.valueChanged.connect(self._ends)
        self._ends()

    def _button(self, text: str, step: int) -> QToolButton:
        b = QToolButton()
        b.setText(text)
        b.setFixedSize(28, 26)
        b.setAutoRepeat(True)
        b.setAutoRepeatDelay(400)
        b.setAutoRepeatInterval(70)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        b.clicked.connect(lambda _c=False: self.spin.stepBy(step))
        return b

    def _ends(self, *_a) -> None:
        v = self.spin.value()
        self.minus.setEnabled(v > self.spin.minimum())
        self.plus.setEnabled(v < self.spin.maximum())

    def value(self) -> int:
        return self.spin.value()

    def setValue(self, value: int) -> None:
        self.spin.setValue(value)

    def setAccessibleName(self, name: str) -> None:
        super().setAccessibleName(name)
        self.spin.setAccessibleName(name)


def _offset_grid(most: int) -> list[int]:
    # Five minutes at a time up to an hour, then quarters of an hour.
    up = list(range(5, 60, 5)) + list(range(60, most + 1, 15))
    return [-v for v in reversed(up)] + [0] + up


class GridSpin(QSpinBox):
    """A spin box that steps along a list of sensible values and shows each
    in words. A stored value off the list (an older setting took anything)
    is kept until it is stepped, and the first step lands on the list. Not
    typed into: the buttons, the arrow keys and the wheel step it."""

    def __init__(self, grid: list[int], text: Callable[[int], str],
                 lo: int | None = None, hi: int | None = None) -> None:
        super().__init__()
        self._grid = sorted(grid)
        self._text = text
        self.setRange(self._grid[0] if lo is None else lo,
                      self._grid[-1] if hi is None else hi)
        self.lineEdit().setReadOnly(True)

    def textFromValue(self, value: int) -> str:
        return self._text(value)

    def valueFromText(self, text: str) -> int:
        return self.value()

    def validate(self, text: str, pos: int):
        from PyQt6.QtGui import QValidator
        return QValidator.State.Acceptable, text, pos

    def stepBy(self, steps: int) -> None:
        v = self.value()
        grid = self._grid
        for _ in range(abs(steps)):
            if steps > 0:
                i = bisect.bisect_right(grid, v)
                v = grid[i] if i < len(grid) else v
            else:
                i = bisect.bisect_left(grid, v) - 1
                v = grid[i] if i >= 0 else v
        self.setValue(v)

    def stepEnabled(self):
        flags = QAbstractSpinBox.StepEnabledFlag.StepNone
        if self.value() > self._grid[0]:
            flags |= QAbstractSpinBox.StepEnabledFlag.StepDownEnabled
        if self.value() < self._grid[-1]:
            flags |= QAbstractSpinBox.StepEnabledFlag.StepUpEnabled
        return flags

    def widest(self, values: list[int] | None = None) -> int:
        """The width of its longest text, so stepping never resizes it."""
        fm = self.fontMetrics()
        pool = self._grid if values is None else values
        return max(fm.horizontalAdvance(self._text(v))
                   for v in pool + [self.minimum(), self.maximum()])


class DurationSpin(GridSpin):
    """Minutes, signed, shown in words: "1 h 30 min later", "45 min
    earlier", or the word for none at 0. One control where a sign dropdown,
    an hours box and a minutes box made three. Steps go five minutes at a
    time under an hour and fifteen above it."""

    def __init__(self, later: str, earlier: str, none: str, hours: str,
                 minutes: str, most: int = 24 * 60 - 1) -> None:
        self._later, self._earlier, self._none = later, earlier, none
        self._hours, self._minutes = hours, minutes
        super().__init__(_offset_grid(most - most % 15), self._words,
                         -most, most)

    def _words(self, value: int) -> str:
        if value == 0:
            return self._none
        h, m = divmod(abs(value), 60)
        parts = []
        if h:
            parts.append(self._hours.format(n=h))
        if m:
            parts.append(self._minutes.format(n=m))
        return (self._later if value > 0 else self._earlier).format(
            time=" ".join(parts))


def size_text(mb: int, none: str) -> str:
    """Megabytes as people say them: 500 MB, 4.5 GB, 2 TB (decimal units,
    as the recorder counts them)."""
    if mb <= 0:
        return none
    for unit, div in (("TB", 1_000_000), ("GB", 1000)):
        if mb >= div:
            n = mb / div
            digits = 0 if abs(n - round(n)) < 0.05 else 1
            return f"{QLocale().toString(n, 'f', digits)} {unit}"
    return f"{mb} MB"


class SizeSpin(GridSpin):
    """A size in megabytes along *grid*, 0 meaning *none* ("No limit").
    *current* widens the range when a stored size is past the grid's end."""

    def __init__(self, grid: list[int], none: str, current: int = 0) -> None:
        super().__init__(grid, lambda v: size_text(v, none), 0,
                         max(max(grid), current))


class ValueSlider(QWidget):
    """A slider with its value written beside it. ``value()`` is the
    slider's position divided by *scale*."""

    def __init__(self, lo: float, hi: float, value: float, scale: int = 10,
                 text: Callable[[float], str] = str,
                 width: int = 260) -> None:
        super().__init__()
        self._scale = scale
        self._text = text
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(10)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setObjectName("SettingsSlider")
        # Tab reaches it, a click does not keep the focus: its handle lit
        # (settings_style) is the keyboard's alone.
        self.slider.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.slider.setRange(round(lo * scale), round(hi * scale))
        self.slider.setValue(round(value * scale))
        self.slider.setCursor(Qt.CursorShape.PointingHandCursor)
        self.label = QLabel()
        self.label.setObjectName("SliderValue")
        fm = self.label.fontMetrics()
        self.label.setMinimumWidth(max(
            fm.horizontalAdvance(text(v / scale))
            for v in range(self.slider.minimum(), self.slider.maximum() + 1)))
        h.addWidget(self.slider, 1)
        h.addWidget(self.label)
        self.valueChanged = self.slider.valueChanged
        self.slider.valueChanged.connect(self._show)
        self._show()
        self.setFixedWidth(width)

    def _show(self, *_a) -> None:
        self.label.setText(self._text(self.value()))

    def value(self) -> float:
        return self.slider.value() / self._scale

    def setValue(self, value: float) -> None:
        self.slider.setValue(round(value * self._scale))

    def setAccessibleName(self, name: str) -> None:
        super().setAccessibleName(name)
        self.slider.setAccessibleName(name)
