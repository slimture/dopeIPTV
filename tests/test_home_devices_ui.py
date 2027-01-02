"""Settings > Home server's "Paired devices" on the server computer itself
(ui/set_home_devices.py, drawn by ui/home_devices.py) against the real API:
every device the server keeps listed in plain words - the apps and web
browsers first, the logins after -, Remove… asked first (No sends nothing,
yes removes it as the server computer's window), the control switch only
where a device may hold it, nothing read while the server does not run,
and every control named for a screen reader. Then the words alone: a
device's kind and the day it was last used. Last the server's page in a
browser: the paired devices apart from its logins, each name as text,
Remove asked first and the device's id alone sent."""
from __future__ import annotations

from dopeiptv.core import server_devices as sd
from dopeiptv.i18n import tr
from tests.test_server_api import _pair, served  # noqa: F401 - the fixture


def _section(monkeypatch, home, answers):
    from PyQt6.QtGui import QPixmap
    from PyQt6.QtWidgets import QApplication, QDialog

    from dopeiptv import i18n
    from dopeiptv.ui import message_box
    from dopeiptv.ui import set_home_devices as shd
    from dopeiptv.ui.settings_ui import SettingsPage, SettingsShell, ToggleSwitch, page_icon
    _section.app = QApplication.instance() or QApplication([])
    i18n.set_language("en")
    asked: list[str] = []
    # The window's pool stands in for a worker: the answer at once.
    monkeypatch.setattr(shd, "run_async",
                        lambda _pool, fn, done, _err=None, *args: done(fn(*args)))
    monkeypatch.setattr(message_box, "confirm",
                        lambda _p, title, *_a, **_k: asked.append(title) or answers.pop(0))
    shell = SettingsShell("Search", "none")
    page = shell.add_page(SettingsPage("home_server", "Home server", ""),
                          page_icon("nerd", lambda k, sz, c: QPixmap(sz, sz)))
    dialog = QDialog()
    win = type("Win", (), {"pool": None, "_home": home})()
    ctx = type("Ctx", (), {"win": win, "dialog": dialog})()
    on = ToggleSwitch(True)
    rows = shd.card(ctx, page, on)
    rows._keep = (shell, dialog, on)
    return rows, asked, win


def _gone() -> None:
    """The rows drawn over let go of (deleteLater)."""
    from PyQt6.QtCore import QEvent
    from PyQt6.QtWidgets import QApplication
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)


def _names(rows) -> list[str]:
    from PyQt6.QtWidgets import QLabel
    _gone()
    return [lbl.text() for lbl in rows.findChildren(QLabel)
            if lbl.objectName() == "SettingsLabel"]


def _facts(rows) -> list[str]:
    from PyQt6.QtWidgets import QLabel
    # parts_line keeps each part whole with no-break spaces.
    return [lbl.text().replace("\xa0", " ") for lbl in rows.findChildren(QLabel)
            if lbl.objectName() == "SettingsHint"]


def _remove_button(rows, name):
    from PyQt6.QtWidgets import QPushButton
    return next(b for b in rows.findChildren(QPushButton)
                if b.accessibleName() == tr("hs_dev_remove_name", name=name))


