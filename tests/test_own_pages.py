"""Settings > Nerd > Player settings and Scripts, and the window's side of
the scripts, without the window."""
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("PyQt6.QtWidgets")
from PyQt6.QtCore import QEvent, QSettings, Qt  # noqa: E402
from PyQt6.QtWidgets import QApplication, QLineEdit, QListWidget, QMenu, QPlainTextEdit, QPushButton, QTreeWidget, QWidget  # noqa: E402

from dopeiptv import i18n  # noqa: E402
from dopeiptv.core import privacy  # noqa: E402
from dopeiptv.core.own_script import COMMANDS, VALUES, Term  # noqa: E402
from dopeiptv.ui import message_box, own_pages  # noqa: E402
from dopeiptv.ui.own_scripts import Scripts  # noqa: E402
from dopeiptv.ui.settings_ui import SettingsPage  # noqa: E402

app = QApplication.instance() or QApplication([])
ON, OFF = Qt.CheckState.Checked, Qt.CheckState.Unchecked


class Window(QWidget):
    """What the pages and the scripts ask of the window."""

    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.done, self.applied = [], 0
        self.player = SimpleNamespace(
            vol=SimpleNamespace(value=lambda: 40, maximum=lambda: 100, setValue=lambda n: self.done.append(("volume", n))),
            video=SimpleNamespace(mpv={"dope-fault": 2, "paused-for-cache": True, "time-pos": 61.7, "duration": 100}),
            extra_options=[], current_url="x", isVisible=lambda: True, _muted=False,
            show_number_entry=lambda text, ms: self.done.append(("show", text)),
            toggle_mute=lambda: self.done.append(("mute",)),
            _pick_track=lambda prop, id: self.done.append((prop, id)),
            _start_sleep_timer=lambda n: self.done.append(("sleep", n)))
        self.rec = SimpleNamespace(jobs=[], cancel=lambda id: self.done.append(("cancel", id)))
        self._last_playback = {"kind": "live", "title": "Kanal 1", "item": {"name": "Kanal 1"}}
        self._prev_live_item = {"name": "x"}
        self._scripts = Scripts(self)

    def scripts(self):
        return self._scripts

    def _scripts_apply(self):
        self.applied += 1
        self._scripts.load()

    def shortcut_keys(self):
        return {"pause": "Space", "x": "F7"}

    def _typing(self):
        return False

    def _events_what(self, title, item, kind, catchup):
        return {"kind": kind, "title": title, "channel": title, "programme": "Nyheter", "source": "Prov"}

    def _tv_tracks(self, kind):
        return [{"id": 3, "lang": "eng"}, {"id": 5, "lang": "sv", "title": "Syntolkat"}]

    def _tv_track_name(self, track):
        return track.get("title", "")

    def __getattr__(self, name):
        if name.startswith("_") and name.strip("_") in {
                "remote_media", "play_channel_named", "play_channel_number", "play_channel_step", "last_channel", "start_channel_skip",
                "toggle_player_fullscreen", "record_now", "show_toast"}:
            return lambda *a: self.done.append((name, *a)) or True
        if name == "tv_command":
            return lambda *a: self.done.append((name, *a))
        if name == "_phone_rec_item":
            return lambda: {"stream_id": 1}
        if name == "_tv_rec_job":
            return lambda: None
        raise AttributeError(name)


@pytest.fixture
def window(tmp_path):
    was = i18n.current_language()
    i18n.set_language("sv")
    settings = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    settings.setValue("nerd_enabled", "true")
    w = Window(settings)
    yield w
    w._scripts.close()
    w.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    i18n.set_language(was)


def spin(what, seconds=5.0):
    end = time.monotonic() + seconds
    while not what() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.002)
    return what()


