"""Fuzzing what podcasts read from outside (tests/fuzz_util.py): Apple's
search answer, a podcast's RSS feed, its durations, and the store's own
values read back (core/podcasts.py). Each holds to what it says it raises,
never hangs, never grows faster than its input."""
from __future__ import annotations

import json

import pytest

from dopeiptv.core import podcasts as store_mod
from dopeiptv.providers import podcasts as pc
from tests import fuzz_util as fz
from tests.test_podcasts import FEED


@pytest.fixture(autouse=True)
def _names_forgotten():
    """A feed's addresses are noted as an internet source's names (core/
    dest_guard.note_outside, providers/podcasts.py): none of them outlives
    its test - another test may use the same name at a home address."""
    from dopeiptv.core import dest_guard
    dest_guard.forget_names()
    yield
    dest_guard.forget_names()


def test_fuzz_the_readers():
    fz.fuzz("podcast_search", pc.read_search,
            lambda rng: fz.json_value(rng, {"results": [{"collectionName": "A", "feedUrl": "https://f.example/a",
                                                         "artworkUrl600": "https://i.example/a.jpg",
                                                         "trackCount": 3}]}),
            check=fz.bounded())
    fz.fuzz("podcast_feed", lambda d: pc.parse_feed(d, "https://feeds.example/f"),
            lambda rng: fz.mutate_xml(rng, FEED, ("rss", "channel", "item", "enclosure", "title",
                                                  "guid", "pubDate", "itunes:duration")),
            allowed=(ValueError, SyntaxError), check=fz.bounded())
    fz.fuzz("podcast_duration", pc.duration_of,
            lambda rng: fz.mutate_text(rng, rng.choice(("59:30", "1:02:03", "3600", ""))))


def test_fuzz_the_store_read_back():
    class S(dict):
        def value(self, k, d=None):
            return self.get(k, d)

        def setValue(self, k, v):
            self[k] = v
    good_subs = '[{"feed": "https://f.example/a", "name": "A", "author": "B", "own": true}]'
    good_state = '{"podcast:abc": [120.0, 600.0, false, 1800000000.0]}'

    def target(data):
        subs, state = data
        st = store_mod.PodcastStore(S({store_mod.SUBS_KEY: subs, store_mod.STATE_KEY: state}))
        st.record("podcast:abc", 300, 600)
        return st.subscriptions()
    fz.fuzz("podcast_store", target,
            lambda rng: (fz.json_body(rng, json.loads(good_subs)).decode("utf-8", "replace"),
                         fz.json_body(rng, json.loads(good_state)).decode("utf-8", "replace")),
            check=fz.bounded())


def test_feed_parsing_is_linear():
    def make(n):
        return (b"<rss><channel><title>T</title>" + b"".join(
            b"<item><title>E</title><guid>%d</guid><enclosure url='https://a.example/%d.mp3'/>"
            b"<description>&lt;p&gt;x&lt;/p&gt;</description></item>" % (i, i)
            for i in range(n)) + b"</channel></rss>")
    fz.linear(lambda d: pc.parse_feed(d, "https://f.example/f"), make, 60)
