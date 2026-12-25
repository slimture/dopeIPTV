"""People on the Search page (ui/search_page.py, ui/mw_search_all.py,
providers/metadata.py: TmdbClient.search_people, people_of,
PosterResolver.find_people).

- TMDB is asked for what was typed only once People's chip is picked - the
  row under All offers it and says TMDB is asked; typing alone sends
  nothing. Not offered where TMDB is turned off or offline mode is on.
- What is sent is the words typed, the key and no adult entries - nothing
  else; nothing of it is kept.
- TMDB's answer is read as from outside: an id in range, one plain line of
  name, a photo only on TMDB's picture server by a path of its own form,
  at most three titles, at most PEOPLE_MAX people.
- An answer for words no longer typed is not shown; a person picked opens
  their titles at the source with their photo.
"""
from __future__ import annotations

import pytest

from dopeiptv.providers import metadata
from dopeiptv.providers.metadata import PEOPLE_MAX, TmdbClient, people_of

BASE = TmdbClient.PROFILE_IMG_BASE


def test_tmdbs_people_are_read_as_from_outside():
    answer = {"results": [
        {"id": 31, "name": "Tom  Hanks\n", "profile_path": "/xndWFsBlClOJFRdhSt4NBwiPq2o.jpg",
         "known_for": [{"title": "Forrest Gump"}, {"name": "Band of Brothers"},
                       {"title": "Cast Away"}, {"title": "Big"}]},
        {"id": 31, "name": "Again"},                                     # the same id once
        {"id": True, "name": "A bool is no id"},
        {"id": 10 ** 13, "name": "Out of range"},
        {"id": -4, "name": "Negative"},
        {"id": "7", "name": "A text id"},
        {"id": 8, "name": ""},
        {"id": 9, "name": "Adult", "adult": True},
        {"id": 10, "name": "Elsewhere", "profile_path": "//evil.example/x.jpg"},
        {"id": 11, "name": "Up", "profile_path": "/../../etc/passwd.jpg"},
        {"id": 12, "name": "Odd", "profile_path": "/a.jpg?x=1", "known_for": "Forrest Gump"},
        {"id": 13, "name": "X" * 500, "known_for": [{"title": ["no"]}, 5, {"title": "Y" * 500}]},
        "no person",
    ]}
    people = people_of(answer)
    assert [p["id"] for p in people] == [31, 10, 11, 12, 13]
    tom = people[0]
    assert tom["name"] == "Tom Hanks"
    assert tom["photo"] == BASE + "/xndWFsBlClOJFRdhSt4NBwiPq2o.jpg"
    assert tom["known_for"] == ["Forrest Gump", "Band of Brothers", "Cast Away"]
    assert all(p["photo"] == "" for p in people[1:])                     # nothing of theirs fetched
    assert people[3]["known_for"] == []
    assert len(people[4]["name"]) == metadata.PERSON_TEXT_MAX
    assert people[4]["known_for"] == ["Y" * metadata.PERSON_TEXT_MAX]
    many = {"results": [{"id": i + 1, "name": f"P{i}"} for i in range(60)]}
    assert len(people_of(many)) == PEOPLE_MAX
    for odd in (None, [], "x", {"results": None}, {"results": {"id": 1}}, {"results": [[]]}):
        assert people_of(odd) == []


def test_only_the_words_typed_go_to_tmdb(monkeypatch):
    asked = []

    class Answer:
        def raise_for_status(self):
            pass

        def json(self):
            return {"results": [{"id": 1, "name": "Ann"}]}

    class Requests:
        @staticmethod
        def get(url, params=None, timeout=None, **kw):
            asked.append((url, dict(params or {}), kw))
            return Answer()

    monkeypatch.setattr(metadata, "requests", Requests)
    got = TmdbClient("k").search_people("tom " * 100)
    assert got == [{"id": 1, "name": "Ann", "photo": "", "known_for": []}]
    (url, params, kw), = asked
    assert url == f"{TmdbClient.BASE}/search/person" and kw == {}
    assert set(params) == {"api_key", "query", "include_adult"}
    assert params["include_adult"] == "false"
    assert len(params["query"]) == metadata.PEOPLE_QUERY_MAX


def test_nothing_is_asked_offline_or_without_words(monkeypatch):
    from dopeiptv.core import offline
    calls = []

    class Client:
        def search_people(self, q):
            calls.append(q)
            return []

    resolver = metadata.PosterResolver.__new__(metadata.PosterResolver)
    resolver.client = Client()
    resolver.pool = None
    monkeypatch.setattr(offline, "on", lambda: True)
    assert resolver.find_people("tom", lambda _p: None) is False
    monkeypatch.setattr(offline, "on", lambda: False)
    assert resolver.find_people("   ", lambda _p: None) is False
    assert calls == []


@pytest.fixture(scope="module")
def app():
    pytest.importorskip("PyQt6")
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _rows(page):
    return [(r.kind, r.group) for r in page.model.rows]


