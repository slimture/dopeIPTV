"""A film in a playlist of channels is played as a film: it has an end."""
from __future__ import annotations

import pytest

from dopeiptv.core import stream_address


@pytest.mark.parametrize("address, film", [
    ("http://h.example/film.mp4", True), ("https://h.example/a/FILM.MKV?token=x.ts", True),
    ("http://h.example/live/u/p/1.ts", False), ("http://h.example/live/1.m3u8?file=a.mp4", False),
    ("http://h.example/film.mp4/playlist.m3u8", False), ("http://h.example/radio.mp3", False),
    ("udp://@239.0.0.1:1234", False), ("", False)])
def test_what_is_a_film(address, film):
    assert stream_address.is_film(address) is film
