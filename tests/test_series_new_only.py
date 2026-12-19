"""A series rule's "only new episodes" (core/series_rules.only_new,
core/series_plan.schedule): an airing the guide says was shown before left
out, and an episode the rule has had - recorded, scheduled, reminded of, or
a recording of it on the disk (core/recording.episodes_on_disk) - and an
episode found twice taken once. A rule from before there was a choice
records everything, as it did."""
from __future__ import annotations

import json

import pytest

from dopeiptv.core import series_plan
from dopeiptv.core import series_rules as sr
from dopeiptv.core.recording import RecordingManager, episodes_on_disk, read_info

NOW = 1_800_000_000.0
H = 3600.0


class _Settings(dict):
    def value(self, key, default=None):
        return self.get(key, default)

    def setValue(self, key, value):  # noqa: N802 - Qt's name
        self[key] = value


CH = {"stream_id": 1, "name": "One"}


def _air(rule, title, start, episode="", repeat=False):
    return sr.Airing(rule, CH, "1", title, start, start + 1800, "http://x/1.ts",
                     episode=episode, repeat=repeat)


def test_the_guides_episode_and_repeat_reach_the_airing():
    rule = sr.make_rule("Show", channel=CH, new_only=True)
    assert rule["new_only"] is True and sr.new_only(rule)

    def programmes(ch, lo, hi, keep):
        return [{"title": "Show", "start_timestamp": NOW + H, "stop_timestamp": NOW + 2 * H,
                 "season": 2, "episode": 5, "repeat": True},
                {"title": "Show", "start_timestamp": NOW + 3 * H, "stop_timestamp": NOW + 4 * H,
                 "episode": 12, "part": 1, "parts": 2}]
    got = sr.find_airings([rule], [CH], programmes, NOW)
    assert [(a.episode, a.repeat) for a in got] == [("2:5", True), (":12:1", False)]
    # A rule from before: no field, off; a value that is not true, off too.
    assert not sr.new_only({"id": "x"}) and not sr.new_only({"new_only": 1})
    assert sr.make_rule("Show").get("new_only") is None


def test_only_new_leaves_out_repeats_what_the_rule_had_and_what_is_on_disk():
    keen = sr.make_rule("Show", new_only=True)
    every = sr.make_rule("Other")
    a = [_air(keen["id"], "Show", NOW + H, "2:5", repeat=True),        # shown before
         _air(keen["id"], "Show", NOW + 2 * H, "2:6"),                 # had
         _air(keen["id"], "Show", NOW + 3 * H, "2:7"),                 # on the disk
         _air(keen["id"], "Show", NOW + 4 * H, "2:8"),                 # new
         _air(keen["id"], "Show", NOW + 5 * H, "2:8"),                 # the same again
         _air(keen["id"], "Show", NOW + 6 * H),                        # no episode: new
         _air(every["id"], "Other", NOW + H, "1:1", repeat=True)]      # another rule's
    out: list = []
    got = sr.only_new(a, [keen, every], {keen["id"]: {"2:6"}}, {("show", "2:7")}, out)
    assert [(x.title, x.episode) for x in got] == [("Other", "1:1"), ("Show", "2:8"), ("Show", "")]
    assert len(out) == 4
    # A rule that records everything leaves all of them in.
    keen.pop("new_only")
    assert len(sr.only_new(a, [keen, every])) == len(a)