def test_the_server_computer_lists_its_devices_and_removes_one_after_asking(
        served, monkeypatch):  # noqa: F811
    from dopeiptv.ui import a11y
    from dopeiptv.ui.settings_ui import ToggleSwitch
    home, api, _host, _settings = served
    api.store.add_login("Kodi")
    _tok, tv = _pair(api, "watch", name="Living room TV", kind="apple-tv")
    _tok, phone = _pair(api, "record", name="Phone", kind="phone")
    laptop = api.store.add_browser("Laptop <b>browser</b>", False, "", "ab" * 32)
    answers = [False, True]
    rows, asked, _win = _section(monkeypatch, home, answers)
    rows.on_shown()
    # The apps and the browser first, the login after; every name as text.
    assert _names(rows) == ["Living room TV", "Phone", "Laptop <b>browser</b>", "Kodi"]
    facts = _facts(rows)
    assert facts[0].startswith(tr("hs_dev_app_apple_tv")) and tr("hs_dev_may_watch") in facts[0]
    assert tr("hs_dev_may_record") not in facts[1], "its switch says it"
    assert tr("hs_dev_may_watch") in facts[1] and tr("hs_dev_used_today") in facts[1]
    assert facts[2].startswith(tr("srv_login_browser"))
    assert facts[3].startswith(tr("srv_login_xtream"))
    # The switches only on an app that watches, seeing recordings on a
    # browser too: never a login.
    switches = rows.findChildren(ToggleSwitch)
    assert sorted(s.accessibleName() for s in switches) == sorted([
        f"{tr('srv_pair_control')} Living room TV", f"{tr('srv_pair_control')} Phone",
        f"{tr('hs_dev_download')} Living room TV", f"{tr('hs_dev_download')} Phone",
        f"{tr('hs_dev_record')} Living room TV", f"{tr('hs_dev_record')} Phone",
        f"{tr('hs_dev_recordings')} Laptop <b>browser</b>",
        f"{tr('hs_dev_recordings')} Living room TV", f"{tr('hs_dev_recordings')} Phone"])
    see = rows.see_switches
    assert not see[tv].isChecked() and see[tv].isEnabled()
    assert see[phone].isChecked() and not see[phone].isEnabled(), "recording holds it"
    keep = rows.keep_switches
    assert set(keep) == {tv, phone}, "never a browser or a login"
    for on in (True, False):
        keep[phone].setChecked(on)
        assert api.store.get(phone).downloads() is on and keep[phone].isEnabled()
    see[laptop.id].setChecked(True)
    assert api.store.get(laptop.id).scopes == ("watch", "recordings")
    assert not rows.rec_switches[tv].isChecked() and rows.rec_switches[phone].isChecked()
    assert a11y.unnamed(rows) == []
    # Remove… asks first: No sends nothing.
    by: list = []
    revoke = api.revoke
    monkeypatch.setattr(api, "revoke", lambda did, who: by.append(who) or revoke(did, who))
    _remove_button(rows, "Living room TV").click()
    assert asked == [tr("hs_dev_remove_q_title")] and by == []
    assert api.store.get(tv) is not None
    # Yes: removed as the server computer's window, the list without it.
    _remove_button(rows, "Living room TV").click()
    assert api.store.get(tv) is None
    assert by[0].name == "the server computer's window" and by[0].local
    assert rows.says.text() == tr("hs_dev_removed", name="Living room TV")
    assert not rows.says.isHidden()
    assert _names(rows) == ["Phone", "Laptop <b>browser</b>", "Kodi"]
    assert api.store.get(phone) is not None and api.store.get(laptop.id) is not None
    # Control given from here: the server keeps it.
    sw = next(s for s in rows.findChildren(ToggleSwitch) if s.accessibleName() == f"{tr('srv_pair_control')} Phone")
    sw.setChecked(True)
    assert "control" in api.store.get(phone).scopes and sw.isEnabled()
    sw.setChecked(False)
    assert "control" not in api.store.get(phone).scopes
    # Recording taken away and given back: the same switch, not drawn again.
    rec = rows.rec_switches[phone]
    rec.setChecked(False)
    assert api.store.get(phone).scopes == ("watch",) and rec.isEnabled()
    assert rows.see_switches[phone].isEnabled() and not rows.see_switches[phone].isChecked()
    rec.setChecked(True)
    assert api.store.get(phone).scopes == ("record",) and rows.rec_switches[phone] is rec


def test_nothing_is_read_while_the_server_does_not_run(monkeypatch):
    home = type("Home", (), {"running": False, "api": None})()
    rows, asked, win = _section(monkeypatch, home, [])
    rows.on_shown()
    assert _names(rows) == [] and asked == []
    win._home = None
    rows.on_shown()
    assert _names(rows) == []


