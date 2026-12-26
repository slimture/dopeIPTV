"""Podcasts (providers/podcasts.py, core/podcasts.py, ui/mw_podcasts.py):
Apple's search asked with the words typed alone; a feed read from its own
address over https, never redirected down to http nor home; the RSS parsed
as hostile XML, bounded; an address from outside never at home; the
subscriptions and each episode's place kept - nothing of a private
playback; an episode played as music, from where it got to, as no
source's; a kids profile has none."""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from dopeiptv.core import podcasts as store_mod
from dopeiptv.providers import podcasts as pc
from tests import fuzz_util as fz


@pytest.fixture(autouse=True)
def _names_forgotten():
    """A feed's addresses are noted as an internet source's names (core/
    dest_guard.note_outside, providers/podcasts.py): none of them outlives
    its test - another test may use the same name at a home address."""
    from dopeiptv.core import dest_guard
    dest_guard.forget_names()
    yield
    dest_guard.forget_names()


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
<channel><title>Good Show</title><itunes:author>Ann</itunes:author>
<description>&lt;p&gt;About &lt;b&gt;things&lt;/b&gt;&lt;/p&gt;</description>
<itunes:image href="https://cdn.example/show.jpg"/>
<item><title>Old one</title><guid>ep1</guid><pubDate>Mon, 01 Jan 2024 10:00:00 +0000</pubDate>
<enclosure url="https://cdn.example/1.mp3" type="audio/mpeg" length="1000"/>
<itunes:duration>59:30</itunes:duration></item>
<item><title>New one</title><guid>ep2</guid><pubDate>Tue, 02 Jan 2024 10:00:00 +0000</pubDate>
<enclosure url="https://cdn.example/2.mp3" type="audio/mpeg"/>
<itunes:duration>1:02:03</itunes:duration><description>Two</description></item>
<item><title>No file</title><guid>ep3</guid></item>
<item><title>A file here</title><enclosure url="file:///etc/passwd"/></item>
<item><title>At home</title><enclosure url="http://192.168.1.5/x.mp3"/></item>
<item><title>Loopback</title><enclosure url="http://127.0.0.1/x.mp3"/></item>
</channel></rss>"""


def test_the_feed_parsed_bounded_and_kept_off_home():
    f = pc.parse_feed(FEED, "https://feeds.example/show.xml")
    assert (f.title, f.author, f.image) == ("Good Show", "Ann", "https://cdn.example/show.jpg")
    assert f.desc == "About things"
    assert [e.title for e in f.episodes] == ["New one", "Old one"]       # the newest first
    new, old = f.episodes
    assert new.duration == 3723 and old.duration == 3570 and old.size == 1000
    assert new.key == pc.episode_key("https://feeds.example/show.xml", "ep2")
    assert new.key.startswith("podcast:") and "example" not in new.key
    # A feed the person typed at home: what it names may be at home too.
    home = pc.parse_feed(FEED, "http://192.168.1.5/show.xml", home_ok=True)
    assert "At home" in [e.title for e in home.episodes]
    assert "Loopback" not in [e.title for e in home.episodes]           # never this computer


def test_an_episode_whose_file_has_spaces_in_its_name_is_there():
    feed = pc.parse_feed(
        b'<rss><channel><title>Show</title><item><title>One</title>'
        b'<enclosure url="https://cdn.example/My Show/part 1.mp3?a=b c"/></item>'
        b'<item><title>Two</title><enclosure url="https://cdn .example/2.mp3"/></item>'
        b'</channel></rss>', "https://show.example/rss")
    assert [e.url for e in feed.episodes] == ["https://cdn.example/My%20Show/part%201.mp3?a=b%20c"]


def test_a_long_feed_written_oldest_first_keeps_its_newest_episodes(monkeypatch):
    monkeypatch.setattr(pc, "EPISODES_MAX", 3)
    items = "".join(
        f'<item><title>E{n}</title><pubDate>Mon, {n:02d} Jan 2024 10:00:00 GMT</pubDate>'
        f'<enclosure url="https://cdn.example/{n}.mp3" type="audio/mpeg"/></item>'
        for n in range(1, 10))
    feed = pc.parse_feed(
        f"<rss><channel><title>Show</title>{items}</channel></rss>".encode(),
        "https://show.example/rss")
    assert [e.title for e in feed.episodes] == ["E9", "E8", "E7"]


def test_a_feed_with_a_dtd_or_no_channel_is_refused():
    bomb = (b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;">]>'
            b"<rss><channel><title>&b;</title></channel></rss>")
    with pytest.raises(ValueError):
        pc.parse_feed(bomb, "https://x.example/f")
    with pytest.raises(ValueError):
        pc.parse_feed(b"<feed/>", "https://x.example/f")
    big = b"<rss><channel>" + b"<item><enclosure url='https://a.example/x.mp3'/><guid>%d</guid></item>" \
        * 2 + b"</channel></rss>"
    assert len(pc.parse_feed(big.replace(b"%d", b"1"), "https://x.example/f").episodes) == 1
    many = b"<rss><channel>" + b"".join(
        b"<item><guid>%d</guid><enclosure url='https://a.example/x.mp3'/></item>" % i
        for i in range(pc.EPISODES_MAX + 50)) + b"</channel></rss>"
    assert len(pc.parse_feed(many, "https://x.example/f").episodes) == pc.EPISODES_MAX


def test_the_search_sends_the_words_typed_alone():
    answer = {"resultCount": 3, "results": [
        {"collectionName": "Good Show", "artistName": "Ann", "feedUrl": "https://feeds.example/a",
         "artworkUrl600": "https://img.example/a.jpg", "primaryGenreName": "News", "trackCount": 9},
        {"collectionName": "Home", "feedUrl": "http://10.0.0.2/feed"},
        {"collectionName": "Same", "feedUrl": "https://feeds.example/a"},
        {"collectionName": "No feed"}]}
    seen = []

    def net(asked):
        seen.append(asked)
        return json.dumps(answer)
    with fz.FakeNet(net):
        got = pc.search("  the  daily ")
    assert [p.title for p in got] == ["Good Show"] and got[0].count == 9
    assert seen[0].url.startswith("https://itunes.apple.com/search?")
    assert seen[0].query == {"media": "podcast", "entity": "podcast", "term": "the daily",
                             "limit": str(pc.RESULTS)}
    assert pc.search("a") == []                        # nothing asked for one letter
    assert len(seen) == 1


def test_the_search_sends_a_stores_country_and_nothing_else():
    seen = []

    def net(asked):
        seen.append(asked)
        return json.dumps({"results": []})
    with fz.FakeNet(net):
        pc.search("the daily", "se")
        pc.search("the daily", "ZZ")                 # no store of Apple's: none sent
        pc.search("the daily", "x" * 40)
        pc.search("the daily")
    assert seen[0].query == {"media": "podcast", "entity": "podcast", "term": "the daily",
                             "limit": str(pc.RESULTS), "country": "SE"}
    assert all("country" not in a.query for a in seen[1:]) and len(seen) == 4


def test_the_country_picked_or_the_systems_kept_for_the_household():
    from dopeiptv.core import profiles, sync

    class S(dict):
        def value(self, k, d=None):
            return self.get(k, d)
    assert store_mod.store_code(" se ") == "SE" and store_mod.store_code("ZZ") == ""
    assert store_mod.store_code(None) == "" and store_mod.store_code(["SE"]) == ""
    assert store_mod.chosen_country(S()) == ""
    assert store_mod.chosen_country(S({store_mod.COUNTRY_KEY: "de"})) == "DE"
    assert store_mod.chosen_country(S({store_mod.COUNTRY_KEY: "<script>"})) == ""
    assert store_mod.country_for("", "SE") == "SE"                 # nothing picked: the system's
    assert store_mod.country_for("DE", "SE") == "DE"
    assert store_mod.country_for("", "ZZ") == "" and store_mod.country_for("", "") == ""
    # The household's, never a profile's own; never synced, as the podcasts.
    assert store_mod.COUNTRY_KEY not in profiles.OWN_KEYS
    assert not sync.syncable(store_mod.COUNTRY_KEY)


def test_a_feed_is_read_over_https_and_never_redirected_down(monkeypatch):
    calls = []

    def net(asked):
        calls.append(asked.url)
        if asked.url == "https://feeds.example/a":
            return 302, {"Location": "https://feeds.example/b"}, b""
        if asked.url == "https://feeds.example/b":
            return FEED
        if asked.url == "https://feeds.example/down":
            return 301, {"Location": "http://feeds.example/b"}, b""
        if asked.url == "https://feeds.example/home":
            return 302, {"Location": "http://192.168.0.9/feed"}, b""
        if asked.url == "https://feeds.example/huge":
            return b"<rss>" + b" " * (pc.FEED_MAX + 10)
        return 404, b""
    with fz.FakeNet(net):
        assert pc.fetch_feed("https://feeds.example/a").title == "Good Show"
        for bad in ("https://feeds.example/down", "https://feeds.example/home",
                    "https://feeds.example/huge", "file:///etc/x", "http://127.0.0.1/f"):
            with pytest.raises(pc.PodcastError):
                pc.fetch_feed(bad)
    assert "http://feeds.example/b" not in calls and "http://192.168.0.9/feed" not in calls


def test_the_store_keeps_places_and_marks(tmp_path):
    class S(dict):
        def value(self, k, d=None):
            return self.get(k, d)

        def setValue(self, k, v):
            self[k] = v
    s = S()
    st = store_mod.PodcastStore(s)
    assert st.subscribe({"feed": "https://f.example/a", "name": "A", "author": "Ann"})
    assert not st.subscribe({"feed": "https://f.example/a", "name": "A"})
    assert not st.subscribe({"feed": "file:///x", "name": "X"})
    k = "podcast:abc"
    st.record(k, 10, 600)
    assert st.position(k) == 0                         # under KEEP_FROM_S
    st.record(k, 120, 600)
    assert st.position(k) == 120 and not st.played(k)
    st.record(k, 590, 600)
    assert st.played(k) and st.position(k) == 0
    st.mark(k, False)
    assert not st.played(k) and st.progress(k) == (0.0, 0.0, False)
    again = store_mod.PodcastStore(s)
    assert again.subscriptions()[0]["name"] == "A"
    s[store_mod.STATE_KEY] = '{"podcast:x": [1e999, "x", true, null], "other": [1,2,3,4]}'
    s[store_mod.SUBS_KEY] = '[{"feed": "javascript:x", "name": "Y"}, 5, null]'
    odd = store_mod.PodcastStore(s)
    assert odd.subscriptions() == [] and odd.played("podcast:x") and "other" not in odd._state
    st.unsubscribe("https://f.example/a")
    assert not st.is_subscribed("https://f.example/a")


def test_a_subscriptions_picture_is_judged_again_when_read_back():
    """Its address was kept in the settings: another run's, or a backup's.
    Never at home for a podcast from outside, and its name an outsider's
    again (the DNS guard's names are this run's alone)."""
    from dopeiptv.core import dest_guard
    from dopeiptv.ui import mw_podcasts
    sub = {"feed": "https://feeds.example/a", "name": "A", "author": "Ann", "own": False}
    for bad in ("http://192.168.1.10/a.png", "http://127.0.0.1:8080/a.png",
                "http://169.254.169.254/latest", "file:///etc/passwd", 7, None):
        assert mw_podcasts.sub_row({**sub, "stream_icon": bad})["stream_icon"] == "", bad
    row = mw_podcasts.sub_row({**sub, "stream_icon": "https://img.example/a.png"})
    assert row["stream_icon"] == "https://img.example/a.png" and row["_kind"] == "podcast"
    assert row["_key"] == "podcast:feed:" + pc.feed_id(sub["feed"]) and row["_sub"] == "Ann"
    assert dest_guard._outside_name("img.example")
    # The person's own feed at home may keep a picture at home - not on this computer.
    own = {"feed": "http://192.168.1.5/feed.xml", "name": "Mine", "own": True}
    assert mw_podcasts.sub_row({**own, "stream_icon": "http://192.168.1.5/a.png"})["stream_icon"]
    assert not mw_podcasts.sub_row({**own, "stream_icon": "http://127.0.0.1/a.png"})["stream_icon"]
    # One typed that is on the internet names nothing at home.
    typed = {"feed": "https://feeds.example/a", "name": "A", "own": True}
    assert not mw_podcasts.sub_row({**typed, "stream_icon": "http://192.168.1.5/a.png"})["stream_icon"]


def test_the_podcasts_are_a_profiles_own_and_never_synced():
    from dopeiptv.core import profiles, sync
    for key in (store_mod.SUBS_KEY, store_mod.STATE_KEY):
        assert key in profiles.OWN_KEYS
        assert not sync.syncable(key) and not sync.syncable(f"profiles/kid/{key}")


def test_an_episode_keeps_its_place_while_the_demo_is_the_source():
    """A podcast is no source's: while the demo is in use - whose playbacks
    are kept nowhere - an episode's place is kept as radio's and files' are,
    and leaving the demo does not stop it."""
    from dopeiptv.core import privacy
    from dopeiptv.ui import mw_onboarding
    privacy.keep_nothing(True, mw_onboarding._OWN_KINDS)
    try:
        privacy.playback_started("podcast", "podcast:abc")
        assert not privacy.playback_private("podcast", "podcast:abc")
        privacy.playback_started("live", "1")
        assert privacy.playback_private("live", "1")           # the demo's own still is
    finally:
        privacy.keep_nothing(False)
        privacy.playback_started("", None)


def test_a_date_no_clock_can_say_is_none():
    feed = FEED.replace(b"Tue, 02 Jan 2024", b"Tue, 02 Jan 3100")
    eps = {e.title: e for e in pc.parse_feed(feed, "https://feeds.example/f").episodes}
    assert eps["New one"].published == 0.0 and eps["Old one"].published > 0
    from dopeiptv.ui import mw_podcasts
    assert mw_podcasts._date_words(1e18) == "" and mw_podcasts._date_words(1704189600.0)


def test_a_feed_cut_off_on_its_way_is_a_miss_without_its_address():
    import requests

    class R:
        def iter_content(self, _n):
            yield b"<rss>"
            raise requests.exceptions.ChunkedEncodingError("https://feeds.example/secret-feed")
    with pytest.raises(pc.PodcastError) as e:
        pc._read(R())
    assert "feeds.example" not in str(e.value)


_CHILD = r"""
import json, os, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tmp)
s = QSettings(os.path.join(tmp, "s.ini"), QSettings.Format.IniFormat)
from dopeiptv.core import privacy
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import tr
from dopeiptv.providers import podcasts as pc
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import mw_radio
import dopeiptv.ui.main_window as mw
from tests.test_podcasts import FEED

