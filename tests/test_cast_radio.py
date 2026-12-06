"""A radio station cast to a TV or an amplifier: its own address, said to be
sound to a DLNA renderer (an amplifier refuses what it is told is video),
on no account (providers/dlna.py, ui/mw_cast.py, ui/mw_connections.py)."""
from __future__ import annotations

from dopeiptv.providers import dlna


def test_a_station_is_sound_whatever_its_address_says():
    assert dlna.station_mime("MP3") == "audio/mpeg"
    assert dlna.station_mime("AAC+") == "audio/aac"
    assert dlna.station_mime("OGG") == "audio/ogg"
    assert dlna.station_mime("", hls=True) == "application/vnd.apple.mpegurl"
    assert dlna.station_mime("UNKNOWN", url="http://r.example/live.flac") == "audio/flac"
    assert dlna.station_mime("", url="http://r.example/stream") == "audio/mpeg"
    assert dlna.station_mime(None, url="http://r.example/video.mp4") == "audio/mpeg"


def test_what_the_window_said_wins_over_the_extension_and_is_bounded():
    url = "http://r.example/listen"
    assert dlna.mime_for(url) == "video/mp2t"
    dlna.note_mime(url, "audio/mpeg")
    assert dlna.mime_for(url) == "audio/mpeg"
    assert "audioItem" in dlna.didl(url, "Radio", dlna.mime_for(url))
    for n in range(dlna.HINTS_MAX + 3):
        dlna.note_mime(f"http://r.example/{n}", "audio/aac")
    assert len(dlna._HINTS) == dlna.HINTS_MAX and dlna.mime_for(url) == "video/mp2t"
    dlna.note_mime("", "audio/mpeg")
    assert "" not in dlna._HINTS


def test_a_cast_of_a_station_holds_no_provider_connection():
    from dopeiptv.ui.mw_connections import _ConnectionsMixin

    class _Cast:
        active = object()

    class _Host(_ConnectionsMixin):
        cast = _Cast()
        _cast_ctx = {"kind": "radio", "row_url": "http://r.example/listen"}

    h = _Host()
    assert h._conn_casting() is False
    h._cast_ctx = {"kind": "live", "row_url": "http://p.example/live/1.m3u8"}
    assert h._conn_casting() is True
