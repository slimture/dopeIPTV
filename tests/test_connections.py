"""Connections to the account (core/connections.py): the limit an Xtream
account gives, which streams count, and the app's own against the limit -
what a provider says is in use is not counted."""
from __future__ import annotations

from dopeiptv.core import connections as cn
from dopeiptv.core.connections import Ledger, Use


def test_limit_from_user_info():
    assert cn.limit_of({"max_connections": "2", "active_cons": "1"}) == 2
    assert cn.limit_of({"max_connections": 0, "active_cons": "0"}) is None
    assert cn.limit_of({"max_connections": "x"}) is None
    assert cn.limit_of(None) is None
    assert cn.limit_of({"max_connections": "3.0", "active_cons": -1}) == 3
    assert cn.limit_of({"max_connections": "1e999"}) is None


def test_what_counts_as_a_connection():
    assert cn.is_network("http://h.example.com/live/u/p/1.ts")
    assert cn.is_network("https://user:pw@h.example.com:8080/x")
    assert cn.is_network("rtmp://h.example.com/live")
    for local in ("", None, "/home/me/film.mkv", "file:///home/me/film.mkv",
                  "http://127.0.0.1:41234/live?t=abc", "http://localhost:8000/x",
                  "http://[::1]:9000/x", "C:\\Videos\\a.mkv"):
        assert not cn.is_network(local), local


def test_own_count_per_source():
    uses = [Use("player", "a"), Use("recording", "b"), Use("multiview", ""), Use("buffer", "a")]
    assert cn.own_count(uses, "a") == 3          # an unknown source counts
    assert cn.own_count(uses, "b") == 2
    assert cn.kinds_of(uses, "a") == ("player", "buffer", "multiview")
    assert cn.counted(["multiview", "player", "multiview"]) == [("player", 1), ("multiview", 2)]


def test_unknown_limit_says_nothing():
    led = Ledger()
    assert led.check("a", [Use("player", "a")] * 5) is None
    led.report("a", None)
    assert led.check("a", [Use("player", "a")] * 5) is None


def test_over_the_limit_with_the_apps_own():
    led = Ledger()
    uses = [Use("player", "a")]
    assert led.check("a", uses, limit=2) is None
    v = led.check("a", uses, limit=1)
    assert v is not None and (v.limit, v.own, v.after) == (1, 1, 2)
    assert v.kinds == ("player",)
    # Another source's connections are not this account's.
    assert led.check("a", [Use("recording", "b")], limit=1) is None
    assert led.check("a", uses, adding=0, limit=1) is None


def test_the_limit_kept_and_nothing_of_other_devices():
    led = Ledger()
    led.report("a", 2)
    assert led.limit("a") == 2
    assert led.check("a", [Use("player", "a")]) is None          # 1 + 1 of 2
    v = led.check("a", [Use("player", "a")] * 2)
    assert v is not None and (v.own, v.after) == (2, 3)
    led.report("a", None)                       # an answer without a limit keeps it
    assert led.limit("a") == 2
    led.forget("a")
    assert led.limit("a") is None
    assert not hasattr(led, "others") and not hasattr(v, "others")


def test_the_sentence_for_every_case():
    assert cn.count_key(2, 5) == ("conn_count_own", {"own": 2, "max": 5})
    assert cn.count_key(1, None) == ("conn_count_own_open", {"own": 1})
    assert cn.count_key(-3, 1) == ("conn_count_own", {"own": 0, "max": 1})


def test_one_provider_account_however_it_was_added():
    """The same server and user name is one account: other names, another
    category set, the scheme's own port written or not, the host's case, an
    M3U of the same panel; a portal by its MAC address."""
    a = {"id": "a", "server": "http://Panel.example.com", "username": "u"}
    assert cn.account_of(a) == "http://panel.example.com:80|u"
    for same in ({"server": "panel.example.com:80", "username": "u"},
                 {"server": "http://panel.example.com:80/", "username": " u "},
                 {"server": "http://panel.example.com/get.php?username=u&password=p&type=m3u",
                  "kind": "m3u"}):
        assert cn.account_of(same) == cn.account_of(a), same
    for other in ({"server": "http://panel.example.com", "username": "v"},
                  {"server": "https://panel.example.com", "username": "u"},
                  {"server": "http://panel.example.com:8080", "username": "u"},
                  {"server": "http://other.example.com", "username": "u"}):
        assert cn.account_of(other) != cn.account_of(a), other
    # Nothing to tell: no server, no user name (a box, a plain M3U).
    assert cn.account_of({"server": "http://box.local"}) == ""
    assert cn.account_of({"username": "u"}) == "" and cn.account_of(None) == ""
    assert cn.account_of({"server": "http://[fd00::5]:8080", "username": "u"}) == \
        "http://[fd00::5]:8080|u"
    assert cn.account_of({"server": "http://portal.example/c/", "mac": "00:1A:79:AA:BB:CC"}) == \
        "http://portal.example:80|mac=00:1a:79:aa:bb:cc"


