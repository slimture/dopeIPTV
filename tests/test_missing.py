"""What a copy built from source lacks on a Linux computer (core/missing.py)
and how it is told (ui/missing_here.py)."""
from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from dopeiptv.core import backup, missing

REPO = Path(__file__).resolve().parent.parent


def test_only_a_linux_copy_built_from_source():
    assert missing.applies({}, "linux", False)
    assert not missing.applies({}, "linux", True)           # the project's own build
    assert not missing.applies({}, "darwin", False)
    assert not missing.applies({}, "win32", False)
    assert not missing.applies({"FLATPAK_ID": "io.x"}, "linux", False)
    assert not missing.applies({"SNAP_NAME": "dopeiptv", "SNAP": "/snap/x"}, "linux", False)


@pytest.mark.parametrize("said, name", [
    ("ID=arch\n", "arch"),
    ("ID=cachyos\nID_LIKE=arch\n", "arch"),
    ('ID="linuxmint"\nID_LIKE="ubuntu debian"\n', "debian"),
    ("ID=ubuntu\nID_LIKE=debian\n", "debian"),
    ("ID=debian\n", "debian"),
    ("ID=fedora\n", "fedora"),
    ("ID=steamos\nID_LIKE=arch\n", ""),      # a system that is read only
    ("ID=nixos\n", ""),
    ("junk\n=\nID\n", ""),
    ("", ""),
])
def test_the_distribution(said, name):
    assert missing.family(said, ostree=False) == name
    assert missing.family(said, ostree=True) == ""


def test_the_command_is_the_distributions_own():
    keys = [missing.YTDLP, missing.GPU, missing.TMDB]
    assert missing.command(keys, "arch") == (
        "sudo pacman -S --needed --asdeps yt-dlp libva vulkan-icd-loader")
    assert missing.command(keys, "debian").startswith("sudo apt install yt-dlp libva2 ")
    assert missing.command(keys, "fedora").startswith("sudo dnf install yt-dlp ")
    assert missing.command(keys, "") == "" and "yt-dlp" in missing.packages(keys, "")
    assert missing.command([missing.TMDB], "arch") == ""    # a key is no package


def test_the_packages_are_those_the_packagers_page_names():
    """docs/PACKAGING.md and the command say the same names."""
    doc = (REPO / "docs" / "PACKAGING.md").read_text(encoding="utf-8")
    rows = [line.split("|")[1:5] for line in doc.splitlines() if line.startswith("| ")]
    for column, distro in ((1, "arch"), (2, "debian"), (3, "fedora")):
        named = {n for row in rows for n in re.findall(r"`([^`]+)`", row[column])}
        assert set(missing.packages(missing.ORDER, distro)) <= named


def test_what_is_looked_for(monkeypatch):
    monkeypatch.setattr(missing, "_decodes", lambda: False)
    monkeypatch.setattr(missing.ytdlp, "find", lambda *a, **k: None)
    monkeypatch.setattr(missing.ytdlp, "pinned", lambda *a: None)
    monkeypatch.setattr(missing, "find_spec", lambda name: None)
    monkeypatch.setattr(missing.sys, "prefix", missing.sys.base_prefix)
    assert missing.look(ytdlp_managed=True, formats=[], tmdb_key=False) == list(missing.ORDER)
    # A build that may download yt-dlp itself lacks nothing, nor does a venv.
    monkeypatch.setattr(missing.ytdlp, "pinned", lambda *a: ("2026.1.1", {"x": "0"}))
    monkeypatch.setattr(missing.ytdlp, "asset_name", lambda *a: "yt-dlp_linux")
    monkeypatch.setattr(missing.sys, "prefix", "/somewhere/venv")
    monkeypatch.setattr(missing, "_decodes", lambda: True)
    assert missing.look(ytdlp_managed=True, formats=["svg", "webp"], tmdb_key=True) == []
    assert missing.look(ytdlp_managed=False, formats=["svg", "webp"], tmdb_key=True) == ["ytdlp"]


def test_the_graphics_card(monkeypatch):
    monkeypatch.setattr(missing.glob, "glob", lambda p: ["/dev/dri/renderD128"])
    assert not missing._decodes(lambda lib: False)
    assert missing._decodes(lambda lib: lib == "libvulkan.so.1")
    assert missing._decodes(lambda lib: lib.startswith("libva"))
    assert not missing._decodes(lambda lib: lib == "libva.so.2")    # libva-drm is needed too
    monkeypatch.setattr(missing.glob, "glob", lambda p: [])
    assert missing._decodes(lambda lib: False)                      # no card, nothing to ask for


def test_told_again_only_of_something_new():
    assert missing.news(["ytdlp"], "") and not missing.news(["ytdlp"], "ytdlp,gpu")
    assert missing.news(["ytdlp", "gpu"], "ytdlp") and not missing.news([], "")
    assert backup.left_out(missing.SETTING_TOLD)            # this computer's alone


