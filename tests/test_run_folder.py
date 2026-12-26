"""Two copies of the app at once: neither sweeps away what the other is
casting or playing from (core/run_folder.py)."""
import os
import subprocess
import sys
import time

import pytest

from dopeiptv.core import run_folder
from dopeiptv.providers import airplay_bridge as ab
from dopeiptv.providers import cast_bridge as cb
from dopeiptv.services import server_transcode as st

OTHER = """
import sys, time
from dopeiptv.core import run_folder
path = run_folder.make(sys.argv[1], sys.argv[2])
open(path + "/piece00000", "wb").write(b"x")
print(path, flush=True)
sys.stdin.readline()
"""


@pytest.fixture
def other():
    """Another copy with a run going, as (its process, its folder)."""
    started = []

    def begin(base, prefix):
        p = subprocess.Popen([sys.executable, "-c", OTHER, str(base), prefix], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True,
                             cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        started.append(p)
        return p, p.stdout.readline().strip()
    yield begin
    for p in started:
        p.kill()
        p.wait()
        p.stdin.close()
        p.stdout.close()


def _old(path):
    for name in (path, os.path.join(path, run_folder.LOCK)):
        if os.path.exists(name):
            os.utime(name, (time.time() - 3600,) * 2)


def _cast(base):
    run_folder.sweep(str(base), "cast-")


def _airplay(base):
    ab.sweep_leftovers(str(base))


def _server(base):
    for name in os.listdir(base):               # a play's folder has no more to its name
        if len(name) > 22:
            os.rename(os.path.join(base, name), os.path.join(base, name[:22]))
    st.Plays(object(), base=str(base))._sweep()


@pytest.mark.parametrize("sweep, prefix", [(_cast, "cast-"), (_airplay, "airplay-999999-"),
                                           (_server, "p_" + "0" * 20 + "-")])
def test_a_running_copy_s_folder_stays_and_a_dead_one_s_goes(tmp_path, other, sweep, prefix):
    p, path = other(tmp_path, prefix)
    _old(path)
    sweep(tmp_path)
    if prefix.startswith("p_"):
        path = path[:len(str(tmp_path)) + 23]
    assert os.path.exists(os.path.join(path, "piece00000")), "the other copy is still at it"
    p.kill()
    p.wait()
    sweep(tmp_path)
    assert not os.path.exists(path), "what a crash left goes"


def test_one_s_own_and_one_just_made_stay(tmp_path):
    own = run_folder.make(str(tmp_path), "cast-")
    _old(own)
    bare = tmp_path / "cast-older-version"
    bare.mkdir()
    assert run_folder.sweep(str(tmp_path), "cast-") == 0
    _old(str(bare))
    assert run_folder.sweep(str(tmp_path), "cast-") == 1 and os.path.isdir(own)
    run_folder.remove(own)
    assert not os.path.exists(own)


def test_the_lock_is_never_served(tmp_path):
    folder = run_folder.make(str(tmp_path), "cast-")
    assert not cb._hls_name_ok(run_folder.LOCK) and not st.NAMES.fullmatch(run_folder.LOCK)
    run_folder.remove(folder)