def test_two_sources_of_one_account_share_its_limit():
    pls = [{"id": "a", "server": "http://p.example.com", "username": "u"},
           {"id": "box", "server": "http://box.local"},
           {"id": "b", "server": "http://P.example.com:80", "username": "u"},
           {"id": "c", "server": "http://p.example.com", "username": "w"}]
    acc = cn.accounts(pls)
    assert acc == {"a": "a", "box": "box", "b": "a", "c": "c"}
    uses = cn.on_accounts([Use("player", "a"), Use("recording", "b"), Use("cast", "c"),
                           Use("multiview", "")], acc)
    assert [(u.kind, u.source) for u in uses] == [
        ("player", "a"), ("recording", "a"), ("cast", "c"), ("multiview", "")]
    led = Ledger()
    led.report(acc["b"], 2)                       # b's provider said two: a's too
    v = led.check(acc["b"], uses)
    assert v is not None and v.own == 3 and v.limit == 2   # a's player, b's recording, the cell
    assert v.kinds == ("player", "recording", "multiview")
    assert led.check(acc["c"], uses) is None       # another account: its own (unknown) limit


def test_a_sources_own_limit_as_its_options_say():
    assert cn.own_limit(None) is None and cn.own_limit({}) is None       # Automatic
    assert cn.own_limit({cn.OWN_KEY: "2"}) == 2
    assert cn.own_limit({cn.OWN_KEY: " NONE "}) == cn.NO_LIMIT
    # Anything else is Automatic: a typo, a value out of range, a newer
    # app's word - never a guess at a number.
    for bad in ("0", "-1", "51", "1.5", "two", "²", "", None, [2], "9" * 40):
        assert cn.own_limit({cn.OWN_KEY: bad}) is None, bad
    assert cn.own_limit({cn.OWN_KEY: 3}) == 3
    assert cn.own_limit("conn_limit=2") is None            # not a set of options
    # What is stored reads back as it was set; Automatic is left out.
    for limit in (1, 7, cn.OWN_MOST, cn.NO_LIMIT):
        assert cn.own_limit({cn.OWN_KEY: cn.own_option(limit)}) == limit
    assert cn.own_option(None) is None and cn.own_option(0) is None
    assert cn.own_option(cn.OWN_MOST + 1) is None


def test_the_persons_limit_over_the_providers():
    led = Ledger()
    led.report("a", 1)                            # the provider says one, and one is in use
    assert led.check("a", [Use("player", "a")]) is not None
    assert led.check("a", [Use("player", "a")], limit=3) is None
    # No limit: never over it, however much is open.
    many = [Use("player", "a")] + [Use("multiview", "a")] * 9
    assert led.check("a", many, limit=cn.NO_LIMIT) is None
    assert cn.shown_limit(cn.NO_LIMIT) is None and cn.shown_limit(None) is None
    assert cn.shown_limit(4) == 4


def test_two_sources_of_one_account_and_their_own_limits():
    pls = [{"id": "a", "server": "http://p.example.com", "username": "u",
            "options": {cn.OWN_KEY: "3"}},
           {"id": "b", "server": "http://p.example.com", "username": "u",
            "options": {cn.OWN_KEY: "2"}},
           {"id": "c", "server": "http://q.example.com", "username": "u",
            "options": {cn.OWN_KEY: "none"}},
           {"id": "d", "server": "http://r.example.com", "username": "u"}]
    acc = cn.accounts(pls)
    assert cn.account_own_limit(pls, acc, "a") == 2          # the smaller one wins
    assert cn.account_own_limit(pls, acc, "c") == cn.NO_LIMIT
    assert cn.account_own_limit(pls, acc, "d") is None       # Automatic
    pls[1]["options"] = {cn.OWN_KEY: "none"}
    assert cn.account_own_limit(pls, acc, "a") == 3          # a number over no limit


def test_a_limit_from_another_computer_waits_for_a_look():
    """conn_limit comes by sync or a backup only once the person has seen it
    (core/backup.RISKY_SOURCE): No limit, or a higher number, changes when the
    app asks before one more connection."""
    from dopeiptv.core import backup, sync
    from dopeiptv.ui import sync_review
    assert cn.OWN_KEY in backup.RISKY_SOURCE and sync_review.labels_known()
    taken, waits = sync.hold_back({"name": "N", "options": {cn.OWN_KEY: cn.OWN_NONE}},
                                  {"name": "N"})
    assert waits == {cn.OWN_KEY: cn.OWN_NONE}
    assert cn.OWN_KEY not in (taken.get("options") or {})

def test_recordings_kept_off_another_connection_when_the_source_says():
    """rec_more: on unless "false"; rec_held_alone holds a recording only
    where the account allows more than one and the app holds one already."""
    assert cn.rec_more(None) and cn.rec_more({}) and cn.rec_more({cn.REC_MORE_KEY: "true"})
    assert not cn.rec_more({cn.REC_MORE_KEY: "false"}) and not cn.rec_more({cn.REC_MORE_KEY: " FALSE "})
    assert cn.rec_held_alone(False, 1, 2) and cn.rec_held_alone(False, 1, cn.NO_LIMIT)
    assert not cn.rec_held_alone(True, 1, 2)            # the source lets them
    assert not cn.rec_held_alone(False, 0, 2)           # nothing of the app's on it
    assert not cn.rec_held_alone(False, 1, 1)           # one: the count holds it
    assert not cn.rec_held_alone(False, 1, None)        # unknown: asked as before
    from dopeiptv.core import backup, sync
    assert cn.REC_MORE_KEY in backup.RISKY_SOURCE
    _taken, waits = sync.hold_back({"name": "N", "options": {cn.REC_MORE_KEY: "true"}},
                                   {"name": "N"})
    assert waits == {cn.REC_MORE_KEY: "true"}