mw.launch_window = lambda *a, **k: None
asked = []
pc.search = lambda words, country="": asked.append((words, country)) or [
    pc.Podcast("https://feeds.example/show.xml", "Good Show", "Ann", "https://cdn.example/a.jpg")]
pc.fetch_feed = lambda url, home_ok=False: pc.parse_feed(FEED, url, home_ok)
w = mw.MainWindow(DemoClient(), s, PlaylistStore(s))
if w.player is None:
    print("POD_SKIP", flush=True)
    os._exit(0)
played = []
w.player.play = lambda url, title, start=0.0, **k: played.append((url, start)) or True


def spin(secs=0.2):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)


def until(cond, secs=5.0):
    end = time.monotonic() + secs
    while not cond() and time.monotonic() < end:
        spin(0.02)
    return cond()


w.show()
w.switch_mode("radio")
spin(0.3)
row = next(i for i in range(w.cat_list.count())
           if w.cat_list.item(i).data(0x0100) == mw_radio.PODCASTS)
w.cat_list.setCurrentRow(row)
spin(0.3)
assert w.list_model.rowCount() == 0
assert w.search.placeholderText() == tr("podcast_search_placeholder")
w.search.setText("good show")
assert until(lambda: w.list_model.rowCount() == 1), w.all_items
# Nothing picked: the system's country (none where Apple has no store).
from dopeiptv.core import podcasts as store_mod
from dopeiptv.ui import mw_podcasts
auto = store_mod.country_for("", mw_podcasts.system_country())
assert asked == [("good show", auto)], asked
# The country beside the search: shown under Podcasts, its menu Automatic
# then the stores by name; one picked is the household's and searched in.
place = w._rap_page
assert place is not None and until(lambda: not place.country.isHidden())
m = place.country.menu()
m.aboutToShow.emit()
acts = [a for a in m.actions() if not a.isSeparator()]
assert acts[0].isChecked() and len(acts) > 100
names = mw_podcasts.country_names()
sweden = next(a for a in acts if a.text() == names["SE"])
sweden.trigger()
assert s.value(store_mod.COUNTRY_KEY) == "SE"
assert until(lambda: asked[-1] == ("good show", "SE")), asked
assert until(lambda: place.country.text() == "SE")
assert names["SE"] in place.country.accessibleName()
m.aboutToShow.emit()
assert next(a for a in m.actions() if a.text() == names["SE"]).isChecked()
w._podcast_set_country("")
assert store_mod.chosen_country(s) == "" and w._podcast_country() == auto
assert until(lambda: w.list_model.rowCount() == 1), w.all_items
pod = w.list_model.item_at(0)
assert pod["_kind"] == "podcast" and pod["name"] == "Good Show"
w._podcast_toggle_sub(pod)
assert w._podcasts().is_subscribed("https://feeds.example/show.xml")
w._podcast_activate(pod)
assert until(lambda: w.list_model.rowCount() == 2), w.all_items
ep = w.list_model.item_at(0)
assert ep["_kind"] == "podcast_ep" and ep["name"] == "New one"