def test_the_page_asks_only_once_people_is_picked(app):
    from dopeiptv.ui.search_page import PEOPLE, SearchPage
    page = SearchPage()
    wanted, opened = [], []
    page.people_wanted.connect(wanted.append)
    page.person_activated.connect(opened.append)
    assert page.chips[PEOPLE].isHidden()                                  # not until TMDB is known
    page.set_query("tom")
    assert ("ask", PEOPLE) not in _rows(page) and wanted == []
    page.set_people_on(True)
    assert not page.chips[PEOPLE].isHidden()
    rows = page.model.rows
    ask = next(r for r in rows if r.kind == "ask")
    assert "tom" in ask.text and "TMDB" in ask.text
    assert wanted == []                                                    # typing alone sends nothing
    page.set_query("tom h")
    assert wanted == []
    page._chosen(ask)                                                     # the person's own choice
    assert page.filter == PEOPLE and wanted == ["tom h"]
    page.people_asking("tom h")
    assert ("note", PEOPLE) in _rows(page)
    page.show_people("tom", [{"id": 1, "name": "Old answer"}])            # words no longer typed
    assert not any(r.kind == "person" for r in page.model.rows)
    people = [{"id": i, "name": f"Tom {i}", "photo": "", "known_for": ["Big"]} for i in range(1, 6)]
    page.show_people("tom h", people)
    persons = [r for r in page.model.rows if r.kind == "person"]
    assert len(persons) == 5
    assert page.model.data(page.model.index(page.model.rows.index(persons[0]), 0)) == "Tom 1, Known for Big"
    page._chosen(persons[1])
    assert opened == [people[1]]
    # Under All: a few, then "Show all"; nothing asked again for the same words.
    page.set_filter("all")
    kinds = _rows(page)
    assert kinds.count(("person", PEOPLE)) == 3 and ("more", PEOPLE) in kinds
    page.set_filter(PEOPLE)
    assert wanted == ["tom h"]
    # New words while People is picked: asked for them.
    page.set_query("meryl")
    assert wanted == ["tom h", "meryl"]
    page.show_people("meryl", None)
    note = next(r for r in page.model.rows if r.kind == "note")
    assert note.text and "TMDB" in note.text
    page.show_people("meryl", [])
    assert next(r for r in page.model.rows if r.kind == "note").text != note.text
    # Turned off (TMDB off, offline): People goes, All is picked again.
    page.set_people_on(False)
    assert page.filter == "all" and page.chips[PEOPLE].isHidden()
    assert all(g != PEOPLE for _k, g in _rows(page))
    page.set_query("x")
    assert wanted == ["tom h", "meryl"]


def test_the_window_asks_tmdb_for_the_newest_words_and_opens_the_person(app, monkeypatch):
    from dopeiptv.core import offline
    from dopeiptv.ui.mw_search_all import _SearchAllMixin
    from dopeiptv.ui.search_page import PEOPLE, SearchPage

    class Resolver:
        def __init__(self):
            self.asked = []

        def find_people(self, q, cb):
            self.asked.append((q, cb))
            return True

    class Timer:
        def __init__(self):
            self.started = 0
            self.timeout = self

        def setSingleShot(self, _v):
            pass

        def setInterval(self, _v):
            pass

        def connect(self, fn):
            self.fn = fn

        def start(self):
            self.started += 1

    class Window(_SearchAllMixin):
        def __init__(self):
            self.tmdb = Resolver()
            self._search_page = SearchPage()
            self.opened = []

        def _sa_new_timer(self):
            return Timer()

        def _open_person_page(self, name, pid=None, photo=""):
            self.opened.append((name, pid, photo))

    monkeypatch.setattr(offline, "on", lambda: False)
    w = Window()
    page = w._search_page
    page.people_wanted.connect(w._sa_people_wanted)
    page.person_activated.connect(w._sa_person)
    page.set_people_on(w._sa_people_ok())
    page.set_query("tom")
    page.set_filter(PEOPLE)
    page.set_query("tom hanks")
    assert w.tmdb.asked == []                                             # only once typing rested
    w._sa_people_timer.fn()
    (q, cb), = w.tmdb.asked
    assert q == "tom hanks"
    page.set_query("tom hanks x")                                        # typed on before the answer
    cb([{"id": 3, "name": "Late", "photo": "", "known_for": []}])
    assert not any(r.kind == "person" for r in page.model.rows)
    w._sa_people_timer.fn()
    q2, cb2 = w.tmdb.asked[-1]
    assert q2 == "tom hanks x"
    cb2([{"id": 31, "name": "Tom Hanks", "photo": BASE + "/a.jpg", "known_for": []}])
    person = next(r for r in page.model.rows if r.kind == "person")
    page._chosen(person)
    assert w.opened == [("Tom Hanks", 31, BASE + "/a.jpg")]
    # TMDB turned off, or offline: not offered, nothing asked.
    w.tmdb = None
    assert w._sa_people_ok() is False
    w.tmdb = Resolver()
    monkeypatch.setattr(offline, "on", lambda: True)
    assert w._sa_people_ok() is False
    w._sa_people_ask()
    assert w.tmdb.asked == [] and page.filter == "all"


def test_the_chips_wrap_on_a_narrow_pane(app):
    """A pane narrower than the chips in a row: each keeps its whole label and
    goes on the next line, never squeezed into the others' room."""
    from dopeiptv import i18n
    from dopeiptv.ui.search_page import SearchPage
    i18n.set_language("it")
    try:
        page = SearchPage()
        page.set_people_on(True)
        page.retranslate()
        page.resize(280, 500)
        page.show()
        app.processEvents()
        chips = list(page.chips.values())
        for chip in chips:
            assert chip.width() >= chip.sizeHint().width(), chip.text()
            assert chip.geometry().right() <= page.width(), chip.text()
        assert len({chip.y() for chip in chips}) > 1
        for i, a in enumerate(chips):
            assert not any(a.geometry().intersects(b.geometry()) for b in chips[i + 1:]), a.text()
        page.close()
    finally:
        i18n.set_language("en")
