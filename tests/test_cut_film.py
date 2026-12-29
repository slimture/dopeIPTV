"""A film whose file ends long before what it says (core/own_convert.made_all):
the player calls it an error, and what there was of it plays all the same -
on a TV, through the home server, into subtitles."""
import pytest

from dopeiptv.core import own_convert
from dopeiptv.providers import cast_player
from tests.own_player import CLIP, needs_player


@pytest.fixture
def cut(tmp_path):
    """Nine seconds of film, and the first half of its bytes."""
    whole, half = tmp_path / "whole.mkv", tmp_path / "half.mkv"
    job = own_convert.Conversion([CLIP] * 3, str(whole), "mkv")
    assert job.wait(20) == 0, job.error
    data = whole.read_bytes()
    half.write_bytes(data[:len(data) // 2])
    return str(whole), str(half)


@needs_player
@pytest.mark.parametrize("which, reason", [(0, 0), (1, own_convert.MISSING)], ids=["whole", "cut"])
def test_what_there_is_of_a_file_is_made_and_a_cut_one_is_known(cut, which, reason):
    got = bytearray()
    job = own_convert.Conversion(cut[which], lambda _n, data: got.extend(data) or True, "ts")
    assert (job.wait(20), job.reason) == (0, reason), job.error
    assert job.seconds > 2 and got
    told: list = []
    run = cast_player.Conversion(cut[which], lambda *_a: True, "ts", at_end=lambda *a: told.append(a))
    assert run.wait(20) == 0, run.error
    (code, _error, why, missing), = told
    assert bool(cast_player.cut_short(code, why, missing)) is bool(which)


@pytest.mark.parametrize("state, reason, error, made", [
    (3, 0, "", True), (4, own_convert.MISSING, own_convert.CUT_OFF, True),
    (4, own_convert.MISSING, "404", False), (4, 0, "", False)],
    ids=["done", "the file was cut", "its server had none", "broken off"])
def test_only_a_cut_file_counts_as_made(state, reason, error, made):
    assert own_convert.made_all(state, reason, error) is made
