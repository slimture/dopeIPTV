"""Loading a big guide without the window crawling. The parse runs in a
process of its own (a thread shares the interpreter with the window), the
old guide's index stands in while a new one comes, and a guide in memory
answers while a refresh holds the lock."""
import gzip
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

from dopeiptv.providers import epg
from dopeiptv.providers.epg import (
    XmltvGuide, parse_xmltv, read_index_blob)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _guide(title: str = "Show") -> bytes:
    now = datetime.now(timezone.utc)
    fmt = "%Y%m%d%H%M%S +0000"
    rows = []
    for c in range(3):
        for h in range(-2, 6):
            a = (now + timedelta(hours=h)).strftime(fmt)
            b = (now + timedelta(hours=h + 1)).strftime(fmt)
            rows.append(f'<programme start="{a}" stop="{b}" channel="c{c}">'
                        f'<title>{title} {c}/{h}</title><desc>About {h}.</desc>'
                        '</programme>')
    chans = "".join(f'<channel id="c{c}"><display-name>Chan {c}'
                    '</display-name></channel>' for c in range(3))
    return f"<tv>{chans}{''.join(rows)}</tv>".encode()


def test_the_parse_process_gives_what_a_parse_here_gives():
    data = gzip.compress(_guide())
    r = subprocess.run([sys.executable, "-m", "dopeiptv.providers.epg_index",
                        epg.INDEX_FLAG], input=data, capture_output=True,
                       cwd=ROOT, timeout=120)
    assert r.returncode == 0, r.stderr
    assert read_index_blob(r.stdout) == parse_xmltv(
        data, XmltvGuide.KEEP_PAST_DAYS)


def test_the_frozen_entry_hands_the_flag_to_the_parser():
    # dopeiptv.py is the frozen app's entry: the flag must reach the parser
    # before anything opens a window.
    r = subprocess.run([sys.executable, os.path.join(ROOT, "dopeiptv.py"),
                        epg.INDEX_FLAG], input=_guide(), capture_output=True,
                       cwd=ROOT, timeout=120)
    assert r.returncode == 0, r.stderr
    by_id, by_name = read_index_blob(r.stdout)
    assert sorted(by_id) == ["c0", "c1", "c2"]
    assert by_name["chan1"] == "c1"


def test_a_download_is_parsed_in_a_process_of_its_own(tmp_path, monkeypatch):
    def not_here(self, data):
        raise AssertionError("parsed or packed in the app's own process")
    monkeypatch.setattr(XmltvGuide, "_parse", not_here)
    monkeypatch.setattr(XmltvGuide, "_write_cache", not_here)
    # A guide of any size (a small one parses here: test_a_small_guide_...).
    monkeypatch.setattr(XmltvGuide, "PARSE_HERE_MAX", 0)
    cache = tmp_path / "epg_x.xml"
    data = _guide()
    g = XmltvGuide(client=None, cache_path=str(cache))
    g._download = lambda: data
    assert g.ensure_loaded() is True
    assert g.listings_for({"epg_channel_id": "c1"})
    # The process kept the guide, gzipped, and its index for the next start.
    assert gzip.decompress(cache.read_bytes()) == data
    g2 = XmltvGuide(client=None, cache_path=str(cache))
    assert g2._load_index() is True


def test_a_fresh_guide_on_disk_loads_without_its_xml(tmp_path, monkeypatch):
    cache = tmp_path / "epg_x.xml"
    first = XmltvGuide(client=None, cache_path=str(cache))
    first._download = _guide
    assert first.ensure_loaded() is True

    def not_read(self, max_age=None):
        raise AssertionError("unpacked the XML although the index is good")
    monkeypatch.setattr(XmltvGuide, "_read_cache", not_read)
    g = XmltvGuide(client=None, cache_path=str(cache))
    g._download = lambda: (_ for _ in ()).throw(AssertionError("downloaded"))
    assert g.ensure_loaded() is True
    assert g.listings_for({"epg_channel_id": "c2"})


def test_gentle_gzip_matches_gzip(tmp_path):
    data = os.urandom(300_000) + b"guide " * 200_000
    assert gzip.decompress(epg.gzip_gently(data)) == data
    assert epg.gunzip_gently(gzip.compress(data)) == data
    two = gzip.compress(b"one ") + gzip.compress(b"two")
    assert epg.gunzip_gently(two) == gzip.decompress(two)
    # Joined of many, as bgzip writes them, with padding after the last.
    many = b"".join(gzip.compress(data[i:i + 65280]) for i in range(0, len(data), 65280))
    assert epg.gunzip_gently(many) == data == epg.gunzip_gently(many + b"\0" * 512)
    import pytest
    import zlib
    with pytest.raises(zlib.error):
        epg.gunzip_gently(gzip.compress(data)[:-50_000])


