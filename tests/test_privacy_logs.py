"""Private viewing keeps what is watched out of the log too, and nothing new
is kept for a channel; an error report never carries the MQTT broker, the
series rules' words or the recordings' titles."""
from __future__ import annotations

import logging
import threading
import types

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from dopeiptv.core import privacy, report  # noqa: E402
from dopeiptv.core.log import log  # noqa: E402


class _S(dict):
    def value(self, key, default=None):
        return self.get(key, default)

    def setValue(self, key, value):  # noqa: N802 - Qt's name
        self[key] = value

    def remove(self, key):
        self.pop(key, None)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def lines():
    seen: list[str] = []

    class Catch(logging.Handler):
        def emit(self, record):
            seen.append(record.getMessage())
    h = Catch()
    level = log.level
    log.setLevel(logging.DEBUG)
    log.addHandler(h)
    privacy.set_private(True)
    yield seen
    privacy.set_private(False)
    log.removeHandler(h)
    log.setLevel(level)


def test_a_recording_not_started_is_not_named(app, lines, tmp_path):
    from PyQt6.QtCore import QSettings

    from dopeiptv.core.recording import RecordingManager
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    rec = RecordingManager(s)
    rec._timer.stop()
    j = {"id": "j", "title": "Secret Show", "status": "scheduled"}
    rec._no_address(j, "the source gave none")
    assert j["status"] == "failed"
    assert any("not started" in m for m in lines)
    assert not [m for m in lines if "Secret Show" in m], lines


def test_server_mode_and_a_finished_recording_name_nothing_while_private(lines, tmp_path):
    """Rule 4: the restream's channel names, a recording's file and the
    errors that quote its path go through privacy.for_log."""
    import sys

    from dopeiptv.core import rec_extras, rec_mp4, restream
    assert restream._named("7", "Secret TV") == "<private>"
    folder = tmp_path / "Secret Show 2026-11-19.ts"
    folder.mkdir()
    (folder / "x").write_text("x")
    rec_mp4._drop(str(folder))                       # a folder: os.remove refuses it
    proc = rec_extras.run_post(f'"{sys.executable}" -c pass', str(tmp_path / "Secret Show.ts"),
                               "Secret Show")
    if proc is not None:
        proc.wait(10)
    rec_extras.run_post("/no/such/program-Secret", str(tmp_path / "Secret Show.ts"), "Secret Show")
    assert [m for m in lines if m.startswith("recording:")], lines
    assert not [m for m in lines if "Secret" in m], lines
    privacy.set_private(False)
    assert restream._named("7", "Secret TV") == "Secret TV"


def test_a_series_channel_without_an_address_is_not_named(lines):
    from dopeiptv.core import series_rules as sr
    from dopeiptv.ui import mw_series

    class Xtream:
        def live_streams(self, _c=None):
            return []

        def live_url(self, sid, fmt="ts"):
            raise RuntimeError("down")

    class Guide:
        def programmes_in(self, ch, lo, hi, keep):
            return [{"title": "Secret Show", "start_timestamp": lo + 600,
                     "stop_timestamp": lo + 4200}]
    import time
    rule = sr.make_rule("Secret Show", sr.EXACT, {"stream_id": 4, "name": "Hidden Channel"})
    found = mw_series._find(Xtream(), Guide(), [rule], None, time.time(), 0.0)
    assert found and found[0].url == ""
    assert any("no address" in m for m in lines)
    assert not [m for m in lines if "Hidden Channel" in m or "Secret Show" in m], lines


def test_a_portals_archive_lines_say_no_channel_or_time(lines):
    from dopeiptv.providers.stalker import StalkerClient
    c = StalkerClient("http://portal.example", "00:1A:79:00:00:01")
    c.archive_programme = lambda *a, **k: None
    assert c.archive_link(4711, 1_800_000_000.0) is None
    hit = [m for m in lines if "no programme" in m]
    assert hit and "4711" not in hit[0] and "<private>" in hit[0], hit


def test_a_channels_audio_delay_is_not_kept_while_private(lines):
    from dopeiptv.media.embedded import EmbeddedPlayer
    kept: list = []

    class Prefs:
        def set_delay(self, chan, value):
            kept.append((chan, value))
            return {"adelay": value}

    class Player:
        _remember_delay = EmbeddedPlayer._remember_delay
        _delay_chan = "pl1:7"
        _delay_key = None
        _delay_set = False
        _chan_own: dict = {}
        _settings = _S()

        def _prefs_store(self):
            return Prefs()
    p = Player()
    p._remember_delay(0.25)
    assert kept == [] and p._delay_set and dict(p._settings) == {}
    # One without a channel (a film): its own key, not kept either.
    p._delay_chan, p._delay_key = None, "nerd_adelay/abc"
    p._remember_delay(0.5)
    assert dict(p._settings) == {}
    privacy.set_private(False)
    p._remember_delay(0.5)
    assert p._settings == {"nerd_adelay/abc": "0.5"}
    p._delay_chan = "pl1:7"
    p._remember_delay(0.25)
    assert kept == [("pl1:7", 0.25)]


