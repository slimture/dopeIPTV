"""What is no stream's address is never handed to the recorder.

A playlist's line is whatever its author wrote: an address that would be read
as an option, this computer's files by another name (concat:, subfile:), a
socket or a descriptor, gopher:, which sends what the address says to any
port (a window of its own: tests/test_own_window.py).
"""

from __future__ import annotations

import pytest

from tests.own_player import fake_recorders

EVIL = ("--log-file=/tmp/x", "--include=http://evil.invalid/mpv.conf", "-v",
        "--script=/tmp/x.lua", "--sout=#std{access=file,dst=/tmp/x}")


NOT_STREAMS = (*EVIL, "concat:/etc/passwd|/etc/hosts", "subfile,,start,0,end,9,,:/etc/passwd",
               "gopher://127.0.0.1:6379/_FLUSHALL", "unix:///run/user/1000/bus", "fd:0",
               "pipe:0", "cache:http://h.invalid/1.ts", "memory://#EXTM3U", "edl://x",
               "av://v4l2:/dev/video0", "ytdl://file:///etc/passwd", "", " ")


def test_the_schemes_a_stream_has():
    from dopeiptv.core import player_exec as pe

    for url, scheme in (("http://h/1.ts", "http"), ("HTTPS://h/1.m3u8", "https"),
                        ("/films/a:b.mkv", ""), ("C:\\Films\\a.mkv", ""), ("c:/x.ts", ""),
                        ("film.mkv", ""), ("file:///films/a.mkv", "file"),
                        ("concat:/a|/b", "concat"), ("subfile,,start,0,end,9,,:/a", "subfile"),
                        ("crypto+file:///a", "crypto+file"), ("gopher://h:70/_x", "gopher"),
                        ("--log-file=/x", ""), ("", "")):
        assert pe.address_scheme(url) == scheme, url
    for url in ("http://h/1.ts", "https://h/x.m3u8", "rtsp://h/x", "rtmp://h/app/x",
                "rtp://239.0.0.1:5000", "udp://@239.0.0.1:1234", "srt://h:9000",
                "mms://h/x", "mmsh://h/x", "/films/a.mkv", "C:\\a.mkv", "file:///films/a.mkv"):
        assert pe.fetchable(url), url


@pytest.mark.parametrize("url", [u for u in NOT_STREAMS if u.strip()])
def test_what_is_no_streams_address_is_never_recorded(url, tmp_path, monkeypatch):
    from PyQt6.QtCore import QSettings

    from dopeiptv.core.recording import NOT_A_STREAM, RecordingManager

    s = QSettings("dopeIPTV-test", "recnostream")
    s.clear()
    s.setValue("recordings_dir", str(tmp_path))
    begun = fake_recorders(monkeypatch)
    job = {"url": url, "title": "T", "stop": None, "status": "scheduled"}
    RecordingManager(s)._spawn(job)
    assert begun == []
    assert job["status"] == "failed" and job["error"] == NOT_A_STREAM