def test_one_removed_meanwhile_is_no_failure(monkeypatch):
    from dopeiptv.services.server_api import ApiError
    from dopeiptv.ui import set_home_devices as shd

    class Api:
        def __init__(self):
            self.store = type("Store", (), {"devices": lambda _s: [phone]})()

        def revoke(self, did, by):
            raise ApiError(404, "not_found", "no such device")

    phone = sd.Device("d_" + "1" * 16, "Phone", "phone", ("watch",), False, "", 0, "")
    home = type("Home", (), {"running": True, "api": Api()})()
    rows, _asked, _win = _section(monkeypatch, home, [True])
    rows.on_shown()
    _remove_button(rows, "Phone").click()
    assert rows.says.text() == tr("hs_dev_removed", name="Phone")
    shd.remove(Api(), phone.id)     # no exception


def test_a_device_s_words():
    from PyQt6.QtCore import QDate, QLocale

    from dopeiptv import i18n
    from dopeiptv.ui import home_devices as hd
    i18n.set_language("en")
    assert hd.kind_words("android-tv") == tr("hs_dev_app_android_tv")
    assert hd.kind_words("something new") == tr("hs_dev_other")
    assert hd.used_words("2026-12-16", "2026-12-16") == tr("hs_dev_used_today")
    assert hd.used_words("2026-12-15", "2026-12-16") == tr("hs_dev_used_yesterday")
    assert hd.used_words("2026-12-13", "2026-12-16") == tr("hs_dev_used_days", n=3)
    when = QLocale().toString(QDate(2025, 6, 1), QLocale.FormatType.ShortFormat)
    assert hd.used_words("2025-06-01", "2026-12-16") == tr("hs_dev_used_on", date=when)
    assert hd.used_words("", "2026-12-16") == tr("hs_dev_used_never")
    assert hd.used_words("<script>", "2026-12-16") == tr("hs_dev_used_never")
    # A clock that was ahead: today, never "-2 days ago".
    assert hd.used_words("2026-12-18", "2026-12-16") == tr("hs_dev_used_today")
    login = sd.Device("d_" + "2" * 16, "Kodi", "xtream", ("xtream",), False, "", 0)
    app = sd.Device("d_" + "3" * 16, "TV", "apple-tv", ("watch",), False, "", 0)
    assert hd.in_order([login, app]) == [app, login]
    kid = sd.Device("d_" + "4" * 16, "Tablet", "tablet", ("watch", "control"), True, "", 0)
    words = hd.facts(kid, "2026-12-16").replace("\xa0", " ")
    assert tr("hs_dev_kids") in words and tr("hs_dev_may_control") in words


# -- the server's page in a browser: the paired devices apart from the logins -----------------

_PAGE = r"""
const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 380, height: 800 } });
  await p.setContent(require("node:fs").readFileSync(process.argv[2], "utf8"));
  const got = await p.evaluate(async () => {
    document.getElementById("app").hidden = false;
    const day = new Date().toISOString().slice(0, 10);
    const tv = {id: "d_1", name: "Living room TV", kind: "apple-tv", scopes: ["watch", "control"],
                kids: false, seen: day};
    const web = {id: "d_2", name: "<img src=x onerror=alert(1)>", kind: "browser",
                 scopes: ["watch"], kids: true, seen: null};
    const calls = [], asked = [], answers = [false, true];
    window.confirm = (q) => { asked.push(q); return answers.shift(); };
    api = async (path, body) => { calls.push([path, body]);
      return {logins: [{id: "d_3", name: "Kodi", kind: "xtream", seen: day}], devices: [web]}; };
    showLogins({logins: [{id: "d_3", name: "Kodi", kind: "xtream", seen: day}], devices: [tv, web]});
    const box = document.getElementById("devices"), logins = document.getElementById("logins");
    const before = {rows: box.querySelectorAll(".row").length, text: box.textContent,
      shown: !document.getElementById("sDevices").hidden, safe: !box.querySelector("img"),
      logins: logins.textContent, label: box.querySelector("button").getAttribute("aria-label")};
    box.querySelector("button").click();
    await new Promise((r) => setTimeout(r, 0));
    const no = calls.length;
    box.querySelector("button").click();
    await new Promise((r) => setTimeout(r, 50));
    return {before, no, asked, calls, after: box.textContent,
      rows: box.querySelectorAll(".row").length};
  });
  process.stdout.write(JSON.stringify(got));
  await b.close();
})();
"""


