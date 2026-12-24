#!/usr/bin/env python3
"""The names of settings, pages and buttons in the help answers follow the
app's when a release changes them.

    tools/help_names.py --was <the app at the last release> --app <at the new one> [--fix]

An answer names what the app shows in bold: <b>Settings → General</b>. The
site describes the version people have, so a name a release words anew in a
language (dopeiptv/locale/<lang>.json) is changed in that language's answers.
A bold name is changed only where the English answer names that very text of
the app, the translation says it as the app did (--was), and the app
(--app) has one new wording for it. What it finds is printed; --fix writes it.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LANG = os.path.join(os.path.dirname(HERE), "site", "lang")
BOLD = re.compile(r"(?<=<b>)(.*?)(?=</b>)", re.S)
ARROW = re.compile(r"(\s*[→←]\s*)")
_READ = ("import json, sys; sys.path.insert(0, sys.argv[1]); from dopeiptv import i18n; "
         "t = max((v for v in vars(i18n).values() if isinstance(v, dict)), key=len); "
         "print(json.dumps({k: v['en'] if isinstance(v, dict) else v for k, v in t.items()}))")

#: English text -> what the app calls it in one language (a text may be there twice).
Names = dict[str, set[str]]


def _shown(text: str) -> str:
    """A name of the app's as an answer's HTML has it."""
    return html.escape(text.strip(), quote=False)


def app_names(app: str) -> dict[str, Names]:
    """Each language's names in the app at *app*."""
    got = subprocess.run([sys.executable, "-c", _READ, os.path.abspath(app)], check=True,
                         capture_output=True, text=True)
    english = json.loads(got.stdout)
    folder = os.path.join(app, "dopeiptv", "locale")
    out: dict[str, Names] = {}
    for name in sorted(os.listdir(folder)):
        if name.endswith(".json"):
            with open(os.path.join(folder, name), encoding="utf-8") as fh:
                texts = json.load(fh)
            names = out[name[:-5]] = {}
            for key, text in english.items():
                if texts.get(key):
                    names.setdefault(_shown(text), set()).add(_shown(texts[key]))
    return out


def renamed(english: str, theirs: str, was: Names, now: Names) -> tuple[str, list[tuple[str, str]]]:
    """*theirs* with the names the app changed, and those: (said, says now)."""
    change: dict[str, set[str]] = {}
    keep: set[str] = set()
    for bold in BOLD.findall(english):
        for name in ARROW.split(bold)[::2]:
            new = now.get(name.strip(), set())
            keep |= new
            for old in was.get(name.strip(), set()) - new:
                change.setdefault(old, set()).update(new)
    done: list[tuple[str, str]] = []

    def one(m: re.Match) -> str:
        parts = ARROW.split(m.group(1))
        for i in range(0, len(parts), 2):
            said = parts[i].strip()
            new = change.get(said, set())
            if len(new) == 1 and said not in keep:
                says = next(iter(new))
                parts[i] = parts[i].replace(said, says)
                done.append((said, says))
        return "".join(parts)
    return BOLD.sub(one, theirs), done


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--was", required=True)
    p.add_argument("--app", required=True)
    p.add_argument("--fix", action="store_true")
    args = p.parse_args()
    was, now = app_names(args.was), app_names(args.app)
    with open(os.path.join(LANG, "en.json"), encoding="utf-8") as fh:
        english = json.load(fh)
    count = 0
    for lang in now:
        path = os.path.join(LANG, f"{lang}.json")
        with open(path, encoding="utf-8") as fh:
            raw = fh.read()
        words = json.loads(raw)
        for key, text in english.items():
            if not key.startswith("help_") or key not in words:
                continue
            new, done = renamed(text, words[key], was.get(lang, {}), now[lang])
            for said, says in done:
                count += 1
                print(f"{lang} {key}: {said!r} -> {says!r}")
            if done:
                # The value alone, so the file's own lines stay as they are.
                raw = raw.replace(json.dumps(words[key], ensure_ascii=False),
                                  json.dumps(new, ensure_ascii=False))
        json.loads(raw)
        if args.fix:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(raw)
    print(f"{count} names" + (" changed" if args.fix else " to change (--fix writes them)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
