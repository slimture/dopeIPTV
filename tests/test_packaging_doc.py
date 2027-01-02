"""What docs/PACKAGING.md and packaging/arch/PKGBUILD tell a distribution's
packager follows what the app needs: the AUR's package asked for mpv and
FFmpeg long after the app had stopped using them, and not for cryptography."""
from __future__ import annotations

import re
import tomllib
from pathlib import Path

import dopeiptv

ROOT = Path(__file__).resolve().parent.parent
DOC = (ROOT / "docs" / "PACKAGING.md").read_text(encoding="utf-8")
PKGBUILD = (ROOT / "packaging" / "arch" / "PKGBUILD").read_text(encoding="utf-8")
PYPROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

#: A Python package the app needs on Linux: its name in Arch, and in Debian
#: and Fedora. A new one is added here, on the page and in the recipe.
NAMES = {"PyQt6": ("python-pyqt6", "python3-pyqt6"),
         "requests": ("python-requests", "python3-requests"),
         "cryptography": ("python-cryptography", "python3-cryptography")}
#: What the app used before it had a player of its own.
GONE = ("mpv", "python-mpv", "ffmpeg", "vlc", "python-pychromecast")


def _array(name: str) -> list[str]:
    body = re.search(rf"^{name}=\((.*?)^\)", PKGBUILD, re.M | re.S)
    assert body, name
    return [x.split(":")[0] for x in re.findall(r"'([^']+)'", body[1])]


def _rows(title: str) -> list[list[str]]:
    part = DOC.split(f"## {title}\n")[1].split("\n## ")[0]
    rows = [[c.strip() for c in line.strip("|").split("|")]
            for line in part.splitlines() if line.startswith("|")]
    return rows[2:]


def _on_linux() -> set[str]:
    return {re.match(r"[A-Za-z0-9_.-]+", d)[0] for d in PYPROJECT["project"]["dependencies"]
            if "sys_platform == " not in d}


def test_the_python_packages_are_the_app_s():
    assert _on_linux() == set(NAMES), "name it in NAMES, docs/PACKAGING.md and the PKGBUILD"
    table = str(_rows("To run"))
    for arch, other in NAMES.values():
        assert arch in _array("depends") and f"`{arch}`" in table
        assert table.count(f"`{other}`") == 2, other


def test_the_page_and_the_recipe_name_the_same():
    def arch(title):
        return {n for row in _rows(title) for n in re.findall(r"`([^`]+)`", row[1])}
    # The icons' folder belongs to a package in Arch alone.
    assert set(_array("depends")) - {"hicolor-icon-theme"} == arch("To run")
    assert set(_array("optdepends")) == arch("Better with, never needed") - {"qt6-base"}
    assert set(_array("makedepends")) - {"git"} == arch("To build")


def test_nothing_the_app_stopped_using_is_asked_for():
    asked = _array("depends") + _array("makedepends") + _array("optdepends")
    assert not set(asked) & set(GONE) and "rust" not in _array("depends")


def test_the_versions_are_the_app_s():
    assert f"\npkgver={dopeiptv.__version__}\n" in PKGBUILD
    python = PYPROJECT["project"]["requires-python"].removeprefix(">=")
    assert f"Python {python} or newer" in DOC
    qt = next(d for d in PYPROJECT["project"]["dependencies"] if d.startswith("PyQt6"))
    assert f"PyQt6 {re.search('>=([0-9.]+)', qt)[1]} or newer" in DOC
    tools = PYPROJECT["build-system"]["requires"][0].removeprefix("setuptools>=")
    assert f"setuptools {tools} or newer" in DOC
    cargo = tomllib.loads((ROOT / "player" / "Cargo.toml").read_text(encoding="utf-8"))
    assert f"Rust {cargo['package']['rust-version']} or newer" in DOC
    assert not cargo.get("dependencies"), "the page says no crates"


def test_the_files_they_install_are_there():
    for name in re.findall(r"install -Dm644 (?!\")(\S+)", PKGBUILD):
        assert (ROOT / name).is_file(), name
    for size in re.search(r"for size in ([\d ]+);", PKGBUILD)[1].split():
        assert (ROOT / f"packaging/icons/io.github.slimture.dopeIPTV-{size}.png").is_file(), size


def test_every_library_the_player_opens_is_on_the_page():
    """What a binary links with does not tell of these: the player opens
    them as it runs. A new one is placed here and, where a desktop does not
    always have it, on the page and in the recipe."""
    on_the_page = {"ssl": "openssl", "asound": "alsa-lib", "pulse": "libpulse", "va": "libva",
                   "va-drm": "libva", "vulkan": "vulkan-icd-loader"}
    a_desktop_has = {"EGL", "X11", "c", "dbus-1", "wayland-client", "wayland-egl"}
    android = {"aaudio", "android", "mediandk", "nativewindow"}
    made_up = {"finns-inte"}            # the player's own test of one that is not there
    opened = {name for f in (ROOT / "player" / "src").rglob("*.rs")
              for name in re.findall(r'c"lib([A-Za-z0-9_-]+)\.so', f.read_text(encoding="utf-8"))}
    assert opened == set(on_the_page) | a_desktop_has | android | made_up
    assert set(on_the_page.values()) <= set(_array("depends") + _array("optdepends"))
