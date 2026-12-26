"""tools/make_ico.py: the Windows icon without an imaging library."""
import os
import re
import struct
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))
import make_ico  # noqa: E402

from tests import workflows  # noqa: E402


def _source() -> bytes:
    with open(os.path.join(REPO, "packaging", "icons", "windows-256.png"), "rb") as f:
        return f.read()


def test_the_icon_holds_every_size_of_the_same_picture():
    ico = make_ico.make_ico(_source())
    assert struct.unpack("<HHH", ico[:6]) == (0, 1, len(make_ico.SIZES))
    end = 6 + 16 * len(make_ico.SIZES)
    for i, size in enumerate(make_ico.SIZES):
        w, h, _c, _r, _p, bits, n, at = struct.unpack("<BBBBHHII", ico[6 + 16 * i:22 + 16 * i])
        assert (w or 256, h or 256, bits, at) == (size, size, 32, end)
        got_w, got_h, px = make_ico.read_png(ico[at:at + n])
        assert (got_w, got_h) == (size, size)
        corner, blue = px[:4], px[4 * (size * (size // 2) + size // 8):][:4]
        assert corner[3] < 128, "the tile's corners are see-through"
        assert blue[3] == 255 and blue[2] > blue[0], blue
        end = at + n
    assert end == len(ico)
    assert make_ico.read_png(ico[at:])[2] == make_ico.read_png(_source())[2]


def test_a_see_through_pixel_lends_no_colour():
    px = bytes((255, 0, 0, 255)) + b"\0\0\0\0" + bytes((255, 0, 0, 255)) + b"\0\0\0\0"
    assert make_ico.shrink(2, 2, px, 1) == bytes((255, 0, 0, 128))


@pytest.mark.parametrize("bad", [b"", b"GIF89a", _source()[:200], make_ico.write_png(16, b"\0" * 1024)])
def test_what_is_no_such_picture_stops_the_build(bad):
    with pytest.raises((ValueError, make_ico.zlib.error, struct.error)):
        make_ico.make_ico(bad)


def test_no_imaging_library_goes_into_a_package():
    """python-mpv names Pillow, so PyInstaller took it along wherever the
    build had it - unused, and with its vulnerabilities."""
    for name in ("packaging/requirements-release.in", "packaging/requirements-release.txt",
                 "requirements.txt", *([".github/workflows/release.yml"] if workflows.here() else [])):
        with open(os.path.join(REPO, name), encoding="utf-8") as f:
            assert not re.search(r"\bpillow\b|\bfrom PIL\b", f.read(), re.I), name
