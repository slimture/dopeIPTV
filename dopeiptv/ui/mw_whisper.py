"""MainWindow mixin: subtitles made from a file's sound on this computer
(core/whisper.py makes them; ui/whisper_dialog.py asks how).

"Make subtitles from the sound…" is offered for the person's own video
files alone - in the player's Subtitles menu while one plays, and in the
menus of Local files, Recordings and Downloaded (``_whisper_menu``) - never
for an address, and never for what plays privately
(``privacy.playback_private``). One file at a time, as a job in the notices
with its progress, the time left and Cancel; a speech model is downloaded
only once the person said yes to its size (``_whisper_get_model``), never
while offline mode is on. The result lands beside the file (or in the app's
subtitles cache, said where), and is loaded into the player while that file
still plays. Private viewing turned on stops a run (``_whisper_private_on``);
the window's close stops it too (``_whisper_shutdown``).

Settings > Picture and sound > Subtitles from the sound (``_whisper_card``):
the model to use (``whisper.MODEL_KEY``, this computer's - never synced or
in a backup), each model downloaded with its size and Remove, or Download.
"""

from __future__ import annotations

import os
import threading
import time
from functools import partial
from typing import TYPE_CHECKING, Any

from PyQt6 import sip
from PyQt6.QtCore import QObject
from PyQt6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QWidget

from ..core import privacy
from ..core.log import log
from ..core.workers import default_image_cache_dir, on_gui_thread
from ..i18n import current_language, tr
from . import message_box
from .mw_downloads import left_text
from .notices import hub_of

if TYPE_CHECKING:
    from ..core import whisper


def _w():
    """core/whisper.py, loaded the first time it is needed - never at the
    window's start (tests/test_perf_start.py)."""
    from ..core import whisper
    return whisper


def size_words(n: int) -> str:
    from .whisper_dialog import size_words as words
    return words(n)

#: How often a run's or a download's progress reaches the notices at most.
_SAY_EVERY_S = 0.5
#: The notices' safety time for a run: it says something now and then, but
#: reading a long film's sound says nothing for a while.
_JOB_TIMEOUT_MS = 12 * 3600 * 1000

_WHY = {
    "no_program": "whisper_why_no_program", "no_ffmpeg": "whisper_why_no_ffmpeg",
    "no_model": "whisper_why_no_model", "not_local": "whisper_why_not_local",
    "offline": "whisper_why_offline", "download": "whisper_why_download",
    "checksum": "whisper_why_checksum", "disk": "whisper_why_disk",
    "no_sound": "whisper_why_no_sound", "extract": "whisper_why_extract",
    "whisper": "whisper_why_whisper", "start": "whisper_why_whisper",
    "timeout": "whisper_why_whisper", "write": "whisper_why_write",
    "folder": "whisper_why_write", "host": "whisper_why_host",
    "not_https": "whisper_why_host",
}


def downloaded() -> dict[str, int]:
    """The models on the disk by their key, with their size there."""
    return {m.key: size for m, size in _w().on_disk()}


def why_text(code: str) -> str:
    """Why a run or a download failed, in the app's words."""
    return tr(_WHY.get(code, "whisper_why_other"))


def local_path(url: Any) -> str:
    """The path of what plays when it is a file of this computer: a plain
    absolute path, or a file: address as one - "" for anything else."""
    text = str(url or "")
    if text.lower().startswith("file:"):
        from ..core.commands import file_url_path
        text = file_url_path(text) or ""
    return text if _w().looks_local(text) else ""


