"""Sync's promise, held against many random histories: three computers whose
clocks are up to an hour apart, some on an older version until they update,
which add sources by hand, take them out, change their address, file and
remove favorites, set settings, start again and sync in any order. Whatever
the order, nothing a person did not remove disappears, and nothing removed
comes back (core/sync.py: State.had, State.known)."""
from __future__ import annotations

import json
import os
import random

import pytest

from dopeiptv.core import sync
from dopeiptv.core.stores import FavoriteStore, HistoryStore, PassingSettings, PlaylistStore

KEY = b"k" * 32
#: What an older version did not sync yet.
NEWER = frozenset({"sound_beside_video", "mv_sets"})
OLD_KEYS = ("theme", "accent", "language")
FAVS = ("favorites", "settings", "history")
RUNS = int(os.environ.get("DOPEIPTV_SYNC_RUNS", "40"))


class Slot:
    """The site's one slot, in this process."""

    def __init__(self):
        self.version, self.blob = 0, None
        #: The next copy put here arrives, and its answer does not.
        self.lose = False
        #: Nothing answers at all.
        self.away = False

    def get(self):
        if self.away:
            raise sync.SyncError("net")
        return (self.version, self.blob) if self.blob else None

    def put(self, seen, blob):
        if seen != self.version:
            return False, self.get()
        self.version, self.blob = self.version + 1, blob
        if self.lose:
            self.lose = False
            raise sync.SyncError("net")
        return True, self.version


class PC:
    def __init__(self, name, slot, skew=0, old=False):
        self.name, self.slot, self.skew, self.old = name, slot, skew, old
        self.settings, self.resume = PassingSettings(), PassingSettings()
        self.playlists = PlaylistStore(self.settings)
        self.state = sync.State("unused", "slot")
        self.joined = False

    def ctx(self):
        return sync.Context(self.settings, self.resume, self.playlists, held=self.state.held)

    def as_its_version(self, fn, *args, **kwargs):
        """*fn* with the settings this computer's version syncs."""
        allow = sync.SETTINGS_ALLOW
        sync.SETTINGS_ALLOW = allow - NEWER if self.old else allow
        try:
            return fn(*args, **kwargs)
        finally:
            sync.SETTINGS_ALLOW = allow

    def round(self, now, cats=FAVS):
        return self.as_its_version(self._round, now + self.skew, cats)

    def _round(self, now, cats):
        st = self.state
        if not self.joined:
            st.fresh = self.slot.get() is not None
            st.seen = set() if st.fresh else set(cats)
            self.joined = True
        snap = sync.collect(self.ctx(), cats)
        if not self.old:
            st.adopt(snap)
        try:
            res = sync.round_trip(self.slot, KEY, st.doc, snap, cats, now=now, fresh=st.fresh,
                                  seen=frozenset(st.seen), had=None if self.old else st.had)
        except sync.SyncError as e:
            if not self.old:
                st.missed(snap, cats, now, e.sent)
            return sync.Applied()
        applied, st.doc = sync.apply(self.ctx(), res, snap, sync.collect(self.ctx(), cats), cats)
        if not self.old:
            st.took(snap, sync.collect(self.ctx(), cats), applied)
        st.fresh = False
        st.seen |= sync.seen_after(cats, applied)
        return applied

    def restart(self, now, cats=FAVS, update=False):
        self.as_its_version(self._close, now + self.skew, cats)
        data = json.loads(self.state.dump())
        if self.old:
            del data["had"], data["known"]      # no such thing in its file
            self.old = not update
        st = self.state = sync.State("unused", "slot")
        st.doc, st.fresh, st.seen = data["doc"], data["fresh"], set(data["seen"])
        st.had, st.known = data.get("had") or {}, data.get("known") or {}
        self.playlists = PlaylistStore(self.settings)
        if self.joined and not self.old and not st.fresh:
            st.adopt(sync.collect(self.ctx(), cats))

    def _close(self, now, cats):
        if not self.joined or self.state.fresh:
            return
        snap = sync.collect(self.ctx(), cats)
        if not self.old:
            self.state.adopt(snap)
        sync.stamp(self.state.doc, snap, cats, now, had=None if self.old else self.state.had)
        if not self.old:
            self.state.note(snap)

    def pid(self, source):
        return next((p["id"] for p in self.playlists.items if p["name"] == source), None)

    def favs(self, source):
        return FavoriteStore(self.settings, f"favorites_{self.pid(source)}")

    def history(self, source):
        return HistoryStore(self.settings, f"history_{self.pid(source)}")