def test_a_parse_process_that_fails_leaves_the_parse_here(tmp_path,
                                                          monkeypatch):
    monkeypatch.setattr(epg, "_index_command", lambda: (
        [sys.executable, "-c", "import sys; sys.exit(3)"], dict(os.environ)))
    g = XmltvGuide(client=None, cache_path=str(tmp_path / "epg_x.xml"))
    g._download = _guide
    assert g.ensure_loaded() is True
    assert g.listings_for({"epg_channel_id": "c2"})


def test_a_parse_process_that_cannot_start_leaves_the_parse_here(
        tmp_path, monkeypatch):
    monkeypatch.setattr(epg, "_index_command", lambda: (
        [str(tmp_path / "no-such-program")], dict(os.environ)))
    g = XmltvGuide(client=None, cache_path=str(tmp_path / "epg_x.xml"))
    g._download = _guide
    assert g.ensure_loaded() is True
    assert g.listings_for({"epg_channel_id": "c0"})


def test_a_stale_guide_comes_from_its_index_while_the_new_one_loads(
        tmp_path, monkeypatch):
    cache = tmp_path / "epg_x.xml"
    first = XmltvGuide(client=None, cache_path=str(cache))
    first._download = lambda: _guide("Old")
    first._write_cache(_guide("Old"))
    assert first.ensure_loaded() is True        # writes the index
    old = time.time() - 30 * 86400               # far past the TTL
    os.utime(cache, (old, old))
    os.utime(first._index_path(), (old + 1, old + 1))

    parsed = []
    real = XmltvGuide._parse_and_index

    def counting(self, data, **kw):
        parsed.append(data)
        real(self, data, **kw)
    monkeypatch.setattr(XmltvGuide, "_parse_and_index", counting)
    g = XmltvGuide(client=None, cache_path=str(cache))
    seen_during_download = []

    def download():
        # The old guide is already up while the new one downloads.
        seen_during_download.append(
            g.current_programme({"epg_channel_id": "c1"}))
        return _guide("New")
    g._download = download
    assert g.ensure_loaded() is True
    assert seen_during_download[0]["title"].startswith("Old")
    assert len(parsed) == 1                     # the new guide only
    assert g.current_programme({"epg_channel_id": "c1"})["title"] \
        .startswith("New")


def test_a_refresh_shows_the_guide_on_disk_until_the_new_one_is_in(tmp_path):
    # A playlist refresh (button or auto-refresh) starts a new guide object
    # with force=True: it showed no programmes at all for the half minute
    # the new guide took.
    cache = tmp_path / "epg_x.xml"
    first = XmltvGuide(client=None, cache_path=str(cache))
    first._download = lambda: _guide("Old")
    assert first.ensure_loaded() is True
    g = XmltvGuide(client=None, cache_path=str(cache))
    seen = []

    def download():
        seen.append(g.current_programme({"epg_channel_id": "c0"}))
        return _guide("New")
    g._download = download
    assert g.ensure_loaded(force=True) is True
    assert seen[0]["title"].startswith("Old")
    assert g.current_programme({"epg_channel_id": "c0"})["title"] \
        .startswith("New")


def test_a_loaded_guide_answers_while_a_refresh_holds_the_lock(tmp_path):
    g = XmltvGuide(client=None, cache_path=str(tmp_path / "epg_x.xml"))
    g._download = _guide
    assert g.ensure_loaded() is True
    answers = []
    with g._lock:                     # a refresh downloading and parsing
        t = threading.Thread(target=lambda: answers.append(
            g.listings_for({"epg_channel_id": "c1"})))
        t.start()
        t.join(timeout=5)
        assert not t.is_alive(), "waited for the refresh"
    assert answers and answers[0]


def test_a_small_guide_is_parsed_here(tmp_path, monkeypatch):
    """A guide of a few channels (the demo's, a box's) parses in less time
    than a process takes to start: here, its index kept as ever."""
    def not_elsewhere(self, data, cache=None):
        raise AssertionError("a process started for a small guide")
    monkeypatch.setattr(XmltvGuide, "_parse_elsewhere", not_elsewhere)
    cache = tmp_path / "epg_s.xml"
    g = XmltvGuide(client=None, cache_path=str(cache))
    data = _guide()
    assert len(data) <= XmltvGuide.PARSE_HERE_MAX
    g._download = lambda: data
    assert g.ensure_loaded() is True and sorted(g._by_id) == ["c0", "c1", "c2"]
    assert cache.exists() and g._index_path().exists()