# Played as music, as no source's, from the start; its place kept as it stops.
w._podcast_activate(ep)
assert played[-1] == ("https://cdn.example/2.mp3", 0.0), played
assert w._last_playback["kind"] == "podcast" and w._playing_group == "podcast"
w.player.current_url = "https://cdn.example/2.mp3"
w.player.playback_position = lambda: 600.0
w.player.playback_duration = lambda: 3723.0
w._save_resume_position()
assert w._podcasts().position(ep["_key"]) == 600.0
w._podcast_activate(ep)
assert played[-1] == ("https://cdn.example/2.mp3", 600.0), played   # where it got to, no question
assert w._sp_start_once is None
# Not started after all: its place is not left for whatever plays next.
real_start = w._start_playback
w._start_playback = lambda *a, **k: None
w._podcast_activate(ep)
w._start_playback = real_start
assert w._sp_start_once is None
# Private viewing keeps nothing of what plays privately.
privacy.set_private(True)
assert privacy.playback_private("podcast", ep["_key"])
w.player.playback_position = lambda: 900.0
w._save_resume_position()
w._podcast_ended()
assert w._podcasts().position(ep["_key"]) == 600.0 and not w._podcasts().played(ep["_key"])
privacy.set_private(False)
# Played to its end: played.
w._podcast_ended()
assert w._podcasts().played(ep["_key"])
# Back: the subscriptions.
assert w._podcast_up()
w.search.setText("")
assert until(lambda: w.list_model.rowCount() == 1 and w.list_model.item_at(0)["_kind"] == "podcast")
assert until(lambda: not place.country.isHidden())
w._podcast_activate(w.list_model.item_at(0))
assert until(lambda: w.list_model.rowCount() == 2)
assert until(lambda: place.country.isHidden())     # a podcast opened: nothing to search
print("POD_OK", flush=True)
os._exit(0)
"""


def test_podcasts_in_the_window():
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""))
    r = subprocess.run([sys.executable, "-c", _CHILD], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=180)
    if "POD_SKIP" in r.stdout:
        return
    assert "POD_OK" in r.stdout, r.stdout[-3000:] + r.stderr[-6000:]


def test_a_kids_profile_has_no_podcasts():
    from dopeiptv.ui import mw_profiles
    assert "podcast" in mw_profiles.KIDS_NEVER
