"""What the app's own player tells the person: why something did not play in
the app's language (never the player's own words), its figures in Stats for
nerds, Arabic and Hebrew subtitles read from the right whatever language
the app has - and what a list may lead it to."""
from __future__ import annotations

import io
import os
import time

import pytest

from dopeiptv import i18n
from dopeiptv.core import net_bridge, player_info
from tests.own_player import CLIP, needs_player, playing_core, plays, until


@pytest.fixture
def core():
    c = playing_core()
    yield c
    c.terminate()


@pytest.fixture
def swedish():
    before = i18n.current_language()
    i18n.set_language("sv")
    yield
    i18n.set_language(before)


def _failed(core, address: str, **options) -> str:
    said: list = []

    @core.event_callback("end-file")
    def _over(event) -> None:
        if event.data.reason == 4:
            said.append(event.data.error)
    for name, value in options.items():
        core[name.replace("_", "-")] = value
    core.play(address)
    assert until(lambda: said, 20)
    return said[0]


@needs_player
def test_why_it_did_not_play_is_said_in_the_apps_language(core, tmp_path):
    bad = tmp_path / "bad.ts"
    bad.write_bytes(b"<html>no video</html>" * 50)
    assert _failed(core, str(bad), reconnect="no") == i18n.tr("webp_failed")


@needs_player
def test_a_file_that_is_gone_or_may_not_be_read(core, tmp_path, swedish):
    assert _failed(core, str(tmp_path / "gone.ts"), reconnect="no") == i18n.tr("own_why_file")
    assert _failed(core, str(tmp_path), reconnect="no") == i18n.tr("own_why_file")
    assert i18n.tr("own_why_file") != i18n.english("own_why_file")


def test_the_pictures_format_in_words():
    hdr = {"hdr": 1, "depth": 10, "sampling": 420, "matrix": 2020, "primaries": 2020, "range": 1}
    assert (player_info.colour(hdr), player_info.pixels(hdr)) == ("HDR10 (PQ) · BT.2020 · limited range", "10-bit 4:2:0")
    old = {"hdr": 0, "depth": 8, "sampling": 444, "matrix": 601, "primaries": 709, "range": 2}
    assert (player_info.colour(old), player_info.pixels(old)) == ("SDR · BT.601 · full range", "8-bit 4:4:4")
    assert player_info.colour({**hdr, "hdr": 2, "primaries": 3}) == "HLG · BT.2020 · primaries P3 · limited range"
    before = {"hdr": 0, "depth": 0, "sampling": 0, "matrix": 0, "primaries": 0, "range": 0}
    assert (player_info.colour(before), player_info.pixels(before)) == ("SDR", "")


@needs_player
def test_a_server_that_is_gone_is_said_so(core, swedish):
    words = _failed(core, "http://127.0.0.1:9/a.ts", reconnect="no")
    assert words in {i18n.tr(k) for k in ("own_why_down", "own_why_unreachable")}
    assert words not in {i18n.english(k) for k in ("own_why_down", "own_why_unreachable")}


@needs_player
def test_a_list_leads_only_where_it_may(core, tmp_path):
    import http.server
    import threading

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_a) -> None:
            pass

        def do_GET(self) -> None:  # noqa: N802
            body = b"#EXTM3U\n#EXTINF:-1,Radio\nudp://127.0.0.1:9\n"
            self.send_response(200)
            self.send_header("Content-Type", "audio/x-mpegurl")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        said = _failed(core, f"http://127.0.0.1:{srv.server_address[1]}/a.m3u", reconnect="no",
                       follow_schemes="http,https")
        assert said == i18n.tr("own_why_denied")
    finally:
        srv.shutdown()
        srv.server_close()


def test_what_a_list_may_lead_to(monkeypatch):
    out = {"_kind": "m3u", "_server": "http://provider.example/list.m3u"}
    url = "http://provider.example/a"
    assert net_bridge.follow_schemes(out, url) == "http,https"
    monkeypatch.setattr(net_bridge, "bridge_at", lambda proxy: object() if proxy == "ours" else None)
    assert net_bridge.follow_schemes(out, url, "http://theirs.example:3128") == "http,https"
    ours = net_bridge.follow_schemes(out, url, "ours").split(",")
    assert "rtsp" in ours and "rtmp" in ours and not {"udp", "rtp", "srt"} & set(ours)
    home = net_bridge.follow_schemes({"_kind": "m3u", "_server": "http://192.168.1.5/l.m3u"},
                                     "http://192.168.1.5/a").split(",")
    assert {"udp", "rtp", "srt", "rtsp"} <= set(home)


@needs_player
def test_stats_for_nerds_have_the_players_own_figures(core):
    from dopeiptv.media.stats_overlay import _figures
    assert player_info.version(core).startswith("dopeplayer (library API ")
    core.play(CLIP)
    assert plays(core) and until(lambda: _figures(core)["shown"] > 0)
    got = _figures(core)
    assert set(got) == {"shown", "dropped", "damaged", "stalls", "reconnects", "hdr", "interlaced", "keeps_mb",
                        "dolby_vision", "atmos", "depth", "sampling", "matrix", "primaries", "range"}
    assert (got["depth"], got["sampling"], got["range"]) == (8, 420, 1)
    assert all(isinstance(v, int) for v in got.values())
    assert _figures(object()) is None
    assert any(line.startswith("Picture now: 8-bit 4:2:0 · SDR · BT.") for line in player_info.lines(core))


# -- subtitles read from the right ----------------------------------------------------------

def _drawn(core, text: str, tmp_path):
    """The lines *text* draws under the picture, as a picture of them alone."""
    from PIL import Image, ImageChops
    file = tmp_path / f"{time.monotonic_ns()}.srt"
    file.write_text(f"1\n00:00:00,000 --> 00:09:00,000\n{text}\n", encoding="utf-8")
    core.command("sub-add", str(file), "select")
    assert until(lambda: any(t["type"] == "sub" and t["selected"] for t in core.track_list))
    time.sleep(0.3)
    core["pause"] = True
    bare, over = (Image.open(io.BytesIO(core._player.still(on))).convert("L") for on in (False, True))
    return ImageChops.difference(over, bare).point(lambda v: 255 if v > 60 else 0)


@needs_player
@pytest.mark.parametrize("word", ["שלום", "مرحبا"])
def test_arabic_and_hebrew_end_at_the_left_in_a_swedish_app(core, swedish, tmp_path, word):
    """A mark at the end of the line stands at its left end - alone it looks
    the same from both sides, so it is measured: low, at the baseline."""
    pytest.importorskip("PIL")
    core["loop-file"] = "inf"
    core.play(os.path.join(os.path.dirname(CLIP), "hls_720.ts"))
    assert plays(core)
    lines = _drawn(core, f"{word} {word}......", tmp_path)
    box = lines.getbbox()
    if box is None:
        pytest.skip("no font for it here")
    left, top, right, bottom = box
    width, height = right - left, bottom - top

    def ink(x0: float, x1: float) -> float:
        part = lines.crop((int(left + x0 * width), top, int(left + x1 * width), top + int(height * 0.6))).histogram()
        return part[255] / max(1, sum(part))
    assert ink(0.0, 0.12) < ink(0.88, 1.0), "the dots are not at the left"


@needs_player
def test_a_film_gone_on_with_is_opened_there(core):
    """Never from its beginning with a jump after: the player is told the place."""
    core["start"] = "2.0"
    seen: list[float] = []
    core.observe_property("time-pos", lambda _name, value: value is not None and seen.append(value))
    core.play(CLIP)
    assert plays(core) and until(lambda: seen)
    assert core._starts and min(seen) >= 1.0
