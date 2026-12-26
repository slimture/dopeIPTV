"""Settings > Nerd > Player settings and Scripts: the person's own player
settings (core/own_settings.py) and scripts (core/own_script.py), written
here and checked as they are written.

Two pages of their own, made by ``add`` and filled the first time they are
shown. A page needs nothing of the others: its commit goes in
``page_commits`` as every page's does.
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from PyQt6 import sip
from PyQt6.QtCore import QSignalBlocker, Qt, QTimer
from PyQt6.QtGui import QTextCursor
from PyQt6.QtWidgets import (
    QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMenu, QPlainTextEdit, QPushButton, QTreeWidget, QTreeWidgetItem)

from ..core import own_settings
from ..core.own_script import Program, ScriptError, read
from ..core.own_script_help import EXAMPLES, code_of, help_text, name_of
from ..core.own_script_store import MAX_NAME, Script, ScriptStore
from ..core.own_words import written
from ..i18n import english, tr
from . import file_pick, message_box
from .mw_scripts import _player_settings
from .nerd_settings import text_box
from .settings_ui import SettingsPage
from .theme import P

SETTINGS, SCRIPTS = "own_settings", "own_scripts"
CHECK_MS = 250
_ON, _OFF = Qt.CheckState.Checked, Qt.CheckState.Unchecked


def add(window: Any, page: Callable[..., SettingsPage], tint: str, page_commits: dict[str, Any]) -> list[SettingsPage]:
    """The two pages, in the sidebar's order, each with its builder."""
    out = []
    for key, title, about, icon, build in (
            (SETTINGS, tr("own_p_settings"), tr("own_p_settings_about"), "knobs", _settings_page),
            (SCRIPTS, tr("own_p_scripts"), tr("own_p_scripts_about"), "keyboard", _scripts_page)):
        pg = page(key, title, about, icon, tint)
        pg.set_builder(lambda pg=pg, key=key, build=build: page_commits.update({key: build(window, pg)}))
        out.append(pg)
    return out


def _status() -> QLabel:
    label = QLabel("")
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


def _tell(label: QLabel, text: str, bad: bool = False) -> None:
    label.setStyleSheet(f"color:{message_box.colours()['danger_text'] if bad else P['muted']};")
    label.setText(text)


def _later(owner: QLabel, fn: Callable[[], None]) -> Callable[..., None]:
    """*fn* a moment after the last call: the check while one types."""
    timer = QTimer(owner)
    timer.setSingleShot(True)
    timer.setInterval(CHECK_MS)
    timer.timeout.connect(fn)
    return lambda *_a: timer.start()


def _read_only(text: str, lines: int, name: str) -> QPlainTextEdit:
    box = text_box(text, "", lines)
    box.setReadOnly(True)
    box.setAccessibleName(name)
    return box


# -- the player's settings -------------------------------------------------------------------

