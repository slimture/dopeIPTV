"""What the controls of an open Settings window showed when they last agreed
with what is stored.

A setting can change behind the window: settings sync puts another
computer's value in place, the window's server a paired admin's. A page
stores what its controls say, so a control nobody touched wrote the old
value back over the new one - and with sync on, on every computer. Here each
control is kept with the keys it stands for: one left alone shows what is
stored now, before any page is stored; one the person has changed stays the
person's. The Nerd pages keep their own account of it (nerd_settings.build)."""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from PyQt6 import sip
from PyQt6.QtCore import QSignalBlocker
from PyQt6.QtWidgets import QAbstractButton, QComboBox, QLineEdit


def _gone(control: Any) -> bool:
    return isinstance(control, sip.simplewrapper) and sip.isdeleted(control)


def said(control: Any) -> Any:
    """What *control* says: a switch, a list, a number or a text field."""
    if isinstance(control, QAbstractButton):
        return control.isChecked()
    if isinstance(control, QComboBox):
        return control.currentData()
    if isinstance(control, QLineEdit):
        return control.text()
    return control.value()


def show(control: Any, value: Any) -> None:
    """*value* on *control*; one a list does not have leaves it as it is."""
    if isinstance(control, QAbstractButton):
        control.setChecked(bool(value))
    elif isinstance(control, QComboBox):
        at = control.findData(value)
        if at >= 0:
            control.setCurrentIndex(at)
    elif isinstance(control, QLineEdit):
        control.setText(str(value))
    elif hasattr(control, "set_value"):
        control.set_value(value)
    else:
        control.setValue(value)


def show_quietly(control: Any, value: Any) -> None:
    """The same for a control that stores and applies as it changes."""
    blocker = QSignalBlocker(control)
    show(control, value)
    blocker.unblock()


@dataclass(eq=False)
class _Row:
    control: Any
    read: Callable[[], Any]
    keys: tuple[str, ...]
    say: Callable[[Any], Any]
    show: Callable[[Any, Any], None]
    after: Callable[[], None] | None
    value: Any = None
    stored: tuple[str | None, ...] = ()


class ShownControls:
    """One per Settings window; *settings* the window's own."""

    def __init__(self, settings: Any) -> None:
        self._settings = settings
        self._rows: list[_Row] = []
        self._by_key: dict[str, _Row] = {}

    def add(self, control: Any, read: Callable[[], Any], *keys: str,
            say: Callable[[Any], Any] = said, show: Callable[[Any, Any], None] = show,
            after: Callable[[], None] | None = None) -> None:
        """*control*, just made from what is stored, stands for *keys*;
        *read* gives what it would say of what is stored now. *after* runs
        once when any control with it has followed a change."""
        row = _Row(control, read, keys, say, show, after)
        row.value, row.stored = say(control), self._now(row)
        self._rows.append(row)
        self._by_key.update(dict.fromkeys(keys, row))

    def keys(self) -> set[str]:
        return set(self._by_key)

    def _now(self, row: _Row) -> tuple[str | None, ...]:
        values = (self._settings.value(k) for k in row.keys)
        return tuple(None if v is None else str(v) for v in values)

    def _alone(self, row: _Row) -> bool:
        return bool(row.say(row.control) == row.value)

    def follow(self, _keys: Iterable[str] = ()) -> None:
        """Every control left alone whose setting changed behind it shows
        what is stored now."""
        after: list[Callable[[], None]] = []
        for row in self._rows:
            now = self._now(row)
            if now == row.stored or _gone(row.control) or not self._alone(row):
                continue
            value = row.read()
            row.show(row.control, value)
            if row.say(row.control) == value:
                row.value, row.stored = value, now
                if row.after is not None and row.after not in after:
                    after.append(row.after)
        for done in after:
            done()

    def left_alone(self, key: str) -> bool:
        """*key* changed behind a control that could not show it (a value
        its list does not have) and was not touched: not its to write."""
        row = self._by_key.get(key)
        return self.untouched(key) and row is not None and self._now(row) != row.stored

    def untouched(self, key: str) -> bool:
        """The person has not changed *key*'s control: what it says - the
        default, or the nearest it has to a value it does not know - is
        nobody's choice, and sync would hand it to every computer."""
        row = self._by_key.get(key)
        return row is not None and not _gone(row.control) and self._alone(row)

    def written(self) -> None:
        """The pages have stored what was changed on them: what each
        control says and what is stored agree from here."""
        for row in self._rows:
            if not _gone(row.control):
                value = row.say(row.control)
                if value == row.read():
                    row.value, row.stored = value, self._now(row)