def test_the_server_s_page_lists_paired_devices_apart_and_removes_one_after_asking(tmp_path):
    import json
    import subprocess

    import pytest

    from dopeiptv import i18n
    from dopeiptv.core import server_page
    from dopeiptv.ui import theme
    from tests.test_server_page_layout import _node
    found = _node()
    if found is None:
        pytest.skip("no Playwright with its Chromium here")
    node, env = found
    i18n.set_language("en")
    palette = theme.THEMES[next(iter(theme.THEMES))]
    html, _csp = server_page.render(palette, palette, {k: tr(k) for k in server_page.WORDS})
    page = tmp_path / "page.html"
    page.write_bytes(html)
    script = tmp_path / "look.js"
    script.write_text(_PAGE)
    r = subprocess.run([node, str(script), str(page)], capture_output=True, text=True,
                       timeout=90, env=env)
    assert r.returncode == 0, r.stderr[-2000:]
    got = json.loads(r.stdout)
    before = got["before"]
    assert before["shown"] and before["rows"] == 2 and before["safe"], before
    assert "Living room TV" in before["text"] and "<img src=x onerror=alert(1)>" in before["text"]
    for words in (tr("hs_dev_app_apple_tv"), tr("hs_dev_may_watch"), tr("hs_dev_may_control"),
                  tr("hs_dev_used_today"), tr("srv_login_browser"), tr("hs_dev_kids"),
                  tr("hs_dev_used_never")):
        assert words in before["text"], words
    assert "Kodi" in before["logins"] and "Living room TV" not in before["logins"]
    assert before["label"] == tr("hs_dev_remove_name", name="Living room TV")
    # No sends nothing; yes the device's id alone, the list as the server answers.
    assert got["no"] == 0 and len(got["asked"]) == 2
    assert got["asked"][0] == tr("hs_dev_remove_q", name="Living room TV")
    assert got["calls"] == [["api/logins", {"revoke": "d_1"}]]
    assert got["rows"] == 1 and "Living room TV" not in got["after"]


def test_names_in_latin_letters_begin_at_the_right_in_a_right_to_left_window():
    """A device's name and the page's own "dopeIPTV · ..." stood at the far
    side of their rows in Arabic and Hebrew."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication

    from dopeiptv.ui import home_devices, home_tiles
    app = QApplication.instance() or QApplication([])
    was = app.layoutDirection()
    try:
        app.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        tile = home_tiles.Tile("film", "Plex · Jellyfin", "VLC", "Go")
        head = home_tiles.StatusHead()
        head.set_state(home_tiles.OK, "dopeIPTV · x", "")
        for label in (home_devices._plain("iPhone"), tile.title, tile.text, head.title):
            assert label.text().startswith("\u200f"), label.text()
        assert head.line.text() == "" and head.accessibleName() == "dopeIPTV · x"
        app.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        assert home_devices._plain("iPhone").text() == "iPhone"
    finally:
        app.setLayoutDirection(was)


def test_the_tiles_ask_for_no_more_height_than_they_fill():
    """At every width they asked for the room they need one under another:
    the page scrolled on into an empty half screen below its last card."""
    from PyQt6.QtWidgets import QApplication

    from dopeiptv.ui.home_tiles import GAP, TILE_MIN, Tile, TileRow
    _app = QApplication.instance() or QApplication([])
    row = TileRow([Tile("film", f"Name {i}", "A few words of it", "Go") for i in range(4)])
    for cols in (2, 4):
        width = cols * TILE_MIN + (cols - 1) * GAP
        assert row.minimumSizeHint().height() <= row.heightForWidth(width)
    assert row.heightForWidth(TILE_MIN) > row.heightForWidth(2 * TILE_MIN + GAP)