class _WhisperMixin:
    """MainWindow mixin: subtitles made from the sound."""

    _whisper_run: whisper.Run | None = None
    _whisper_token: int = 0
    _whisper_thread: threading.Thread | None = None
    _whisper_dl: dict | None = None
    _whisper_prog: Any = False
    #: How far the run has come (its percent), for TV mode's tile.
    _whisper_pct: int | None = None

    # -- what is offered --------------------------------------------------------

    def _whisper_program(self) -> str | None:
        """whisper-cli, looked for once a session."""
        if self._whisper_prog is False:
            self._whisper_prog = _w().program()
            if self._whisper_prog:
                log.info("whisper: whisper-cli at %s", self._whisper_prog)
        return self._whisper_prog or None

    def _whisper_ffmpeg(self) -> str | None:
        rec = getattr(self, "rec", None)
        return rec.ffmpeg() if rec is not None else None

    def _whisper_offered(self, path: Any, kind: str = "local", key: Any = None,
                         video: bool = True) -> bool:
        """Whether "Make subtitles from the sound…" is offered for *path*:
        a video file of this computer, not what plays privately, a model to
        use and whisper-cli to use it with. Nothing read from the disk but
        the one look for whisper-cli a session."""
        p = local_path(path)
        if not p or not video or not _w().models():
            return False
        if privacy.private() or privacy.playback_private(kind, key if key is not None else p):
            return False
        return self._whisper_program() is not None

    def _whisper_menu(self, menu, path: Any, kind: str, key: Any = None,
                      title: str = "", video: bool = True) -> None:
        """The entry in a list's menu, when it is offered for *path*."""
        if self._whisper_offered(path, kind, key, video):
            menu.addAction(tr("whisper_menu"),
                           partial(self._whisper_make, local_path(path), kind, key, title))

    def _whisper_playing(self) -> tuple[str, str, Any, str] | None:
        """What the docked player plays, when the entry is offered for it:
        (path, kind, key, title)."""
        player = getattr(self, "player", None)
        path = local_path(getattr(player, "current_url", None))
        lp = getattr(self, "_last_playback", None) or {}
        if not path or not path.lower().endswith(tuple(self.VIDEO_EXTS)):
            return None                 # music: no words to write down
        # The playback's own kind and key - a downloaded film's is its
        # source's, the very one private viewing knows it by.
        kind = str(lp.get("kind") or "local")
        key = lp.get("key") if lp.get("key") is not None else path
        if privacy.playing_private() or not self._whisper_offered(path, kind, key):
            return None
        return path, kind, key, str(lp.get("title") or os.path.basename(path))

    def _whisper_player_offered(self) -> bool:
        return self._whisper_playing() is not None

    def _whisper_player_make(self) -> None:
        now = self._whisper_playing()
        if now is not None:
            self._whisper_make(*now)

    # -- TV mode's Options -------------------------------------------------------

    def _whisper_tv_tile(self) -> tuple[bool, str, bool]:
        """TV mode's Options tile, as the player's own entry is offered:
        shown while a video file of this computer plays - or while subtitles
        are being made -, its line the speech model it uses or how far the
        work has come, and pressed only while nothing is being made."""
        if self._whisper_dl is not None:
            model = _w().model_by_key(self._whisper_dl.get("model"))
            return True, tr("whisper_downloading", name=tr(model.words) if model else ""), False
        if self._whisper_run is not None:
            pct = self._whisper_pct
            return True, (tr("whisper_step_sound") if pct is None
                          else tr("opt_percent", n=pct)), False
        if self._whisper_playing() is None:
            return False, "", False
        model = _w().model_by_key(self._whisper_model_key())
        return True, tr(model.words) if model else "", model is not None

    def _whisper_tv_make(self) -> None:
        """TV mode's Options: subtitles made for what plays with no window
        to fill in - the language found out by itself, not translated, the
        speech model Settings names -, the model's download asked as TV
        mode asks (or the phone, when the phone pressed it: _choice_dialog)."""
        now = self._whisper_playing()
        if now is None or self._whisper_run is not None or self._whisper_dl is not None:
            return
        if not self._whisper_ffmpeg():
            self._whisper_tv_tell(tr("whisper_why_no_ffmpeg"))
            return
        model = _w().model_by_key(self._whisper_model_key())
        if model is None:
            return
        go = partial(self._whisper_start, *now, model, "auto", False)
        if model.key in downloaded():
            go()
            return
        from ..core import offline
        if offline.on():
            self._whisper_tv_tell(tr("whisper_why_offline"))
            return
        self._whisper_get_model(model, then=go, done=lambda _ok: self._whisper_tv_sync(),
                                ask=self._whisper_tv_ask)
        self._whisper_tv_sync()

    def _whisper_tv_ask(self, title: str, text: str, yes: str, no: str) -> bool:
        return self._choice_dialog(title, text, [(yes, "primary"), (no, "normal")]) == 0

    def _whisper_tv_tell(self, text: str) -> None:
        self._choice_dialog(tr("whisper_title"), text, [(tr("common_ok"), "primary")])

    def _whisper_tv_sync(self) -> None:
        """TV mode's Options tile said again, when it shows."""
        sync = getattr(self, "_tv_whisper_changed", None)
        if callable(sync):
            sync()

    # -- asked ------------------------------------------------------------------

    def _whisper_model_key(self) -> str:
        key = str(self.settings.value(_w().MODEL_KEY, _w().DEFAULT_MODEL) or "")
        return key if _w().model_by_key(key) else _w().DEFAULT_MODEL

    def _whisper_make(self, path: str, kind: str = "local", key: Any = None,
                      title: str = "") -> None:
        """The window that asks how, then the run - the model downloaded
        first where it is not here, once the person said yes."""
        if self._whisper_run is not None or self._whisper_dl is not None:
            message_box.information(self, tr("whisper_title"), tr("whisper_busy"))
            return
        if not self._whisper_offered(path, kind, key):
            return
        if not self._whisper_ffmpeg():
            message_box.warning(self, tr("whisper_title"), tr("whisper_why_no_ffmpeg"))
            return
        present = downloaded()
        models = [(m, m.key in present) for m in _w().models()]
        from .whisper_dialog import WhisperDialog
        dlg = WhisperDialog(self, title or os.path.basename(path), models,
                            self._whisper_model_key(), current_language())
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        language, translate, model_key = dlg.choice()
        model = _w().model_by_key(model_key)
        if model is None:
            return
        if model.key != self._whisper_model_key():
            self.settings.setValue(_w().MODEL_KEY, model.key)
        go = partial(self._whisper_start, path, kind, key, title, model, language, translate)
        if model.key in present:
            go()
        else:
            self._whisper_get_model(model, then=go)

    # -- the model's download ---------------------------------------------------

    def _whisper_get_model(self, model: whisper.Model, then: Any = None,
                           done: Any = None, ask: Any = None) -> None:
        """*model* downloaded once the person said yes to its size - never
        while offline mode is on; *then* runs once it is here, *done(ok)*
        either way. *ask(title, text, yes, no)*: the question asked
        another way than in a box (TV mode's, the phone's)."""
        from ..core import offline
        if self._whisper_dl is not None:
            message_box.information(self, tr("whisper_title"), tr("whisper_busy"))
            return
        if offline.on():
            message_box.warning(self, tr("whisper_title"), tr("whisper_why_offline"))
            return
        name = tr(model.words)
        words = (tr("whisper_download_title"),
                 tr("whisper_download_ask", name=name, size=size_words(model.size)),
                 tr("dl_download"), tr("common_cancel"))
        if callable(ask):
            if not ask(*words):
                return
        elif not message_box.confirm(self, words[0], words[1], yes=words[2], no=words[3]):
            return
        stop = threading.Event()
        hub = hub_of(self)
        token = hub.start(tr("whisper_downloading", name=name), key="whisper-model",
                          kind="download", mine=True, cancel=lambda: (stop.set(), True)[1],
                          cancel_text=tr("dl_cancel"), done=0.0, total=float(model.size),
                          timeout_ms=_JOB_TIMEOUT_MS)
        self._whisper_dl = {"model": model.key, "stop": stop, "token": token}
        last = [0.0]

        def progress(got: int, total: int) -> None:
            now = time.monotonic()
            if now - last[0] >= _SAY_EVERY_S or got >= total:
                last[0] = now
                on_gui_thread(self._whisper_dl_progress, token, got, total, name)

        def work() -> None:
            try:
                _w().download_model(model, progress=progress, cancelled=stop.is_set)
            except _w().WhisperError as e:
                on_gui_thread(self._whisper_dl_over, token, model, e.code, then, done)
                return
            except Exception:
                log.warning("whisper: the model's download failed", exc_info=True)
                on_gui_thread(self._whisper_dl_over, token, model, "download", then, done)
                return
            on_gui_thread(self._whisper_dl_over, token, model, "", then, done)

        threading.Thread(target=work, name="whisper-model", daemon=True).start()

    def _whisper_dl_progress(self, token: int, got: int, total: int, name: str) -> None:
        text = (tr("whisper_downloading", name=name) + " · "
                + tr("dl_of", done=size_words(got), total=size_words(total)))
        hub_of(self).update(token, text, done=float(got), total=float(total))

    def _whisper_dl_over(self, token: int, model: whisper.Model, code: str,
                         then: Any, done: Any) -> None:
        self._whisper_dl = None
        hub = hub_of(self)
        name = tr(model.words)
        if not code:
            hub.update(token, tr("whisper_downloading", name=name))
            hub.finish(token)
        elif code == "cancelled":
            hub.cancel(token)
        else:
            log.warning("whisper: the %s model was not downloaded (%s)", model.key, code)
            hub.fail(token, tr("whisper_download_failed", name=name, why=why_text(code)))
        if callable(done):
            done(not code)
        if not code and callable(then):
            then()

    # -- the run ----------------------------------------------------------------

    def _whisper_start(self, path: str, kind: str, key: Any, title: str,
                       model: whisper.Model, language: str, translate: bool) -> None:
        if self._whisper_run is not None:
            return
        program, ffmpeg = self._whisper_program(), self._whisper_ffmpeg()
        if not program or not ffmpeg:
            message_box.warning(self, tr("whisper_title"),
                                why_text("no_program" if not program else "no_ffmpeg"))
            return
        if privacy.private() or privacy.playback_private(kind, key if key is not None else path):
            return
        shown = title or os.path.basename(path)
        hub = hub_of(self)
        token = hub.start(tr("whisper_job", title=shown), key="whisper", kind="work",
                          mine=True, cancel=self._whisper_cancel, cancel_text=tr("dl_cancel"),
                          timeout_ms=_JOB_TIMEOUT_MS)
        last = [0.0]

        def progress(stage: str, percent: int | None, left: float | None) -> None:
            now = time.monotonic()
            if stage == _w().WORDS and now - last[0] < _SAY_EVERY_S:
                return
            last[0] = now
            on_gui_thread(self._whisper_progress, token, shown, stage, percent, left)

        run = _w().Run(video=path, program=program, ffmpeg=ffmpeg, model=model,
                          language=language, translate=translate,
                          work_base=str(default_image_cache_dir("whisper-work")),
                          fallback=str(default_image_cache_dir("subtitles")),
                          progress=progress)
        self._whisper_run, self._whisper_token = run, token
        self._whisper_pct = None
        self._whisper_tv_sync()
        log.info("whisper: making subtitles (%s model, %s%s)", model.key, language,
                 ", into English" if translate else "")

        def work() -> None:
            try:
                result = run.start()
            except _w().WhisperError as e:
                on_gui_thread(self._whisper_over, run, token, shown, path, None, e.code)
                return
            except Exception:
                log.warning("whisper: the run failed", exc_info=True)
                on_gui_thread(self._whisper_over, run, token, shown, path, None, "other")
                return
            on_gui_thread(self._whisper_over, run, token, shown, path, result, "")

        self._whisper_thread = threading.Thread(target=work, name="whisper", daemon=True)
        self._whisper_thread.start()

    def _whisper_progress(self, token: int, shown: str, stage: str, percent: int | None,
                          left: float | None) -> None:
        text = tr("whisper_job", title=shown)
        if stage == _w().CHECK:
            text += " · " + tr("whisper_step_model")
        elif stage == _w().SOUND:
            text += " · " + tr("whisper_step_sound")
        else:
            if percent is not None:
                text += " · " + tr("opt_percent", n=percent)
            if left is not None:
                text += " · " + left_text(left)
        hub_of(self).update(token, text, done=None if percent is None else float(percent),
                            total=None if percent is None else 100.0)
        if token == self._whisper_token and stage == _w().WORDS and percent is not None:
            if percent != self._whisper_pct:
                self._whisper_pct = percent
                self._whisper_tv_sync()

    def _whisper_cancel(self) -> bool:
        run = self._whisper_run
        if run is not None:
            run.cancel()
        return True

    def _whisper_over(self, run: whisper.Run, token: int, shown: str, path: str,
                      result: whisper.Result | None, code: str) -> None:
        if self._whisper_run is run:
            self._whisper_run, self._whisper_token, self._whisper_thread = None, 0, None
            self._whisper_pct = None
            self._whisper_tv_sync()
        hub = hub_of(self)
        if result is None:
            if code == "cancelled" or run.cancelled():
                hub.cancel(token)
                return
            log.warning("whisper: no subtitles made (%s)", code)
            hub.fail(token, tr("whisper_failed", title=shown, why=why_text(code)))
            return
        hub.update(token, tr("whisper_job", title=shown))
        hub.finish(token)
        log.info("whisper: subtitles made (%s)", result.language)
        player = getattr(self, "player", None)
        if player is not None and local_path(getattr(player, "current_url", None)) == path:
            player.add_subtitle(result.path, tr("whisper_track"), result.language)
        if result.beside:
            hub.note(tr("whisper_done", name=os.path.basename(result.path)))
        else:
            folder = os.path.dirname(result.path)
            from ..core.xdg import open_folder
            hub.post(tr("whisper_done_cache", folder=folder), level="info",
                     action=partial(open_folder, folder), action_label=tr("btn_open_folder"))

    def _whisper_private_on(self) -> None:
        """Private viewing turned on: a run stops (said in a note)."""
        if self._whisper_run is not None:
            self._whisper_run.cancel()
            hub_of(self).note(tr("whisper_private_stopped"))

    def _whisper_shutdown(self) -> None:
        """The window closes: a run's programs end now, and what it left in
        its work folder (the sound read out) goes."""
        run, thread = self._whisper_run, self._whisper_thread
        if self._whisper_dl is not None:
            self._whisper_dl["stop"].set()
        if run is None:
            return
        run.cancel()
        if thread is not None:
            thread.join(2.0)
        _w().sweep_work(str(default_image_cache_dir("whisper-work")))

    # -- Settings > Picture and sound -------------------------------------------

    def _whisper_card(self, page, dlg) -> Any:
        """The "Subtitles from the sound" section: the model to use (its
        combo, which the page's commit stores), each model downloaded or
        not with Remove or Download, and why it is not offered when it is
        not. Returns the combo."""
        c = page.card(tr("whisper_card"), section=1)
        program = self._whisper_program()
        offered = _w().models()
        if program is None:
            c.note(tr("whisper_no_program"))
        model_box = self._combo([(m.key, tr(m.words)) for m in offered], self._whisper_model_key())
        model_box.setAccessibleName(tr("whisper_model"))
        c.row(tr("whisper_model"), model_box, tr("whisper_card_hint"),
              search="whisper speech transcribe transcription subtitles sound translate")
        card = _WhisperCard(self, dlg, usable=program is not None)
        for m in offered:
            state = QLabel("")
            state.setObjectName("SettingsHint")
            button = QPushButton("")
            holder = QWidget()
            h = QHBoxLayout(holder)
            h.setContentsMargins(0, 0, 0, 0)
            h.addWidget(state)
            h.addWidget(button)
            c.row(tr(m.words), holder, search="whisper model")
            card.add(m, state, button)
        card.refresh()
        return model_box


