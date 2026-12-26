"""The player's own settings and scripts speak every language of the app: what
explains them is in i18n.py, and Swedish and English beside each other in the
code is the scripts' own language and nothing else."""
import ast
import json
import pathlib
import re

import pytest

from dopeiptv import i18n
from dopeiptv.core import own_script as lang
from dopeiptv.core import own_settings as own
from dopeiptv.core.own_script import ScriptError, read

PACKAGE = pathlib.Path(i18n.__file__).parent
MODULES = [PACKAGE / "core" / f"own_{name}.py" for name in ("words", "settings", "script", "script_help", "script_run", "script_store")]
MODULES += [PACKAGE / "ui" / f"own_{name}.py" for name in ("pages", "scripts")]
KEYS = [k for k in i18n.base_string_keys() if k.startswith("own_")]


@pytest.fixture(autouse=True)
def _language():
    was = i18n.current_language()
    yield
    i18n.set_language(was)


def _words(text: str) -> set[str]:
    return set(re.findall(r"[^\W\d_]+", text.casefold()))


def _language_words() -> set[str]:
    """Every word a script or a heading may be written with."""
    texts = [t for p in (*lang.EVENTS, *lang.TIMES, *lang.COMMANDS) for t in (p.sv, p.en)]
    texts += [w for words, _own in lang.VALUES.values() for w in words]
    texts += [w for table in (lang.TERMS, own.KINDS) for words in table.values() for w in words]
    texts += [w for _op, words in lang._COMPARE for w in words]
    texts += [*lang._KEYWORDS, *lang._FIXED, *own._ALL, *own._YES, own._NAMED.pattern]
    # Names a person gives, in the help's and the examples' own lines.
    texts += ["namn name inställning setting försök tries reserv spare note say line account other back channel menu done failed SVT HD SD Ctrl Alt Right",
              "sträck fyll"]
    return set().union(*map(_words, texts))


def _docstrings(tree: ast.AST) -> set[int]:
    return {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef)) and n.body and isinstance(n.body[0], ast.Expr)}


def two_languages(source: str) -> list[str]:
    """What *source* says in words of its own that are not a script's."""
    known, tree = _language_words(), ast.parse(source)
    docs, found = _docstrings(tree), []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "written":
            for part in (c for a in node.args for c in ast.walk(a)):
                if isinstance(part, ast.Constant) and isinstance(part.value, str) and _words(part.value) - known:
                    found.append(part.value)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            if any(re.search("[åäö]", w) for w in _words(node.value) - known):
                found.append(node.value)
        elif isinstance(node, ast.Name) and node.id in ("say", "swedish"):
            found.append(node.id)
    return found


def test_nothing_is_said_in_two_languages_alone():
    for path in MODULES:
        source = path.read_text(encoding="utf-8")
        assert not two_languages(source), path.name
        assert path.name == "own_words.py" or "current_language" not in source, path.name


def test_the_look_for_it_finds_it():
    assert two_languages('x = say("Raden är tom.", "The line is empty.")')
    assert two_languages('x = ("Bilden är för stor", "The picture is too big")')
    assert two_languages('x = written("Nothing plays", "Nothing plays")')
    assert not two_languages('x = written("när kanalen byts", "when the channel changes")')


def test_every_language_has_every_word_with_what_goes_in_it():
    assert len(KEYS) > 300
    for code in i18n._NATIVE_NAMES:
        words = json.loads((PACKAGE / "locale" / f"{code}.json").read_text(encoding="utf-8"))
        assert not [k for k in KEYS if not words.get(k, "").strip()], code
        for key in KEYS:
            wanted, got = (sorted(re.findall(r"\{\w*\}", t)) for t in (i18n.english(key), words[key]))
            assert wanted == got, f"{key} [{code}]"


WRONG = ('when the channel changed\n pause', 'when the channel changes\n show hi', 'when the channel changes\n show "hi', 'pause',
         'when the channel changes\n if volume > 3\n  pause', 'when the channel changes do set timeshift to 3',
         'when the channel changes do set nonsense to 3', 'when the channel changes\n let volume be 3', 'when the key "Esc" is pressed do pause',
         'when the key "Ctrl+J, F8" is pressed do pause', 'every 1 second do pause', 'every day at noon do pause', 'when the channel changes\n show 3 $',
         'when the channel changes do end', 'when the channel changes\n repeat 3\n end', 'when the channel changes\n show (1', 'when nothing\n pause',
         'when the channel changes, if volume is between 1 do pause', 'when the channel changes do show', 'let a be 1',
         'when the channel changes\n show 25:00', 'when the channel changes\nelse', 'when the channel changes do pause pause', 'x' * 30_000)
LINES = "\n".join(("txt-size = 1", "text-size = 9", "text-size", "sub-scale = 1", "proxy = x", "clearkey = x", "simulate = x", "reconnect = x", "start = 1",
                   "text-color = x", "zoom = x", "aspect = x", "crop = x", "equalizer = x", "passthrough = x", "audio-language = x", "hwdec = atuo",
                   "timeshift = 1.5", "speed = 1", "speed = 2", "audio-output = " + "x" * 300, "speed = " + "1" * 600, "[flim]", "speed = 1", "[movie"))


@pytest.mark.parametrize("code", list(i18n.LANGUAGES))
def test_every_message_is_whole_in_every_language(code):
    i18n.set_language(code)
    said = []
    for script in WRONG:
        with pytest.raises(ScriptError) as e:
            read(script)
        said.append(str(e.value))
    problems = own.parse(LINES).problems
    assert len(problems) == 24
    said += [*map(str, problems), own.help_text(), own.translate("vf=x\nscript=y\nvolume=1\nfs\ncache=1\nsub-x=1\nzzz=1\nhwdec=\n%%\n[a]\nsub-scale=99").text]
    for choice in own.CHOICES.values():
        said += [own.said(choice.values), own.said(choice.usual), choice.about]
    for text in said:
        assert text and not re.search(r"[{}]|(?<!\w)\?own_", text), text
    # A script's own words are never put into another language.
    assert ('"when"' if code == "en" else "när" if code == "sv" else "when") in said[3]