def _settings_page(window: Any, page: SettingsPage) -> Callable[..., None]:
    settings = window.settings
    card = page.card(tr("own_p_yours"))
    edit = text_box(str(settings.value(own_settings.KEY, "") or ""), "text-size = 1.2\n\n" + written("[film]", "[movie]") + "\naudio-language = eng, swe", 12)
    edit.setAccessibleName(tr("own_p_yours"))
    status = _status()
    card.widget(edit, "own_settings mpv.conf dopeplayer " + " ".join(own_settings.CHOICES))
    card.widget(status)

    def check() -> None:
        found = own_settings.parse(edit.toPlainText())
        count = sum(map(len, found.sections.values()))
        ours = _player_settings()
        old = sorted((ours.refused if ours is not None else set()) & {n for each in found.sections.values() for n in each})
        if found.problems:
            _tell(status, "\n".join(map(str, found.problems[:8])), bad=any(not p.mild for p in found.problems))
        elif old:
            _tell(status, tr("own_p_old", names=", ".join(old)), bad=True)
        elif count:
            _tell(status, tr("own_p_well", n=count))
        else:
            _tell(status, tr("own_p_unset"))
    edit.textChanged.connect(_later(status, check))
    check()

    def insert(text: str) -> None:
        """On a line of its own, where the cursor is, or where the last
        heading does not reach it: under what is written."""
        cursor = edit.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.EndOfLine)
        cursor.insertText(("\n" if cursor.block().text().strip() else "") + text)
        edit.setTextCursor(cursor)
        edit.setFocus()

    # -- each choice there is
    card = page.card(tr("own_p_all"))
    search = QLineEdit()
    search.setPlaceholderText(tr("own_p_search"))
    search.setClearButtonEnabled(True)
    card.row(tr("nav_search"), search)
    table = QTreeWidget()
    table.setAccessibleName(tr("own_p_all"))
    table.setHeaderLabels([tr("playlist_name"), tr("own_p_values"), tr("own_p_usual"), tr("own_p_does")])
    table.setRootIsDecorated(False)
    table.setUniformRowHeights(True)
    table.setAlternatingRowColors(False)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setFixedHeight(280)
    for choice in own_settings.CHOICES.values():
        about = choice.about + ("" if choice.now else " " + tr("own_p_next"))
        row = QTreeWidgetItem([choice.name, own_settings.said(choice.values), own_settings.said(choice.usual), about])
        row.setData(0, Qt.ItemDataRole.UserRole, choice)
        row.setToolTip(3, about)
        table.addTopLevelItem(row)
    for column in range(3):
        table.resizeColumnToContents(column)
        table.setColumnWidth(column, min(table.columnWidth(column), 190))
    header = table.header()
    if header is not None:
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
    card.widget(table, " ".join(c.about for c in own_settings.CHOICES.values()))

    def narrow(text: str) -> None:
        words = text.casefold().split()
        for i in range(table.topLevelItemCount()):
            row = table.topLevelItem(i)
            c = row.data(0, Qt.ItemDataRole.UserRole)
            row.setHidden(not all(w in f"{c.name} {c.about} {english(c.key)}".casefold() for w in words))
    search.textChanged.connect(narrow)
    put_in = QPushButton(tr("own_p_add"))
    put_in.setEnabled(False)

    def chosen() -> Any:
        rows = [r for r in table.selectedItems() if not r.isHidden()]
        return rows[0].data(0, Qt.ItemDataRole.UserRole) if rows else None

    def put_chosen(*_a: Any) -> None:
        choice = chosen()
        if choice is not None:
            insert(f"{choice.name} = {choice.example}")
    table.itemSelectionChanged.connect(lambda: put_in.setEnabled(chosen() is not None))
    table.itemActivated.connect(put_chosen)
    put_in.clicked.connect(put_chosen)
    card.buttons(put_in)

    # -- from mpv
    card = page.card(tr("own_p_mpv"))
    pasted = text_box("", "sub-scale=1.2\ndeinterlace=yes", 5)
    pasted.setAccessibleName(tr("own_p_mpv_box"))
    card.widget(pasted, "mpv.conf")
    open_file = QPushButton(tr("own_p_open", file="mpv.conf"))
    old = str(settings.value("nerd_mpv_options", "") or "").strip()
    fetch = QPushButton(tr("own_p_fetch"))
    turn = QPushButton(tr("own_p_translate"))
    if old:
        fetch.clicked.connect(lambda: pasted.setPlainText(old))
        card.buttons(turn, open_file, fetch)
    else:
        fetch.deleteLater()
        card.buttons(turn, open_file)
    result = _status()
    card.widget(result)
    _tell(result, tr("own_p_paste"))

    def pick() -> None:
        folder = Path.home() / ".config" / "mpv"
        path = file_pick.open_file(page.window(), "mpv.conf", str(folder if folder.is_dir() else Path.home()), "mpv.conf (*.conf);;* (*)")
        if not path:
            return
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                pasted.setPlainText(f.read(own_settings.MAX_TEXT))
        except OSError:
            _tell(result, tr("own_p_unread"), bad=True)
    open_file.clicked.connect(pick)

    def translate() -> None:
        done = own_settings.translate(pasted.toPlainText())
        if done.lines:
            # Above every heading: they are for everything.
            text = edit.toPlainText()
            edit.setPlainText("\n".join(["# " + tr("own_p_mpv"), *done.lines]) + ("\n\n" + text if text.strip() else "\n"))
        said = [tr("own_p_put", n=len(done.lines))]
        said += [f"{left.name}: {left.why}" for left in done.left]
        _tell(result, "\n".join(said), bad=not done.lines)
    turn.clicked.connect(translate)

    card = page.card(tr("own_p_how"))
    card.widget(_read_only(own_settings.help_text(), 17, tr("own_p_how")))

    def commit(put: Callable[..., bool], changed: set[str], final: bool) -> None:
        text = edit.toPlainText()[:own_settings.MAX_TEXT]
        if text != str(settings.value(own_settings.KEY, "") or ""):     # an untouched page stores nothing
            put(own_settings.KEY, text)
        if own_settings.KEY in changed:
            window._scripts_apply()
    return commit


