"""Nerd: the highest quality adaptive (HLS) streams play at. What each
choice tells the player (nothing at all for Best or with Nerd off), the
Nerd page storing it with a line that says what it does, and the player
playing a three-variant HLS stream from a fake server at the variant each
cap allows (a stream that is not HLS untouched)."""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from dopeiptv.core import hls_cap, nerd
from dopeiptv.core.hls_cap import Cap, cap_of, options_of
from dopeiptv.core.nerd_check import FAIL, INFO, OK
from tests.own_player import plays
from tests.test_nerd import TS, S, _libmpv, _plays

DATA = Path(__file__).parent / "data"


@pytest.fixture(autouse=True)
def _nerd_reset(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost,::1")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost,::1")
    yield
    nerd.install(None)


# -- the choices and mpv --------------------------------------------------------------

@pytest.mark.parametrize("quality, kbps, options", [
    ("", 0, []), ("", "0", []), (None, None, []), ("best", 0, []),
    ("lowest", 0, [("hls-bitrate", "min")]), ("lowest", 5000, [("hls-bitrate", "min")]),
    ("1080", 0, [("max-height", "1080")]), ("720p", 0, [("max-height", "720")]),
    ("480", 2000, [("hls-bitrate", "2000000"), ("max-height", "480")]),
    ("", 2500, [("hls-bitrate", "2500000")]), ("", "800.0", [("hls-bitrate", "800000")]),
    ("", "junk", []), ("", -5, []), ("4k", 0, []),
])
def test_each_choice_as_the_player_is_told(quality, kbps, options):
    assert options_of(cap_of(quality, kbps)) == options


def test_a_cap_reaches_the_core_only_while_nerd_is_on_and_not_best():
    def opts(**kw):
        return nerd.Nerd(S(**kw)).core_options()
    assert opts(nerd_enabled="false", nerd_hls_quality="720", nerd_hls_max_kbps="3000") == []
    assert nerd.Nerd(S(nerd_enabled="false", nerd_hls_quality="720")).hls_cap() == Cap()
    assert opts(nerd_enabled="true", nerd_hls_quality="", nerd_hls_max_kbps="0") == []
    assert opts(nerd_enabled="true", nerd_hls_quality="720") == [("max-height", "720")]
    assert opts(nerd_enabled="true", nerd_hls_max_kbps="4000") == [("hls-bitrate", "4000000")]
    assert opts(nerd_enabled="true", nerd_hls_quality="lowest") == [("hls-bitrate", "min")]
    on = nerd.Nerd(S(nerd_enabled="true", nerd_hls_quality="480", nerd_hls_max_kbps="1500")).hls_cap()
    assert on == Cap(height=480, bits=1_500_000) and on.active and not Cap().active


# -- the line under the setting ----------------------------------------------------------------

class _Takes(dict):
    def terminate(self):
        pass


class _Refuses(_Takes):
    def __setitem__(self, key, value):
        raise RuntimeError("('mpv property does not exist', -8, (None, b'x'))")


def test_the_line_says_what_the_cap_does_and_that_the_player_takes_it():
    assert hls_cap.check(Cap()).state == INFO
    c = hls_cap.check(cap_of("720", 2000), make_mpv=_Takes)
    assert (c.state, c.key, c.params) == (OK, "nerd_ck_hls_cap", {"what": "720p · 2000 kbit/s"})
    assert "hls-bitrate=2000000, max-height=720" in c.detail and "not affected" in c.detail
    assert hls_cap.check(cap_of("", 900), make_mpv=_Takes).params == {"what": "900 kbit/s"}
    assert hls_cap.check(cap_of("lowest"), make_mpv=_Takes).key == "nerd_ck_hls_lowest"
    bad = hls_cap.check(cap_of("480"), make_mpv=_Refuses)
    assert (bad.state, bad.key) == (FAIL, "nerd_ck_hls_refused")
    assert hls_cap.check(cap_of("480"), make_mpv=None).key == "nerd_ck_mpv_unavailable"


@pytest.fixture(scope="module")
def app():
    pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_the_player_page_stores_the_cap(app, tmp_path, monkeypatch):
    from PyQt6.QtCore import QSettings
    from PyQt6.QtWidgets import QComboBox, QDialog, QSpinBox

    from dopeiptv.ui import nerd_settings
    from tests.test_nerd_ui import _shell
    monkeypatch.setattr(nerd_settings, "throwaway_mpv", lambda: _Takes())
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    s.setValue("nerd_enabled", "true")
    shell, page = _shell()
    commit = nerd_settings.build(page, s, QDialog())
    stored: dict = {}
    commit(lambda k, v: stored.__setitem__(k, v))
    assert "nerd_hls_quality" not in stored and "nerd_hls_max_kbps" not in stored
    q = next(c for c in page.findChildren(QComboBox) if c.findData("lowest") >= 0)
    rate = next(sp for sp in page.findChildren(QSpinBox) if sp.suffix() == " kbit/s")
    assert [q.itemData(i) for i in range(q.count())] == list(hls_cap.QUALITIES)
    assert rate.value() == 0 and rate.specialValueText()
    q.setCurrentIndex(q.findData("720"))
    rate.setValue(3000)
    commit(lambda k, v: stored.__setitem__(k, v))
    assert stored["nerd_hls_quality"] == "720" and stored["nerd_hls_max_kbps"] == "3000"
    assert "nerd_hls_quality" in nerd_settings.PART_KEYS["player"]
    # Read back as it was left.
    s.setValue("nerd_hls_quality", "lowest")
    s.setValue("nerd_hls_max_kbps", "1500")
    shell, page = _shell()
    nerd_settings.build(page, s, QDialog())
    q = next(c for c in page.findChildren(QComboBox) if c.findData("lowest") >= 0)
    rate = next(sp for sp in page.findChildren(QSpinBox) if sp.suffix() == " kbit/s")
    assert q.currentData() == "lowest" and rate.value() == 1500


