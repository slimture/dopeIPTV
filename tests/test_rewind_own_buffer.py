"""Whose buffer a live channel rewinds in (core/local_buffer.own_buffer):
dopeIPTV's own on disk for everyone, the player's memory only where Nerd >
Player says so - and the old switches gone from Playback and from sync."""
from __future__ import annotations

from dopeiptv.core import local_buffer, sync
from dopeiptv.core.local_buffer import MEMORY_MAX_MINUTES, own_buffer


class _S(dict):
    def value(self, key, default=None):
        return self.get(key, default)


class _Broken:
    def value(self, key, default=None):
        raise RuntimeError("settings file gone")


def test_everyone_s_own_buffer_unless_nerd_chose_the_player_s_way():
    assert own_buffer(_S())
    assert own_buffer(_S(nerd_rewind_player="true")), "read only while Nerd is on"
    assert own_buffer(_S(nerd_enabled="true"))
    assert not own_buffer(_S(nerd_enabled="true", nerd_rewind_player="true"))
    assert not own_buffer(_S(nerd_enabled=True, nerd_rewind_player="1"))
    assert own_buffer(_S(nerd_enabled="true", nerd_rewind_player="false"))
    assert own_buffer(_Broken()), "settings that cannot be read keep the default"
    assert not own_buffer(None), "no settings: no buffer of the app's started"


def test_the_player_s_own_rewind_stays_in_memory():
    assert not hasattr(local_buffer, "PLAYER_DISK_KEY")
    assert not hasattr(local_buffer, "player_on_disk")
    assert local_buffer.rewind_bytes(10_000) == MEMORY_MAX_MINUTES * local_buffer.BYTES_PER_MINUTE


def test_the_old_switches_are_gone_and_the_hatch_is_nerd_s():
    from dopeiptv import i18n
    from dopeiptv.ui import nerd_settings
    for key in ("setting_dvr_kept", "setting_dvr_kept_hint",
                "setting_live_rewind_disk", "setting_live_rewind_disk_hint"):
        assert key not in i18n._STRINGS, key
    assert local_buffer.PLAYER_KEY in nerd_settings.PART_KEYS["player"]
    assert "live_rewind_kept" not in sync.SETTINGS_ALLOW
    assert "live_rewind_disk" not in sync.SETTINGS_ALLOW
    assert local_buffer.PLAYER_KEY.startswith(sync.SETTINGS_DENY_PREFIX), "this computer's"


def test_every_language_names_the_nerd_setting_with_the_same_placeholders():
    import json
    import re
    from pathlib import Path

    import dopeiptv
    from dopeiptv import i18n
    marks = re.compile(r"\{(\w+)\}")
    for key in ("tsa_need_buffer", "ttx_needs_buffer", "rec_pause_not_recorded",
                "nerd_rewind_player", "nerd_rewind_player_hint", "setting_live_rewind_hint"):
        want = sorted(marks.findall(i18n._STRINGS[key]["en"]))
        for f in sorted((Path(dopeiptv.__file__).parent / "locale").glob("*.json")):
            text = json.loads(f.read_text(encoding="utf-8"))[key]
            assert sorted(marks.findall(text)) == want, (f.stem, key)