def _source(name, address=0):
    return {"name": name, "kind": "xtream", "server": f"http://{name}-{address}.example",
            "username": "anna", "password": "pw"}


class World:
    """The people's doings, and what they come to."""

    def __init__(self, seed, moves):
        self.r = random.Random(seed)
        self.now = 2_000_000_000
        slot = Slot()
        self.pcs = [PC(n, slot, self.r.randint(-1800, 1800), self.r.random() < 0.4) for n in "abc"]
        self.moves = moves
        self.items: dict[int, str] = {}
        self.gone: set[int] = set()
        self.watched: dict[int, str] = {}
        self.written: dict[str, list[str]] = {}
        self.n = 0
        self.told: list[str] = []

    def step(self):
        self.now += self.r.randint(60, 9000)
        pc, src = self.r.choice(self.pcs), self.r.choice(("one", "two"))
        op = self.r.choice(("source", "again", "move", "file", "file", "file", "drop", "drop",
                            "watch", "set", "set", "round", "round", "round", "restart"))
        self.told.append(f"{pc.name}{'(old)' if pc.old else ''} {op} {src}")
        getattr(self, "do_" + op)(pc, src)

    def do_source(self, pc, src):
        # An older version takes what it finds missing for removed, whatever
        # the others do: its own fault, mended by its update.
        if pc.pid(src) is None and not (pc.old and pc.joined):
            pc.playlists.add(_source(src))

    def do_again(self, pc, src):
        if pc.pid(src) is None or pc.old:
            return
        pc.round(self.now)      # what was never sent goes with the source
        address = pc.playlists.get(pc.pid(src))["server"]
        pc.playlists.remove(pc.pid(src))
        pc.playlists.add(dict(_source(src), server=address))
        if self.moves:
            pc.round(self.now)  # else what it takes stays at that address

    def do_move(self, pc, src):
        if self.moves and pc.pid(src) is not None and not pc.old:
            pc.playlists.update(pc.pid(src), server=_source(src, self.r.randint(0, 1))["server"])

    def do_file(self, pc, src):
        if pc.pid(src) is not None:
            self.n += 1
            self.items[self.n] = src
            pc.favs(src).add(self.r.choice(("all", "Sport")), {"stream_id": self.n, "name": "x"})
            self.told[-1] += f" {self.n}"

    def do_drop(self, pc, src):
        here = [x["stream_id"] for x in pc.favs(src).items()] if pc.pid(src) is not None else []
        if here:
            sid = self.r.choice(here)
            pc.favs(src).remove(sid)
            self.gone.add(sid)
            self.told[-1] += f" {sid}"

    def do_watch(self, pc, src):
        if pc.pid(src) is not None:
            self.n += 1
            self.watched[self.n] = src
            pc.history(src).add(f"http://x/{self.n}", "x", None, str(self.n), "movie")

    def do_set(self, pc, src):
        key = self.r.choice(OLD_KEYS if pc.old else (*OLD_KEYS, *NEWER))
        self.n += 1
        self.written.setdefault(key, []).append(f"v{self.n}")
        pc.settings.setValue(key, f"v{self.n}")
        self.told[-1] += f" {key}=v{self.n}"

    def do_round(self, pc, src):
        pc.slot.lose = not pc.old and pc.joined and not pc.state.fresh and self.r.random() < 0.2
        pc.round(self.now)
        pc.slot.lose = False

    def do_restart(self, pc, src):
        pc.restart(self.now, update=self.r.random() < 0.6)

    def settle(self):
        """Every computer updated, with both sources at one address, and all
        synced until nothing moves."""
        for pc in self.pcs:
            pc.restart(self.now, update=True)
            for src in ("one", "two"):
                if pc.pid(src) is None:
                    pc.playlists.add(_source(src, 1 if self.moves else 0))
                elif self.moves:
                    pc.playlists.update(pc.pid(src), server=_source(src, 1)["server"])
        for _ in range(4):
            for pc in self.pcs:
                self.now += 60
                pc.round(self.now)
        version = self.pcs[0].slot.version
        for pc in self.pcs:
            assert not pc.round(self.now).any(), "still moving"
        assert self.pcs[0].slot.version == version, "still sending"


