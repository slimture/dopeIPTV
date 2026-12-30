#!/usr/bin/env python3
"""Tests for what the admins do among themselves with a report (feedback.py's
desk: who has it in hand, notes, back to do, the saved answers, the search,
the guard against two answers at once) and its routes in donate.py - and that
none of it reaches the apps, whose requests and answers stay as they were for
every version already out there.

Plain Python: ``python3 donate/test_feedback_desk.py`` runs them all (pytest
finds them too). Everything in a temporary directory; the service on
127.0.0.1 for the HTTP part.
"""

from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import feedback  # noqa: E402
from test_feedback_threads import CODE, _admin_post, _feedback, _follow, _fresh, _report  # noqa: E402
from test_official import _admin_get, _call, _service  # noqa: E402

SECRET = "nobody outside may read this"


def _one(d: str, rid: str) -> dict:
    return next(i for i in feedback.summary(d, 0)["items"] if i["id"] == rid)


def _error(d: str, text: str = "boom") -> tuple[str, str]:
    status, got = feedback.accept(d, {"kind": "error", "version": "1.6.3", "os": "Linux", "reply": CODE,
                                      "text": f"Kind: error\n\nError:\nTraceback:\nValueError: {text}\n"}, "official")
    assert status == 200
    return got["id"], feedback.summary(d, 0)["groups"][0]["key"]


def test_who_has_it_the_notes_and_the_way_back_to_do():
    d = _fresh()
    rid = _report(d)
    assert (_one(d, rid)["who"], _one(d, rid)["todo"], _one(d, rid)["notes"]) == ("", False, 0)
    assert feedback.assign(d, rid, "anna") and _one(d, rid)["who"] == "anna"
    assert not feedback.assign(d, rid, "no such <name>") and not feedback.assign(d, "../x", "anna")
    assert feedback.assign(d, rid, "") and _one(d, rid)["who"] == ""
    assert feedback.note(d, rid, "  Seen before  ", "anna") and not feedback.note(d, rid, "   ", "anna")
    got = feedback.item(d, rid)["notes"]
    assert [(n["by"], n["text"]) for n in got] == [("anna", "Seen before")]
    assert not feedback.note_delete(d, rid, got[0]["id"], "bo")               # another's
    assert feedback.note_delete(d, rid, got[0]["id"], "anna") and feedback.item(d, rid)["notes"] == []
    # Done, back to do, done again.
    assert feedback.archive(d, rid, True) and _one(d, rid)["archived"]
    assert feedback.todo(d, rid) and (_one(d, rid)["archived"], _one(d, rid)["todo"]) == (False, True)
    assert feedback.archive(d, rid, True) and (_one(d, rid)["archived"], _one(d, rid)["todo"]) == (True, False)


def test_a_fixed_problem_that_comes_again_is_new_again():
    d = _fresh()

    def send(version, text):
        feedback._seen.clear() if hasattr(feedback, "_seen") else None
        assert feedback.accept(d, {"kind": "crash", "version": version, "os": "Linux", "text": text}, "official")[0] == 200

    def stands(key):
        g = next(g for g in feedback.summary(d, 0)["groups"] if g["key"] == key)
        return g["state"], g["archived"]
    frame = "Fatal Python error: Bus error\n\nCurrent thread 0x1:\n  File \"/x/window.py\", line 9 in close\n"
    send("2.0.3", frame)
    key = feedback.summary(d, 0)["groups"][0]["key"]
    for put_away in (lambda: feedback.mark(d, key, "fixed"), lambda: feedback.archive(d, key, True)):
        assert put_away()
        was = stands(key)
        assert was != ("new", False)
        send("2.0.3", frame + f"again {was}")
        send("2.0.2", frame + f"older {was}")
        assert stands(key) == was, "a version that had it: somebody has not updated"
        send("2.0.10" if was[0] == "fixed" else "2.1.0.625", frame + f"newer {was}")
        assert stands(key) == ("new", False), "a newer version has it"
    # Crashes outside Python share a row: the next one can be another crash.
    outside = "Fatal Python error: Segmentation fault\n\nThread 0x2 (most recent call first):\n  File \"/x/a.py\", line 1 in b\n"
    send("2.0.3", outside)
    other = next(g["key"] for g in feedback.summary(d, 0)["groups"] if g["key"] != key)
    assert feedback.mark(d, other, "fixed")
    send("2.0.3", outside + "another")
    assert stands(other) == ("new", False)


