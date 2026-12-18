"""dopeIPTV as a Snap (core/snap.py, packaging/snap/snapcraft.yaml, the
release workflow's snap jobs): what the sandbox cannot do is not offered,
the person's files go to their own home, and the store's login reaches one
job alone. The YAML is read as text: CI installs no YAML parser."""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import pytest

from dopeiptv.core import (
    app_folders,
    desktop_entry,
    downloads,
    power_off,
    rec_wake,
    server_autostart,
    snap,
    standby,
)

ROOT = Path(__file__).resolve().parent.parent
SNAPCRAFT = (ROOT / "packaging/snap/snapcraft.yaml").read_text(encoding="utf-8")
RELEASE = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
NIGHTLY = (ROOT / ".github/workflows/nightly.yml").read_text(encoding="utf-8")


def _ours(home: str = "/home/a") -> dict[str, str]:
    return {"SNAP": "/snap/dopeiptv/7", "SNAP_NAME": "dopeiptv",
            "SNAP_INSTANCE_NAME": "dopeiptv", "SNAP_REAL_HOME": home,
            "HOME": "/home/a/snap/dopeiptv/7"}


@pytest.fixture
def in_the_snap(tmp_path, monkeypatch):
    real = tmp_path / "real-home"
    real.mkdir()
    for k, v in _ours(str(real)).items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("FLATPAK_ID", raising=False)
    monkeypatch.delenv("APPIMAGE", raising=False)
    monkeypatch.delenv("DOPEIPTV_RECORDINGS", raising=False)
    return real


def test_only_our_own_snap_counts():
    assert snap.in_snap(_ours())
    assert not snap.in_snap({})
    # Another snap's terminal (a code editor from the store) hands its own on.
    assert not snap.in_snap({"SNAP": "/snap/code/1", "SNAP_NAME": "code"})
    assert not snap.in_snap({"SNAP_NAME": "dopeiptv"})


def test_the_window_is_tied_to_the_entry_snapd_installs():
    assert snap.desktop_id(_ours()) == "dopeiptv_dopeiptv"
    assert snap.desktop_id({**_ours(), "SNAP_INSTANCE_NAME": "dopeiptv_two"}) \
        == "dopeiptv_two_dopeiptv"
    for odd in ("../x", "dopeiptv_TWO", "other_one", "dopeiptv\n", ""):
        assert snap.desktop_id({**_ours(), "SNAP_INSTANCE_NAME": odd}) == "dopeiptv_dopeiptv"


def test_the_person_s_home_is_their_own_never_the_snap_s(tmp_path):
    real = tmp_path / "home"
    real.mkdir()
    assert snap.real_home(_ours(str(real))) == str(real)
    # A real home that is not one is passed over, as is one outside the snap.
    assert snap.real_home(_ours("relative")) == os.path.expanduser("~")
    assert snap.real_home(_ours(str(tmp_path / "gone"))) == os.path.expanduser("~")
    assert snap.real_home({"SNAP_REAL_HOME": str(real)}) == os.path.expanduser("~")


def test_what_the_sandbox_cannot_do_is_not_offered():
    env = _ours()
    assert not standby.available(env) and standby.available({})
    assert not power_off.available(env) and power_off.available({})
    assert rec_wake.available("linux", env) == rec_wake.SNAP
    assert rec_wake.available("linux", {}) != rec_wake.SNAP
    assert server_autostart.way("linux", env, systemd=True) == ""
    assert server_autostart.look("linux", env, systemd=True).why == server_autostart.NO_SNAP
    done = server_autostart.enable("linux", env, systemd=True, argv=["dopeiptv", "--server"])
    assert not done.ok and done.why == server_autostart.NO_SNAP


def test_every_reason_has_its_words():
    from dopeiptv import i18n
    from dopeiptv.ui import nerd_autostart
    for key in ("rec_wake_no_snap", "srv_autostart_no_snap", "set_updates_snap"):
        assert i18n._STRINGS[key]["en"], key
    assert nerd_autostart.WHY[server_autostart.NO_SNAP] == "srv_autostart_no_snap"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the Snap is Linux's")
def test_no_desktop_entry_of_its_own_and_the_window_snapd_s(in_the_snap, monkeypatch):
    monkeypatch.setattr(desktop_entry, "_in_flatpak", lambda: False)
    assert desktop_entry.can_offer() is False
    assert desktop_entry.launch_choice(dict(os.environ)) == ("dopeiptv_dopeiptv", "snap")


def test_recordings_and_downloads_go_to_the_real_home(in_the_snap):
    assert app_folders.recordings() == os.path.join(str(in_the_snap), "Videos", "dopeIPTV")
    assert downloads.default_folder("linux").startswith(str(in_the_snap) + os.sep)


def test_the_server_is_started_by_snapd_s_command(in_the_snap):
    from dopeiptv.services import home_server as hs
    assert hs.launch_command() == "dopeiptv --server"
    assert hs.ctl_command("status") == "dopeiptv --ctl status"


# -- the package --------------------------------------------------------------

def _top(key: str) -> str:
    m = re.search(rf"^{key}: *(.*)$", SNAPCRAFT, re.MULTILINE)
    assert m, key
    return m.group(1).strip().strip('"')


def test_the_snap_is_the_one_the_app_knows():
    assert _top("name") == snap.NAME
    assert f"\napps:\n  {snap.APP}:\n" in SNAPCRAFT
    assert _top("confinement") == "strict" and _top("grade") == "stable"
    assert _top("base") == "core24"
    # The version is the .deb's, put in by release.yml.
    assert _top("version") == "0"
    assert "    command: opt/dopeiptv/dopeiptv\n" in SNAPCRAFT


