"""core/outside_text.py: words from outside cleaned by one rule everywhere."""

from __future__ import annotations

import pytest

from dopeiptv.core import outside_text, server_devices, server_link
from dopeiptv.services import server_rec, server_sessions

CASES = [
    ("  Living   room ", "Living room"),
    ("a\x1b[31mb", "a[31mb"),                    # a terminal's escape
    ("abc\u202edef", "abcdef"),                  # a right-to-left override
    ("one\ntwo\u2028three", "onetwothree"),
    ("a\u00a0\u3000b", "a b"),                   # other spaces are spaces
    ("\ue000\ud800x", "x"),                      # private use, half a pair
    ("Kök å 日本 العربية", "Kök å 日本 العربية"),
    (" \u200b ", ""),
    (None, ""), (5, ""), (b"x", ""), (["x"], ""),
]


@pytest.mark.parametrize("said, kept", CASES)
def test_words_from_outside_are_kept_by_one_rule(said, kept):
    assert outside_text.clean(said, 40) == kept
    for take in (server_link.text, server_sessions.plain, server_rec._text,
                 server_devices.clean_name):
        assert take(said) == kept


def test_no_more_than_the_length_asked_for_and_never_ends_in_a_space():
    assert outside_text.clean("x" * 100, 7) == "x" * 7
    assert outside_text.clean("abc def", 4) == "abc"
    assert outside_text.clean("\x00" * 40 + "x", 10) == ""     # read to four times it


def test_each_keeps_its_own_length_and_default():
    long = "x" * 5000
    assert len(server_link.text(long)) == server_link.TEXT_MAX
    assert len(server_sessions.plain(long)) == server_sessions.TITLE_MAX
    assert len(server_rec._text(long)) == server_rec.TITLE_MAX
    assert len(server_devices.clean_name(long)) == server_devices.NAME_MAX
    assert server_devices.clean_name("\n", "a device") == "a device"


def test_the_rule_is_written_once():
    import ast
    import pathlib
    root = pathlib.Path(outside_text.__file__).parent.parent
    copies = []
    for path in root.rglob("*.py"):
        for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(n, (ast.Tuple, ast.Set, ast.List)) and {"Cc", "Cf", "Zl", "Zp", "Cs"} <= {
                    getattr(e, "value", None) for e in n.elts}:
                copies.append(path.name)
    assert copies == ["outside_text.py"]