def test_the_store_remembers_a_rules_episodes_and_old_rules_read_as_before():
    s = _Settings()
    # A rule from before there was a choice, as an older app wrote it.
    old = {"id": "abc", "kind": sr.EXACT, "text": "Show", "scope": sr.ANY}
    s["series_rules_p"] = json.dumps({"rules": [old], "taken": []})
    store = sr.SeriesRuleStore(s, "p")
    assert store.rules() == [old] and not sr.new_only(store.rules()[0])
    assert store.note_episodes("abc", ["1:1"]) is False      # it records everything
    keen = store.add(sr.make_rule("News", new_only=True))
    assert store.note_episodes(keen["id"], ["1:1", "1:2", "1:1"]) is True
    assert store.note_episodes(keen["id"], ["1:2"]) is False
    again = sr.SeriesRuleStore(s, "p")
    assert again.episodes(keen["id"]) == {"1:1", "1:2"}
    jobs = [{"rule": keen["id"], "status": "scheduled", "episode": "1:3"},
            {"rule": keen["id"], "status": "failed", "episode": "1:4"},
            {"rule": keen["id"], "status": "done", "episode": "1:5"}]
    assert again.had(jobs)[keen["id"]] == {"1:1", "1:2", "1:3", "1:5"}
    # The same rule asked again for every episode: off, kept so.
    back = again.add(sr.make_rule("News"))
    assert back["id"] == keen["id"] and not sr.new_only(back)
    assert not sr.new_only(sr.SeriesRuleStore(s, "p").get(keen["id"]))
    # Bounded, and gone with its rule.
    again.add(sr.make_rule("News", new_only=True))
    again.note_episodes(keen["id"], [f"1:{n}" for n in range(sr.EPISODES_KEPT + 50)])
    assert len(again.episodes(keen["id"])) == sr.EPISODES_KEPT
    again.remove(keen["id"])
    assert "episodes" not in json.loads(s["series_rules_p"])
    # A damaged memory reads as none.
    s["series_rules_q"] = json.dumps({"rules": [old], "episodes": {"abc": "x", "zz": [1]}})
    assert sr.SeriesRuleStore(s, "q").episodes("abc") == set()


class _Rec:
    def __init__(self):
        self.jobs: list[dict] = []
        self.open_shared = None

    def recorder(self):
        return "ffmpeg", "/bin/true"

    def total_cap_exceeded(self):
        return False

    def cancel(self, job_id):
        pass

    def remove_job(self, job_id):
        pass

    def update_job_times(self, job_id, start, stop, extra=None):
        pass

    def add_job(self, url, title, start, stop, icon=None, channel="", extra=None):
        job = {"id": str(len(self.jobs)), "url": url, "title": title, "start": start,
               "stop": stop, "status": "scheduled", **(extra or {})}
        self.jobs.append(job)
        return job


def test_schedule_keeps_the_episode_on_the_job_and_records_each_once():
    s = _Settings()
    store = sr.SeriesRuleStore(s, "p")
    keen = store.add(sr.make_rule("Show", channel=CH, new_only=True))
    rec = _Rec()

    def found(*airings):
        out = series_plan.Airings(airings)
        out.on_disk = {("show", "3:3")}
        return out
    done = series_plan.schedule(
        found(_air(keen["id"], "Show", NOW + H, "3:1"), _air(keen["id"], "Show", NOW + 2 * H, "3:1"),
              _air(keen["id"], "Show", NOW + 3 * H, "3:2", repeat=True),
              _air(keen["id"], "Show", NOW + 4 * H, "3:3")),
        rec, store, s, later=False, max_connections=None, name_of=lambda c: c["name"],
        extra_of=lambda c: {}, now=NOW)
    assert [(p.airing.start, p.airing.episode) for p in done.added] == [(NOW + H, "3:1")]
    assert rec.jobs[0]["episode"] == "3:1"
    # Recorded since: into the rule's memory, and a later airing of it left out.
    rec.jobs[0]["status"] = "done"
    done = series_plan.schedule(found(_air(keen["id"], "Show", NOW + 30 * H, "3:1")), rec, store, s,
                                later=False, max_connections=None, name_of=lambda c: c["name"],
                                extra_of=lambda c: {}, now=NOW)
    assert not done.added and store.episodes(keen["id"]) == {"3:1"}
    # A recording that failed is not had: its next airing is recorded.
    rec.jobs[0]["status"] = "failed"
    store2 = sr.SeriesRuleStore(_Settings(), "p")
    keen2 = store2.add(sr.make_rule("Show", channel=CH, new_only=True))
    rec.jobs[0]["rule"] = keen2["id"]
    done = series_plan.schedule(found(_air(keen2["id"], "Show", NOW + 30 * H, "3:1")), rec, store2,
                                _Settings(), later=False, max_connections=None,
                                name_of=lambda c: c["name"], extra_of=lambda c: {}, now=NOW)
    assert [p.airing.episode for p in done.added] == ["3:1"]


