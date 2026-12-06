"""macOS: no hwdec of its own on the docked player's core. Every Mac core
was given hwdec=videotoolbox-copy as it was made (platform_macos's
extra_mpv_opts), and the docked player is told the setting's decoder on
every play before the stream loads (EmbeddedPlayer._play_base_options) -
so on the docked player it never decoded a frame. A multiview cell is never
told one: there it was what decodes, and it stays so, as the cell's own
option (platform_macos.cell_mpv_opts), set at the same place."""
from __future__ import annotations

import inspect
import json
import sys
from pathlib import Path

from dopeiptv.core import platform_macos
from dopeiptv.media import video_surface as vs

KEPT = Path(__file__).resolve().parent / "playback" / "play_ops.json"


class _Core(dict):
    pass


class _Owner:
    EXTRA_OPTS: dict = {}
    variant_picker = False
    hwdec_pref = None


def _built(monkeypatch, owner) -> dict:
    monkeypatch.setattr(vs, "_create_core", _Core)
    monkeypatch.delenv("DOPEIPTV_HWDEC", raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    return vs.build_core(owner)


def test_no_hwdec_comes_back_into_the_mac_options():
    assert "hwdec" not in platform_macos.extra_mpv_opts()


def test_the_docked_players_core_on_a_mac_has_the_settings_decoder(monkeypatch):
    class Docked(_Owner):
        hwdec_pref = "auto-copy-safe"
    core = _built(monkeypatch, Docked())
    assert core["hwdec"] == "auto-copy-safe" and core["ao"] == platform_macos.MAC_AO
    assert _built(monkeypatch, _Owner())["hwdec"] == "no"


def test_a_multiview_cell_on_a_mac_decodes_as_it_always_has(monkeypatch):
    class Cell(_Owner):
        EXTRA_OPTS = platform_macos.cell_mpv_opts()
    core = _built(monkeypatch, Cell())
    assert core["hwdec"] == platform_macos.CELL_HWDEC == "videotoolbox-copy"
    assert core["ao"] == platform_macos.MAC_AO
    # The very options, in the very order, a cell's core had when every
    # Mac core was given the hwdec.
    monkeypatch.setattr(platform_macos, "extra_mpv_opts",
                        lambda: {"hwdec": "videotoolbox-copy", "ao": platform_macos.MAC_AO})
    before = _built(monkeypatch, _Owner())
    assert list(core.items()) == list(before.items())


def test_the_cell_takes_its_own_on_a_mac_alone():
    from dopeiptv.ui.multiview_cell import _MultiviewCell
    src = inspect.getsource(_MultiviewCell.__init__)
    i = src.index("make_video_surface(self)")
    rest = src[i:i + 500]
    assert 'sys.platform == "darwin"' in rest and "self.video.EXTRA_OPTS = cell_mpv_opts()" in rest


def test_every_play_tells_the_docked_player_its_decoder_before_the_stream_loads():
    """What makes a core-wide hwdec moot on the docked player: each play
    sets it before its load (the record of what mpv is told)."""
    kept = json.loads(KEPT.read_text(encoding="utf-8"))
    loads = 0
    for way, rec in kept.items():
        ops = rec["ops"]
        for i, op in enumerate(ops):
            if op[0] == "play" or (op[0] == "command" and op[1] == "loadfile"):
                loads += 1
                assert any(o[:2] == ["set", "hwdec"] for o in ops[:i]), way
    assert loads >= 10
