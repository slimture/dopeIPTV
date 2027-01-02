"""The welcome's Bring step (ui/welcome.py, ui/mw_onboarding.py): a person who
uses dopeIPTV on another computer brings their settings over by sync code or
from a backup. Sync is faked at its seam (core/sync.Remote, kept in memory);
everything else - the code, the round trip, the merge, the window's stores -
runs as it does in the app. Nothing here reaches the network."""
from __future__ import annotations

import json
import logging
import tempfile
import time

import pytest
from PyQt6.QtCore import QSettings

from dopeiptv.core import backup, build_check, sync
from dopeiptv.core.log import log
from dopeiptv.core.stores import FavoriteStore, PlaylistStore
from dopeiptv.i18n import tr

QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tempfile.mkdtemp())

PROVIDER = {"name": "Home IPTV", "kind": "xtream", "server": "http://iptv.example:8080",
            "username": "anna", "password": "pw", "epg_url": "", "refresh": "never"}


_APP: list = []


@pytest.fixture
def qapp():
    from PyQt6.QtWidgets import QApplication
    if not _APP:
        # Kept: a QApplication let go between tests takes Qt down with the
        # windows the tests before left (a crash at a test's end, now and then).
        _APP.append(QApplication.instance() or QApplication([]))
    return _APP[0]


class Site:
    """dopeiptv.org's /sync/ in memory, behind core/sync.Remote's methods."""

    def __init__(self):
        self.slots: dict[str, tuple[int, bytes]] = {}
        self.calls = 0
        self.fail = ""
        site = self

        class FakeRemote:
            def __init__(self, slot, endpoint=None, timeout=20.0, auth=""):
                self.slot = slot

            @classmethod
            def of(cls, raw, endpoint=None, timeout=20.0):
                return cls(sync.derive(raw)[0], endpoint, timeout, auth=sync.auth_of(raw))

            def _ask(self):
                site.calls += 1
                if site.fail:
                    raise sync.SyncError(site.fail)

            def get(self):
                self._ask()
                return site.slots.get(self.slot)

            def put(self, version_seen, blob):
                self._ask()
                version = site.slots.get(self.slot, (0, b""))[0]
                if version_seen != version:
                    return False, site.slots.get(self.slot)
                site.slots[self.slot] = (version + 1, blob)
                return True, version + 1

            def delete(self):
                self._ask()
                site.slots.pop(self.slot, None)
                return True

        self.Remote = FakeRemote


@pytest.fixture
def site(monkeypatch):
    s = Site()
    monkeypatch.setattr(sync, "Remote", s.Remote)
    return s


def _other_computer(tmp_path, site, with_source: bool, now: int | None = None) -> tuple[str, str]:
    """A computer that syncs already: its code, and its source's id ("" for
    none). With a source it syncs sources too (turned on there). *now*: when
    it last synced (a while ago, for a copy left old)."""
    st = QSettings(str(tmp_path / "other.ini"), QSettings.Format.IniFormat)
    rs = QSettings(str(tmp_path / "other-r.ini"), QSettings.Format.IniFormat)
    store = PlaylistStore(st)
    pid = ""
    if with_source:
        pid = store.add(dict(PROVIDER))["id"]
        FavoriteStore(st, f"favorites_{pid}").add("all", {"stream_id": 5, "name": "Five"})
    st.setValue("theme", "nord")
    cats = sync.CATEGORIES if with_source else sync.DEFAULT_CATS
    ctx = sync.Context(st, rs, store)
    code = sync.new_code()
    slot, key = sync.derive(sync.parse_code(code))
    sync.round_trip(site.Remote(slot), key, sync.empty_doc(), sync.collect(ctx, cats), cats, now=now)
    site.calls = 0
    return code, pid


