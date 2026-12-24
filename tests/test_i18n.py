"""Smoke tests for the i18n translation module."""

import ast
import pathlib
import re
import shutil
import subprocess
import sys

from dopeiptv import i18n


def test_every_tr_key_used_in_code_is_defined():
    """Guard against typos / forgotten keys: every tr("literal") referenced
    anywhere in the package must have an entry in _STRINGS."""
    pkg = pathlib.Path(i18n.__file__).parent
    used = set()
    for path in pkg.rglob("*.py"):
        for m in re.finditer(r'tr\(\s*"([a-z0-9_]+)"\s*[,)]', path.read_text(encoding="utf-8")):
            used.add(m.group(1))
    # Illustrative keys in the module docstring, not real usage.
    used -= {"your_key", "some_key"}
    missing = sorted(k for k in used if k not in i18n._STRINGS)
    assert not missing, f"tr() keys used but not defined: {missing}"


def test_every_string_is_named_somewhere():
    """A string nothing shows any more goes, with its 26 translations. Named:
    a word of any string in the app (tr("..."), a table of keys, a page's own
    script), or one built from parts - f"sort_{by}", "count_" + kind."""
    words, built = set(), []
    for path in pathlib.Path(i18n.__file__).parent.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        own = set()
        if path.name == "i18n.py":
            own = {id(k) for n in ast.walk(tree) if isinstance(n, ast.Dict) for k in n.keys}
        for n in ast.walk(tree):
            if isinstance(n, ast.JoinedStr):
                parts = [v.value if isinstance(v, ast.Constant) else "" for v in n.values]
                if re.fullmatch(r"[a-z0-9_]{3,}", "".join(parts)):
                    built.append("".join(re.escape(x) or r"\w+" for x in parts))
            elif isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
                left, right = (getattr(x, "value", None) for x in (n.left, n.right))
                if isinstance(left, str) and re.fullmatch(r"[a-z0-9_]+_", left):
                    built.append(re.escape(left) + r"\w+")
                if isinstance(right, str) and re.fullmatch(r"_[a-z0-9_]+", right):
                    built.append(r"\w+" + re.escape(right))
            elif isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in own:
                words.update(re.findall(r"\w+", n.value))
    made = re.compile("|".join(sorted(set(built))))
    unused = [k for k in i18n._STRINGS if k not in words and not made.fullmatch(k)]
    assert not unused, f"strings nothing shows: {unused}"


def test_every_key_has_english_source_and_no_stray_langs():
    """English is the inline source, so every key must carry an "en" string.
    Add-on locales may cover only part of the keys (they fall back to English by
    design), so we don't require every language on every key - but no entry may
    carry a language code we don't declare (a typo'd locale filename, say)."""
    for key, translations in i18n._STRINGS.items():
        assert translations.get("en"), f"{key} has no English source"
        assert set(translations) == {"en"}, f"{key}: other languages live in locale/"
    files = {p.stem for p in (pathlib.Path(i18n.__file__).parent / "locale").glob("*.json")
             if not p.name.startswith("_")}
    assert files == set(i18n._NATIVE_NAMES), "a locale file and its declaration differ"


def test_placeholders_match_across_languages():
    for key, translations in i18n._STRINGS.items():
        en_ph = set(re.findall(r"\{(\w+)\}", translations["en"]))
        for code in i18n.LANGUAGES:
            text = i18n._table(code).get(key, translations["en"])
            ph = set(re.findall(r"\{(\w+)\}", text))
            assert ph == en_ph, f"{key}[{code}] placeholders {ph} != {en_ph}"


def test_set_and_current_language():
    i18n.set_language("sv")
    assert i18n.current_language() == "sv"
    assert i18n.tr("nav_movies") == "Filmer"
    i18n.set_language("en")
    assert i18n.tr("nav_movies") == "Movies"


def test_format_substitution():
    i18n.set_language("en")
    assert i18n.tr("status_playing", title="CNN") == "Playing: CNN"


def test_unknown_language_falls_back_to_english():
    i18n.set_language("xx")
    assert i18n.tr("nav_tv") == "TV"
    i18n.set_language("en")


def test_i18n_status_tool_reports_all_locales_healthy():
    # The contributor-facing health tool must stay runnable and, with the
    # shipped locales, report a clean bill (exit 0 = no incomplete/stray/
    # placeholder issues). This doubles as a guard that every locale is sound.
    import importlib.util
    import os

    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "tools", "i18n_status.py")
    spec = importlib.util.spec_from_file_location("i18n_status", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod._table(i18n.base_string_keys()) == 0


def test_locale_dir_found_under_frozen_bundle_root(tmp_path, monkeypatch):
    """In a PyInstaller build the modules live in an archive, so __file__ has
    no locale/ beside it; the files are unpacked under sys._MEIPASS instead.
    _locale_dir must fall back there or the picker collapses to English-only
    (the 1.0.0 packaging regression this guards against)."""
    import os

    # A bundle root that holds dopeiptv/locale/, and a bogus module path with
    # nothing beside it (mimics __file__ pointing into the frozen archive).
    (tmp_path / "dopeiptv" / "locale").mkdir(parents=True)
    (tmp_path / "dopeiptv" / "locale" / "sv.json").write_text("{}")
    monkeypatch.setattr(i18n, "__file__", str(tmp_path / "nope" / "i18n.py"))
    monkeypatch.setattr(i18n._sys, "_MEIPASS", str(tmp_path), raising=False)

    assert i18n._locale_dir() == os.path.join(
        str(tmp_path), "dopeiptv", "locale")


def test_serbian_is_written_in_one_script():
    """The app's Serbian is Latin ("Podešavanja"); strings added later in
    Cyrillic made one window read in two alphabets."""
    import json
    import os

    path = os.path.join(os.path.dirname(i18n.__file__), "locale", "sr.json")
    with open(path, encoding="utf-8") as fh:
        strings = json.load(fh)
    cyrillic = sorted(k for k, v in strings.items()
                      if isinstance(v, str) and re.search("[Ѐ-ӿ]", v))
    assert not cyrillic, cyrillic


def _child(code: str) -> str:
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         timeout=60, cwd=pathlib.Path(__file__).parent.parent)
    assert out.returncode == 0, out.stderr[-2000:]
    return out.stdout