def test_the_frozen_app_starts_itself_as_the_parser(tmp_path, monkeypatch):
    # A bundle is its own interpreter: the parse process is sys.executable
    # with the flag, which dopeiptv.py (the bundle's entry) hands on. The
    # release build's --self-check runs this same probe on every bundle.
    import pytest
    if sys.platform == "win32":
        pytest.skip("a shell script stands in for the frozen executable")
    exe = tmp_path / "dopeiptv"
    exe.write_text(f"#!/bin/sh\nexec '{sys.executable}' "
                   f"'{os.path.join(ROOT, 'dopeiptv.py')}' \"$@\"\n")
    exe.chmod(0o755)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    assert epg._index_command()[0] == [str(exe), epg.INDEX_FLAG]
    probe = XmltvGuide(None)
    assert probe._parse_elsewhere(_guide()) is True
    assert sorted(probe._by_id) == ["c0", "c1", "c2"]


def test_a_lookup_does_not_wait_for_another_threads_load(tmp_path):
    # The detail panel looks a channel up on a pool thread for every click.
    # Waiting for a load already under way kept that thread for the whole
    # download and parse; a few clicks took the whole pool.
    g = XmltvGuide(client=None, cache_path=str(tmp_path / "epg_x.xml"))
    g._download = _guide
    answers = []
    with g._lock:                     # another thread is loading it
        t = threading.Thread(target=lambda: answers.append(
            g.listings_for({"epg_channel_id": "c1"})))
        t.start()
        t.join(timeout=5)
        assert not t.is_alive(), "waited for the other load"
    assert answers == [[]]
    # Nobody loading: the lookup loads the guide itself, as before.
    assert g.listings_for({"epg_channel_id": "c1"})


def test_one_guide_load_at_a_time(monkeypatch):
    import dopeiptv.ui.main_window as mw
    import dopeiptv.ui.mw_guide as mw_guide
    jobs = []
    monkeypatch.setattr(mw_guide, "run_async",
                        lambda _pool, fn, done, err=None: jobs.append(
                            (fn, done)))

    from dopeiptv.ui.mw_busy import _BusyMixin

    class _Window(_BusyMixin):
        _ensure_xmltv_loaded = mw.MainWindow._ensure_xmltv_loaded
        _load_guide = mw.MainWindow._load_guide
        pool = None

        def __init__(self):
            self.xmltv = XmltvGuide(client=None,
                                    custom_url="http://guide.test/xmltv.xml")
            self.xmltv.ensure_loaded = lambda force=False: True
            self.finished = 0
            self.list_model = type("M", (), {"refresh_all": lambda s: None})()
            self.epg_asked = 0

        def _guide_progress(self, token):
            return None

        def _guide_busy_end(self, token, note=None):
            ended = super()._guide_busy_end(token, note)
            self.finished += ended
            return ended

        def _request_epg(self):
            self.epg_asked += 1

    w = _Window()
    for _ in range(4):                # four live lists loaded meanwhile
        w._ensure_xmltv_loaded()
    assert len(jobs) == 1
    fn, done = jobs.pop()
    done(fn())
    assert w.finished == 1
    assert w.epg_asked == 1           # the detail panel filled in now
    w.xmltv._failed = False
    w.xmltv._loaded = False
    w._ensure_xmltv_loaded()          # the next one may go again
    assert len(jobs) == 1


def test_a_guide_without_a_source_asks_nothing_and_says_nothing(monkeypatch):
    # The first start's OfflineClient: no address, no box, no server - no
    # request to "/xmltv.php" and no "EPG download failed" in the log.
    from dopeiptv.providers.client import OfflineClient
    from dopeiptv.providers.epg import NoGuideSource
    said = []
    monkeypatch.setattr(epg.log, "info", lambda msg, *a: said.append(msg % a))
    client = OfflineClient()
    asked = []
    client.session.get = lambda *a, **k: asked.append(a)
    client.get_from_server = lambda *a, **k: asked.append(a)
    g = XmltvGuide(client)
    assert not g.has_source() and not g.can_load()
    assert g.ensure_loaded() is False
    assert asked == [] and said == []
    try:
        g._download()
        raise AssertionError("downloaded from nowhere")
    except NoGuideSource:
        pass
    # Anything to load from is a source: an address of its own, a server.
    assert XmltvGuide(client, "http://guide.test/x.xml").has_source()
    client.server = "http://provider.test"
    assert XmltvGuide(client).has_source()
    assert not XmltvGuide(None).has_source()


