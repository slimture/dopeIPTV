"""Smoke tests: verify every module imports without error."""

import ast
import importlib
import importlib.util
import pathlib

import pytest

import dopeiptv


MODULES = [
    "dopeiptv",
    "dopeiptv.providers.client",
    "dopeiptv.providers.epg",
    "dopeiptv.core.stores",
    "dopeiptv.core.workers",
    "dopeiptv.core.recording",
    "dopeiptv.ui.theme",
    "dopeiptv.core.wakelock",
    "dopeiptv.providers.metadata",
    "dopeiptv.providers.trakt",
]

MODULES_NEED_DISPLAY = [
    "dopeiptv.app",
    "dopeiptv.ui.channel_list",
    "dopeiptv.providers.chromecast",
    "dopeiptv.ui.dialogs",
    "dopeiptv.media.embedded",
    "dopeiptv.ui.main_window",
    "dopeiptv.media.players",
]


@pytest.mark.parametrize("mod", MODULES)
def test_import(mod):
    importlib.import_module(mod)


@pytest.mark.parametrize("mod", MODULES_NEED_DISPLAY)
def test_import_gui(mod):
    importlib.import_module(mod)


def _relative_import_targets():
    """Yield (source_module, target_module) for every relative import in the
    package - including ones nested inside function bodies, which the plain
    import tests above never execute."""
    root = pathlib.Path(dopeiptv.__file__).resolve().parent
    for py in sorted(root.rglob("*.py")):
        rel = py.relative_to(root.parent).with_suffix("")
        modname = ".".join(rel.parts)
        is_pkg = py.name == "__init__.py"
        if is_pkg:
            modname = modname[: -len(".__init__")]
        # Relative imports are resolved against the containing package: the
        # package itself for an __init__, else the module's parent package.
        anchor = modname if is_pkg else (
            modname.rsplit(".", 1)[0] if "." in modname else modname)
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level:
                name = "." * node.level + (node.module or "")
                target = importlib.util.resolve_name(name, anchor)
                # "from ..ui import message_box" imports that module, not the
                # whole package: named as what it is.
                folder = root.parent.joinpath(*target.split("."))
                subs = [f"{target}.{a.name}" for a in node.names
                        if (folder / f"{a.name}.py").is_file() or (folder / a.name).is_dir()]
                yield from ((modname, sub) for sub in subs or [target])


# The one-way rule (docs/ARCHITECTURE.md): what each layer must never import.
_ABOVE = {"core": ("providers", "services", "media", "ui"),
          "providers": ("services", "media", "ui"),
          "media": ("services", "ui"),
          "services": ("ui",)}
# The cross-edges the architecture names: the player overlays' colours
# (the player itself, its loading indicator, its visualiser, the number
# typed in the picture's corner, the pill that says where a stream is from
# and the cover shown in the picture's place while only sound plays).
_CROSS_EDGES = {("dopeiptv.media.embedded", "dopeiptv.ui.theme"),
                ("dopeiptv.media.now_playing", "dopeiptv.ui.theme"),
                ("dopeiptv.media.loading_overlay", "dopeiptv.ui.theme"),
                ("dopeiptv.media.audio_effects", "dopeiptv.ui.theme"),
                ("dopeiptv.media.sleep_timer", "dopeiptv.ui.theme"),
                ("dopeiptv.media.origin_pill", "dopeiptv.ui.theme"),
                ("dopeiptv.media.account_notice", "dopeiptv.ui.theme"),
                # ... and its messages and questions in the app's own look
                # (ui/message_box.py: an external player not found, the sleep
                # timer's minutes, a teletext page).
                ("dopeiptv.media.players", "dopeiptv.ui.message_box"),
                ("dopeiptv.media.sleep_timer", "dopeiptv.ui.message_box"),
                ("dopeiptv.media.teletext_subs", "dopeiptv.ui.message_box"),
                ("dopeiptv.media.tracks", "dopeiptv.ui.file_pick")}


def test_no_layer_imports_one_above_it():
    """core depends on nothing above it, providers and media only on core,
    services never on ui - inline imports included, which run late enough
    to look harmless and still tie the layers together."""
    wrong = []
    for src, target in _relative_import_targets():
        parts, tparts = src.split("."), target.split(".")
        if len(parts) < 3 or len(tparts) < 2 or (src, target) in _CROSS_EDGES:
            continue
        if tparts[1] in _ABOVE.get(parts[1], ()):
            wrong.append(f"{src} -> {target}")
    assert not wrong, wrong


def test_relative_imports_resolve():
    """Every `from .x`/`from ..x` in the package must point at a real module -
    at module level AND inside methods. Catches the classic 'moved a file but
    an inline import still says .foo instead of ..foo' bug."""
    # _tmdb_key, _opensubtitles_key and _simkl_key are git-ignored and only
    # baked into release builds by CI; each is imported inside a try/except,
    # so a missing target there is expected.
    optional = {"dopeiptv._tmdb_key", "dopeiptv._opensubtitles_key",
                "dopeiptv._simkl_key"}
    broken = []
    for src, target in _relative_import_targets():
        if target in optional:
            continue
        try:
            if importlib.util.find_spec(target) is None:
                broken.append(f"{src} -> {target}")
        except ModuleNotFoundError:
            broken.append(f"{src} -> {target}")
    assert not broken, "unresolved relative imports:\n  " + "\n  ".join(broken)


def test_no_glibc_only_strftime_flags():
    """'%-d' and friends exist only in glibc: on Windows strftime raises
    ValueError, which hid the detail pane's schedule list there."""
    import re
    flag = re.compile(r"%-[a-zA-Z]")
    root = pathlib.Path(dopeiptv.__file__).parent
    hits = []
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                    and flag.search(node.value)):
                hits.append(f"{path.relative_to(root)}:{node.lineno}")
    assert not hits, hits