@pytest.mark.parametrize("removed", [False, True])
def test_empty_or_removed_video_does_not_block_the_next_airing(tmp_path, removed):
    video = tmp_path / "Show.ts"
    video.touch()
    rm = RecordingManager.__new__(RecordingManager)
    rm._info_at_start(str(video), {"title": "Show", "episode": "2:5", "channel": "One"}, NOW)
    if removed:
        rm._drop_empty(str(video))
    assert video.exists() is not removed
    assert read_info(str(video))["episode"] == "2:5"
    s = _Settings()
    store = sr.SeriesRuleStore(s, "p")
    rule = store.add(sr.make_rule("Show", channel=CH, new_only=True))
    airing = _air(rule["id"], "Show", NOW + H, "2:5")
    found = series_plan.Airings([airing])
    found.on_disk = episodes_on_disk(str(tmp_path))
    result = series_plan.schedule(found, _Rec(), store, s, later=False, max_connections=1,
                                  name_of=lambda c: c["name"], extra_of=lambda c: {}, now=NOW)
    assert [plan.airing for plan in result.added] == [airing]
    assert video.exists() is not removed and read_info(str(video))["episode"] == "2:5"


def test_a_link_to_another_video_is_not_a_recorded_episode(tmp_path):
    video = tmp_path / "Show.ts"
    target = tmp_path / "Other.ts"
    target.write_bytes(b"other")
    try:
        video.symlink_to(target)
    except OSError:
        pytest.skip("symlinks unavailable")
    rm = RecordingManager.__new__(RecordingManager)
    rm._info_at_start(str(video), {"title": "Show", "episode": "2:5", "channel": "One"}, NOW)
    assert not episodes_on_disk(str(tmp_path))
    assert target.read_bytes() == b"other"


def test_pending_validation_blocks_duplicates_without_becoming_a_permanent_success():
    s = _Settings()
    store = sr.SeriesRuleStore(s, "p")
    rid = store.add(sr.make_rule("Show", channel=CH, new_only=True))["id"]
    rec = _Rec()
    job = rec.add_job("url", "Show", NOW - H, NOW - 60,
                      extra={"rule": rid, "episode": "2:5", "status": "done", "_validating": True})
    airing = _air(rid, "Show", NOW + 30 * H, "2:5")

    def schedule():
        return series_plan.schedule(series_plan.Airings([airing]), rec, store, s,
                                    later=False, max_connections=1, name_of=lambda c: c["name"],
                                    extra_of=lambda c: {}, now=NOW)

    assert not schedule().added and not store.episodes(rid)
    job.pop("_validating")
    job["status"] = "failed"
    assert [plan.airing for plan in schedule().added] == [airing]


def test_a_recordings_episode_is_kept_in_its_sidecar_and_found_on_the_disk(tmp_path):
    video = tmp_path / "sub" / "Show 2026.ts"
    video.parent.mkdir()
    video.write_bytes(b"x")
    rm = RecordingManager.__new__(RecordingManager)
    rm._info_at_start(str(video), {"title": "The  Show", "episode": "2:5", "channel": "One"}, NOW)
    info = read_info(str(video))
    assert (info["programme"], info["episode"], info["channel"]) == ("The  Show", "2:5", "One")
    # An edit of its title keeps what the guide said.
    rm.write_info(str(video), "My title", "words")
    assert read_info(str(video))["episode"] == "2:5"
    assert episodes_on_disk(str(tmp_path)) == {("the show", "2:5")}
    # A sidecar that says another shape of episode is read without it.
    side = tmp_path / "Other.ts.info.json"
    side.write_text(json.dumps({"title": "x", "programme": "Other", "episode": "../../x"}))
    assert "episode" not in read_info(str(tmp_path / "Other.ts"))
    assert episodes_on_disk(str(tmp_path), most=0) == set()
    assert episodes_on_disk(str(tmp_path / "none")) == set()