def made(window, which):
    commits, pages = {}, []

    def page(key, title, about, icon, tint):
        pages.append(SettingsPage(key, title, about))
        return pages[-1]
    own_pages.add(window, page, "#fff", commits)
    pg = pages[which]
    pg._builder()                       # as the shell does the first time it is shown
    return pg, commits[pg.key]


def named(page, kind, name):
    return next(w for w in page.findChildren(kind) if w.accessibleName() == name)


def button(page, text):
    return next(b for b in page.findChildren(QPushButton) if b.text() == text)


def status(page, words):
    from PyQt6.QtWidgets import QLabel
    return spin(lambda: any(words in label.text() for label in page.findChildren(QLabel)))


def test_the_settings_page(window):
    page, commit = made(window, 0)
    edit = named(page, QPlainTextEdit, "Dina inställningar")
    stored = []
    put = lambda key, value: (stored.append(value), window.settings.setValue(key, value), changed.add(key))
    changed = set()
    commit(put, changed, False)
    assert stored == []                                 # untouched: nothing stored
    edit.setPlainText("txt-size = 2")
    assert status(page, 'Rad 1: Det finns ingen inställning som heter "txt-size". Menade du "text-size"?')
    edit.setPlainText("text-size = 2")
    assert status(page, "Allt stämmer")
    commit(put, changed, False)
    assert stored == ["text-size = 2"] and window.applied == 1

    table = page.findChild(QTreeWidget)
    shown = lambda: [table.topLevelItem(i).text(0) for i in range(table.topLevelItemCount()) if not table.topLevelItem(i).isHidden()]
    field = next(e for e in page.findChildren(QLineEdit))
    field.setText("undertext storlek")
    assert shown() == ["text-size"]
    field.setText("deinter")
    table.setCurrentItem(next(table.topLevelItem(i) for i in range(table.topLevelItemCount()) if table.topLevelItem(i).text(0) == "deinterlace"))
    button(page, "Lägg till i texten").click()
    assert edit.toPlainText() == "text-size = 2\ndeinterlace = always"

    named(page, QPlainTextEdit, "mpv-val att översätta").setPlainText("sub-delay=1\nglsl-shaders=x")
    button(page, "Översätt").click()
    assert edit.toPlainText().startswith("# Från mpv\ntext-delay = 1\n\ntext-size = 2")
    assert status(page, "glsl-shaders: ")


def test_the_scripts_page(window, monkeypatch):
    page, commit = made(window, 1)
    listed, edit = page.findChild(QListWidget), named(page, QPlainTextEdit, "Skriptet")
    asked, answer = [], [False]
    monkeypatch.setattr(message_box, "confirm", lambda _p, title, text, **k: (asked.append(text), answer[0])[1])
    monkeypatch.setattr(message_box, "information", lambda _p, title, text: asked.append(text))
    menu = next(b.menu() for b in page.findChildren(QPushButton) if b.menu() is not None)
    assert isinstance(menu, QMenu) and len([a for a in menu.actions() if a.text()]) == 9
    menu.actions()[0].trigger()
    assert listed.count() == 1 and listed.item(0).checkState() == OFF
    edit.setPlainText('när kanalen byts gör visa "hej"')
    assert status(page, "Det kan: visa text")
    listed.item(0).setCheckState(ON)                    # seen, and answered no
    assert "visa text" in asked[-1] and listed.item(0).checkState() == OFF
    answer[0] = True
    listed.item(0).setCheckState(ON)
    script = window.scripts().store.all()[0]
    assert window.scripts().store.is_on(script) and script.id in window.scripts().engine
    window.scripts().happened("channel")
    assert spin(lambda: ("show", "hej") in window.done)

    # The same abilities: stays on without a question. More: asked again.
    count = len(asked)
    edit.setPlainText('när kanalen byts gör visa "hopp"')
    button(page, "Spara").setEnabled(True)
    button(page, "Spara").click()
    assert len(asked) == count and listed.item(0).checkState() == ON
    answer[0] = False
    edit.setPlainText('när kanalen byts gör stoppa')
    button(page, "Spara").setEnabled(True)
    button(page, "Spara").click()
    assert len(asked) == count + 1 and listed.item(0).checkState() == OFF
    assert script.id not in window.scripts().engine

    # A faulty one can be kept, never turned on.
    edit.setPlainText("när kanalen byts\n visa hej")
    assert status(page, 'Rad 2, tecken 7: Jag vet inte vad "hej" är')
    listed.item(0).setCheckState(ON)
    assert "Rätta det först" in asked[-1] and listed.item(0).checkState() == OFF

    # Tried without being on, and what is unsaved is kept as Settings closes.
    edit.setPlainText("när kanalen byts gör logga 1 + 2")
    assert status(page, "Skriptet går att köra")
    button(page, "Prova nu").click()
    assert spin(lambda: "3" in named(page, QPlainTextEdit, "Logg").toPlainText())
    commit(None, set(), True)
    assert window.scripts().store.all()[0].code == "när kanalen byts gör logga 1 + 2"