def test_it_asks_for_no_more_than_it_uses():
    plugs = re.search(r"\n    plugs:\n((?:      - .*\n)+)", SNAPCRAFT)
    assert plugs
    names = {ln.split("#")[0].strip()[2:].strip() for ln in plugs.group(1).splitlines()}
    assert names == {"network", "network-bind", "network-observe", "network-manager-observe",
                     "home", "removable-media", "audio-playback", "screen-inhibit-control",
                     "joystick", "mount-observe"}
    for never in ("classic", "devmode", "shutdown", "system-files", "personal-files",
                  "snapd-control", "docker", "process-control"):
        assert never not in SNAPCRAFT.split("plugs:", 1)[1].split("slots:", 1)[0], never


def test_the_media_keys_slot_is_the_bus_name_the_app_takes():
    from dopeiptv.services import mpris
    assert "slots:\n  mpris:\n    interface: mpris\n    name: dopeiptv\n" in SNAPCRAFT
    assert mpris.BUS_NAME == "org.mpris.MediaPlayer2.dopeiptv"


def test_the_debs_own_commands_stay_out():
    prime = SNAPCRAFT.split("    prime:\n", 1)[1]
    kept = [ln.strip()[2:] for ln in prime.splitlines() if ln.strip().startswith("- ")]
    assert "opt/dopeiptv" in kept and not any(k.startswith("usr/bin") for k in kept)


# -- the workflow -------------------------------------------------------------

def _jobs(text: str) -> dict[str, str]:
    body = text[text.index("\njobs:\n") + 7:]
    out: dict[str, str] = {}
    name = None
    for line in body.splitlines():
        if line.startswith("  ") and not line.startswith("   ") and line.rstrip().endswith(":") \
                and not line.lstrip().startswith("#"):
            name = line.strip()[:-1]
            out[name] = ""
        elif name is not None:
            out[name] += line + "\n"
    return out


def test_the_store_s_login_reaches_the_upload_alone():
    jobs = _jobs(RELEASE)
    named = [n for n, body in jobs.items() if "SNAPCRAFT_STORE_CREDENTIALS" in body]
    assert named == ["snap-store"]
    store = jobs["snap-store"]
    assert "environment: snap-store" in store and "contents: read" in store
    # In the upload step's own environment, never the job's.
    step = store.split("- name: To the Snap Store\n", 1)[1]
    assert "SNAPCRAFT_STORE_CREDENTIALS: ${{ secrets.SNAPCRAFT_STORE_CREDENTIALS }}" in step
    assert "SNAPCRAFT_STORE_CREDENTIALS" not in store.split("steps:", 1)[0]
    assert "contents: read" in jobs["snap"] and "secrets." not in jobs["snap"]


def test_a_release_s_snap_waits_for_its_signed_checksums():
    store = _jobs(RELEASE)["snap-store"]
    assert "needs: [snap, checksums]" in store
    assert "startsWith(github.ref, 'refs/tags/') && needs.checksums.result == 'success'" in store
    assert "CHANNEL=edge" in store and "CHANNEL=stable" in store


def test_the_snap_is_never_attached_to_a_release():
    publish = _jobs(RELEASE)["publish"]
    assert "snap" not in publish
    gather = NIGHTLY.split("- name: Gather the packages\n", 1)[1].split("      - name: ", 1)[0]
    assert ".snap" not in gather


# -- the window ---------------------------------------------------------------

_WINDOW = r"""
import os, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QDialog, QLabel
app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tmp)
s = QSettings(os.path.join(tmp, "s.ini"), QSettings.Format.IniFormat)
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import about, mw_updates
from dopeiptv.ui.main_window import MainWindow
from dopeiptv.ui.settings_ui import SettingsShell, ToggleSwitch

asked = []
mw_updates.fetch_update = about.fetch_update = lambda *a, **k: asked.append(a) or {}
w = MainWindow(DemoClient(), s, PlaylistStore(s))
seen = {}


def settings(self):
    self.show()
    shell = self.findChild(SettingsShell)
    shell.show_page("general")
    general = next(p for p in shell.pages if p.key == "general")
    seen["note"] = any(lbl.text() == tr("set_updates_snap") for lbl in general.findChildren(QLabel))
    seen["switch"] = [x.accessibleName() for x in general.findChildren(ToggleSwitch)
                      if x.accessibleName() == tr("setting_check_updates")]
    self.hide()
    return 0


QDialog.exec = settings
w.open_settings()                     # its commit on Close runs too
w._maybe_check_updates()


def about_seen(self):
    seen["about"] = [lbl.text() for lbl in self.findChildren(QLabel) if lbl.isVisibleTo(self)]
    return 0


QDialog.exec = about_seen
about.show_about(w)
app.processEvents()
print("SNAP_WINDOW", repr((seen["note"], seen["switch"], tr("set_updates_snap") in seen["about"],
                           asked, s.value("check_updates", "unset"))), flush=True)
os._exit(0)
"""


def test_the_window_says_the_store_updates_it_and_asks_nothing(tmp_path):
    import ast
    import subprocess
    real = tmp_path / "home"
    real.mkdir()
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", **_ours(str(real)))
    env.pop("FLATPAK_ID", None)
    out = subprocess.run([sys.executable, "-c", _WINDOW], cwd=str(ROOT), env=env,
                         capture_output=True, text=True, timeout=180)
    line = next((ln for ln in out.stdout.splitlines() if ln.startswith("SNAP_WINDOW ")), "")
    assert line, out.stdout[-2000:] + out.stderr[-3000:]
    note, switch, about_says, asked, kept = ast.literal_eval(line[len("SNAP_WINDOW "):])
    assert note and switch == [] and about_says
    assert asked == [], "nothing asked of the site"
    assert kept == "unset", "Close stores no update setting it never showed"
