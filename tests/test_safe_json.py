"""JSON from outside held to one depth whatever Python reads.

Python 3.11's json stopped a document nested about a thousand deep; from
3.12 it reads one many thousands deep, and a reader that walked what it got
(a Plex tune answer) went over the recursion limit - CI, on 3.12, found it.
``Response.json()`` now refuses a document deeper than core/safe_json's
MAX_DEPTH on every Python."""
import json

import pytest

from dopeiptv.core import safe_json
from dopeiptv.providers import plex


def nested(depth: int):
    doc: object = 1
    for _ in range(depth):
        doc = {"a": [doc]}
    return doc


def test_deeper_than_counts_lists_and_objects_without_recursion():
    assert not safe_json.deeper_than(1)
    assert not safe_json.deeper_than({"a": 1})
    assert safe_json.deeper_than(nested(60), 100)            # 120 levels
    assert not safe_json.deeper_than(nested(40), 100)
    assert safe_json.deeper_than(nested(20_000))             # no RecursionError
    wide = {"rows": [{"id": i, "tags": ["x"]} for i in range(100_000)]}
    assert not safe_json.deeper_than(wide)


def test_an_answer_nested_deeper_than_any_is_no_json(monkeypatch):
    from dopeiptv.core import _lazy_requests
    r = _lazy_requests._classes()["Response"]()      # what every answer becomes
    r.status_code = 200
    r._content = ("[" * 5000 + "]" * 5000).encode()
    r.encoding = "utf-8"
    with pytest.raises(ValueError):
        r.json()
    r._content = json.dumps(nested(10)).encode()
    assert r.json() == nested(10)


def test_a_plex_tune_answer_thousands_deep_is_read_without_recursion():
    deep = nested(5000)
    assert plex._find_session(deep) == ""
    found = {"MediaContainer": {"a": [deep, {"key": "/livetv/sessions/abc"}]}}
    assert plex._find_session(found) == "/livetv/sessions/abc"
    # The answer's own order: the first session in it.
    two = {"x": [{"key": "/livetv/sessions/one"}], "y": {"key": "/livetv/sessions/two"}}
    assert plex._find_session(two) == "/livetv/sessions/one"


# -- loads: json.loads held to one depth on every Python ---------------------------

def _nested(depth):
    doc = []
    for _ in range(depth - 1):
        doc = [doc]
    return doc


def test_loads_reads_what_json_reads():
    assert safe_json.loads('{"a": [1, {"b": 2}]}') == {"a": [1, {"b": 2}]}
    assert safe_json.loads(b'[1, 2]') == [1, 2]


def test_loads_refuses_one_nested_too_deep_whatever_json_does(monkeypatch):
    # 3.11-3.13: json gives up with a RecursionError; 3.14 reads it all.
    deep = "[" * 100_000 + "]" * 100_000
    with pytest.raises(ValueError):
        safe_json.loads(deep)
    with pytest.raises(safe_json.TooDeep):
        safe_json.loads(deep)
    # A json that reads it all, as 3.14's does: refused all the same.
    monkeypatch.setattr(safe_json.json, "loads", lambda _t: _nested(safe_json.MAX_DEPTH + 1))
    with pytest.raises(safe_json.TooDeep):
        safe_json.loads("[]")
    monkeypatch.setattr(safe_json.json, "loads", lambda _t: _nested(safe_json.MAX_DEPTH))
    assert safe_json.loads("[]") == _nested(safe_json.MAX_DEPTH)


def test_the_readers_of_outside_json_take_it_through_loads():
    # Each reader that refused "[[[[..." by Python's RecursionError alone:
    # 3.14 lets it through, so they read through safe_json.loads.
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent / "dopeiptv"
    for rel in ("providers/jellyfin.py", "core/sync.py", "core/rec_claims.py", "core/backup.py",
                "core/downloads.py", "core/instance.py", "core/url_rewrite.py", "core/mitt.py",
                "core/series_view.py", "core/together.py", "core/teletext_subs.py",
                "core/site_out.py"):
        text = (root / rel).read_text(encoding="utf-8")
        assert "safe_json.loads(" in text, rel
