"""Every mpv core of the app reads http(s) through FFmpeg, never through the
curl reader libmpv 0.42 has and turns on by itself: curl goes past the
player's http-proxy - the bridge - to each host NO_PROXY names, and knows no
Digest login in an address (media/players.without_curl)."""
from __future__ import annotations

import pytest

from dopeiptv.media import players
from dopeiptv.media import video_surface as vs


class _Core:
    """A libmpv that has the reader, or (*lacks*) an older one."""
    lacks = False
    made: list[_Core] = []

    def __init__(self, **opts):
        self.set: dict[str, object] = {}
        _Core.made.append(self)

    def __setitem__(self, name, value):
        if self.lacks and name == "curl-enabled":
            raise AttributeError("mpv property does not exist", -8, (self, name, value))
        self.set[name] = value

    def __getitem__(self, name):
        return self.set.get(name)

    def command(self, *a):
        pass


@pytest.fixture
def fake(monkeypatch):
    lib = type("M", (), {"MPV": _Core})
    monkeypatch.setattr(players, "_libmpv", lib)
    monkeypatch.setattr(vs, "_libmpv", lib)
    monkeypatch.setattr(vs.open_guard, "install", lambda core: None)
    monkeypatch.setattr(_Core, "made", [])
    return monkeypatch


MAKERS = [pytest.param(lambda: vs._create_core(), id="docked, pop-out and multiview"),
          pytest.param(lambda: players.throwaway_mpv(sound=True), id="music beside a video"),
          pytest.param(lambda: players.throwaway_mpv(), id="Nerd's checks")]


@pytest.mark.parametrize("make", MAKERS)
def test_every_core_is_made_with_the_curl_reader_off(fake, make):
    assert make().set["curl-enabled"] == "no"


@pytest.mark.parametrize("make", MAKERS)
def test_an_older_libmpv_without_the_option_plays_as_before(fake, make):
    fake.setattr(_Core, "lacks", True)
    core = make()
    assert core is not None and len(_Core.made) == 1, "made once, not tried again with fewer options"


def _real():
    if players._libmpv is None:
        pytest.skip("libmpv not available")
    core = players.throwaway_mpv()
    try:
        core["curl-enabled"]
    except AttributeError:
        pytest.skip("this libmpv has no curl reader")
    finally:
        core.terminate()


@pytest.mark.parametrize("make", MAKERS)
def test_a_real_core_has_it_off(make):
    _real()
    assert players.numeric_c()
    core = make()
    try:
        assert core["curl-enabled"] is False
    finally:
        core.terminate()


def test_nerds_own_options_do_not_turn_it_on_again(fake):
    """Neither as the core is made nor when Settings change while it plays."""
    from dopeiptv.core import nerd
    core = vs._create_core()
    assert nerd.apply_options(core, [("curl-enabled", "yes"), ("deband", "yes")]) == ["deband"]
    assert core.set["curl-enabled"] == "no"