def test_a_later_eligible_showing_survives_a_busy_first_slot():
    s = _Settings()
    s.setValue(sr.PAD_BEFORE_KEY, 3)
    store = sr.SeriesRuleStore(s, "p")
    rule = store.add(sr.make_rule("Show", channel=CH, new_only=True))
    rec = _Rec()
    # Another source of this account overlaps only the first three minutes of padding.
    rec.add_job("other", "Other", NOW + 300, NOW + H - 30, extra={"source": "alias", "stream_key": "9"})
    airings = [_air(rule["id"], "Show", NOW + n * H, "2:4", repeat=(n == 2)) for n in range(1, 5)]
    for airing in airings:
        airing.source = "p"

    def schedule():
        return series_plan.schedule(airings, rec, store, s, later=False, max_connections=1,
                                    accounts={"p": "p", "alias": "p"}, name_of=lambda c: c["name"],
                                    extra_of=lambda c: {"source": "p"}, now=NOW)

    # An existing rule keeps its first choice. Trial slots require opt-in.
    rec.jobs[0].update(source="p", stop=NOW + H + 60)
    assert not schedule().added and len(rec.jobs) == 1
    rec.jobs[0].update(source="alias", stop=NOW + H - 30)
    assert store.set_try_another(rule["id"], True)
    result = schedule()
    assert [p.airing for p in result.added] == [airings[2]] and not result.left_out
    assert rec.jobs[-1]["start"] == NOW + 3 * H - 180
    assert not schedule().added and len(rec.jobs) == 2


@pytest.mark.parametrize("repeat", [False, True])
@pytest.mark.parametrize("limit, effective, free", [
    (1, None, False), (None, None, False), (2, 1, False), (1, 2, False), (2, 2, True)])
def test_try_another_checks_the_shared_account_even_without_a_later_choice(repeat, limit, effective, free):
    s = _Settings()
    s.setValue(sr.PAD_BEFORE_KEY, 3)
    store = sr.SeriesRuleStore(s, "p")
    rule = store.add(sr.make_rule("Show", channel=CH, new_only=True, try_another=True))
    rec = _Rec()
    # An alias of the account holds the connection only during the padding.
    busy = rec.add_job("other", "Other", NOW + 300, NOW + H - 30,
                       extra={"source": "alias", "stream_key": "9"})
    first = _air(rule["id"], "Show", NOW + H, "2:4")
    found = [first]
    if repeat:
        found.append(_air(rule["id"], "Show", NOW + 3 * H, "2:4", repeat=True))
    for airing in found:
        airing.source = "p"
    done = series_plan.schedule(found, rec, store, s, later=False, max_connections=limit,
                                accounts={"p": "p", "alias": "p"}, alternative_limit=effective,
                                name_of=lambda c: c["name"], extra_of=lambda c: {"source": "p"}, now=NOW)
    assert [p.airing for p in done.added] == ([first] if free else [])
    assert done.left_out == ([] if free else [(first, sr.CONNECTIONS)])
    assert rec.jobs[0] is busy and len(rec.jobs) == 1 + int(free)


@pytest.mark.parametrize("source, earlier, use_later", [
    ("alias", True, True), ("alias", False, False), ("p", True, False), ("other", True, False)])