def test_every_command_and_value_has_its_doing(window):
    """The language says it can: the window does it, with nothing left over."""
    scripts = window.scripts()
    scripts.started("1", "Kanal 1", "live")
    here = {"show", "log", "wait", "let", "done"}
    for phrase in COMMANDS:
        assert phrase.id in here or hasattr(scripts, f"_do_{phrase.id}"), phrase
    for name in VALUES.keys() - {"clock", "hour", "minute", "weekday"}:
        scripts.value(name)
    assert scripts.value("fault") == Term("server") and scripts.value("kind") == Term("live")
    assert scripts.value("channel") == "Kanal 1" and scripts.value("position") == 61.0
    assert scripts.do("audio", ("svenska",)) is not None and scripts.do("audio", ("swe",)) is None
    assert scripts.do("text", ("tolk",)) is None and scripts.do("text", ("",)) is None
    assert window.done[-3:] == [("aid", 5), ("sid", 5), ("sid", "no")]
    assert scripts.do("record", (30.0,)) is None and window.done[-1] == ("_record_now", {"stream_id": 1}, 30)
    assert "720" in scripts.do("record", (5000.0,))
    assert scripts.do("volume", (900.0,)) is None and window.done[-1] == ("volume", 100)
    assert "inget tal" in scripts.do("volume", ("högt",))
    window._profile_locked = lambda: True
    assert "Vem som tittar" in scripts.do("step", (1,))


def test_private_viewing_is_kept_from_scripts(window, monkeypatch):
    scripts = window.scripts()
    scripts.started("1", "Kanal 1", "live")
    monkeypatch.setattr(privacy, "playing_private", lambda: True)
    assert [scripts.value(v) for v in ("channel", "programme", "title", "source")] == [""] * 4


def test_reconnects_weak_streams_keys_and_menu_items(window):
    scripts, store = window.scripts(), window.scripts().store
    one = store.add("Ett", 'när kanalen byts gör logga "byte"\nnär strömmen blir svag gör logga felet\nnär strömmen är tillbaka gör logga "bra"\n'
                           'när tangenten "F7" trycks gör pausa\nnär tangenten "Ctrl+Alt+J" trycks gör logga "J"\nnär menyvalet "Mitt" väljs gör logga "meny"')
    store.turn(one.id, True)
    scripts.load()
    said = lambda: [text for _at, _name, level, text in scripts.log if level == "log"]
    assert any("F7 används redan av appen" in line[3] for line in scripts.log) and len(scripts._keys) == 1
    scripts.started("1", "Kanal 1", "live")
    scripts.started("1", "Kanal 1", "live")             # a reconnect
    assert spin(lambda: said() == ["byte"])
    scripts._look_at_stream()
    assert not scripts._weak                            # once is no trouble
    scripts._look_at_stream()
    assert spin(lambda: said()[-1] == "servern")
    window.player.video.mpv["paused-for-cache"] = False
    scripts._look_at_stream(), scripts._look_at_stream()
    assert spin(lambda: said()[-1] == "bra")
    label, action, group = window.player.extra_options[0]
    assert label() == "Mitt" and group == "technical"
    action()
    assert spin(lambda: said()[-1] == "meny")
    store.turn(one.id, False)
    scripts.load()
    assert window.player.extra_options == [] and scripts._keys == [] and not scripts._look.isActive()


