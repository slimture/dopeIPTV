"""What this copy's player and ffmpeg can read (core/media_check.py), and the
ClearKey keys of channels that share an address.

Homebrew's FFmpeg has no DASH reader (its formula builds without libxml2),
so the Apple Silicon build up to 1.7.2 played no .mpd channel and said only
"unsupported format"; Windows shipped no ffmpeg at all. --self-check now
fails such a build (app.py ``_media_readers_missing``), and a player without
a DASH reader says so in plain words (providers/diagnostics.body_reason).

Two channels of one list at one address with other keys took each other's:
the keys a key server gives are kept per key server, and a buffer's
connections each tell its own channel's keys again (core/dvr_ingest)."""
from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

from dopeiptv.core import media_check, stream_extras
from dopeiptv.core.playlist_extras import Extras

OLD = """File formats:
 D. = Demuxing supported
 .E = Muxing supported
 --
 D  3dostr          3DO STR
 D  dash            Dynamic Adaptive Streaming over HTTP
 DE mov,mp4,m4a,3gp,3g2,mj2 QuickTime / MOV
  E mp4             MP4 (MPEG-4 Part 14)
"""
NEW = """File formats:
 D.. = Demuxing supported
 .E. = Muxing supported
 ..d = Is a device
 ---
 D   3dostr          3DO STR
 D d alsa            ALSA audio input
 D   hls             Apple HTTP Live Streaming
 DE  mpegts          MPEG-TS (MPEG-2 Transport Stream)
"""

KID = "feedf00deedeadbeeff0baadf00dd00d"
KEY_A = "00112233445566778899aabbccddeeff"
KEY_B = "ffeeddccbbaa99887766554433221100"


@pytest.fixture(autouse=True)
def _clean():
    media_check.forget()
    stream_extras.clear()
    yield
    media_check.forget()
    stream_extras.clear()


def test_the_format_list_is_read_in_every_ffmpegs_layout():
    assert media_check.parse_formats(OLD) == {"3dostr", "dash", "mov", "mp4", "m4a", "3gp",
                                              "3g2", "mj2"}
    # FFmpeg 7 and later: a device column - a device's row is no format name.
    assert media_check.parse_formats(NEW) == {"3dostr", "alsa", "hls", "mpegts"}
    assert media_check.parse_formats("") == frozenset()
    assert media_check.parse_formats("garbage\n --\nnot a row\n") == frozenset()


def _fake_ffmpeg(monkeypatch, demuxers: str, muxers: str) -> list:
    calls = []

    def run(cmd, **_kw):
        calls.append(cmd)
        text = demuxers if cmd[-1] == "-demuxers" else muxers
        return SimpleNamespace(stdout=text, returncode=0)
    monkeypatch.setattr(media_check.subprocess, "run", run)
    return calls


def test_what_an_ffmpeg_lacks_is_named_and_it_is_asked_once(monkeypatch):
    full = OLD + " D  hls x\n D  mpegts x\n"
    calls = _fake_ffmpeg(monkeypatch, full, " --\n  E mpegts x\n  E mp4 x\n")
    assert media_check.ffmpeg_lacks("/opt/ffmpeg") == []
    assert len(calls) == 2                     # demuxers and muxers, once
    media_check.forget()
    # Homebrew's: no DASH reader.
    homebrew = full.replace(" D  dash            Dynamic Adaptive Streaming over HTTP\n", "")
    _fake_ffmpeg(monkeypatch, homebrew, " --\n  E mpegts x\n  E mp4 x\n")
    assert media_check.ffmpeg_lacks("/opt/brew") == ["dash reader"]


def test_an_ffmpeg_that_cannot_be_asked_has_nothing(monkeypatch):
    def broken(*_a, **_k):
        raise OSError("gone")
    monkeypatch.setattr(media_check.subprocess, "run", broken)
    assert "dash reader" in media_check.ffmpeg_lacks("/gone")
    assert "mpegts writer" in media_check.ffmpeg_lacks("/gone")


def test_the_players_readers_are_noted_once_and_said(caplog):
    assert media_check.player_reads("dash") is None          # no core yet
    core = SimpleNamespace(demuxer_lavf_list=["hls", "mov,mp4,m4a", "mpegts"])
    with caplog.at_level("WARNING", logger="dopeiptv"):
        media_check.note_player(core)
    assert media_check.player_reads("dash") is False
    assert media_check.player_reads("mp4") is True
    assert any("cannot read dash" in r.getMessage() for r in caplog.records)
    media_check.note_player(SimpleNamespace(demuxer_lavf_list=["dash"]))
    assert media_check.player_reads("dash") is False         # the first core's
    assert media_check.mpv_lacks({"dash", "hls", "mov", "mpegts"}) == []
    assert media_check.lavf_names(None) == frozenset()


def test_a_core_whose_list_cannot_be_read_tells_nothing():
    class Broken:
        @property
        def demuxer_lavf_list(self):
            raise RuntimeError("no such property")
    media_check.note_player(Broken())
    assert media_check.player_reads("dash") is None