# -- the scripts --------------------------------------------------------------------------------

def _scripts_page(window: Any, page: SettingsPage) -> Callable[..., None]:
    scripts = window.scripts()
    store: ScriptStore = scripts.store
    card = page.card(tr("own_p_your_scripts"))
    listed = QListWidget()
    listed.setFixedHeight(150)
    listed.setStyleSheet(f"QListWidget::indicator:unchecked {{ width: 13px; height: 13px; border: 1px solid {P['muted']}; border-radius: 3px; }}")
    listed.setAccessibleName(tr("own_p_your_scripts"))
    card.widget(listed, "script lua automation skript")
    new, remove = QPushButton(tr("sp_new") + " …"), QPushButton(tr("ctx_delete"))
    menu = QMenu(new)
    card.buttons(new, trailing=remove)
    card.note(tr("own_p_tick"))

    card = page.card(tr("own_p_write"))
    name = QLineEdit()
    name.setMaxLength(MAX_NAME)
    card.row(tr("playlist_name"), name)
    edit = text_box("", written("när kanalen byts\n  visa kanalen\nslut", "when the channel changes\n  show channel\nend"), 14)
    edit.setAccessibleName(tr("own_p_script"))
    card.widget(edit)
    status = _status()
    card.widget(status)
    save = QPushButton(tr("common_save"))
    part = QComboBox()
    part.setAccessibleName(tr("own_p_part"))
    part.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    part.setMinimumContentsLength(18)
    attempt = QPushButton(tr("own_p_try"))
    line = QHBoxLayout()
    line.setSpacing(8)
    line.addWidget(save)
    line.addStretch(1)
    line.addWidget(part)
    line.addWidget(attempt)
    card.layout_row(line)

    card = page.card(tr("own_p_log"))
    log = _read_only("", 8, tr("own_p_log"))
    log.setPlaceholderText(tr("own_p_log_empty"))
    card.widget(log)
    clear = QPushButton(tr("btn_clear"))
    card.buttons(clear)
    card = page.card(tr("own_p_language"))
    card.widget(_read_only(help_text(), 22, tr("own_p_language")))

    shown: dict[str, Script | None] = {"script": None}
    good: dict[str, Program | None] = {"program": None}

    def abilities(code: str) -> list[str] | None:
        try:
            return read(code).abilities()
        except ScriptError:
            return None

    def fill(select: str | None = None) -> None:
        with QSignalBlocker(listed):
            listed.clear()
            for script in store.all():
                item = QListWidgetItem(script.name)
                item.setData(Qt.ItemDataRole.UserRole, script.id)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(_ON if store.is_on(script) else _OFF)
                listed.addItem(item)
                if script.id == select:
                    listed.setCurrentItem(item)
        show_current()

    def show_current(*_a: Any) -> None:
        item = listed.currentItem()
        script = store.get(item.data(Qt.ItemDataRole.UserRole)) if item is not None else None
        shown["script"] = script
        for box, text in ((name, script.name if script else ""), (edit, script.code if script else "")):
            box.setText(text) if isinstance(box, QLineEdit) else box.setPlainText(text)
            box.setEnabled(script is not None)
        remove.setEnabled(script is not None)
        check()

    def dirty() -> bool:
        script = shown["script"]
        return script is not None and (name.text().strip() != script.name or edit.toPlainText() != script.code)

    def check() -> None:
        program = None
        if shown["script"] is None:
            _tell(status, tr("own_p_choose"))
        else:
            try:
                program = read(edit.toPlainText())
                able = ", ".join(program.abilities())
                _tell(status, tr("own_p_can", what=able) if able else tr("own_p_can_log"))
            except ScriptError as e:
                _tell(status, str(e), bad=True)
        good["program"] = program
        lines = edit.toPlainText().splitlines()
        parts = [tr("own_line", line=h.line, text=lines[h.line - 1].strip()[:50]) for h in program.handlers] if program else []
        if parts != [part.itemText(i) for i in range(part.count())]:
            part.clear()
            part.addItems(parts)
        part.setVisible(len(parts) > 1)
        attempt.setEnabled(program is not None)
        save.setEnabled(dirty())
    soon = _later(status, check)
    edit.textChanged.connect(soon)
    name.textChanged.connect(soon)

    def ask(script: Script) -> bool:
        """Whether it may be on, having seen what it can do."""
        able = abilities(script.code)
        if able is None:
            message_box.information(page.window(), script.name, tr("own_p_error"))
            return False
        what = "\n".join(f"•  {each}" for each in able) or "•  " + tr("own_p_only_log")
        return message_box.confirm(
            page.window(), tr("own_p_ask", name=script.name),
            f"{tr('own_p_ask_can')}\n{what}\n\n{tr('own_p_ask_never')}",
            default_yes=False, yes=tr("hwdec_struggle_on"), no=tr("common_cancel"))

    def ticked(item: QListWidgetItem) -> None:
        on = item.checkState() == _ON       # read first: keep() shows it as stored
        keep()
        script = store.get(item.data(Qt.ItemDataRole.UserRole))
        if script is None:
            return
        if on != store.is_on(script):
            store.turn(script.id, on and ask(script))
            window._scripts_apply()
        with QSignalBlocker(listed):
            item.setCheckState(_ON if store.is_on(script) else _OFF)
            item.setText(script.name)

    def keep(quiet: bool = False) -> None:
        """What is written, stored. A script that was on stays so when it
        can do nothing it could not before, else it is asked about."""
        script = shown["script"]
        if script is None or not dirty():
            return
        was_on, before = store.is_on(script), abilities(script.code) or []
        after = store.change(script.id, name.text(), edit.toPlainText())
        shown["script"] = after
        if after is None:
            return
        if was_on:
            able = abilities(after.code)
            known = able is not None and set(able) <= set(before)
            store.turn(after.id, known or (not quiet and ask(after)))
        window._scripts_apply()
        with QSignalBlocker(listed):
            for i in range(listed.count()):
                item = listed.item(i)
                if item.data(Qt.ItemDataRole.UserRole) == after.id:
                    item.setText(after.name)
                    item.setCheckState(_ON if store.is_on(after) else _OFF)
        save.setEnabled(False)

    def moved(*_a: Any) -> None:
        keep()
        show_current()

    def make(title: str, code: str) -> None:
        keep()
        script = store.add(title, code)
        if script is None:
            message_box.information(page.window(), tr("own_p_scripts"), tr("own_p_many"))
            return
        fill(script.id)
        edit.setFocus()

    def delete() -> None:
        script = shown["script"]
        if script is None or not message_box.confirm(page.window(), tr("own_p_delete", name=script.name),
                                                     tr("own_p_delete_body"), default_yes=False, danger=True):
            return
        store.remove(script.id)
        window._scripts_apply()
        fill()

    def try_now() -> None:
        if good["program"] is None or edit.toPlainText().strip() == "":
            return
        try:
            program = read(edit.toPlainText())      # as it reads now, not at the last check
            scripts.try_(name.text(), program, min(max(0, part.currentIndex()), len(program.handlers) - 1))
        except ScriptError:
            check()

    def show_log() -> None:
        if sip.isdeleted(log):
            return
        log.setPlainText("\n".join(f"{at:%H:%M:%S}  {who}: {text}" for at, who, _level, text in scripts.log))
        bar = log.verticalScrollBar()
        if bar is not None:
            bar.setValue(bar.maximum())
        if any(level == "off" for _at, _who, level, _text in scripts.log):
            with QSignalBlocker(listed):
                for i in range(listed.count()):
                    item = listed.item(i)
                    script = store.get(item.data(Qt.ItemDataRole.UserRole))
                    if script is not None:
                        item.setCheckState(_ON if store.is_on(script) else _OFF)
    follow = _later(status, show_log)
    scripts.changed.connect(follow)
    page.destroyed.connect(lambda: _let_go(scripts, follow))

    blank = menu.addAction(tr("own_p_empty"))
    if blank is not None:
        blank.triggered.connect(lambda: make(tr("own_p_new_script"), ""))
    menu.addSeparator()
    for example in EXAMPLES:
        entry = menu.addAction(name_of(example))
        if entry is not None:
            entry.triggered.connect(lambda _c=False, e=example: make(name_of(e), code_of(e)))
    new.setMenu(menu)
    remove.clicked.connect(delete)
    save.clicked.connect(lambda: keep())
    attempt.clicked.connect(try_now)
    clear.clicked.connect(lambda: (scripts.log.clear(), show_log()))
    listed.itemChanged.connect(ticked)
    listed.currentItemChanged.connect(moved)
    fill()
    show_log()

    def commit(_put: Callable[..., bool], _changed: set[str], final: bool) -> None:
        if final:
            keep(quiet=True)            # Settings closes: nothing written is lost
    return commit


def _let_go(scripts: Any, follow: Callable[..., None]) -> None:
    try:
        scripts.changed.disconnect(follow)
    except (TypeError, RuntimeError):
        pass