def _told(monkeypatch, keys, settings, kids=False):
    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.ui import missing_here as here
    posts: list = []
    win = SimpleNamespace(
        pool=None, _profile_kids=lambda: kids, open_settings_at=posts.append,
        settings=SimpleNamespace(value=lambda k, d=None: settings.get(k, d),
                                 setValue=settings.__setitem__))
    monkeypatch.setattr(here.missing, "applies", lambda: True)
    monkeypatch.setattr(here.missing, "look", lambda **kw: list(keys))
    monkeypatch.setattr(here, "run_async", lambda pool, fn, done, fail: done(fn()))
    monkeypatch.setattr(here, "hub_of", lambda w: SimpleNamespace(
        post=lambda text, **kw: posts.append((text, kw))))
    here.tell(win)
    return posts


def test_the_notice_comes_once(monkeypatch):
    from dopeiptv.i18n import tr
    kept: dict = {}
    (text, kw), = _told(monkeypatch, ["ytdlp", "tmdb"], kept)
    assert tr("ytdlp_card") in text and tr("missing_tmdb") in text
    assert _told(monkeypatch, ["ytdlp", "tmdb"], kept) == []
    assert _told(monkeypatch, ["tmdb"], kept) == []         # one thing put right
    assert len(_told(monkeypatch, ["ytdlp", "tmdb"], kept)) == 1    # and gone again
    assert _told(monkeypatch, [], {}) == []
    fresh: dict = {}
    assert _told(monkeypatch, ["ytdlp"], fresh, kids=True) == [] and not fresh


def test_youtube_says_the_command(monkeypatch):
    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.ui import missing_here as here
    said: list = []
    win = SimpleNamespace(_tv_on=True, _choice_dialog=lambda title, text, options: said.append(text))
    monkeypatch.setattr(here.missing, "applies", lambda: False)
    assert here.offer_ytdlp(win) is False and not said
    monkeypatch.setattr(here.missing, "applies", lambda: True)
    monkeypatch.setattr(here.missing, "family", lambda: "arch")
    assert here.offer_ytdlp(win) and said[-1].endswith("pacman -S --needed --asdeps yt-dlp")
    monkeypatch.setattr(here.missing, "family", lambda: "")
    assert here.offer_ytdlp(win) and "sudo" not in said[-1]


def test_the_card_lists_it_with_one_command(monkeypatch):
    widgets = pytest.importorskip("PyQt6.QtWidgets")
    app = widgets.QApplication.instance() or widgets.QApplication([])
    from dopeiptv.i18n import tr
    from dopeiptv.services import coverart
    from dopeiptv.ui import missing_here as here
    from dopeiptv.ui.settings_ui import SettingsPage
    monkeypatch.setattr(here.missing, "applies", lambda: True)
    monkeypatch.setattr(here.missing, "family", lambda: "arch")
    monkeypatch.setattr(coverart, "bundled_tmdb_key", lambda: "")
    for keys, fields in ((["ytdlp", "gpu", "tmdb"], 1), (["tmdb"], 0), ([], 0)):
        begun: list = []
        monkeypatch.setattr(here, "run_async", lambda *a, begun=begun: begun.append(a))
        win = SimpleNamespace(pool=None, _missing_keys=keys, _profile_kids=lambda: False,
                              settings=SimpleNamespace(value=lambda k, d=None: d))
        page, shown = SettingsPage("general", "General", ""), []
        here.add_card(page, win, shown.append)
        assert len(begun) == 1                  # looked for anew, off this thread
        lines = [f.text() for f in page.findChildren(widgets.QLineEdit)]
        assert len(lines) == fields and all("yt-dlp libva" in line for line in lines)
        words = {lb.text() for lb in page.findChildren(widgets.QLabel)}
        assert (tr("missing_title") in words) is bool(keys)
        for btn in page.findChildren(widgets.QPushButton):
            if btn.text() == tr("missing_copy_command") or btn.text() == tr("srv_copy"):
                btn.click()
                assert app.clipboard().text() == lines[0]
            else:
                btn.click()
        assert shown == (["metadata"] if "tmdb" in keys else [])


def test_a_choice_of_tmdb_without_its_key_is_still_missing(monkeypatch):
    """"My own key" chosen and none typed, or the built-in one chosen on
    another computer: no artwork comes, and the card says so."""
    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.services import coverart
    from dopeiptv.ui import missing_here as here
    monkeypatch.setattr(coverart, "bundled_tmdb_key", lambda: "")

    def ready(**kept):
        return here._tmdb_ready(SimpleNamespace(value=lambda k, d=None: kept.get(k, d)))

    assert not ready()
    assert not ready(metadata_source="custom") and not ready(metadata_source="tmdb")
    assert not ready(metadata_source="custom", tmdb_api_key=" ")
    assert ready(metadata_source="custom", tmdb_api_key="k") and ready(tmdb_api_key="k")
    assert ready(metadata_source="playlist") and ready(metadata_source="off")
    monkeypatch.setattr(coverart, "bundled_tmdb_key", lambda: "k")
    assert ready() and ready(metadata_source="tmdb")
    assert not ready(metadata_source="custom")
