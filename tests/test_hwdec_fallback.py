"""An option the player does not have is skipped as a core is made, never
fatal: the options after it are set as ever (media/video_surface.set_soft,
build_core)."""
from __future__ import annotations

from types import SimpleNamespace

from dopeiptv.media import video_surface as vs
from dopeiptv.media.players import throwaway_mpv
from tests.own_player import needs_player


class _Core(dict):
    """A core that refuses the option names in *refuses*."""

    refuses: frozenset = frozenset()

    def __setitem__(self, key, value):
        if key in self.refuses:
            raise AttributeError(f"{key} is not in the player")
        super().__setitem__(key, value)


class _Owner:
    EXTRA_OPTS: dict = {"ao": "null"}
    variant_picker = False
    hwdec_pref = None


def test_a_refused_option_is_not_fatal(monkeypatch):
    core = type("Core", (_Core,), {"refuses": frozenset({"user-agent", "hwdec"})})
    monkeypatch.setattr(vs, "_libmpv", SimpleNamespace(MPV=core))
    made = vs.build_core(_Owner())
    assert made == {"keep-open": "yes", "ao": "null"}


def test_whether_it_took_is_said():
    core = type("Core", (_Core,), {"refuses": frozenset({"keep-open"})})()
    assert vs.set_soft(core, "keep-open", "yes") is False and core == {}
    assert vs.set_soft(core, "hwdec", "no") is True and core == {"hwdec": "no"}


@needs_player
def test_the_apps_own_player_refuses_what_it_does_not_have():
    core = throwaway_mpv()
    try:
        assert vs.set_soft(core, "hwdec-software-fallback", "3") is False
        assert vs.set_soft(core, "hwdec", "auto-copy-safe") is True and core["hwdec"] == "auto-copy-safe"
    finally:
        core.terminate()
