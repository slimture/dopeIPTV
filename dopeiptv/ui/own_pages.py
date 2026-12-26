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
from ..core.own_script_help import EXAMPLES, help_text
from ..core.own_script_store import MAX_NAME, Script, ScriptStore
from ..core.own_words import say
from ..i18n import tr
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
            (SETTINGS, say("Spelarens inställningar", "Player settings"),
             say("Egna värden för spelaren: för allt, en källa, en kanal eller en sort.",
                 "Your own values for the player: for everything, a source, a channel or a kind."), "knobs", _settings_page),
            (SCRIPTS, say("Skript", "Scripts"),
             say("När något händer, gör något. Egna små regler för appen.", "When something happens, do something. Small rules of your own."),
             "keyboard", _scripts_page)):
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
    card = page.card(say("Dina inställningar", "Your settings"))
    edit = text_box(str(settings.value(own_settings.KEY, "") or ""), "text-size = 1.2\n\n" + say("[film]", "[movie]") + "\naudio-language = eng, swe", 12)
    edit.setAccessibleName(say("Dina inställningar", "Your settings"))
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
            _tell(status, say(f"Spelaren här är äldre än appen och känner inte till: {', '.join(old)}.",
                              f"The player here is older than the app and does not know: {', '.join(old)}."), bad=True)
        elif count:
            _tell(status, say(f"Allt stämmer. {count} inställningar gäller.", f"All is well. {count} settings count."))
        else:
            _tell(status, say("Inget är satt. Spelaren gör som vanligt.", "Nothing is set. The player does as usual."))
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
    card = page.card(say("Allt som går att ställa in", "Everything that can be set"))
    search = QLineEdit()
    search.setPlaceholderText(say("Sök, till exempel undertext", "Search, such as subtitles"))
    search.setClearButtonEnabled(True)
    card.row(say("Sök", "Search"), search)
    table = QTreeWidget()
    table.setAccessibleName(say("Allt som går att ställa in", "Everything that can be set"))
    table.setHeaderLabels([say("Namn", "Name"), say("Värden", "Values"), say("Vanligt", "Usual"), say("Vad det gör", "What it does")])
    table.setRootIsDecorated(False)
    table.setUniformRowHeights(True)
    table.setAlternatingRowColors(False)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setFixedHeight(280)
    for choice in own_settings.CHOICES.values():
        about = choice.about + ("" if choice.now else say(" Gäller från nästa kanal.", " Counts from the next channel."))
        row = QTreeWidgetItem([choice.name, say(*choice.values), say(*choice.usual), about])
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
            row.setHidden(not all(w in f"{c.name} {c.sv} {c.en}".casefold() for w in words))
    search.textChanged.connect(narrow)
    put_in = QPushButton(say("Lägg till i texten", "Add to the text"))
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
    card = page.card(say("Från mpv", "From mpv"))
    pasted = text_box("", "sub-scale=1.2\ndeinterlace=yes", 5)
    pasted.setAccessibleName(say("mpv-val att översätta", "mpv options to translate"))
    card.widget(pasted, "mpv.conf")
    open_file = QPushButton(say("Öppna mpv.conf …", "Open mpv.conf …"))
    old = str(settings.value("nerd_mpv_options", "") or "").strip()
    fetch = QPushButton(say("Hämta mina gamla mpv-val", "Fetch my old mpv options"))
    turn = QPushButton(say("Översätt", "Translate"))
    if old:
        fetch.clicked.connect(lambda: pasted.setPlainText(old))
        card.buttons(turn, open_file, fetch)
    else:
        fetch.deleteLater()
        card.buttons(turn, open_file)
    result = _status()
    card.widget(result)
    _tell(result, say("Klistra in mpv-val eller öppna en mpv.conf. De som har en motsvarighet läggs i texten överst, resten räknas upp här med skäl.",
                      "Paste mpv options or open an mpv.conf. Those with a counterpart go into the text at the top, the rest are listed here with the reason."))

    def pick() -> None:
        folder = Path.home() / ".config" / "mpv"
        path = file_pick.open_file(page.window(), "mpv.conf", str(folder if folder.is_dir() else Path.home()), "mpv.conf (*.conf);;* (*)")
        if not path:
            return
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                pasted.setPlainText(f.read(own_settings.MAX_TEXT))
        except OSError:
            _tell(result, say("Filen gick inte att läsa.", "The file could not be read."), bad=True)
    open_file.clicked.connect(pick)

    def translate() -> None:
        done = own_settings.translate(pasted.toPlainText())
        if done.lines:
            # Above every heading: they are for everything.
            text = edit.toPlainText()
            edit.setPlainText("\n".join(["# " + say("Från mpv", "From mpv"), *done.lines]) + ("\n\n" + text if text.strip() else "\n"))
        said = [say(f"{len(done.lines)} val lades överst i texten.", f"{len(done.lines)} options were put at the top of the text.")]
        said += [f"{left.name}: {left.why}" for left in done.left]
        _tell(result, "\n".join(said), bad=not done.lines)
    turn.clicked.connect(translate)

    card = page.card(say("Så skriver du", "How to write"))
    card.widget(_read_only(own_settings.help_text(), 17, say("Så skriver du", "How to write")))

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
    card = page.card(say("Dina skript", "Your scripts"))
    listed = QListWidget()
    listed.setFixedHeight(150)
    listed.setStyleSheet(f"QListWidget::indicator:unchecked {{ width: 13px; height: 13px; border: 1px solid {P['muted']}; border-radius: 3px; }}")
    listed.setAccessibleName(say("Dina skript", "Your scripts"))
    card.widget(listed, "script lua automation skript")
    new, remove = QPushButton(say("Nytt …", "New …")), QPushButton(say("Ta bort", "Delete"))
    menu = QMenu(new)
    card.buttons(new, trailing=remove)
    card.note(say("Bocka för ett skript för att slå på det. Du får först se vad det kan göra. Skript körs bara medan Nerd är på.",
                  "Tick a script to turn it on. You first see what it can do. Scripts run only while Nerd is on."))

    card = page.card(say("Skriv", "Write"))
    name = QLineEdit()
    name.setMaxLength(MAX_NAME)
    card.row(say("Namn", "Name"), name)
    edit = text_box("", say("när kanalen byts\n  visa kanalen\nslut", "when the channel changes\n  show channel\nend"), 14)
    edit.setAccessibleName(say("Skriptet", "The script"))
    card.widget(edit)
    status = _status()
    card.widget(status)
    save = QPushButton(say("Spara", "Save"))
    part = QComboBox()
    part.setAccessibleName(say("Del att prova", "Part to try"))
    part.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    part.setMinimumContentsLength(18)
    attempt = QPushButton(say("Prova nu", "Try now"))
    line = QHBoxLayout()
    line.setSpacing(8)
    line.addWidget(save)
    line.addStretch(1)
    line.addWidget(part)
    line.addWidget(attempt)
    card.layout_row(line)

    card = page.card(say("Logg", "Log"))
    log = _read_only("", 8, say("Logg", "Log"))
    log.setPlaceholderText(say("Här står vad skripten loggar, och vad som gick fel.", "What the scripts log, and what went wrong, is shown here."))
    card.widget(log)
    clear = QPushButton(say("Töm", "Clear"))
    card.buttons(clear)
    card = page.card(say("Språket", "The language"))
    card.widget(_read_only(help_text(), 22, say("Språket", "The language")))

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
            _tell(status, say("Välj ett skript i listan eller gör ett nytt.", "Choose a script in the list or make a new one."))
        else:
            try:
                program = read(edit.toPlainText())
                able = program.abilities()
                _tell(status, say("Skriptet går att köra. Det kan: ", "The script can run. It can: ")
                      + (", ".join(able) if able else say("inget utanför sin egen logg", "do nothing outside its own log")) + ".")
            except ScriptError as e:
                _tell(status, str(e), bad=True)
        good["program"] = program
        parts = [say(f"Rad {h.line}: ", f"Line {h.line}: ") + edit.toPlainText().splitlines()[h.line - 1].strip()[:50] for h in program.handlers] if program else []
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
            message_box.information(page.window(), script.name, say("Det finns ett fel i skriptet. Rätta det först, felet står under texten.",
                                                                    "There is an error in the script. Put it right first, it is said under the text."))
            return False
        what = "\n".join(f"•  {each}" for each in able) or say("•  skriva i sin egen logg", "•  write in its own log")
        return message_box.confirm(
            page.window(), say(f'Slå på "{script.name}"?', f'Turn on "{script.name}"?'),
            say("Skriptet kan:\n", "The script can:\n") + what + "\n\n" + say("Det kan inte läsa filer, nå nätet eller se adresser och inloggningar.",
                                                                                "It cannot read files, reach the network or see addresses and logins."),
            default_yes=False, yes=say("Slå på", "Turn on"), no=tr("common_cancel"))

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
            message_box.information(page.window(), say("Skript", "Scripts"), say("Det finns redan så många skript som går.", "There are as many scripts as there can be."))
            return
        fill(script.id)
        edit.setFocus()

    def delete() -> None:
        script = shown["script"]
        if script is None or not message_box.confirm(page.window(), say(f'Ta bort "{script.name}"?', f'Delete "{script.name}"?'),
                                                     say("Skriptet går inte att få tillbaka.", "The script cannot be brought back."), default_yes=False, danger=True):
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

    blank = menu.addAction(say("Tomt skript", "Empty script"))
    if blank is not None:
        blank.triggered.connect(lambda: make(say("Nytt skript", "New script"), ""))
    menu.addSeparator()
    for example in EXAMPLES:
        entry = menu.addAction(say(*example.name))
        if entry is not None:
            entry.triggered.connect(lambda _c=False, e=example: make(say(*e.name), say(*e.code)))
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