def _window(tmp_path):
    from types import SimpleNamespace

    from PyQt6.QtWidgets import QMainWindow, QWidget

    from dopeiptv.providers.client import OfflineClient
    from dopeiptv.ui.mw_onboarding import _OnboardingMixin
    from dopeiptv.ui.mw_sync import _SyncMixin

    class Win(_OnboardingMixin, _SyncMixin, QMainWindow):
        def __init__(self):
            super().__init__()
            self.setCentralWidget(QWidget())
            self.resize(1100, 700)
            self.settings = QSettings(str(tmp_path / "here.ini"), QSettings.Format.IniFormat)
            self._resume_settings = QSettings(str(tmp_path / "here-r.ini"),
                                              QSettings.Format.IniFormat)
            self.playlist_store = PlaylistStore(self.settings)
            self._sync_state_file = tmp_path / "here-sync.json"
            self._welcome = None
            self._player_fs = False
            self.client = OfflineClient()
            self.trakt = SimpleNamespace(is_connected=lambda: False)
            self.switched: list[str] = []
            self.picked = 0
            self.closed = 0
            self._init_sync()

        def switch_playlist(self, pid, then=None):
            self.switched.append(pid)

        def _maybe_pick_profile_at_start(self):
            self.picked += 1

        def _set_status(self, text):
            pass

        def start_demo(self):
            pass

        def _show_toast(self, text, ms=0):
            pass

        def _apply_theme_now(self):
            pass

        def close(self):
            self.closed += 1
            return True

    w = Win()
    w.show()
    w.show_welcome()
    return w, w._welcome


def _settle(w, secs=10.0):
    from PyQt6.QtWidgets import QApplication
    end = time.monotonic() + secs
    while time.monotonic() < end:
        QApplication.processEvents()
        if not w._wsync_pending and not w._sync_busy:
            w._sync_pool.waitForDone(2000)
            QApplication.processEvents()
            return True
        time.sleep(0.01)
    return False


def _ask(ov, code):
    ov._open_bring()
    ov._b_code.setText(code)
    ov._ask_sync()


def test_the_link_shows_and_opens_the_step(qapp, tmp_path, site):
    from dopeiptv.ui.welcome import PAGE_BRING, PAGE_WELCOME
    w, ov = _window(tmp_path)
    first = ov._stack.widget(PAGE_WELCOME)
    assert ov._w_bring.isVisibleTo(first) and ov._w_bring.plain() == tr("onb_bring_offer")
    # A long translation wraps, never cut off: narrower, more lines.
    assert ov._w_bring.hasHeightForWidth()
    assert ov._w_bring.heightForWidth(60) > ov._w_bring.heightForWidth(2000)
    ov._w_bring.clicked.emit()
    assert ov._stack.currentIndex() == PAGE_BRING
    step = ov._stack.widget(PAGE_BRING)
    for widget in (ov._b_code, ov._b_go, ov._b_restore, ov._b_back):
        assert widget.isVisibleTo(step) and widget.isEnabled()
    assert not ov._b_quit.isVisibleTo(step) and not ov._b_err.isVisibleTo(step)
    ov._b_back.click()
    assert ov._stack.currentIndex() == PAGE_WELCOME
    assert site.calls == 0 and not w._sync_on()


def test_a_good_code_with_sources_closes_the_welcome_and_loads_them(qapp, tmp_path, site):
    code, pid = _other_computer(tmp_path, site, with_source=True)
    seen: list[str] = []

    class Catch(logging.Handler):
        def emit(self, record):
            seen.append(record.getMessage())

    catch = Catch(logging.DEBUG)
    log.addHandler(catch)
    old_level = log.level
    log.setLevel(logging.DEBUG)
    try:
        w, ov = _window(tmp_path)
        _ask(ov, code.lower())
        assert ov._b_busy and ov._b_wait.isVisibleTo(ov._stack.currentWidget())
        assert not ov._b_go.isEnabled()
        assert _settle(w)
    finally:
        log.removeHandler(catch)
        log.setLevel(old_level)
    assert not ov.isVisible()                                 # the welcome went
    assert w.switched == [pid] and w.playlist_store.active_id == pid
    assert w.picked == 1                                      # "Who's watching?" as at start
    assert w.settings.value("theme") == "nord"
    favs = FavoriteStore(w.settings, f"favorites_{pid}").items()
    assert [f["stream_id"] for f in favs] == [5]
    # Sources follow the other computer, as with their switch on in Settings;
    # sync stays on with the code, which is never logged nor left in the field.
    assert "sources" in sync.chosen(w.settings) and w._sync_on()
    assert ov._b_code.text() == ""
    raw = code.replace("-", "")
    assert not any(code in m or raw in m.replace("-", "") for m in seen)