def test_a_lower_priority_booking_that_will_already_hold_an_alias_connection(source, earlier, use_later):
    busy = {"status": "scheduled", "source": source, "stream_key": "9", "priority": -1,
            "start": NOW + H - (300 if earlier else 0), "stop": NOW + 2 * H}
    first, later = [_air("r", "Show", NOW + n * H, "2:4") for n in (1, 3)]
    first.source = later.source = "p"
    chosen, = sr.plan([first], [busy], [], NOW, connections=1, alternatives=[later],
                      accounts={"p": "p", "alias": "p"})
    assert chosen.airing is (later if use_later else first)


@pytest.mark.parametrize("channel", [None, CH])
def test_keyword_history_distinguishes_titles_with_the_same_episode_number(channel):
    s = _Settings()
    store = sr.SeriesRuleStore(s, "p")
    rule = store.add(sr.make_rule("Show", sr.WORD, channel=channel, new_only=True))
    rid = rule["id"]
    rec = _Rec()

    def schedule(*titles):
        found = [_air(rid, title, NOW + i * H, "2:4") for i, title in enumerate(titles, 1)]
        done = series_plan.schedule(found, rec, store, s, later=False, max_connections=1,
                                    name_of=lambda c: c["name"], extra_of=lambda c: {}, now=NOW)
        return [p.airing.title for p in done.added]

    assert schedule("Show A", "Show B", "  SHOW  a ") == ["Show A", "Show B"]
    assert [j["episode"] for j in rec.jobs] == ["2:4", "2:4"]
    # Pending jobs count, then their history after the files and jobs are gone.
    again = [_air(rid, f"Show {suffix}", NOW + 30 * H, "2:4") for suffix in "ABC"]
    assert sr.only_new(again, [rule], store.had(rec.jobs)) == [again[2]]
    for j in rec.jobs:
        j["status"] = "done"
    assert not schedule()
    restored = sr.SeriesRuleStore(s, "p")
    assert sr.only_new(again, [rule], restored.had()) == [again[2]]
    # Old entries have no title. A matching number stays recorded.
    restored.note_episodes(rid, ["2:5"])
    assert not sr.only_new([_air(rid, "Show A", NOW + H, "2:5")], [rule], restored.had())


def test_keyword_retries_choose_one_slot_for_each_distinct_title():
    s = _Settings()
    store = sr.SeriesRuleStore(s, "p")
    rid = store.add(sr.make_rule("Show", sr.WORD, new_only=True, try_another=True))["id"]
    rec = _Rec()
    rec.add_job("other", "Other", NOW + 300, NOW + 3 * H, extra={"source": "p", "stream_key": "9"})
    found = [_air(rid, f"Show {suffix}", NOW + i * H, "2:4") for i, suffix in enumerate("ABABAB", 1)]
    for airing in found:
        airing.source = "p"
    done = series_plan.schedule(found, rec, store, s, later=False, max_connections=1,
                                name_of=lambda c: c["name"], extra_of=lambda c: {"source": "p"}, now=NOW)
    assert [p.airing for p in done.added] == found[2:4]
    assert not done.left_out


@pytest.mark.parametrize("opted_in", [False, True])
@pytest.mark.parametrize("extra,can_yield", [
    ({}, True),
    ({"by_hand": True}, False),
    ({"_elsewhere": {"who": "server"}}, False),
    ({"_own": False}, False),
    ({"source": "alias"}, False),
])
def test_try_another_respects_a_running_recording_that_cannot_yield(opted_in, extra, can_yield):
    settings = _Settings()
    store = sr.SeriesRuleStore(settings, "p")
    rule = store.add(sr.make_rule("Show", channel=CH, new_only=True, try_another=opted_in))
    assert store.set_priority(rule["id"], 1)
    rec = _Rec()
    active = rec.add_job("other", "Other", NOW - H, NOW + 2 * H,
                         extra={"source": "p", "stream_key": "9", "_own": True, **extra})
    active["status"] = "recording"
    original = dict(active)
    first, later = [_air(rule["id"], "Show", NOW + n * H, "2:4") for n in (1, 3)]
    first.source = later.source = "p"
    done = series_plan.schedule([first, later], rec, store, settings, later=False,
                                max_connections=1, accounts={"p": "p", "alias": "p"},
                                name_of=lambda c: c["name"], extra_of=lambda c: {"source": "p"}, now=NOW)
    booked, = done.added
    assert booked.airing is (later if opted_in and not can_yield else first)
    assert not done.left_out and rec.jobs[-1]["priority"] == 1
    assert rec.jobs[0] == original


