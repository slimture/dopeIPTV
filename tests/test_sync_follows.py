"""The series a person follows, synced (core/sync.py, docs/SYNC_PROTOCOL.md
7.9): begun and stopped on one device is so on the others, nothing is sent
because the provider was asked, and a series that came from another device
is no news for what is out already."""
from __future__ import annotations

from PyQt6.QtCore import QSettings

from dopeiptv.core import profiles, sync
from dopeiptv.core.stores import FollowedSeriesStore, PlaylistStore, episode_rows, series_about

PROVIDER = {"name": "Home IPTV", "kind": "xtream", "server": "http://iptv.example:8080",
            "username": "anna", "password": "pw", "epg_url": "", "refresh": "never"}
FAVS = ("favorites", sync.FOLLOWS)
OLD = ("favorites",)


class Device:
    """A computer's stores and its copy, through the core flow the window runs."""

    def __init__(self, tmp, name, slot, source=True):
        def ini(part):
            return QSettings(str(tmp / f"{name}-{part}.ini"), QSettings.Format.IniFormat)
        self.settings, self.resume, self.kept = ini("s"), ini("r"), ini("f")
        self.playlists = PlaylistStore(self.settings)
        self.ctx = sync.Context(self.settings, self.resume, self.playlists, platform="linux",
                                follows=lambda _pid: self.kept)
        self.state = sync.State(tmp / f"{name}.json", slot)
        self.pid = self.playlists.add(dict(PROVIDER))["id"] if source else ""

    @property
    def followed(self):
        return FollowedSeriesStore(self.kept, self.pid)

    def round(self, remote, key, cats=FAVS, now=None):
        snap = sync.collect(self.ctx, cats)
        self.state.adopt(snap)
        result = sync.round_trip(remote, key, self.state.doc, snap, cats, now=now,
                                 fresh=self.state.fresh, joining=self.state.joining,
                                 seen=self.state.seen, had=self.state.had)
        applied, keep = sync.apply(self.ctx, result, snap, sync.collect(self.ctx, cats), cats)
        self.state.doc, self.state.version = keep, result.version
        self.state.took(snap, sync.collect(self.ctx, cats), applied)
        self.state.fresh = self.state.joining = False
        self.state.seen |= sync.seen_after(cats, applied)
        return result, applied


class Box:
    """The site, in memory: a version and the copy."""

    def __init__(self):
        self.version, self.blob = 0, None

    def get(self):
        return (self.version, self.blob) if self.blob is not None else None

    def put(self, seen, blob):
        if seen != self.version:
            return False, self.get()
        self.version, self.blob = self.version + 1, blob
        return True, self.version


def info(name="The Show", *ids, **more):
    return {"info": {"name": name, "cover": "http://x/c.jpg", "category_id": "7", **more},
            "episodes": {"1": [{"id": i, "episode_num": i} for i in ids]}}


def two(tmp_path, source=True):
    slot, key = sync.derive(b"\x07" * 32)
    a, b = Device(tmp_path, "a", slot), Device(tmp_path, "b", slot, source)
    return Box(), key, a, b


def copy_of(box, key):
    return sync.unseal(key, box.blob)["c"].get(sync.FOLLOWS, {})


def test_followed_on_one_is_followed_on_the_other_and_stopped_too(tmp_path):
    box, key, a, b = two(tmp_path)
    a.followed.follow({"series_id": 12, "name": "The Show", "category_id": "7"})
    a.round(box, key, now=100)
    fp = next(iter(a.ctx.fps()))
    assert copy_of(box, key) == {f'["{fp}", "series", "12"]': {"t": 100, "v": 1}}
    b.state.fresh = True
    _res, applied = b.round(box, key, now=200)
    assert applied.follows == {(profiles.MAIN_ID, b.pid)} and applied.any()
    assert b.followed.is_followed(12) and b.followed.nameless() == ["12"]
    assert b.followed.snapshot(12) == {"series_id": 12}         # the provider's number, as a list has it
    # Received is not begun here: nothing goes back.
    before = box.version
    res, applied = b.round(box, key, now=300)
    assert not res.uploaded and not applied.any() and box.version == before
    b.followed.unfollow(12)
    b.round(box, key, now=400)
    assert list(copy_of(box, key).values()) == [{"t": 400, "d": 1}]
    a.round(box, key, now=500)
    assert not a.followed.ids()
    # Begun again later: that wins.
    a.followed.follow({"series_id": 12, "name": "The Show"})
    a.round(box, key, now=600)
    b.round(box, key, now=700)
    assert b.followed.is_followed(12)


def test_asking_the_provider_sends_nothing(tmp_path):
    box, key, a, _b = two(tmp_path)
    a.followed.follow({"series_id": 12, "name": "The Show"})
    a.round(box, key, now=100)
    before, version = sync.digest(a.ctx, FAVS), box.version
    st = a.followed
    st.update(12, info("The Show", 1, 2))
    st.update(12, info("The Show", 1, 2, 3))
    st.seen(12)
    assert sync.digest(a.ctx, FAVS) == before
    assert not a.round(box, key, now=200)[0].uploaded and box.version == version
    st.follow({"series_id": 13})
    assert sync.digest(a.ctx, FAVS) != before


def test_what_is_out_already_is_no_news_where_it_came(tmp_path):
    box, key, a, b = two(tmp_path)
    a.followed.follow({"series_id": 12, "name": "The Show"})
    a.followed.update(12, info("The Show", 1))
    a.round(box, key, now=100)
    b.round(box, key, now=200)
    got, st = info("The Show", 1, 2), b.followed
    assert st.update_rows(12, [], about=series_about({})) == []         # an empty answer is no look
    assert st.nameless() == ["12"]
    assert st.update_rows(12, episode_rows(got), about=series_about(got)) == []
    assert st.snapshot(12) == {"series_id": 12, "name": "The Show", "cover": "http://x/c.jpg",
                               "category_id": "7"}
    assert st.with_new() == [] and not st.nameless()
    assert [e["id"] for e in st.update(12, info("The Show", 1, 2, 3))] == ["3"]