def test_a_good_code_without_sources_goes_to_connect_with_the_note(qapp, tmp_path, site):
    from dopeiptv.ui.welcome import PAGE_CONNECT
    code, _pid = _other_computer(tmp_path, site, with_source=False)
    w, ov = _window(tmp_path)
    _ask(ov, code)
    assert _settle(w)
    assert ov.isVisible() and ov._stack.currentIndex() == PAGE_CONNECT
    page = ov._stack.widget(PAGE_CONNECT)
    assert ov._c_note.isVisibleTo(page)
    note = ov._c_note.text()
    assert note.startswith(tr("onb_sync_no_sources", what=tr("tab_playlists"), where=tr("sync_nav")))
    # How old what came is, said with it.
    from dopeiptv.ui.qt_i18n import format_when
    assert w._sync_joined_saved and note.endswith(
        tr("sync_joined_saved", when=format_when(w._sync_joined_saved, "d MMM yyyy HH:mm")))
    # The profiles that came asked about as at start ("Who's watching?" - the
    # window shows it only with more than one, over the guide held meanwhile:
    # tests/test_welcome_review.py).
    assert w.switched == [] and w.picked == 1
    assert w.settings.value("theme") == "nord" and w._sync_on()
    # Nothing to follow: this computer's switches stay as they were.
    assert sync.chosen(w.settings) == (*sync.DEFAULT_CATS, sync.FOLLOWS)
    # The connect form shows Xtream's own rows only.
    assert not ov._mac.isVisibleTo(page) and not ov._signin.isVisibleTo(page)
    ov.reset()
    assert not ov._c_note.isVisibleTo(page)


def test_the_short_code_the_other_computer_shows_brings_it_over_too(qapp, tmp_path, site, monkeypatch):
    """Add another computer's ten characters in place of the long code: its
    package taken from the site's /sync/pair/ (a stand-in on 127.0.0.1),
    then the join as the long code's - the sources load, the guide goes."""
    from dopeiptv.core import sync_pair
    from tests.test_sync_pair import PairSite
    for var in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(var, raising=False)
    code, pid = _other_computer(tmp_path, site, with_source=True)
    pair = PairSite()
    try:
        made = sync_pair.offer(sync.parse_code(code), pair.url)
        w, ov = _window(tmp_path)
        w._sync_pair_endpoint = lambda: pair.url
        assert ov._b_sub.text() == tr("onb_bring_sub", page=tr("sync_title"), add=tr("sync_pair_row"))
        _ask(ov, made.code.lower())
        assert ov._b_busy
        assert _settle(w, 20)
        assert not ov.isVisible() and w.switched == [pid]
        assert w.settings.value(sync.K_CODE) == code and w._sync_on()
        assert ov._b_code.text() == ""
        # Taken once: nothing is kept there for anyone after.
        assert pair.pairs[made.slot][1] is None
    finally:
        pair.close()


def test_a_short_code_nobody_offers_is_said_and_sync_stays_off(qapp, tmp_path, site, monkeypatch):
    from dopeiptv.core import sync_pair
    from tests.test_sync_pair import PairSite
    for var in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(var, raising=False)
    pair = PairSite()
    try:
        w, ov = _window(tmp_path)
        w._sync_pair_endpoint = lambda: pair.url
        _ask(ov, sync_pair.new_code())
        assert _settle(w, 20)
        assert ov._b_err.text() == tr("sync_err_pair") and not w._sync_on()
        assert ov._b_code.hasFocus() or not ov.isActiveWindow()
    finally:
        pair.close()


def test_a_bad_code_nothing_there_and_no_network_are_said(qapp, tmp_path, site):
    from dopeiptv.ui.welcome import PAGE_BRING
    w, ov = _window(tmp_path)
    step = ov._stack.widget(PAGE_BRING)
    _ask(ov, "not a code")
    assert ov._b_err.isVisibleTo(step) and ov._b_err.text() == tr("sync_code_bad")
    assert not ov._b_busy and ov._b_go.isEnabled()
    assert site.calls == 0 and not w._sync_on()
    ov._b_code.textEdited.emit("x")                           # typing again clears it
    assert not ov._b_err.isVisibleTo(step)

    _ask(ov, sync.new_code())                                 # a code with nothing under it
    assert _settle(w)
    assert ov._b_err.text() == tr("onb_sync_err_none") and not w._sync_on()
    assert ov._stack.currentIndex() == PAGE_BRING

    site.fail = "net"
    _ask(ov, sync.new_code())
    assert _settle(w)
    assert ov._b_err.text() == tr("onb_sync_err_net")
    assert not w._sync_on() and not w._sync_state_file.exists()   # nothing left joined
    assert not ov._b_busy and ov._b_code.isEnabled()