def _held(world):
    for pc in world.pcs:
        for src in ("one", "two"):
            ids = {x["stream_id"] for x in pc.favs(src).items()}
            mine = {i for i, s in world.items.items() if s == src}
            assert mine - world.gone <= ids, f"lost on {pc.name}"
            if not world.moves:
                # At two addresses for a while a source is two sources: what
                # is removed at one can still be kept at the other.
                assert not ids & world.gone, f"back on {pc.name}"
            seen = {int(e["_key"]) for e in pc.history(src).entries}
            assert {i for i, s in world.watched.items() if s == src} == seen
        for key, values in world.written.items():
            assert pc.settings.value(key) in values, f"{key} lost on {pc.name}"
            assert pc.settings.value(key) == world.pcs[0].settings.value(key)
            assert len(values) > 1 or pc.settings.value(key) == values[0]


@pytest.mark.parametrize("moves", [False, True])
def test_nothing_disappears_and_nothing_comes_back(moves):
    for seed in range(RUNS):
        world = World(seed, moves)
        try:
            for _ in range(60):
                world.step()
            world.settle()
            _held(world)
        except AssertionError as e:
            raise AssertionError(f"seed {seed}: {e}\n" + "\n".join(world.told)) from e


def test_removed_sources_stay_removed_whoever_uses_them():
    """Playlists synced too: one taken out on a computer goes from the others
    once they do not use it - in use there, it neither goes from under them
    nor comes back where it was taken out."""
    for seed in range(RUNS):
        r, slot, now = random.Random(seed), Slot(), 2_000_000_000
        pcs = [PC(n, slot, r.randint(-1800, 1800)) for n in "abc"]
        pcs[0].playlists.add(_source("base"))
        left, told, gone = {"base"}, [], set()
        for n in range(50):
            now += r.randint(4000, 9000)
            pc, op = r.choice(pcs), r.choice(("add", "out", "use", "round", "round", "round", "restart"))
            here = [p for p in pc.playlists.items if p["name"] != "base"]
            told.append(f"{pc.name} {op}")
            if op == "add":
                pc.playlists.add(_source(f"s{n}"))
                left.add(f"s{n}")
            elif op == "out" and here:
                p = r.choice(here)
                if p["id"] != pc.playlists.active_id and p["name"] not in gone:
                    pc.playlists.remove(p["id"])
                    left.discard(p["name"])
                    gone.add(p["name"])
            elif op == "use" and pc.playlists.items:
                pc.playlists.set_active(r.choice(pc.playlists.items)["id"])
            elif op == "round":
                pc.round(now, sync.CATEGORIES)
            elif op == "restart":
                pc.restart(now, sync.CATEGORIES)
        for again in range(5):
            for pc in pcs:
                now += 60
                pc.round(now, sync.CATEGORIES)
                if again > 0:
                    pc.playlists.set_active(pc.pid("base"))
        for pc in pcs:
            assert {p["name"] for p in pc.playlists.items} == left, (seed, pc.name, told)


def _joined(slot, cats=FAVS, old=False):
    """A, whose favorites are there, and B, which joined without the source."""
    a, b = PC("a", slot), PC("b", slot, old=old)
    a.playlists.add(_source("one"))
    for i in range(3):
        a.favs("one").add("Sport", {"stream_id": i, "name": str(i)})
    a.history("one").add("http://x/9", "Heat", None, "9", "movie")
    a.settings.setValue("mv_sets", "saved")
    a.round(1000, cats)
    b.round(2000, cats)
    return a, b


def _ids(pc):
    return {x["stream_id"] for x in pc.favs("one").items()}


def test_a_source_added_by_hand_takes_the_others_favorites():
    """Playlists do not sync by default: the source typed in later on the
    second computer read as every favorite of it removed there."""
    a, b = _joined(Slot())
    b.playlists.add(_source("one"))
    b.round(3000)
    a.round(4000)
    assert _ids(a) == _ids(b) == {0, 1, 2}
    assert [e["name"] for e in b.history("one").entries] == ["Heat"]
    # Its favorites are B's now: one removed there goes on A.
    b.favs("one").remove(1)
    b.round(5000)
    a.round(6000)
    assert _ids(a) == {0, 2}
    # Taken out and added again, to type its login anew.
    b.playlists.remove(b.pid("one"))
    b.playlists.add(_source("one"))
    b.round(7000)
    a.round(8000)
    assert _ids(a) == _ids(b) == {0, 2}


