"""Hardware decoding falls back to the processor only after three failed
frames in a row (mpv's own default), not one: a single bad frame of a live
stream sent the whole stream to the processor. libmpv 0.38 calls it
hwdec-software-fallback, 0.37 vd-lavc-software-fallback: a core that
refuses one name takes the other, and neither refusal is fatal."""
from __future__ import annotations

from dopeiptv.media import video_surface as vs

NEW, OLD = "hwdec-software-fallback", "vd-lavc-software-fallback"


class _Core(dict):
    """A core that refuses the option names in *refuses*, as a libmpv
    without them does."""

    refuses: frozenset = frozenset()

    def __setitem__(self, key, value):
        if key in self.refuses:
            raise AttributeError(("mpv property does not exist", -8))
        super().__setitem__(key, value)


class _Owner:
    EXTRA_OPTS: dict = {}
    variant_picker = False
    hwdec_pref = None


def _built(monkeypatch, refuses=()) -> dict:
    core = type("Core", (_Core,), {"refuses": frozenset(refuses)})
    monkeypatch.setattr(vs, "_create_core", core)
    return vs.build_core(_Owner())


def test_three_failed_frames_in_a_row_on_a_new_libmpv(monkeypatch):
    core = _built(monkeypatch)
    assert vs.SOFTWARE_FALLBACK == "3"
    assert core[NEW] == "3"
    assert OLD not in core            # the old name only where the new one is refused


def test_an_older_libmpv_takes_the_old_name(monkeypatch):
    core = _built(monkeypatch, refuses={NEW})        # libmpv 0.37
    assert NEW not in core and core[OLD] == "3"
    assert core["osd-level"] == 0 and core["keep-open"] == "yes"


def test_neither_name_is_fatal(monkeypatch):
    core = _built(monkeypatch, refuses={NEW, OLD})
    assert NEW not in core and OLD not in core
    # The options after it are set as ever.
    assert core["network-timeout"] == 30 and core["force-window"] == "no"


def test_only_that_option_has_an_older_name():
    core = type("Core", (_Core,), {"refuses": frozenset({"keep-open"})})()
    assert vs.set_soft(core, "keep-open", "yes") is False and core == {}
    assert vs.set_soft(core, "osd-level", 0) is True and core == {"osd-level": 0}


def test_the_libmpv_here_takes_it_by_one_name_or_the_other():
    import pytest

    from dopeiptv.media.players import throwaway_mpv
    core = throwaway_mpv()
    if core is None:
        pytest.skip("no libmpv here")

    def told():
        for name in (NEW, OLD):
            try:
                return core[name]
            except Exception:
                continue
        return None
    try:
        # A value other than mpv's default, so that it is seen to take.
        assert vs.set_soft(core, NEW, "5") is True and told() == 5
        assert vs.set_soft(core, NEW, vs.SOFTWARE_FALLBACK) is True and told() == 3
    finally:
        core.terminate()