def test_a_copy_a_month_old_is_asked_about_before_it_is_taken(qapp, tmp_path, site, monkeypatch):
    """The welcome's Bring step and Settings' join: a copy last saved more
    than a month ago - another computer may have a newer one - is asked
    about first, in plain words, No the default. No: nothing taken, sync
    left off, said why. Yes: joined as ever."""
    from dopeiptv.ui import message_box
    asked = []
    answer = {"yes": False}

    def confirm(parent, title, text, *, default_yes=True, **_k):
        asked.append((text, default_yes))
        return answer["yes"]
    monkeypatch.setattr(message_box, "confirm", confirm)
    code, pid = _other_computer(tmp_path, site, with_source=True, now=int(time.time()) - 45 * 86400)
    w, ov = _window(tmp_path)
    _ask(ov, code)
    assert _settle(w)
    assert asked == [(tr("sync_stale_ask", n=45), False)]
    assert not w._sync_on() and w.settings.value("theme") is None and w.switched == []
    assert ov._b_err.text() == tr("sync_err_stale") and not ov._b_busy
    assert w._sync_status_text()[1] == tr("sync_err_stale")
    # Settings' join, answered Yes: taken.
    answer["yes"] = True
    assert w._sync_join(code) and _settle(w)
    assert len(asked) == 2 and w._sync_on() and w._sync_status[0] == "ok"
    assert w.settings.value("theme") == "nord"
    assert w._sync_state is not None and not w._sync_state.fresh and not w._sync_stale_ok
    # Synced from then on: never asked again, the copy now this week's.
    assert w.sync_now(manual=True) and _settle(w) and len(asked) == 2
    w._sync_forget()
    w._sync_pool.waitForDone(2000)


def test_back_while_fetching_stops_the_sync(qapp, tmp_path, site):
    from dopeiptv.ui.welcome import PAGE_WELCOME
    code, _pid = _other_computer(tmp_path, site, with_source=True)
    w, ov = _window(tmp_path)
    _ask(ov, code)
    ov._b_back.click()
    assert ov._stack.currentIndex() == PAGE_WELCOME and not ov._b_busy
    assert not w._sync_on()
    _settle(w)
    assert w.switched == [] and w.playlist_store.playlists() == []


def _synced_already(tmp_path, site):
    """A window that syncs its settings - no source with them - and its
    guide: (window, guide, its code, its copy at the site)."""
    w, ov = _window(tmp_path)
    w.settings.setValue("theme", "dracula")
    own = w._sync_start_here()
    assert _settle(w) and w._sync_status[0] == "ok" and w._sync_state_file.exists()
    return w, ov, own, dict(site.slots)


def _as_it_was(w, own):
    """Its own code in use, its copy on disk, and its next round works."""
    slot = sync.derive(sync.parse_code(own))[0]
    assert w._sync_on() and w.settings.value(sync.K_CODE) == own
    assert w.settings.value(sync.K_LAST) and w._sync_timer.isActive()
    assert json.loads(w._sync_state_file.read_text())["slot"] == slot
    state = w._sync_state_now()
    assert state.slot == slot and not state.fresh and state.doc["c"]
    assert w.sync_now(manual=True) and _settle(w) and w._sync_status[0] == "ok"
    assert w.settings.value("theme") == "dracula"