class _WhisperCard(QObject):
    """The models' rows on the Settings page: each one's state and its
    button (Download, Remove). Lives as long as the dialog."""

    def __init__(self, win, dlg, usable: bool = True) -> None:
        super().__init__(dlg)
        self.win, self.usable = win, usable
        self.rows: list[tuple[whisper.Model, QLabel, QPushButton]] = []

    def add(self, model: whisper.Model, state: QLabel, button: QPushButton) -> None:
        self.rows.append((model, state, button))
        button.clicked.connect(partial(self.act, model))

    def refresh(self, *_a) -> None:
        here = downloaded()
        busy = self.win._whisper_dl
        running = self.win._whisper_run is not None
        for model, state, button in self.rows:
            if sip.isdeleted(state) or sip.isdeleted(button):
                continue
            name = tr(model.words)
            if busy is not None and busy.get("model") == model.key:
                state.setText(tr("subs_downloading"))
                button.setText(tr("btn_remove"))
                button.setEnabled(False)
            elif model.key in here:
                state.setText(tr("whisper_model_on", size=size_words(here[model.key])))
                button.setText(tr("btn_remove"))
                button.setEnabled(not running)
            else:
                state.setText(tr("whisper_model_off", size=size_words(model.size)))
                button.setText(tr("dl_download"))
                button.setEnabled(busy is None and self.usable)
            button.setAccessibleName(f"{button.text()} - {name}")

    def act(self, model: whisper.Model) -> None:
        if model.key in downloaded():
            name = tr(model.words)
            if message_box.confirm(self.win, tr("whisper_remove_title"),
                                   tr("whisper_remove_ask", name=name),
                                   yes=tr("btn_remove"), no=tr("common_cancel"),
                                   danger=True, default_yes=False):
                _w().remove_model(model)
            self.refresh()
            return
        self.win._whisper_get_model(model, done=self.refresh)
        self.refresh()