#: Which locale files a program opens, in order.
_OPENED = """
import builtins, os
opened = []
real = builtins.open
def seen(name, *a, **k):
    if os.path.basename(os.path.dirname(str(name))) == "locale":
        opened.append(os.path.basename(str(name)))
    return real(name, *a, **k)
builtins.open = seen
from dopeiptv import i18n
"""


def test_only_the_language_in_use_is_read():
    """All 26 files read in every process took more of the start than any
    other module of the app's, and 19 MB."""
    assert _child(_OPENED + """
assert opened == [] and len(i18n.LANGUAGES) == 27, opened
assert list(i18n.LANGUAGES) == ["en", *i18n._NATIVE_NAMES]
i18n.set_language("sv")
assert i18n.tr("nav_movies") == "Filmer" and i18n.tr("settings_title") != "?settings_title"
i18n.set_language("ar")                     # another picked while it runs
assert i18n.is_rtl() and i18n.tr("nav_movies") not in ("Filmer", "Movies")
assert i18n.english_of(i18n.tr("nav_movies")) == "Movies"
i18n.set_language("sv")
assert not i18n.is_rtl() and i18n.english_of("Filmer") == "Movies"
# The web player's page in the browser's language, the app's own left alone.
assert i18n.tr_in(i18n.language_of("de-AT,de;q=0.9"), "nav_movies") == "Filme"
assert i18n.tr("nav_movies") == "Filmer" and i18n.tr_in("en", "nav_movies") == "Movies"
assert i18n.tr_in("xx", "nav_movies") == "Movies"
i18n.set_language("en")
assert i18n.tr("nav_movies") == "Movies"
print(opened)
""").strip() == "['sv.json', 'ar.json', 'de.json']"


def test_many_threads_ask_first_and_each_gets_its_words():
    """The server's threads ask for a language nobody has read yet."""
    assert _child(_OPENED + """
import threading
go = threading.Barrier(16)
said = []
def ask():
    go.wait()
    said.append((i18n.tr_in("sv", "nav_movies"), i18n.tr_in("de", "nav_movies")))
threads = [threading.Thread(target=ask) for _ in range(16)]
for t in threads: t.start()
for t in threads: t.join()
assert said == [("Filmer", "Filme")] * 16, said
print(sorted(opened))
""").strip() == "['de.json', 'sv.json']"


def _own_locales(tmp_path, monkeypatch) -> pathlib.Path:
    """The app's locale files in a folder of the test's, nothing read yet."""
    folder = tmp_path / "locale"
    shutil.copytree(pathlib.Path(i18n.__file__).parent / "locale", folder)
    monkeypatch.setattr(i18n, "_locale_dir", lambda: str(folder))
    monkeypatch.setattr(i18n, "_TABLES", {"en": {}})
    monkeypatch.setattr(i18n, "_ENGLISH_OF", {})
    return folder


def test_a_file_that_cannot_be_read_is_english_never_an_error(tmp_path, monkeypatch):
    folder = _own_locales(tmp_path, monkeypatch)
    for broken in ("{not json", "[1, 2]", "[" * 100_000):
        (folder / "sv.json").write_text(broken, encoding="utf-8")
        i18n._TABLES.pop("sv", None)
        i18n.set_language("sv")
        assert i18n.current_language() == "en" and i18n.tr("nav_movies") == "Movies"
        assert i18n.tr_in("sv", "nav_movies") == "Movies"
    i18n.set_language("en")


def test_a_build_with_a_language_missing_or_thin_is_told(tmp_path, monkeypatch):
    """--self-check and the wheel's check go by this: the app itself reads
    only the language in use, so nothing else would notice."""
    folder = _own_locales(tmp_path, monkeypatch)
    assert i18n.broken_languages() == []
    (folder / "fr.json").unlink()
    (folder / "ko.json").write_text("{", encoding="utf-8")
    (folder / "th.json").write_text('{"nav_movies": "x"}', encoding="utf-8")
    assert sorted(i18n.broken_languages()) == ["fr", "ko", "th"]
    root = pathlib.Path(__file__).parent.parent
    for check in ("dopeiptv/app.py", ".github/workflows/release.yml"):
        assert "broken_languages()" in (root / check).read_text(encoding="utf-8"), check