@pytest.mark.parametrize("why", ["none", "net", "stale", "pair", "back", "back_pair", "closed"])
def test_a_new_code_that_does_not_work_leaves_the_one_in_use(qapp, tmp_path, site, monkeypatch, why):
    from dopeiptv.core import sync_pair
    from dopeiptv.ui import message_box
    monkeypatch.setattr(message_box, "confirm", lambda *a, **k: False)
    w, ov, own, slots = _synced_already(tmp_path, site)
    code = sync.new_code()
    if why == "stale":
        code, _pid = _other_computer(tmp_path, site, with_source=True,
                                     now=int(time.time()) - 45 * 86400)
    if why in ("pair", "back_pair"):
        def take(*_a, **_k):
            raise sync.SyncError("pair")
        monkeypatch.setattr(sync_pair, "take", take)
        code = sync_pair.new_code()
    site.fail = "net" if why in ("net", "back", "closed") else ""
    _ask(ov, code)
    assert w.settings.value(sync.K_CODE) == own             # while it is tried, too
    if why.startswith("back"):
        ov._b_back.click()
    elif why == "closed":
        w._wizard_closing()
        w._sync_on_close()
    assert _settle(w)
    if why in ("none", "net", "stale", "pair"):
        assert ov._b_err.text() == tr({"pair": "sync_err_pair", "stale": "sync_err_stale"}.get(
            why, f"onb_sync_err_{why}"))
    site.fail = ""
    assert _until_idle(w)
    _as_it_was(w, own)
    assert set(slots) <= set(site.slots)
    w._sync_forget()
    w._sync_pool.waitForDone(2000)


def _until_idle(w) -> bool:
    from PyQt6.QtWidgets import QApplication
    end = time.monotonic() + 10
    while w._sync_busy and time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.01)
    return not w._sync_busy


def test_a_new_code_that_works_takes_the_place_of_the_one_in_use(qapp, tmp_path, site):
    w, ov, own, _slots = _synced_already(tmp_path, site)
    code, pid = _other_computer(tmp_path, site, with_source=True)
    _ask(ov, code)
    assert w.settings.value(sync.K_CODE) == own
    assert _settle(w)
    assert w.settings.value(sync.K_CODE) == code and w._sync_trial is None
    assert w.switched == [pid] and w.settings.value("theme") == "nord"
    w._sync_pool.waitForDone(2000)
    slot = sync.derive(sync.parse_code(code))[0]
    assert json.loads(w._sync_state_file.read_text())["slot"] == slot
    w._sync_forget()
    w._sync_pool.waitForDone(2000)
    assert not w._sync_on() and not w._sync_state_file.exists()


def test_a_modified_build_is_refused(qapp, tmp_path, site):
    build_check.set_verdict(build_check.Verdict(build_check.MODIFIED, reason="files"))
    code, _pid = _other_computer(tmp_path, site, with_source=True)
    w, ov = _window(tmp_path)
    ov._open_bring()
    step = ov._stack.currentWidget()
    assert ov._b_err.isVisibleTo(step) and ov._b_err.text() == build_check.notice("sync")
    assert not ov._b_go.isEnabled() and not ov._b_code.isEnabled()
    assert ov._b_restore.isEnabled()                          # a backup is this computer's
    ov._b_code.setText(code)
    ov._ask_sync()
    w._wizard_sync(code)                                      # and asked anyway: refused
    assert ov._b_err.text() == build_check.notice("sync")
    assert site.calls == 0 and not w._sync_on()


def _backup_file(tmp_path) -> str:
    src = QSettings(str(tmp_path / "src.ini"), QSettings.Format.IniFormat)
    src.setValue("playlists", json.dumps([dict(PROVIDER, id="b1")]))
    src.setValue("theme", "nord")
    path = str(tmp_path / "backup.json")
    backup.write(path, backup.collect({"main": src}, "1.6.1"))
    return path