def test_the_app_closing_ends_a_parser_still_running(tmp_path, monkeypatch):
    """A guide parser is the app's own program: one still parsing after the
    window closed held its file, and the Windows installer could not replace
    dopeiptv.exe ("Error opening file for writing"). The app closing ends
    it, and the guide is not parsed in the app instead."""
    monkeypatch.setattr(epg, "_closing", False)
    monkeypatch.setattr(epg, "_PARSERS", set())
    monkeypatch.setattr(epg, "_index_command", lambda: (
        [sys.executable, "-c", "import time; time.sleep(60)"], dict(os.environ)))
    g = XmltvGuide(client=None, cache_path=str(tmp_path / "epg_x.xml"))
    parsed_here = []
    monkeypatch.setattr(g, "_parse", lambda data: parsed_here.append(data))
    big = _guide() + b"<!--" + b" " * (XmltvGuide.PARSE_HERE_MAX + 1) + b"-->"
    done = threading.Event()
    t = threading.Thread(target=lambda: (g._parse_and_index(big), done.set()))
    started = time.monotonic()
    t.start()
    deadline = time.monotonic() + 20
    while not epg._PARSERS and time.monotonic() < deadline:
        time.sleep(0.02)
    assert epg._PARSERS, "the parser never started"
    proc = next(iter(epg._PARSERS))
    assert epg.stop_parsers() == 1
    assert done.wait(10), "the guide's worker waited on for the parser"
    assert time.monotonic() - started < 30
    assert proc.poll() is not None, "the parser is still running"
    assert not epg._PARSERS
    assert parsed_here == [], "parsed in the app while it closed"
    # Closed: none starts any more, and nothing is parsed in its place.
    assert g._parse_elsewhere(big) is False
    g._parse_and_index(big)
    assert parsed_here == [] and epg.parsers_stopped()


def test_a_guide_cut_short_never_takes_the_place_of_the_copy(tmp_path, monkeypatch):
    """A provider's answer that stopped part-way (one stopped at 64 KiB:
    "ParseError: unclosed token: line 1, column 65519") is read neither in
    the parse process nor here - and the guide on disk and in memory stay
    as they were. It was kept first, before the parse, and replaced the
    good copy."""
    cache = tmp_path / "epg_x.xml"
    first = XmltvGuide(client=None, cache_path=str(cache))
    first._download = lambda: _guide("Old")
    assert first.ensure_loaded() is True
    kept = cache.read_bytes()
    whole = _guide("New")
    for here in (True, False):
        monkeypatch.setattr(XmltvGuide, "PARSE_HERE_MAX", 1 << 30 if here else 0)
        for cut in (whole[:len(whole) // 2], gzip.compress(whole)[:-40]):
            g = XmltvGuide(client=None, cache_path=str(cache))
            g._download = lambda cut=cut: cut
            assert g.ensure_loaded(force=True) is True          # the copy there is
            assert cache.read_bytes() == kept
            assert g.current_programme({"epg_channel_id": "c0"})["title"].startswith("Old")
        g = XmltvGuide(client=None, cache_path=str(cache))
        g._download = lambda: whole
        assert g.ensure_loaded(force=True) is True
        assert g.current_programme({"epg_channel_id": "c0"})["title"].startswith("New")
        cache.write_bytes(kept)
        os.utime(cache)


def test_the_parse_process_keeps_only_a_guide_it_read(tmp_path):
    cache = tmp_path / "epg_x.xml"
    cache.write_bytes(b"the copy there is")
    whole = _guide()
    r = subprocess.run([sys.executable, "-m", "dopeiptv.providers.epg_index",
                        epg.INDEX_FLAG, "--cache", str(cache)],
                       input=whole[:len(whole) - 30], capture_output=True,
                       cwd=ROOT, timeout=120)
    assert r.returncode != 0
    assert cache.read_bytes() == b"the copy there is"
    r = subprocess.run([sys.executable, "-m", "dopeiptv.providers.epg_index",
                        epg.INDEX_FLAG, "--cache", str(cache)],
                       input=whole, capture_output=True, cwd=ROOT, timeout=120)
    assert r.returncode == 0, r.stderr
    assert gzip.decompress(cache.read_bytes()) == whole


def test_a_whole_guide_is_told_from_one_cut_short():
    whole = _guide() + b"\n<!-- end -->\n"
    packed = gzip.compress(whole)
    assert epg.whole_guide(whole) and epg.whole_guide(packed)
    assert not epg.whole_guide(whole[:-40])
    assert not epg.whole_guide(packed[:-40])                 # the gzip stream ends early
    assert not epg.whole_guide(packed[:len(packed) // 2])
    assert not epg.whole_guide(b"\x1f\x8b" + os.urandom(200))  # damaged
    assert not epg.whole_guide(b"")
    # Several members (a server that gzips as it goes), padding after.
    half = len(whole) // 2
    two = gzip.compress(whole[:half]) + gzip.compress(whole[half:])
    assert epg.whole_guide(two) and epg.whole_guide(two + b"\0" * 64)
    assert not epg.whole_guide(gzip.compress(whole[:half]) + gzip.compress(whole[half:])[:-30])
    assert not epg.whole_guide(gzip.compress(whole[:half]))  # its second member never came
    # A large one is unpacked a slice at a time; only its tail matters.
    big = b"<tv>" + b"<channel id='x'/>" * 400_000 + b"</tv>"
    assert epg.whole_guide(gzip.compress(big))
    assert not epg.whole_guide(gzip.compress(big[:-10]))