def test_the_self_check_fails_a_package_without_dash_or_without_ffmpeg(monkeypatch):
    from dopeiptv import app
    from dopeiptv.core.recording import RecordingManager
    from dopeiptv.media import players

    class Core:
        def __init__(self, names):
            self.demuxer_lavf_list = names
            self.ended = False

        def terminate(self):
            self.ended = True
    good = ["dash", "hls", "mov,mp4", "mpegts"]
    monkeypatch.setenv("DOPE_WITHOUT_MPV", "0")         # they are asked for by name
    monkeypatch.setattr(players, "throwaway_mpv", lambda: Core(good))
    monkeypatch.setattr(RecordingManager, "ffmpeg", staticmethod(lambda: "/opt/ffmpeg"))
    monkeypatch.setattr(media_check, "ffmpeg_lacks", lambda _e: [])
    assert app._media_readers_missing() == ""
    monkeypatch.setattr(players, "throwaway_mpv", lambda: Core(["hls", "mov", "mpegts"]))
    assert "the player cannot read dash" in app._media_readers_missing()
    monkeypatch.setattr(players, "throwaway_mpv", lambda: Core(good))
    monkeypatch.setattr(media_check, "ffmpeg_lacks", lambda _e: ["dash reader"])
    assert "has no dash reader" in app._media_readers_missing()
    # A package's own ffmpeg must be there; a checkout may go without.
    monkeypatch.setattr(RecordingManager, "ffmpeg", staticmethod(lambda: None))
    monkeypatch.delenv("FLATPAK_ID", raising=False)
    monkeypatch.setattr(app.sys, "frozen", False, raising=False)
    assert app._media_readers_missing() == ""
    monkeypatch.setattr(app.sys, "frozen", True, raising=False)
    assert app._media_readers_missing() == "this package has no ffmpeg"
    # One made without mpv and FFmpeg has none, and says nothing of it.
    monkeypatch.setenv("DOPE_WITHOUT_MPV", "1")
    assert app._media_readers_missing() == ""
    monkeypatch.delenv("DOPE_WITHOUT_MPV")
    assert app._media_readers_missing() == ""
    monkeypatch.setenv("DOPE_WITHOUT_MPV", "0")
    monkeypatch.setattr(app.sys, "frozen", False, raising=False)
    monkeypatch.setenv("FLATPAK_ID", "io.github.slimture.dopeIPTV")
    assert app._media_readers_missing() == "this package has no ffmpeg"


def test_a_player_without_a_dash_reader_says_so(monkeypatch):
    from dopeiptv.providers import diagnostics
    mpd = b'<?xml version="1.0"?><MPD xmlns="urn:mpeg:dash:schema:mpd:2011"></MPD>'
    url = "https://p.example/live/1.mpd"
    assert diagnostics.body_reason(url, mpd) is None          # not known: nothing said
    media_check.note_player(SimpleNamespace(demuxer_lavf_list=["hls", "mov", "mpegts"]))
    assert diagnostics.body_reason(url, mpd) == diagnostics.tr("diag_no_dash")
    media_check.forget()
    media_check.note_player(SimpleNamespace(demuxer_lavf_list=["dash", "hls"]))
    assert diagnostics.body_reason(url, mpd) is None


# -- channels sharing an address ------------------------------------------------------

class _Http:
    """A server's manifest naming one key id, and two key servers that each
    give a key of their own for it."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    @staticmethod
    def _resp(body: bytes):
        return SimpleNamespace(raise_for_status=lambda: None,
                               iter_content=lambda _n: iter([body]))

    def get(self, url, **_kw):
        return self._resp(f'<MPD xmlns:cenc="urn:mpeg:cenc:2013"><ContentProtection '
                          f'cenc:default_KID="{KID}"/></MPD>'.encode())

    def post(self, url, **_kw):
        self.asked.append(url)
        import base64
        key = KEY_A if url.endswith("/a") else KEY_B
        b64 = base64.urlsafe_b64encode(bytes.fromhex(key)).decode().rstrip("=")
        kid = base64.urlsafe_b64encode(bytes.fromhex(KID)).decode().rstrip("=")
        return self._resp(json.dumps({"keys": [{"kty": "oct", "kid": kid, "k": b64}]}).encode())


def test_two_key_servers_at_one_address_keep_their_own_keys():
    url = "https://cdn.example/same/manifest.mpd"
    http = _Http()
    a = Extras(clearkey=True, license_url="https://lic.example/a")
    b = Extras(clearkey=True, license_url="https://lic.example/b")
    assert stream_extras.fetch_license(url, a, http=http) == ((KID, KEY_A),)
    assert stream_extras.fetch_license(url, b, http=http) == ((KID, KEY_B),)
    assert stream_extras.keys_for(url, a) == ((KID, KEY_A),)
    assert stream_extras.keys_for(url, b) == ((KID, KEY_B),)
    stream_extras.forget([url])
    assert stream_extras.keys_for(url, a) == ()


def test_a_buffers_connection_tells_its_own_channels_keys_again():
    from dopeiptv.core.dvr_ingest import Ingest
    url = "https://cdn.example/same/manifest.mpd"
    mine = Extras(clearkey=True, keys=((KID, KEY_A),))
    other = Extras(clearkey=True, keys=((KID, KEY_B),))
    stream_extras.note(url, mine)
    ingest = Ingest(url, store=None, opener=lambda **_kw: None)
    # Another channel at the same address is played meanwhile.
    stream_extras.note(url, other)
    ingest._own_extras()                       # as its next connection opens
    assert stream_extras.of(url) is mine
    assert stream_extras.keys_for(url) == ((KID, KEY_A),)
    # A channel without extras of its own leaves the address alone.
    plain = Ingest("https://cdn.example/plain.ts", store=None, opener=lambda **_kw: None)
    plain._own_extras()
    assert stream_extras.of("https://cdn.example/plain.ts") is None


def test_nothing_here_starts_a_program(monkeypatch):
    """The checks ask the ffmpeg they are given, nothing else."""
    started = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: started.append(a))
    media_check.parse_formats(OLD)
    media_check.mpv_lacks(["dash"])
    assert started == []