def test_the_apps_own_key_wins_when_the_shortcuts_change(window):
    from PyQt6.QtGui import QKeySequence, QShortcut

    from dopeiptv.ui.mw_scripts import _ScriptsMixin
    from dopeiptv.ui.mw_shortcuts import _ShortcutsMixin
    keys = {"pause": "Space"}

    class App(_ScriptsMixin, _ShortcutsMixin):
        SHORTCUT_ACTIONS = [("pause", "Space", "")]
        _scripts = window.scripts()
        _shortcuts = {"pause": QShortcut(QKeySequence("Space"), window)}
        shortcut_keys = staticmethod(lambda: dict(keys))
        _shortcut_tips = staticmethod(lambda _keys: None)
    window.shortcut_keys = App.shortcut_keys
    scripts, app_ = window.scripts(), App()
    one = scripts.store.add("Ett", 'när tangenten "F9" trycks gör pausa')
    scripts.store.turn(one.id, True)
    scripts.load()
    assert [k.key().toString() for k in scripts._keys] == ["F9"]
    keys["pause"] = "F9"
    app_.apply_shortcuts()
    assert scripts._keys == [] and any("F9 används redan av appen" in line[3] for line in scripts.log)
    keys["pause"] = "Space"
    app_.apply_shortcuts()
    assert [k.key().toString() for k in scripts._keys] == ["F9"]


def test_a_window_of_its_own_gets_its_settings_and_no_script(window):
    import json

    from dopeiptv.core import window_handoff
    from dopeiptv.ui.mw_scripts import _ScriptsMixin
    window.playlist_store = SimpleNamespace(active=lambda: {"name": "Prov"})
    window.channel_display_name = lambda it: "Mitt namn"
    window._own_playing = lambda *a: _ScriptsMixin._own_playing(window, *a)
    settings_for = lambda *a: _ScriptsMixin._own_settings_for(window, *a)
    window.settings.setValue("own_settings", "zoom = 1.1\n[källa: Prov]\ngamma = 5\n[kanal: Mitt namn]\nspeed = 1.5\n[kanal: Annan]\nspeed = 2")
    window.scripts().store.add("Hemligt", "när kanalen byts gör pausa")
    it = {"name": "Kanal 1"}
    assert settings_for("http://x.invalid/1", "Kanal 1", "live", it, False) == "zoom = 1.1\ngamma = 5\nspeed = 1.5"
    assert settings_for("http://x.invalid/1", "Kanal 1", "live", None, True) == "zoom = 1.1"
    data = window_handoff.packet("http://x.invalid/1", "T", window.settings, own="zoom = 1.1")
    assert json.loads(data)["own"] == "zoom = 1.1"
    assert not any(key.startswith("own_") for key in json.loads(data)["settings"]) and "Hemligt" not in data.decode()
    window.settings.setValue("nerd_enabled", "false")
    assert settings_for("http://x.invalid/1", "Kanal 1", "live", it, False) == ""


def test_nothing_runs_while_nerd_is_off(window):
    scripts, store = window.scripts(), window.scripts().store
    one = store.add("Ett", "varje 10 sekunder gör pausa")
    store.turn(one.id, True)
    scripts.load()
    assert one.id in scripts.engine and scripts._timer.isActive()
    window.settings.setValue("nerd_enabled", "false")
    scripts.load()
    assert one.id not in scripts.engine and not scripts._timer.isActive()
