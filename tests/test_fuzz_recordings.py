"""Fuzzing what the recorder's new helpers read from outside
(tests/fuzz_util.py): comskip's EDL and frames' list (core/comskip.py - a
program's output, read into "Skip ad" marks), what the system's tools say
for a wake (core/rec_wake.py: powercfg's answer, the RTC's alarm, a
process's capabilities, the wake kept in the settings) and a series rule's
retention (core/rec_retention.limit_of - a rule from a backup or another
computer's copy). Each gives values of its type and in range, or none -
never an exception, a hang, or time that grows faster than its input."""
from __future__ import annotations

from dopeiptv.core import comskip, rec_wake, skip_marks
from dopeiptv.core import rec_retention as rr
from tests import fuzz_util as fz
from tests.test_comskip import EDL, TXT
from tests.test_rec_wake import POWERCFG, STATUS


def test_fuzz_comskip_output():
    def target(data: bytes) -> None:
        for reader in (comskip.read_edl, comskip.read_txt):
            got = reader(data)
            assert len(got) <= skip_marks.ADS_MAX
            for m in got:
                assert m.kind == skip_marks.AD and 0 <= m.start < m.end <= comskip.TIME_MOST
                assert skip_marks.LEAST_S <= m.end - m.start <= skip_marks.MOST_S

    fz.fuzz("comskip-output", target,
            lambda rng: fz.mutate_bytes(rng, rng.choice((EDL, TXT)), tokens=[b"\t", b"\n", b"e9"]),
            seeds=[EDL, TXT, b"", b"\n" * 100_000, b"1e999 1e999 0\n", b"nan inf 0\n"])
    # A huge output is read no further than its cap, in time with it.
    fz.linear(lambda d: comskip.read_edl(d), lambda n: b"10 20 0\n" * n, 50_000)


def test_fuzz_what_the_system_says():
    def target(text: str) -> None:
        got = rec_wake.parse_powercfg(text)
        assert got is None or all(v in (0, 1, 2) for v in got)
        alarm = rec_wake.parse_wakealarm(text)
        assert alarm is None or 0 < alarm < 1e11
        assert rec_wake.wake_alarm_capable(text) in (True, False)
        rec_wake.kept(text)

    fz.fuzz("wake-system-text", target,
            lambda rng: fz.mutate_text(rng, rng.choice((POWERCFG, STATUS, "1800000000\n")),
                                       tokens=["0x", "CapEff:", "\n", "\t"]),
            seeds=[POWERCFG, STATUS, "", "0x" * 40_000])
    fz.linear(rec_wake.parse_powercfg, lambda n: "0x0000000A " * n, 5_000)


def test_fuzz_a_rules_limit():
    def target(rule):
        limit = rr.limit_of(rule)
        assert limit is None or (limit[0] in rr.MOST and 1 <= limit[1] <= rr.MOST[limit[0]])
        recs = [rr.Rec(str(i), float(i), bool(i % 2), i % 5 == 0) for i in range(12)]
        got = rr.plan(recs, limit, 50.0, "11")
        assert "11" not in got and len(set(got)) == len(got)
        assert not {r.path for r in recs if r.kept} & set(got)

    seed = {"id": "a1", "kind": "title", "text": "x", "scope": "any", "keep": {"latest": 3}}
    fz.fuzz("rule-keep", target, lambda rng: fz.json_value(rng, seed),
            seeds=[seed, {"keep": {"days": 7}}])


def test_fuzz_archive_window():
    from dopeiptv.core import rec_archive as archive

    now = 1_800_000_000
    seed = {"source": "a", "source_kind": "xtream", "stream_key": "7", "auto_target": "target",
            "start": now, "stop": now + 1920, "prog_start": now - 2400, "prog_stop": now - 600,
            "url_later": {"source": "a", "archive": {
                "start": now - 2400, "stop": now - 600, "depth": 1440}}}

    def target(fields):
        if not isinstance(fields, dict):
            return
        if archive.ready(fields, now):
            assert archive.is_archive(fields)
            assert str(fields["stream_key"]).isascii() and str(fields["stream_key"]).isdigit()
            arc = fields["url_later"]["archive"]
            length = float(arc["stop"]) - float(arc["start"])
            assert 0 < length <= 86400 and now + length <= float(fields["stop"])

    assert archive.ready(seed, now)
    fz.fuzz("archive-window", target, lambda rng: fz.json_value(rng, seed), seeds=[seed])