def test_the_backup_path_stages_and_offers_quit(qapp, tmp_path, site, monkeypatch):
    from dopeiptv.ui import dialogs, file_pick
    files = {"open": _backup_file(tmp_path)}
    monkeypatch.setattr(file_pick, "open_file", lambda *a, **k: files["open"])
    pending = tmp_path / "pending.json"
    monkeypatch.setattr(backup, "pending_path", lambda folder=None: str(pending))
    answer = {"choice": "replace"}
    shown = []

    def exec_(dlg):
        shown.append(dlg)
        (dlg.replace if answer["choice"] == "replace" else dlg.add).setChecked(True)
        return 1

    monkeypatch.setattr(dialogs.RestoreBackupDialog, "exec", exec_)
    w, ov = _window(tmp_path)
    ov._open_bring()
    step = ov._stack.currentWidget()

    # A file that is no backup: said, nothing staged.
    bad = tmp_path / "bad.json"
    bad.write_text('{"dopeiptv_backup": 1, "stores": {"main": {"the', encoding="utf-8")
    files["open"] = str(bad)
    ov._b_restore.click()
    assert ov._b_rerr.isVisibleTo(step) and ov._b_rerr.text() == tr("restore_invalid")
    assert not shown and not pending.exists()

    # Over everything: staged for the next start, Quit offered.
    files["open"] = str(tmp_path / "backup.json")
    ov._b_restore.click()
    assert shown and pending.exists()
    assert backup.read(str(pending)).stores["main"]["theme"] == "nord"
    assert ov._b_ready.isVisibleTo(step) and ov._b_ready.text() == tr("onb_restore_ready")
    assert ov._b_quit.isVisibleTo(step) and not ov._b_rerr.isVisibleTo(step)
    assert not ov._b_go.isEnabled()                       # a sync now would be replaced
    assert w.playlist_store.playlists() == []             # nothing changed until the start
    ov._b_quit.click()
    assert w.closed == 1 and w._resetting
    assert site.calls == 0


def test_an_encrypted_backup_asks_its_password_then_stages(qapp, tmp_path, site, monkeypatch):
    """A backup with a password: asked for (a wrong one says so, asks
    again), opened, then as any backup - shown, staged, Quit offered.
    Cancelled at the question: nothing said, nothing staged."""
    from dopeiptv.ui import backup_dialogs, dialogs, file_pick
    src = QSettings(str(tmp_path / "src.ini"), QSettings.Format.IniFormat)
    src.setValue("playlists", json.dumps([dict(PROVIDER, id="b1")]))
    src.setValue("theme", "nord")
    path = str(tmp_path / "locked.json")
    backup.write(path, backup.lock(backup.collect({"main": src}, "1.6.9"), "hemligt",
                                   backup.MIN_ROUNDS))
    monkeypatch.setattr(file_pick, "open_file", lambda *a, **k: path)
    pending = tmp_path / "pending.json"
    monkeypatch.setattr(backup, "pending_path", lambda folder=None: str(pending))
    answers = {"pw": ["fel", "hemligt"]}

    def unlock(dlg):
        for pw in answers["pw"]:
            if pw is None:
                dlg.reject()
                break
            dlg.field.setText(pw)
            dlg.go.click()
            end = time.monotonic() + 20
            while dlg.working() and time.monotonic() < end:
                qapp.processEvents()
            if dlg.result():
                break
            assert dlg.wrong.isVisibleTo(dlg)
        return dlg.result()

    shown = []
    monkeypatch.setattr(backup_dialogs.UnlockBackupDialog, "exec", unlock)
    monkeypatch.setattr(dialogs.RestoreBackupDialog, "exec",
                        lambda dlg: shown.append(dlg) or dlg.replace.setChecked(True) or 1)
    w, ov = _window(tmp_path)
    ov._open_bring()
    step = ov._stack.currentWidget()
    answers["pw"] = [None]
    ov._b_restore.click()
    assert not shown and not pending.exists() and not ov._b_rerr.isVisibleTo(step)
    answers["pw"] = ["fel", "hemligt"]
    ov._b_restore.click()
    assert shown and pending.exists()
    assert backup.read(str(pending)).stores["main"]["theme"] == "nord"   # the plain copy waits
    assert ov._b_quit.isVisibleTo(step) and w.playlist_store.playlists() == []
    assert site.calls == 0


def test_a_backups_playlists_alone_load_as_after_connect(qapp, tmp_path, site, monkeypatch):
    from dopeiptv.ui import dialogs, file_pick
    path = _backup_file(tmp_path)
    monkeypatch.setattr(file_pick, "open_file", lambda *a, **k: path)

    def exec_(dlg):
        dlg.add.setChecked(True)
        return 1

    monkeypatch.setattr(dialogs.RestoreBackupDialog, "exec", exec_)
    w, ov = _window(tmp_path)
    ov._open_bring()
    ov._b_restore.click()
    ids = [p["id"] for p in w.playlist_store.playlists()]
    assert len(ids) == 1 and w.switched == ids and not ov.isVisible()