def test_a_report_is_scrubbed_of_the_broker_rules_and_recordings():
    from dopeiptv.core import series_rules as sr
    from dopeiptv.ui.mw_report import _ReportMixin
    s = _S(nerd_mqtt_host="mqtt.myhouse.example", nerd_mqtt_user="annasson")
    for pid, text in (("pl1", "Wallander"), ("pl2", "Morden i Sandhamn")):
        sr.SeriesRuleStore(s, pid).add(sr.make_rule(text))

    class Store:
        def playlists(self):
            return [{"id": "pl1", "name": "Mine"}, {"id": "pl2", "name": "Other"}]

    class Rec:
        jobs = [{"title": "Rapport 19.30"}]

    class W(_ReportMixin):
        settings = s
        playlist_store = Store()
        rec = Rec()
    values = W()._personal_values()
    for v in ("mqtt.myhouse.example", "annasson", "Wallander", "Morden i Sandhamn", "Rapport 19.30"):
        assert v in values, v
    text = ("events: connected to mqtt.myhouse.example as annasson; [series] rule: title "
            "'Wallander'; Morden i Sandhamn moved; record: Rapport 19.30 not started")
    out = report.scrub(text, values)
    for v in ("myhouse", "annasson", "Wallander", "Sandhamn", "Rapport 19.30"):
        assert v not in out, out


def test_a_cast_names_no_title_and_no_address_while_private(lines, monkeypatch):
    """The title went out as the receiver's metadata, and a redirect's
    address, a failed request's and AirPlay's own with the server's name."""
    from dopeiptv.core import _lazy_requests
    from dopeiptv.providers import chromecast
    from dopeiptv.services import airplay_macos
    said = threading.Event()

    class Status:
        stream_type, duration, supported_media_commands = "BUFFERED", 1, 3

        @property
        def media_metadata(self):
            return {"title": "Secret Show", "metadataType": 0}

    mc = types.SimpleNamespace(update_status=lambda: None, status=Status())
    monkeypatch.setattr(chromecast.threading, "Event",
                        lambda: types.SimpleNamespace(wait=lambda _s: None))
    monkeypatch.setattr(chromecast.threading, "Thread", lambda target, **_k: types.SimpleNamespace(
        start=lambda: (target(), said.set())))
    chromecast.ChromecastManager._report_receiver_ui(
        types.SimpleNamespace(active=types.SimpleNamespace(name="TV")), mc)
    assert said.is_set()
    assert any("receiver calls it" in m and "metadataType" in m for m in lines), lines

    answers = [types.SimpleNamespace(headers={"Location": "http://cdn.secret.example/hls/T0KEN/5"},
                                     close=lambda: None),
               types.SimpleNamespace(headers={}, close=lambda: None, iter_content=lambda _n: iter([b"G"]))]

    def get(url, **_k):
        if not answers:
            raise RuntimeError(f"no answer from {url}")
        return answers.pop(0)
    monkeypatch.setattr(_lazy_requests, "requests", types.SimpleNamespace(
        get=get, compat=types.SimpleNamespace(urljoin=lambda _a, b: b)))
    url = "http://panel.secret.example/live/u/p/5"
    assert chromecast._resolve_redirects(url)[0] == "http://cdn.secret.example/hls/T0KEN/5"
    chromecast._resolve_redirects(url)              # no answer at all
    chromecast._probe_codecs(url)
    assert any("resolved redirect" in m for m in lines) and any("resolve failed" in m for m in lines)
    rx = types.SimpleNamespace(bridge=types.SimpleNamespace(prefix="/T0KEN/"))
    lines.append(airplay_macos.AirPlayReceiver._where(rx, url))
    lines.append(airplay_macos._clean(f"cannot open {url}"))
    for word in ("Secret Show", "secret.example", "T0KEN", "/live/"):
        assert not [m for m in lines if word in m], (word, lines)


def test_a_boxs_and_a_probes_stream_is_not_named_while_private(lines, monkeypatch):
    from dopeiptv.providers import diagnostics, enigma2
    url = "http://box.secret.example:8001/1:0:1:T0KEN"

    def refuse(*_a, **_k):
        raise RuntimeError(f"no answer from {url}")
    box = types.SimpleNamespace(_own_stream=lambda _u: True, _stream_head=refuse)
    assert enigma2.Enigma2Client.scrambled(box, url) is None
    box._stream_head = lambda _u: b"G" * 188
    enigma2.Enigma2Client.scrambled(box, url)
    monkeypatch.setattr(diagnostics.requests, "get", refuse)
    monkeypatch.setattr(diagnostics, "_headers_for", lambda _u: {})
    diagnostics._probe_url(url)
    assert any("encryption check" in m for m in lines) and any("probe failed" in m for m in lines)
    assert any(m.startswith("enigma2: <private> is") for m in lines), lines
    assert not [m for m in lines if "secret.example" in m or "T0KEN" in m], lines
