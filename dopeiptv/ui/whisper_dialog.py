"""Make subtitles from the sound: the small window that asks how
(ui/mw_whisper.py opens it, core/whisper.py makes them) - the spoken
language (found by itself, or one of the app's languages), whether to
translate into English, and the speech model (a model not downloaded says
its size; the window asks before it downloads one)."""

from __future__ import annotations

import re

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout,
)

from ..core import whisper
from ..i18n import LANGUAGES, tr
from .theme import P


def size_words(n: int) -> str:
    """A model's size as the person reads it ("488 MB", "1.6 GB")."""
    from ..core.recording import format_size
    return format_size(int(n))


def spoken_languages(ui_lang: str = "") -> list[tuple[str, str]]:
    """The languages the dialog offers - "Find out by itself" first, then
    the app's language, English, and the rest by their own names - as
    (whisper's code, the language's own name)."""
    names = {code: re.sub(r"\s*\(.*\)$", "", name) for code, name in LANGUAGES.items()}
    first = [c for c in (ui_lang, "en") if c in names]
    rest = sorted((c for c in names if c not in first), key=lambda c: names[c].casefold())
    return [("auto", tr("whisper_find_out"))] + [(c, names[c]) for c in dict.fromkeys(first + rest)]


def model_label(model: whisper.Model, downloaded: bool) -> str:
    name = tr(model.words)
    if downloaded:
        return tr("whisper_model_ready", name=name)
    return tr("whisper_model_get", name=name, size=size_words(model.size))


class WhisperDialog(QDialog):
    """How to make the subtitles for the file *title*: ``choice()`` once
    accepted. *models*: each offered model and whether it is downloaded."""

    def __init__(self, parent, title: str, models: list[tuple[whisper.Model, bool]],
                 model_key: str, ui_lang: str = "") -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("whisper_title"))
        self.setModal(True)
        self.setMinimumWidth(480)
        self._models = list(models)
        col = QVBoxLayout(self)
        col.setContentsMargins(24, 22, 24, 20)
        col.setSpacing(10)
        head = QLabel(tr("whisper_title"))
        head.setTextFormat(Qt.TextFormat.PlainText)
        head.setStyleSheet(f"font-size:16px; font-weight:700; color:{P['text']};")
        col.addWidget(head)
        name = QLabel(title)
        name.setTextFormat(Qt.TextFormat.PlainText)    # a file's name: words, never markup
        name.setWordWrap(True)
        name.setStyleSheet(f"font-size:13px; color:{P['text']};")
        col.addWidget(name)
        intro = QLabel(tr("whisper_intro"))
        intro.setTextFormat(Qt.TextFormat.PlainText)
        intro.setWordWrap(True)
        intro.setStyleSheet(f"font-size:12px; color:{P['muted']};")
        col.addWidget(intro)
        form = QFormLayout()
        form.setSpacing(8)
        self.language = QComboBox()
        for code, words in spoken_languages(ui_lang):
            self.language.addItem(words, code)
        self.language.setAccessibleName(tr("whisper_spoken"))
        form.addRow(tr("whisper_spoken"), self.language)
        self.translate = QCheckBox(tr("whisper_translate"))
        form.addRow("", self.translate)
        self.model = QComboBox()
        for model, downloaded in self._models:
            self.model.addItem(model_label(model, downloaded), model.key)
        at = self.model.findData(model_key)
        self.model.setCurrentIndex(at if at >= 0 else 0)
        self.model.setAccessibleName(tr("whisper_model"))
        form.addRow(tr("whisper_model"), self.model)
        col.addLayout(form)
        self.note = QLabel("")
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        self.note.setWordWrap(True)
        self.note.setStyleSheet(f"font-size:12px; color:{P['muted']};")
        col.addWidget(self.note)
        col.addSpacing(6)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton(tr("common_cancel"))
        self.go = QPushButton(tr("whisper_start"), objectName="Primary")
        self.go.setDefault(True)
        cancel.clicked.connect(self.reject)
        self.go.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(self.go)
        col.addLayout(buttons)
        self.language.currentIndexChanged.connect(self._sync)
        self.model.currentIndexChanged.connect(self._sync)
        self._sync()

    def _picked(self) -> tuple[whisper.Model, bool] | None:
        key = self.model.currentData()
        return next(((m, d) for m, d in self._models if m.key == key), None)

    def _sync(self, *_a) -> None:
        english = self.language.currentData() == "en"
        # Words already in English need no translating.
        self.translate.setEnabled(not english)
        if english:
            self.translate.setChecked(False)
        picked = self._picked()
        if picked is not None and not picked[1]:
            self.note.setText(tr("whisper_download_first", size=size_words(picked[0].size)))
            self.go.setText(tr("whisper_download_start"))
        else:
            self.note.setText("")
            self.go.setText(tr("whisper_start"))
        self.note.setVisible(bool(self.note.text()))
        self.go.setEnabled(picked is not None)

    def choice(self) -> tuple[str, bool, str]:
        """(the spoken language or "auto", translate, the model's key)."""
        return (str(self.language.currentData() or "auto"),
                self.translate.isEnabled() and self.translate.isChecked(),
                str(self.model.currentData() or ""))