# -- the player, a real HLS stream ----------------------------------------------------------------

VARIANTS = [("v720", 3_000_000, "hls_720.ts", "1280x720"), ("v480", 1_500_000, "hls_480.ts", "854x480"),
            ("v240", 400_000, "hls_240.ts", "426x240")]


class HlsServer:
    """Three variants of one stream (720p, 480p, 240p), each one segment,
    and a plain MPEG-TS beside them. Records what is asked."""

    def __init__(self):
        self.requests: list[str] = []
        segs = {f"/{name}/seg.ts": (DATA / file).read_bytes() for name, _b, file, _s in VARIANTS}
        master = "#EXTM3U\n" + "".join(
            f"#EXT-X-STREAM-INF:BANDWIDTH={bits},RESOLUTION={size}\n{name}/index.m3u8\n"
            for name, bits, _f, size in VARIANTS)
        media = ("#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:1\n#EXT-X-MEDIA-SEQUENCE:0\n"
                 "#EXTINF:0.6,\nseg.ts\n#EXT-X-ENDLIST\n")
        srv = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                srv.requests.append(self.path)
                p = self.path.split("?")[0]
                if p == "/master.m3u8":
                    body, ctype = master.encode(), "application/vnd.apple.mpegurl"
                elif p.endswith("/index.m3u8"):
                    body, ctype = media.encode(), "application/vnd.apple.mpegurl"
                elif p in segs:
                    body, ctype = segs[p], "video/mp2t"
                elif p == "/plain.ts":
                    body, ctype = TS, "video/mp2t"
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def hls():
    srv = HlsServer()
    yield srv
    srv.close()


@pytest.mark.parametrize("on, quality, kbps, height", [
    ("false", "480", "0", 720),          # Nerd off: as ever
    ("true", "", "0", 720),              # Best
    ("true", "480", "0", 480),
    ("true", "1080", "0", 720),
    ("true", "lowest", "0", 240),
    ("true", "", "2000", 480),
    ("true", "720", "1000", 240),
])
def test_the_player_plays_the_variant_the_cap_allows(hls, on, quality, kbps, height):
    m = _libmpv()
    kw = {"nerd_enabled": on, "nerd_hls_quality": quality, "nerd_hls_max_kbps": kbps}
    try:
        nerd.install(S(**kw))
        nerd.apply_core(m)
        m.command("loadfile", f"{hls.base}/master.m3u8")
        assert plays(m), kw
        assert m.height == height, (kw, m.track_list)
        # Never one above the cap asked for, not even to start with.
        other = [r for r in hls.requests if r.endswith("seg.ts") and r != f"/v{height}/seg.ts"]
        assert other == [], (kw, hls.requests)
    finally:
        m.terminate()


def test_the_player_plays_a_stream_that_is_not_adaptive_as_it_is(hls):
    m = _libmpv()
    try:
        nerd.install(S(nerd_enabled="true", nerd_hls_quality="480"))
        nerd.apply_core(m)
        assert _plays(m, f"{hls.base}/plain.ts")
        assert m.height == 48
    finally:
        m.terminate()


def test_the_player_takes_a_changed_cap_and_goes_back_to_its_own_choice():
    """Settings changed while a core plays: the cap goes on it for the next
    stream, and back to the player's own once it is Best again or Nerd off."""
    m = _libmpv()
    try:
        before = m["hls-bitrate"], m["max-height"]
        s = S(nerd_enabled="true")
        nerd.install(s)
        nerd.apply_core(m)
        s["nerd_hls_quality"] = "720"
        nerd.install(s)
        nerd.reapply_core(m)
        assert m["max-height"] == "720"
        s["nerd_hls_quality"], s["nerd_hls_max_kbps"] = "", "2500"
        nerd.install(s)
        nerd.reapply_core(m)
        assert m["hls-bitrate"] == "2500000" and m["max-height"] == before[1]
        s["nerd_hls_max_kbps"] = "0"
        nerd.install(s)
        assert "hls-bitrate" in nerd.reapply_core(m)["restored"]
        assert (m["hls-bitrate"], m["max-height"]) == before
        s["nerd_hls_quality"] = "lowest"
        nerd.install(s)
        nerd.reapply_core(m)
        s["nerd_enabled"] = "false"
        nerd.install(s)
        nerd.reapply_core(m)
        assert (m["hls-bitrate"], m["max-height"]) == before
    finally:
        m.terminate()