def test_an_address_changed_and_back_keeps_both_sides_changes():
    a, b = _joined(Slot())
    b.playlists.add(_source("one"))
    b.round(3000)
    a.playlists.update(a.pid("one"), server=_source("one", 1)["server"])
    a.round(4000)
    a.favs("one").remove(0)                     # while A is at the other address
    b.favs("one").add("Sport", {"stream_id": 7, "name": "7"})
    b.round(5000)
    a.round(6000)
    a.playlists.update(a.pid("one"), server=_source("one")["server"])
    a.round(7000)
    b.round(8000)
    assert _ids(a) == _ids(b) == {1, 2, 7}


def test_an_address_changed_elsewhere_takes_nothing_from_this_computer():
    """With playlists synced the new address comes with a round, and the
    favorites filed there: what was filed here meanwhile is put with them."""
    a, b = _joined(Slot(), sync.CATEGORIES)
    b.round(3000, sync.CATEGORIES)
    assert _ids(b) == {0, 1, 2}
    b.favs("one").add("Sport", {"stream_id": 7, "name": "7"})
    a.playlists.update(a.pid("one"), server=_source("one", 1)["server"])
    a.round(4000, sync.CATEGORIES)
    assert b.round(5000, sync.CATEGORIES).again
    assert _ids(b) == {0, 1, 2, 7}
    b.round(6000, sync.CATEGORIES)
    a.round(7000, sync.CATEGORIES)
    assert _ids(a) == _ids(b) == {0, 1, 2, 7}


def test_an_update_takes_the_settings_it_is_the_first_to_sync():
    """A setting only a newer version syncs, chosen on the computer updated
    first, was removed everywhere by the next one's update - or lost to what
    that one happened to have."""
    a, b = _joined(Slot(), old=True)
    a.settings.setValue("sound_beside_video", "both")
    a.round(3000)
    b.settings.setValue("sound_beside_video", "one")    # its own, not synced yet
    b.round(4000)
    b.restart(5000, update=True)
    b.round(6000)
    a.round(7000)
    for pc in (a, b):
        assert pc.settings.value("mv_sets") == "saved"
        assert pc.settings.value("sound_beside_video") == "both"
    # The same between two versions that both keep State.had.
    b.old = True
    known = b.state.known["settings"]
    b.old = False
    for name in NEWER:
        known.pop(name)
        b.state.had["settings"].pop(name, None)
    b.settings.remove("mv_sets")
    b.round(8000)
    assert b.settings.value("mv_sets") == "saved"


def test_what_is_removed_right_after_the_update_is_removed():
    """The first start with State.had, before its first round - or offline
    for a week: what the person takes out is taken out everywhere."""
    a, b = _joined(Slot())
    for pc in (a, b):
        pc.old = True
    b.playlists.add(_source("one"))
    b.old = False
    b.round(3000)
    b.old = True
    b.restart(4000, update=True)
    assert b.state.known
    b.favs("one").remove(1)
    b.settings.setValue("theme", "nord")
    b.restart(5000)                             # closed again without a round
    b.round(6000)
    a.old = False
    a.round(7000)
    assert _ids(a) == _ids(b) == {0, 2}
    assert a.settings.value("theme") == "nord"


def test_a_source_in_use_elsewhere_does_not_come_back():
    slot = Slot()
    a, b = PC("a", slot), PC("b", slot)
    a.playlists.add(_source("one"))
    a.playlists.add(_source("two"))
    a.round(1000, sync.CATEGORIES)
    b.round(2000, sync.CATEGORIES)
    a.playlists.set_active(a.pid("two"))
    b.playlists.set_active(b.pid("one"))
    a.playlists.remove(a.pid("one"))
    for t in range(3000, 9000, 1000):
        (a if t % 2000 else b).round(t, sync.CATEGORIES)
        assert a.pid("one") is None and b.pid("one") is not None
    b.playlists.set_active(b.pid("two"))
    b.round(9000, sync.CATEGORIES)
    assert b.pid("one") is None