def test_an_answer_takes_it_in_hand_says_who_wrote_it_and_never_goes_twice():
    d = _fresh()
    rid = _report(d)
    feedback.todo(d, rid)
    assert feedback.add_reply(d, "report", rid, "thanks", by="anna", known=0)
    assert (_one(d, rid)["who"], _one(d, rid)["todo"]) == ("anna", False)
    try:
        feedback.add_reply(d, "report", rid, "note", "Me too", by="bo", known=0)
        raise AssertionError("answered twice")
    except feedback.Changed:
        pass
    got = feedback.item(d, rid)
    assert got["known"] == {"report": 1, "group": 0}
    assert [e.get("by") for e in got["conversation"]] == ["anna"]
    assert feedback.add_reply(d, "report", rid, "note", "Me too", by="bo", known=1)
    assert _one(d, rid)["who"] == "anna"                                      # hers still


def test_a_problem_s_notes_are_its_own_and_go_with_it():
    d = _fresh()
    rid, key = _error(d)
    assert feedback.note(d, key, "In the log since Monday", "anna")
    assert len(feedback.item(d, rid, key)["notes"]) == 1 and feedback.item(d, rid)["notes"] == []
    assert feedback.summary(d, 0)["groups"][0]["notes"] == 1
    assert feedback.delete(d, key, True) == 1
    assert feedback._desk(d)["case"] == {}


def test_the_saved_answers_are_shared_changed_and_deleted():
    d = _fresh()
    cid = feedback.canned_save(d, "", "Log", "Please turn on the log and try again.", "anna")
    assert cid and feedback.canned_save(d, "", "", "Words\nalone", "bo")
    assert [c["title"] for c in feedback.summary(d, 0)["canned"]] == ["Log", "Words alone"]
    assert feedback.canned_save(d, cid, "Log", "Other words", "bo") == cid
    assert feedback.summary(d, 0)["canned"][0]["text"] == "Other words"
    assert not feedback.canned_save(d, "nosuch", "x", "y", "bo") and not feedback.canned_save(d, "", "x", " ", "bo")
    assert feedback.canned_delete(d, cid) and not feedback.canned_delete(d, cid)


def test_the_search_reads_the_whole_conversation():
    d = _fresh()
    rid = _report(d, "The guide is empty after a while.")
    other = _report(d, "Lovely app", "beef" * 16)
    feedback.add_reply(d, "report", rid, "needinfo", "Which provider type?", by="anna")
    feedback.accept(d, _follow("An Xtream one, ÅTERIGEN"), "official")
    feedback.note(d, rid, "looks like the timezone fault", "anna")
    for q in ("GUIDE empty", "provider type", "återigen", "timezone", rid):
        assert feedback.find(d, q)["items"] == [rid], q
    assert feedback.find(d, "lovely")["items"] == [other]
    assert feedback.find(d, "  ") == {"items": [], "groups": []}
    err, key = _error(d, "zebra")
    assert feedback.find(d, "zebra") == {"items": [err], "groups": [key]}


def test_messages_about_the_same_thing_know_of_each_other():
    d = _fresh()
    texts = ["The subtitles are out of sync when I watch recordings", "Subtitles come two seconds late on every recording",
             "Lovely app, thank you", "Please add a sleep timer for the radio", "The guide is empty after an update",
             "Can you support CarPlay some day?", "Guide shows nothing at all since the last update"]
    ids = [_report(d, t, format(n, "064x")) for n, t in enumerate(texts)]
    like = {i["id"]: i.get("like", []) for i in feedback.summary(d, 0)["items"]}
    assert like[ids[0]] == [ids[1]] and like[ids[1]] == [ids[0]]
    assert like[ids[4]] == [ids[6]] and like[ids[6]] == [ids[4]]
    assert like[ids[2]] == like[ids[3]] == like[ids[5]] == []
    assert feedback.alike([]) == {}


