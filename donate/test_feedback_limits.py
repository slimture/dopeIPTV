#!/usr/bin/env python3
"""The feedback store cannot be filled by anyone (feedback.py, donate.py):
texts kept to what the app and the site's box send, in bytes; a day's room
after which a report keeps its start; a full file making room by its oldest
reports instead of refusing; the answers' index read only where it grew;
and the admins told one notice at a time.

Plain Python: ``python3 donate/test_feedback_limits.py`` runs them all
(pytest finds them too). Everything in a temporary directory.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import feedback  # noqa: E402

CODE = "c0de" * 16


def _fresh() -> str:
    feedback._seen.clear()
    feedback._ASKING.update(key=None, rows=[], at=0)
    return tempfile.mkdtemp()


def _lines(d: str) -> list[dict]:
    with open(os.path.join(d, "feedback.jsonl"), encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


def _body(text: str, **more) -> dict:
    return {"kind": "feedback", "version": "1.6.7", "os": "Linux", "topic": "idea", "text": text, **more}


def test_a_text_is_kept_to_what_its_sender_can_send_counted_in_bytes():
    d = _fresh()
    wide = "漢" * 47_990                         # three bytes a letter: 144 KB as characters allowed
    assert feedback.accept(d, _body(wide + "1"), "official")[0] == 200
    assert feedback.accept(d, _body(wide + "2", **{"from": "site"}), "unknown")[0] == 200
    app, site = _lines(d)
    assert len(app["text"].encode("utf-8")) <= feedback.MAX_BYTES
    assert len(site["text"].encode("utf-8")) <= feedback.SITE_BYTES and site["from"] == "site"
    # Cut between letters, never inside one.
    assert set(app["text"]) == {"漢"} and set(site["text"]) == {"漢"}
    # Plain text as long as the app sends is kept whole.
    plain = "word " * 9000
    assert feedback.accept(d, {**_body(plain), "kind": "error"}, "official")[0] == 200
    assert _lines(d)[-1]["text"] == plain.strip()


def test_half_an_emoji_never_loses_a_report():
    # A text cut in the middle of an emoji comes as a lone surrogate, which
    # UTF-8 has no bytes for: the report was refused with an error, and lost.
    d = _fresh()
    status, said = feedback.accept(d, _body("It stops \ud83d", reply=CODE), "official")
    assert status == 200 and _lines(d)[0]["text"] == "It stops \ufffd"
    assert feedback.add_reply(d, "report", said["id"], "note", "Thanks \ud83d", let_reply=True)
    assert feedback.replies_for(d, [CODE])[CODE][0]["text"] == "Thanks \ufffd"
    assert feedback.accept(d, {"thread": CODE, "text": "More \udc00"}, "official")[0] == 200
    assert _lines(d)[1]["text"] == "More \ufffd"


class _FullDisk:
    """The first bytes of a line written, and then no room left."""

    def __init__(self, fh):
        self._fh = fh

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        self._fh.close()

    def __getattr__(self, name):
        return getattr(self._fh, name)

    def write(self, data):
        self._fh.write(data[:20])
        self._fh.flush()
        raise OSError(28, "No space left on device")


def test_a_report_the_disk_had_no_room_for_is_taken_when_it_comes_again():
    # Remembered before it was written, the app's next try was told
    # "duplicate" - and the report was nowhere.
    d = _fresh()
    assert feedback.accept(d, _body("The first."), "official")[0] == 200
    feedback.open = lambda path, mode="r", **k: (
        _FullDisk(open(path, mode, **k)) if "a" in mode else open(path, mode, **k))
    try:
        feedback.accept(d, _body("The second."), "official")
    except OSError:
        pass
    else:
        raise AssertionError("a report not written was said to be")
    finally:
        del feedback.open
    assert [r["text"] for r in _lines(d)] == ["The first."]           # nothing half written left
    assert feedback.accept(d, _body("The second."), "official")[1].get("duplicate") is None
    assert [r["text"] for r in _lines(d)] == ["The first.", "The second."]


def test_a_line_a_stop_cut_short_takes_no_other_with_it():
    # The computer stopped in the middle of a write: the next report was
    # written on the same line, and neither could be read.
    import reviews
    d = _fresh()
    assert feedback.accept(d, _body("The first."), "official")[0] == 200
    review = {"consent": True, "stars": 5, "text": "Good."}
    assert reviews.accept(d, review)[0] == 200
    for name in ("feedback.jsonl", "reviews.jsonl"):
        with open(os.path.join(d, name), "a", encoding="utf-8") as fh:
            fh.write('{"id": "abcdef012345", "t": 17')
    feedback._seen.clear()
    assert feedback.accept(d, _body("The second.", reply=CODE), "official")[0] == 200
    assert [r["text"] for r in feedback._rows(d)] == ["The first.", "The second."]
    assert [r["reply"] for r in feedback._asking(d)] == [CODE]
    assert reviews.accept(d, {**review, "text": "Very good."})[0] == 200
    assert [r["text"] for r in reviews._rows(d)] == ["Good.", "Very good."]


def test_a_byte_that_is_no_letter_never_shuts_the_box():
    # Half a letter at the end of a line cut short: every report after it was
    # refused, the page could not be shown and nothing old was removed.
    import reviews
    d = _fresh()
    old = int(time.time()) - (feedback.KEEP_DAYS + 1) * 86400
    bad = b'{"id": "abcdef012345", "t": 17, "text": "caf\xc3\n'
    with open(os.path.join(d, "feedback.jsonl"), "wb") as fh:
        fh.write(json.dumps({"id": "0ld00000", "t": old, "kind": "feedback", "version": "1",
                             "os": "L", "text": "Old."}).encode() + b"\n" + bad
                 + json.dumps({"id": "abcdef99", "t": int(time.time()) - (feedback.CODE_DAYS + 1) * 86400, "kind":
                               "feedback", "version": "1", "os": "L", "reply": CODE, "text": "Quiet."}).encode() + b"\n")
    review = {"id": "abcdef0123456789", "t": 5, "stars": 4, "text": "Fine."}
    with open(os.path.join(d, "reviews.jsonl"), "wb") as fh:
        fh.write(bad + json.dumps(review).encode() + b"\n")
    assert feedback.accept(d, _body("The next."), "official")[0] == 200
    assert feedback.summary(d, 0)["total"] == 3
    assert feedback.prune(d) == 1
    assert [r["text"] for r in feedback._rows(d)] == ["Quiet.", "The next."]
    assert not feedback._rows(d)[0].get("reply")
    assert reviews.accept(d, {"consent": True, "stars": 5, "text": "Good."})[0] == 200
    assert len(reviews.view(d)["reviews"]) == 2 and reviews.delete(d, review["id"])
    # What cannot be read is left as it was, never dropped and never changed.
    for name in ("feedback.jsonl", "reviews.jsonl"):
        with open(os.path.join(d, name), "rb") as fh:
            assert bad in fh.read()


def test_answers_and_marks_not_to_be_read_just_now_are_not_written_over():
    # Too many files open for a moment: the answers read as none, and the
    # next one written took every answer given with it.
    import reviews
    d = _fresh()
    rid = feedback.accept(d, _body("The first."), "official")[1]["id"]
    assert reviews.accept(d, {"consent": True, "stars": 5, "text": "Good."})[0] == 200
    review = reviews._rows(d)[0]["id"]
    assert feedback.add_reply(d, "report", rid, "thanks") and feedback.mark(d, rid, "seen")
    assert reviews.mark(d, review, "shown")

    def busy(path, *a, **k):
        if str(path).endswith((".json",)) and "w" not in (a[0] if a else ""):
            raise OSError(24, "Too many open files")
        return open(path, *a, **k)
    feedback.open = reviews.open = busy
    try:
        for change in (lambda: feedback.add_reply(d, "report", rid, "note", "More."),
                       lambda: feedback.mark(d, "abcdef99", "seen"), lambda: feedback.archive(d, rid, True),
                       lambda: feedback.delete(d, rid), lambda: reviews.mark(d, review, "hidden")):
            try:
                change()
            except OSError:
                continue
            raise AssertionError("written over what could not be read")
    finally:
        del feedback.open, reviews.open
    assert [a["code"] for a in feedback._replies(d)["report"][rid]] == ["thanks"]
    assert feedback._state(d) == {rid: "seen"} and reviews._state(d) == {review: "shown"}
    assert [r["text"] for r in _lines(d)] == ["The first."]


def test_the_cleaning_reads_no_more_than_a_report_can_keep():
    # A request may carry four times what is kept (donate.py takes 200 000
    # bytes): it is cut first, at a line's end, with room for what the
    # cleaning shortens - never cleaned whole and then cut.
    d = _fresh()
    read = []
    real = feedback.scrub
    feedback.scrub = lambda text, version="": read.append(len(text)) or real(text, version)
    try:
        long = ("12:04:31 INFO player: opening http://line.example-tv.net:8080/live/kalle/pw/4711.ts\n"
                * 2500)                          # 200 000 characters, every address a long one
        assert feedback.accept(d, {**_body(long), "kind": "error"}, "official")[0] == 200
    finally:
        feedback.scrub = real
    assert read and max(read) <= 2 * feedback.MAX_TEXT
    kept = _lines(d)[-1]["text"]
    # Cleaned to its end, then cut to what is kept: whole lines, cleaned,
    # and the start of the next.
    assert "line.example-tv.net" not in kept and "kalle" not in kept
    clean = "12:04:31 INFO player: opening http://<address>"
    *whole, last = kept.split("\n")
    assert set(whole) == {clean} and clean.startswith(last) and len(kept) == feedback.MAX_TEXT
    # As long as the app sends (MAX_TEXT), it is read and kept whole as before.
    assert feedback._head("a\nb", 10) == "a\nb"
    assert feedback._head("x" * 9 + "\n" + "y" * 10, 15) == "x" * 9
    assert feedback._head("x" * 30, 15) == "x" * 15


def test_a_follow_up_is_kept_short_in_bytes_too():
    d = _fresh()
    assert feedback.accept(d, _body("It stops after a while.", reply=CODE), "official")[0] == 200
    rid = _lines(d)[0]["id"]
    assert feedback.add_reply(d, "report", rid, "needinfo")
    status, got = feedback.accept(d, {**_body("ü" * 1990 + "!"), "reply": CODE, "thread": CODE}, "official")
    assert status == 200, got
    assert len(_lines(d)[-1]["text"].encode("utf-8")) <= feedback.THREAD_BYTES


def test_past_the_days_room_a_report_keeps_its_start():
    d = _fresh()
    old = feedback.DAY_BYTES
    feedback.DAY_BYTES = 30_000
    try:
        for i in range(6):
            assert feedback.accept(d, _body(f"{i} " + "long words here " * 500), "official")[0] == 200
        rows = _lines(d)
        whole = [r for r in rows if not r.get("cut")]
        cut = [r for r in rows if r.get("cut")]
        assert len(whole) == 3 and len(cut) == 3
        for r in cut:
            assert r["text"].endswith(" …") and len(r["text"].encode("utf-8")) <= feedback.LATE_BYTES + 4
        # Short ones still come whole: their start is all of them.
        assert feedback.accept(d, _body("Short and kind."), "official")[0] == 200
        assert _lines(d)[-1]["text"] == "Short and kind." and not _lines(d)[-1].get("cut")
        # A new start reads the day's room from the file.
        feedback._seen.clear()
        assert feedback.accept(d, _body("7 " + "long words here " * 500), "official")[0] == 200
        assert _lines(d)[-1].get("cut")
    finally:
        feedback.DAY_BYTES = old


def _write_old(d: str, n: int, size: int, start: float) -> list[str]:
    ids = []
    with open(os.path.join(d, "feedback.jsonl"), "a", encoding="utf-8") as fh:
        for i in range(n):
            rid = uuid.uuid4().hex[:12]
            ids.append(rid)
            fh.write(json.dumps({"id": rid, "t": int(start + i * 60), "kind": "feedback", "version": "1",
                                 "os": "x", "build": "official", "sig": "", "text": "x" * size}) + "\n")
    return ids


def test_a_full_file_makes_room_by_its_oldest_reports_and_takes_the_new_one():
    d = _fresh()
    old = feedback.MAX_FILE
    feedback.MAX_FILE = 40_000
    try:
        ids = _write_old(d, 40, 1000, time.time() - 30 * 86400)
        # A follow-up to the oldest goes with it; one to a newer report stays.
        with open(os.path.join(d, "feedback.jsonl"), "a", encoding="utf-8") as fh:
            for rid in (ids[0], ids[-1]):
                fh.write(json.dumps({"id": uuid.uuid4().hex[:12], "t": int(time.time() - 86400),
                                     "kind": "feedback", "thread_of": rid, "to": "a1", "text": "more"}) + "\n")
        assert os.path.getsize(os.path.join(d, "feedback.jsonl")) >= feedback.MAX_FILE
        status, got = feedback.accept(d, _body("A real report after an attack."), "official")
        assert status == 200, got
        rows = _lines(d)
        kept = [r["id"] for r in rows if not r.get("thread_of")]
        assert rows[-1]["text"] == "A real report after an attack."
        assert ids[0] not in kept and ids[-1] in kept
        # The oldest went first, the rest kept in order; three quarters of the file left.
        assert kept[:-1] == ids[ids.index(kept[0]):]
        assert [r["thread_of"] for r in rows if r.get("thread_of")] == [ids[-1]]
        assert os.path.getsize(os.path.join(d, "feedback.jsonl")) <= feedback.MAX_FILE * 3 // 4 + 1200
    finally:
        feedback.MAX_FILE = old


def test_a_file_nothing_can_go_from_still_refuses():
    d = _fresh()
    old = feedback.MAX_FILE
    feedback.MAX_FILE = 10_000
    try:
        with open(os.path.join(d, "feedback.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(("not json " * 20 + "\n") * 80)
        assert feedback.accept(d, _body("Hello."), "official") == (503, {"error": "full"})
    finally:
        feedback.MAX_FILE = old


def test_the_answers_index_reads_only_what_was_added():
    d = _fresh()
    path = os.path.join(d, "feedback.jsonl")
    assert feedback.accept(d, _body("First, with a code.", reply=CODE), "official")[0] == 200
    first = feedback._asking(d)
    assert [r["reply"] for r in first] == [CODE]
    at = feedback._ASKING["at"]
    assert at == os.path.getsize(path)
    other = "be" * 32
    assert feedback.accept(d, _body("Second, with another.", reply=other), "official")[0] == 200
    again = feedback._asking(d)
    # The same list, grown by the new line alone.
    assert again is first and [r["reply"] for r in again] == [CODE, other]
    assert feedback._ASKING["at"] == os.path.getsize(path) > at
    # A rewrite is another file: read whole again.
    feedback.delete(d, _lines(d)[0]["id"])
    assert [r["reply"] for r in feedback._asking(d)] == [other]
    # A file swapped in from elsewhere, or cut shorter, is read whole too.
    tmp = path + ".x"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"id": "abc123abc123", "t": int(time.time()), "kind": "feedback",
                             "reply": CODE, "text": "swapped"}) + "\n")
    os.replace(tmp, path)
    assert [r["reply"] for r in feedback._asking(d)] == [CODE]


def test_the_admins_are_told_one_notice_at_a_time():
    root = tempfile.mkdtemp()
    conf = os.path.join(root, "donate.conf")
    with open(conf, "w") as fh:
        fh.write(f"STATS_DIR={root}\nLISTEN=127.0.0.1:0\n")
    os.environ["DONATE_CONFIG"] = conf
    sys.modules.pop("donate", None)
    import donate
    sent: list[tuple] = []
    donate.push = lambda *a, **k: sent.append(a) or (1, "")
    donate.FEEDBACK_PUSH_GAP = 0.4
    assert donate.feedback_notice("Feedback from the app", "dopeIPTV 1.6.7 · Linux") is True
    for _ in range(5):
        assert donate.feedback_notice("Feedback from the app", "dopeIPTV 1.6.7 · Linux") is False
    time.sleep(0.2)
    assert [s[0] for s in sent] == ["Feedback from the app"]
    deadline = time.time() + 5
    while len(sent) < 2 and time.time() < deadline:
        time.sleep(0.05)
    assert [s[0] for s in sent] == ["Feedback from the app", "5 more reports"]
    assert sent[1][2] == "/admin/#feedback"
    # The gap starts again from the summary: the next one waits as well.
    assert donate.feedback_notice("An error report from the app", "x") is False
    deadline = time.time() + 5
    while len(sent) < 3 and time.time() < deadline:
        time.sleep(0.05)
    assert sent[2][0] == "1 more report"


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        fn()
        print("ok", name)
    print(f"{len(tests)} passed")