def test_an_answer_that_comes_after_a_round_puts_nothing_back(tmp_path):
    box, key, a, b = two(tmp_path)
    a.followed.follow({"series_id": 12, "name": "The Show"})
    a.followed.follow({"series_id": 13, "name": "Other"})
    a.round(box, key, now=100)
    b.round(box, key, now=200)
    window = b.followed                         # the window's own, read before the next round
    a.followed.unfollow(12)
    a.followed.follow({"series_id": 14, "name": "Third"})
    a.round(box, key, now=300)
    b.round(box, key, now=400)
    window.update(13, info("Other", 1))
    assert sorted(b.followed.ids()) == ["13", "14"] == sorted(window.ids())


def test_a_source_that_is_not_here_keeps_the_entry(tmp_path):
    box, key, a, b = two(tmp_path, source=False)
    a.followed.follow({"series_id": 12, "name": "The Show"})
    a.round(box, key, now=100)
    kept = copy_of(box, key)
    b.state.fresh = True
    _res, applied = b.round(box, key, now=200)
    b.round(box, key, now=300)
    assert not applied.follows and copy_of(box, key) == kept
    # Added here later: followed then.
    b.pid = b.playlists.add(dict(PROVIDER))["id"]
    b.round(box, key, now=400)
    assert b.followed.is_followed(12) and copy_of(box, key) == kept


def test_the_version_before_keeps_them_and_the_update_joins_both(tmp_path):
    """2.1.1 knows nothing of the category: it stays in the copy through its
    rounds, and what both followed when the update comes is put together."""
    box, key, a, b = two(tmp_path)
    b.followed.follow({"series_id": 50, "name": "B's own"})
    b.round(box, key, cats=OLD, now=50)
    a.followed.follow({"series_id": 12, "name": "The Show"})
    a.round(box, key, now=100)
    b.round(box, key, cats=OLD, now=200)
    assert len(copy_of(box, key)) == 1 and b.followed.ids() == ["50"]
    b.round(box, key, now=300)
    a.round(box, key, now=400)
    assert sorted(a.followed.ids()) == sorted(b.followed.ids()) == ["12", "50"]


def test_ids_of_another_form_are_passed_over_and_kept(tmp_path):
    box, key, a, _b = two(tmp_path)
    fp = next(iter(a.ctx.fps()))
    odd = {i: {"t": 90, "v": 1} for i in (
        f'["{fp}", "film", "3"]', f'["{fp}", "series", ""]', f'["{fp}", "series"]', "x")}
    more = {f'["{fp}", "series", "tt-7"]': {"t": 90, "v": {"later": 1}}}
    box.put(0, sync.seal(key, {"v": 1, "c": {sync.FOLLOWS: {**odd, **more}}}))
    a.round(box, key, now=100)
    a.round(box, key, now=200)
    assert a.followed.ids() == ["tt-7"] and a.followed.snapshot("tt-7") == {"series_id": "tt-7"}
    assert copy_of(box, key) == {**odd, **more}


def test_they_go_along_with_the_favorites(tmp_path):
    a = Device(tmp_path, "a", "s")
    assert sync.chosen(a.settings) == ("favorites", "settings", sync.FOLLOWS)
    sync.set_chosen(a.settings, sync.chosen(a.settings))
    assert a.settings.value(sync.K_CATS) == "favorites,settings"
    sync.set_chosen(a.settings, ("settings",))
    assert sync.chosen(a.settings) == ("settings",)
    a.state.seen |= {"favorites", sync.FOLLOWS}
    a.state.doc = {"v": 1, "c": {sync.FOLLOWS: {"x": {"t": 1, "v": 1}}, "later": {"y": {"t": 1, "v": 1}}}}
    assert a.state.limit_to(sync.chosen(a.settings))
    assert sync.FOLLOWS not in a.state.doc["c"] and "later" in a.state.doc["c"]
    assert sync.FOLLOWS not in a.state.seen


def test_each_profile_follows_its_own(tmp_path):
    box, key, a, b = two(tmp_path)
    for d in (a, b):                            # as the window makes it (mw_sync._sync_ctx)
        d.kept, d.settings, d.resume = (
            profiles.ProfileSettings(s.fileName(), QSettings.Format.IniFormat)
            for s in (d.kept, d.settings, d.resume))
        d.main, d.other = (profiles.pinned(d.kept, pid) for pid in (profiles.MAIN_ID, "p1a2b3c4"))
        st = profiles.pinned(d.settings, "p1a2b3c4")
        d.ctx.others = [("p1a2b3c4", st, profiles.pinned(d.resume, "p1a2b3c4"))]
        d.ctx.follows = lambda pid, d=d: profiles.pinned(d.kept, pid)
    FollowedSeriesStore(a.other, a.pid).follow({"series_id": 9, "name": "Theirs"})
    FollowedSeriesStore(a.main, a.pid).follow({"series_id": 12, "name": "Mine"})
    a.round(box, key, now=100)
    fp = next(iter(a.ctx.fps()))
    assert set(copy_of(box, key)) == {f'["{fp}", "series", "12"]', f'["{fp}@p1a2b3c4", "series", "9"]'}
    _res, applied = b.round(box, key, now=200)
    assert applied.follows == {(profiles.MAIN_ID, b.pid), ("p1a2b3c4", b.pid)}
    assert FollowedSeriesStore(b.main, b.pid).ids() == ["12"] and FollowedSeriesStore(b.other, b.pid).ids() == ["9"]