def test_the_states_file_keeps_what_was_here(tmp_path):
    a, _b = _joined(Slot())
    path = tmp_path / "state.json"
    sync.write_private(path, a.state.dump())
    st = sync.State.load(path, "slot")
    assert st.had == a.state.had and st.known == a.state.known and st.had["favorites"]
    # Damaged, it reads as a state that says nothing.
    data = json.loads(a.state.dump())
    data["had"], data["known"] = [1], {"favorites": 7}
    path.write_text(json.dumps(data), encoding="utf-8")
    st = sync.State.load(path, "slot")
    assert st.had == {} and st.known == {}
    st.limit_to(("settings",))
    a.state.limit_to(("settings",))
    assert set(a.state.had) == set(a.state.known) == {"settings"}


def test_a_lost_answer_brings_nothing_back():
    """The copy arrived, its answer did not: what it had is this computer's
    to remove before the next round too."""
    a, b = _joined(Slot())
    b.playlists.add(_source("one"))
    b.round(3000)
    a.favs("one").add("Sport", {"stream_id": 7, "name": "7"})
    a.settings.setValue("theme", "nord")
    a.slot.lose = True
    a.round(4000)
    b.round(4500)
    assert 7 in _ids(b) and b.settings.value("theme") == "nord"
    a.favs("one").remove(7)
    a.settings.remove("theme")
    a.round(5000)
    b.round(6000)
    assert _ids(a) == _ids(b) == {0, 1, 2}
    assert a.settings.value("theme") is None and b.settings.value("theme") is None


def test_a_change_made_while_nothing_answers_has_its_own_time():
    """Changed here offline, then later on another computer: the later one
    stands, whichever of them reaches the site first."""
    a, b = _joined(Slot())
    a.settings.setValue("theme", "nord")
    a.slot.away = True
    a.round(3000)
    a.slot.away = False
    b.settings.setValue("theme", "dawn")
    b.round(4000)
    a.round(5000)
    b.round(6000)
    assert a.settings.value("theme") == b.settings.value("theme") == "dawn"


def test_a_folder_of_a_kind_only_a_newer_version_has_stays():
    a, b = _joined(Slot())
    b.playlists.add(_source("one"))
    fp = sync.source_fp(_source("one"))
    newer = [sync._eid(fp, "clips", "g", "Best"), sync._eid(fp, "clips", "o", "Best"),
             sync._eid("*", "clips", "g", "Best")]
    doc = sync.unseal(KEY, a.slot.blob)
    doc["c"]["favorites"].update((i, {"t": 2500, "v": 1}) for i in newer)
    a.slot.put(a.slot.version, sync.seal(KEY, doc))
    for now in (3000, 4000, 5000, 6000):
        (b if now % 2000 else a).round(now)
    there = sync.unseal(KEY, a.slot.blob)["c"]["favorites"]
    assert all("v" in there[i] for i in newer)


@pytest.mark.parametrize("old", (False, True))
@pytest.mark.parametrize("typed", (False, True))
@pytest.mark.parametrize("again", (0, 3))
def test_two_that_each_have_favorites_meet_and_both_lists_stay(old, typed, again):
    """The same provider on both, one with its FHD channels and one with the
    HD ones of the same names: both lists on both, however many rounds the
    first had before the other joined, and whichever version joins."""
    slot = Slot()
    a, b = PC("a", slot), PC("b", slot, old=old)
    source = {"id": "default", "kind": "xtream", "name": "P", "server": "http://p.example:8080",
              "username": "u", "password": "p"}
    a.playlists.add(dict(source))
    b.playlists.add(dict(source, id="typed" if typed else "default"))
    pid = {x: x.playlists.items[0]["id"] for x in (a, b)}

    def favs(x):
        return FavoriteStore(x.settings, f"favorites_{pid[x]}")

    def has(x):
        return {(g, str(r["stream_id"])) for g, rows in favs(x).groups.items() for r in rows}
    for x, quality, base in ((a, "FHD", 1000), (b, "HD", 2000)):
        for i in range(20):
            favs(x).add("all" if i % 2 else "Sport", {"stream_id": base + i, "name": f"C{i} {quality}"})
    both = has(a) | has(b)
    assert len(both) == 40
    for i in range(1 + again):
        a.round(1000 + i)
    b.round(2000)
    assert has(b) == both, "the one that joins keeps its own and takes the other's"
    a.round(3000)
    assert has(a) == both, "and so does the one that was there first"
    for n, x in enumerate((b, a, b)):
        x.round(4000 + n)
    assert has(a) == has(b) == both