def test_the_list_says_who_answered_last_and_when():
    d = _fresh()
    rid = _report(d)
    assert "told" not in _one(d, rid)
    feedback.add_reply(d, "report", rid, "thanks", by="anna")
    feedback.add_reply(d, "report", rid, "note", "And this", by="bo")
    assert _one(d, rid)["told"]["by"] == "bo" and _one(d, rid)["told"]["t"] > 0


def test_nothing_the_admins_keep_among_themselves_reaches_the_app_or_the_copies():
    d = _fresh()
    rid = _report(d)
    feedback.note(d, rid, SECRET, "annasname")
    feedback.canned_save(d, "", SECRET, SECRET, "annasname")
    feedback.add_reply(d, "report", rid, "needinfo", "Which version?", by="annasname")
    told = feedback.replies_for(d, [CODE])
    # The very keys every version of the app was told before.
    assert set(told[CODE][0]) == {"t", "code", "text", "open"}
    for out in (told, feedback.item(d, rid)["copy"], feedback.copies(d, [rid]), feedback.export(d, 0)):
        text = json.dumps(out)
        assert SECRET not in text and "annasname" not in text


def test_an_old_app_sends_asks_and_replies_as_it_always_did():
    srv, stats, donate = _service()
    feedback._seen.clear()
    try:
        mark = {"X-Dopeiptv-Report": "1"}
        # As 1.6.3 sent it: no build, no new field.
        status, got = _call(srv, "POST", "/feedback/report", None, _feedback("It stops"), headers=mark)
        assert status == 200 and set(got) == {"ok", "id"}
        rid = got["id"]
        ok = {"target": "report", "key": rid, "code": "needinfo", "text": "When?"}
        assert _admin_post(srv, donate, "/admin/feedback-reply", ok) == (200, {"ok": True})   # an old page: no "known"
        status, got = _call(srv, "POST", "/feedback/replies", None, {"codes": [CODE]}, headers=mark)
        answers = (got.get("replies") or got).get(CODE)
        assert status == 200 and answers[0]["text"] == "When?" and "by" not in answers[0], got
        status, got = _call(srv, "POST", "/feedback/report", None, _follow("At night"), headers=mark)
        assert status == 200 and _one(stats, rid)["waiting"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_the_routes_are_the_signed_in_admins_alone():
    srv, stats, donate = _service()
    feedback._seen.clear()
    try:
        rid = _report(stats)

        def say(what, body, **kw):
            return _admin_post(srv, donate, "/admin/feedback-" + what, body, **kw)
        for what in ("todo", "assign", "note", "canned", "find", "here"):
            assert "/admin/feedback-" + what in donate.ADMIN_POST
            assert say(what, {"key": rid}, signed_in=False)[0] == 401
            assert say(what, {"key": rid}, origin=False)[0] == 403
        status, got = _admin_get(srv, "/admin/feedback?days=0")
        assert status == 200 and got["me"] == "tester" and got["team"] == [{"user": "tester", "name": "tester"}]
        assert got["since"] > 0 and got["canned"] == []
        rev = got["rev"]
        assert _admin_get(srv, "/admin/feedback?days=0&rev=" + rev)[1]["same"]
        assert say("note", {"key": rid, "text": "Mine"})[0] == 200
        assert "same" not in _admin_get(srv, "/admin/feedback?days=0&rev=" + rev)[1]     # the others see it
        got = _admin_get(srv, "/admin/feedback-item?id=" + rid)[1]
        assert got["notes"][0]["by"] == "tester"
        assert say("note", {"key": rid, "delete": got["notes"][0]["id"]})[0] == 200
        assert say("assign", {"key": rid, "who": "tester"})[0] == 200
        assert say("assign", {"key": rid, "who": "stranger"})[0] == 400
        assert say("todo", {"key": rid}) == (200, {"ok": True})
        assert say("find", {"q": "guide"})[1]["items"] == [rid]
        status, got = say("canned", {"title": "A", "text": "B"})
        assert status == 200 and say("canned", {"delete": got["id"]})[0] == 200
        body = {"target": "report", "key": rid, "code": "note", "text": "Hi", "known": 0}
        assert say("reply", body)[0] == 200
        assert say("reply", body) == (409, {"ok": False, "error": "answered"})
        assert len(feedback._replies(stats)["report"][rid]) == 1
        assert say("here", {"key": rid, "writing": True}) == (200, {"others": []})
    finally:
        srv.shutdown()
        srv.server_close()


def test_what_is_deleted_takes_no_answer_note_or_owner():
    d = _fresh()
    rid = _report(d)
    feedback.delete(d, rid)
    for key in (rid, "0123456789abcdef"):
        for target in ("report", "group"):
            try:
                feedback.add_reply(d, target, key, "note", "Hello", by="anna", known=0)
                raise AssertionError("answered what is not there")
            except feedback.Gone:
                pass
        assert not feedback.note(d, key, "x", "anna") and not feedback.assign(d, key, "anna") and not feedback.todo(d, key)
    assert not os.path.exists(os.path.join(d, "feedback-replies.json")) or \
        not json.load(open(os.path.join(d, "feedback-replies.json"), encoding="utf-8"))["report"]
    # A problem's last report gone: nothing of it is in anybody's hand.
    rid, key = _error(d)
    assert feedback.assign(d, key, "anna")
    feedback.delete(d, rid)
    assert key not in feedback._desk(d)["case"]


def test_an_answer_stands_though_the_desk_cannot_be_written():
    d = _fresh()
    rid = _report(d)

    def full(*_a):
        raise OSError(28, "full")
    was, feedback._off_todo = feedback._off_todo, full
    try:
        assert feedback.add_reply(d, "report", rid, "note", "Hello", by="anna", known=0)
        assert feedback.archive(d, rid, True) and _one(d, rid)["replies"] == 1
    finally:
        feedback._off_todo = was


def test_a_damaged_desk_is_put_aside_never_written_over():
    d = _fresh()
    rid = _report(d)
    path = os.path.join(d, "feedback-desk.json")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write('{"case": {"half')
    assert _one(d, rid)["who"] == "" and not os.path.exists(path + ".bad")     # read: left as it is
    assert feedback.assign(d, rid, "anna")
    with open(path + ".bad", encoding="utf-8") as fh:
        assert fh.read() == '{"case": {"half'


def test_what_follows_an_answer_is_done_with_it():
    d = _fresh()
    rid = _report(d)
    assert feedback.after_reply(d, rid, False, "done") and _one(d, rid)["archived"]
    assert feedback.after_reply(d, rid, False, "todo") and (_one(d, rid)["archived"], _one(d, rid)["todo"]) == (False, True)
    assert feedback.after_reply(d, rid, False, "fixed") and _one(d, rid)["state"] == "fixed"
    _rid, key = _error(d)
    for then, state in (("read", "seen"), ("todo", "new"), ("done", "seen"), ("fixed", "fixed")):
        assert feedback.after_reply(d, key, True, then) and feedback.summary(d, 0)["groups"][0]["state"] == state


def test_two_with_the_same_message_open_see_each_other_for_a_while():
    srv, _stats, donate = _service()
    srv.server_close()
    d = donate.Desks()
    assert d.here("anna", "k1", True, 100.0) == []
    assert d.here("bo", "k1", False, 101.0) == [{"user": "anna", "writing": True}]
    assert d.here("bo", "k2", False, 102.0) == []
    assert d.here("anna", "k1", False, 103.0) == []
    assert d.here("bo", "k1", False, 104.0 + d.FOR) == []                     # hers forgotten


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        fn()
        print("ok", name)
    print(f"{len(tests)} passed")