def test_a_cancelled_episode_or_a_different_episode_never_becomes_a_retry():
    first = _air("r", "Show", NOW + H, "2:4")
    busy = {"status": "scheduled", "source": "p", "start": NOW + H, "stop": NOW + 2 * H}
    later = _air("r", "Show", NOW + 3 * H, "2:4")
    taken = [{"key": first.key, "start": first.start, "stop": first.stop, "title": "show"}]
    assert not sr.plan([first], [busy], taken, NOW, connections=1, alternatives=[later])
    third = _air("r", "Show", NOW + 5 * H, "2:4")
    taken = [{"key": later.key, "start": later.start, "stop": later.stop, "title": "show"}]
    assert not sr.plan([first], [busy], taken, NOW, connections=1, alternatives=[later, third])
    later.detail = ("a different subtitle",)
    assert not sr.plan([first], [busy], [], NOW, connections=1, alternatives=[later])
    later.detail = ()
    later.title = "Another show"
    assert not sr.plan([first], [busy], [], NOW, connections=1, alternatives=[later])


def test_try_another_is_explicit_checked_and_remembered_per_recording_rule():
    s = _Settings()
    store = sr.SeriesRuleStore(s, "p")
    rule = store.add(sr.make_rule("Show", new_only=True))
    assert "try_another" not in rule and not sr.try_another(rule)
    assert sr.make_rule("Show", try_another=True) is None
    assert sr.make_rule("Show", action=sr.REMIND, new_only=True, try_another=True) is None
    for bad in (1, "true", None):
        assert not store.add(dict(rule, try_another=bad))
        assert not store.set_try_another(rule["id"], bad)
    store.note_episodes(rule["id"], ["1:2"])
    assert store.set_try_another(rule["id"], True)
    again = sr.SeriesRuleStore(s, "p")
    assert sr.try_another(again.get(rule["id"]))
    assert again.set_try_another(rule["id"], False)
    fresh = sr.SeriesRuleStore(s, "p")
    assert fresh.rules() == [rule] and fresh.episodes(rule["id"]) == {"1:2"}
    assert sr.try_another(fresh.add(sr.make_rule("Show", new_only=True, try_another=True)))
    assert not sr.try_another(fresh.add(sr.make_rule("Show")))
    assert not fresh.set_try_another(rule["id"], True)


@pytest.mark.parametrize("earlier", [True, False])
@pytest.mark.parametrize("limit, effective, expected", [(1, None, 15000), (None, None, 15000),
                                                      (2, 1, 15000), (2, 2, 10000)])
def test_a_fixed_recordings_margin_cannot_be_trimmed(earlier, limit, effective, expected):
    a, b = (9000, 10000) if earlier else (11000, 12000)
    fixed = {"status": "scheduled", "stream_key": "1", "prog_start": a, "prog_stop": b,
             "start": a - 120, "stop": b + 120}
    first = sr.Airing("r", CH, "1", "Show", 10000, 11000, episode="2:4")
    later = sr.Airing("r", CH, "1", "Show", 15000, 16000, episode="2:4")
    plan, = sr.plan([first], [fixed], [], 8000, connections=limit, alternative_limit=effective,
                    alternatives=[later])
    assert plan.start == expected and fixed["start"] == a - 120 and fixed["stop"] == b + 120
