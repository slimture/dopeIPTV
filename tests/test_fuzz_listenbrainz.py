"""Fuzzing what ListenBrainz's side reads from outside (tests/fuzz_util.py):
its answers to Check token and to a listen, as JSON and as the bytes a
server could send, and a song's tags made into what is told. Each holds to
what it says it raises, never hangs, never grows faster than its input."""
from __future__ import annotations

from dopeiptv.providers import listenbrainz as lb
from tests import fuzz_util as fz

TOKEN = "f2b5c3d4-aaaa-4bbb-8ccc-1234567890ab"
VALID = {"code": 200, "message": "Token valid.", "valid": True, "user_name": "rob"}
TAKEN = {"status": "ok"}


def test_fuzz_the_readers():
    fz.fuzz("listenbrainz_validation", lb.read_validation,
            lambda rng: fz.json_value(rng, VALID),
            allowed=(lb.ListenBrainzError,), check=fz.bounded())
    fz.fuzz("listenbrainz_submission", lb.read_submission,
            lambda rng: fz.json_value(rng, TAKEN))


def test_fuzz_the_answers_as_sent():
    statuses = (200, 200, 200, 400, 401, 429, 500, 302)

    def target(given):
        status, data = given
        with fz.FakeNet(lambda _asked: (status, data)):
            return lb.Client().validate(TOKEN)

    fz.fuzz("listenbrainz_answer", target,
            lambda rng: (rng.choice(statuses), fz.json_body(rng, VALID)),
            allowed=(lb.ListenBrainzError,), check=fz.bounded())


def test_fuzz_what_is_told():
    def target(given):
        artist, title, album, length = given
        t = lb.track(artist, title, album, length)
        return lb.body(lb.SINGLE, t, 1) if t else None

    fz.fuzz("listenbrainz_track", target,
            lambda rng: (fz.mutate_text(rng, "Robyn"), fz.mutate_text(rng, "Dancing On My Own"),
                         fz.mutate_text(rng, "Body Talk"),
                         rng.choice((None, 0, -1, 1e308, float("nan"), 212.5, "212", True))),
            check=fz.bounded())


def test_reading_is_linear():
    fz.linear(lambda d: lb.read_validation({"valid": True, "user_name": d}),
              lambda n: "rob" + " \x1b\u202e" * n, 20000)
    fz.linear(lambda d: lb.track(d, d, d), lambda n: "a \t\x00" * n, 20000)
