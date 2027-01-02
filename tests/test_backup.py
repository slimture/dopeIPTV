"""Backup and restore (core/backup.py): everything a person would miss on a
new computer in one file, and back - over everything, or the playlists only.

- export then restore into fresh settings gives the same data;
- what stays out (window layout, caches, update state, feedback codes, this
  computer's graphics) is never written, and never taken from a file;
- a restore replaces what a backup covers and keeps the rest;
- folders this computer does not have are left out, its own kept;
- an export from before (a list of playlists) still reads, as playlists;
- a broken or newer file is refused before anything changes;
- the Settings card, in a window in a child process.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile

import pytest
from PyQt6.QtCore import QByteArray, QSettings

from dopeiptv.core import backup
from dopeiptv.core.stores import PlaylistStore

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def test_radio_stations_and_web_streams_are_favorites_the_yt_dlp_check_is_not_kept():
    assert backup._kind_of("radio_favorites") == "favorites"
    assert backup._kind_of("web_favorites") == "favorites"
    assert backup._kind_of("web_favorites_colors") == ""
    assert backup.covered("main", "radio_favorites") and backup.covered("main", "ytdlp_managed")
    assert backup.left_out("ytdlp_checked")


SOURCES = [
    {"id": "a", "name": "A", "kind": "xtream", "server": "http://a.invalid",
     "username": "user", "password": "secret", "epg_url": "", "refresh": "never"},
    {"id": "b", "name": "B", "kind": "m3u", "server": "http://b.invalid/l.m3u"},
]

KEPT_OUT = {
    "window_geometry": QByteArray(b"\x01\xd9\xd0\xcb"), "splitter_state": "x",
    "sidebar_collapsed": "true", "docked_video_height": "300",
    "guide_channel_col": "220", "settings_side_w": "300",
    "mv_geometry": "g", "popout_geometry": "g", "update_check_ts": "123",
    "update_channel": "nightly", "update_latest_tag": "v9", "feedback_tickets": "[1]",
    "feedback_last": "1", "desktop_entry": "true", "desktop_entry_asked": "true",
    "selfupdate_old_path": "/tmp/old.AppImage", "local_tmdb_posters_v2": "{}",
    "music_art_v1": "{}", "home_pcache_a": "{}", "ts_broken/a": "1", "ts_depth/a": "60",
    "nerd_health_data": "{}", "hwdec_mode": "auto-safe", "force_x11": "true",
    "cast_devices": "TV", "subtitle_files": "{}", "tmdb_poster_cache_v3": "{}",
    "channel_stream_info": "{}",
    # The PIN's wrong guesses and its lock (an older file would give them back).
    "pin_tries": '{"tries": 4, "until": 1700000000}',
}


def _ini(path) -> QSettings:
    return QSettings(str(path), QSettings.Format.IniFormat)


def _stores(tmp_path, tag: str) -> dict:
    return {name: _ini(tmp_path / f"{tag}-{name}.ini") for name in backup.STORES}


def _fill(st: dict) -> None:
    m = st["main"]
    m.setValue("playlists", json.dumps(SOURCES))
    m.setValue("active_playlist", "a")
    m.setValue("favorites_a", json.dumps({"Favorites": [{"stream_id": 1, "name": "One"}],
                                          "Sport": [{"stream_id": 2, "name": "Two"},
                                                    {"stream_id": 1, "name": "One"}]}))
    m.setValue("favorites_a_locked", json.dumps(["Sport"]))
    m.setValue("movie_favorites_a", json.dumps({"Favorites": [{"stream_id": 30}]}))
    m.setValue("series_favorites_a", json.dumps({"Favorites": [{"series_id": 40}]}))
    m.setValue("history_a", json.dumps([{"_key": i, "_kind": "live"} for i in range(3)]))
    m.setValue("epg_reminders_a", json.dumps([{"stream_id": 1, "start": 9}]))
    m.setValue("recording_jobs", json.dumps([{"id": "j", "url": "http://x", "start": 1.0,
                                              "stop": None, "status": "scheduled"}]))
    m.setValue("category_overrides_a", json.dumps({"live": {"5": {"hidden": True}}}))
    m.setValue("channel_overrides_a", json.dumps({"live": {"k1": {"name": "X"},
                                                           "k2": {"hidden": True}}}))
    m.setValue("nerd_chno_a", json.dumps({"1": 101}))
    m.setValue("nerd_adelay/0abc1234", "0.2")
    m.setValue("nerd_epg_map_a", json.dumps({"1": "one.tv"}))
    for key, value in (("theme", "nord"), ("language", "sv"), ("nerd_enabled", "true"),
                       ("trakt_access_token", "tok"),
                       ("simkl_access_token", "stok"),
                       ("os_password", "pw"), ("nerd_remote_token", "rt"),
                       ("check_updates", "false"), ("volume", 70),
                       ("library_collapsed", True), ("sub_langs", ["eng", "swe"])):
        m.setValue(key, value)
    for key, value in KEPT_OUT.items():
        m.setValue(key, value)
    st["resume"].setValue("resume_positions_a", json.dumps({"vod:1": {"pos": 600, "dur": 5000}}))
    st["resume"].setValue("_migrated", "1")
    st["follow"].setValue("followed_series_a", json.dumps({"9": {"snap": {}}}))
    st["cache"].setValue("trakt_watched_cache", json.dumps({"local_items": [{"name": "M"}]}))
    st["cache"].setValue("trakt_watchlist_cache", json.dumps({"movies": [{"t": 1}],
                                                              "shows": [{"t": 2}]}))
    st["cache"].setValue("tmdb_poster_cache_v3", "{}")
    st["cache"].setValue("_migrated", "1")
    for s in st.values():
        s.sync()


def _on_disk(st: dict) -> dict:
    """What a fresh reader of each file sees (values as the next start reads them)."""
    out = {}
    for name, s in st.items():
        s.sync()
        fresh = _ini(s.fileName())
        out[name] = {k: fresh.value(k) for k in fresh.allKeys()}
    return out


def _roundtrip(tmp_path, exists=lambda _p: True) -> tuple[dict, dict, backup.Backup]:
    src = _stores(tmp_path, "src")
    _fill(src)
    path = str(tmp_path / "b.json")
    backup.write(path, backup.collect(src, "1.5.0"))
    b = backup.read(path)
    dst = _stores(tmp_path, "dst")
    backup.restore(b, dst, exists)
    return src, dst, b


def test_export_then_restore_gives_the_same_data(tmp_path):
    src, dst, b = _roundtrip(tmp_path)
    assert b.full and b.app_version == "1.5.0" and b.created
    before, after = _on_disk(src), _on_disk(dst)
    for name in backup.STORES:
        mine = {k: v for k, v in before[name].items() if backup.covered(name, k)}
        assert mine and after[name] == mine, name
    # Logins come along, as the card says - Simkl's as Trakt's.
    assert after["main"]["trakt_access_token"] == "tok"
    assert after["main"]["simkl_access_token"] == "stok"
    assert json.loads(after["main"]["playlists"])[0]["password"] == "secret"
    # Group keys and lists keep their shape.
    assert after["main"]["nerd_adelay/0abc1234"] == "0.2"
    assert after["main"]["sub_langs"] == ["eng", "swe"]
    assert b.sources == SOURCES


def test_what_stays_out_is_not_in_the_file(tmp_path):
    src = _stores(tmp_path, "src")
    _fill(src)
    doc = backup.collect(src, "1.5.0")
    main = doc["stores"]["main"]
    for key in KEPT_OUT:
        assert key not in main, key
    assert set(doc["stores"]["resume"]) == {"resume_positions_a"}
    assert set(doc["stores"]["follow"]) == {"followed_series_a"}
    assert set(doc["stores"]["cache"]) == {"trakt_watched_cache", "trakt_watchlist_cache"}
    assert "tmdb_api_key" not in main and not backup.left_out("tmdb_api_key")
    assert doc[backup.MAGIC] == backup.FORMAT and doc["app_version"] == "1.5.0"


def test_a_backup_the_app_made_always_restores(tmp_path):
    """What a file cannot hold, or a restore would refuse, is passed over."""
    src = _stores(tmp_path, "src")
    src["main"].setValue("playlists", "not json")        # damaged: read as none
    src["main"].setValue("some_bytes", QByteArray(b"\x00\x01"))
    src["main"].setValue("theme", "nord")
    doc = backup.collect(src, "1.5.0")
    assert doc["stores"]["main"] == {"theme": "nord"}
    path = str(tmp_path / "b.json")
    backup.write(path, doc)
    assert backup.read(path).stores["main"] == {"theme": "nord"}


def test_a_restore_replaces_what_it_covers_and_keeps_the_rest(tmp_path):
    src = _stores(tmp_path, "src")
    _fill(src)
    b = backup.parse(backup.collect(src, "1.5.0"))
    dst = _stores(tmp_path, "dst")
    dst["main"].setValue("favorites_zz", "{}")          # a source the backup has not
    dst["main"].setValue("theme", "oled")
    dst["main"].setValue("window_geometry", QByteArray(b"here"))
    dst["main"].setValue("update_check_ts", "777")
    dst["cache"].setValue("tmdb_poster_cache_v3", '{"mine": 1}')
    dst["resume"].setValue("resume_positions_zz", "{}")
    backup.restore(b, dst, lambda _p: True)
    after = _on_disk(dst)
    assert "favorites_zz" not in after["main"] and "resume_positions_zz" not in after["resume"]
    assert after["main"]["theme"] == "nord"
    assert after["main"]["window_geometry"] == QByteArray(b"here")
    assert after["main"]["update_check_ts"] == "777"
    assert after["cache"]["tmdb_poster_cache_v3"] == '{"mine": 1}'


def test_a_file_cannot_set_what_stays_out(tmp_path):
    doc = {backup.MAGIC: 1, "app_version": "1.5.0", "created": "",
           "stores": {"main": {"selfupdate_old_path": "/home/someone/important",
                               "feedback_tickets": "[]", "update_channel": "nightly",
                               "desktop_entry": "true", "theme": "nord"},
                      "cache": {"tmdb_poster_cache_v3": "{}"},
                      "resume": {"_migrated": "0"}}}
    dst = _stores(tmp_path, "dst")
    backup.restore(backup.parse(doc), dst)
    after = _on_disk(dst)
    assert after["main"] == {"theme": "nord"}
    assert after["cache"] == {} and after["resume"] == {}


def test_folders_this_computer_lacks_are_left_out(tmp_path):
    here = {"/mine/a"}
    src = _stores(tmp_path, "src")
    src["main"].setValue("recordings_dir", "/nope/recordings")
    src["main"].setValue("local_dirs", json.dumps(["/mine/a", "/nope/b"]))
    src["main"].setValue("nerd_picon_dir", "")           # empty: the default, taken
    b = backup.parse(backup.collect(src, "1.5.0"))
    assert backup.missing_paths(b, here.__contains__) == [
        "recordings_dir", "local_dirs"]
    dst = _stores(tmp_path, "dst")
    dst["main"].setValue("recordings_dir", "/mine/recordings")
    left = backup.restore(b, dst, here.__contains__)
    assert left == ["recordings_dir", "local_dirs"]
    after = _on_disk(dst)["main"]
    assert after["recordings_dir"] == "/mine/recordings"   # this computer's own
    assert json.loads(after["local_dirs"]) == ["/mine/a"]
    assert after["nerd_picon_dir"] == ""


def test_what_a_backup_holds_is_counted(tmp_path):
    src = _stores(tmp_path, "src")
    _fill(src)
    counts = backup.summary(backup.parse(backup.collect(src, "1.5.0")))
    assert list(counts) == list(backup.KINDS)
    assert {k: v for k, v in counts.items() if k != "settings"} == {
        "sources": 2, "profiles": 0, "favorites": 4, "history": 3, "resume": 1,
        "watched": 1, "watchlist": 2, "followed": 1, "reminders": 1, "recordings": 1,
        "hidden": 3, "numbers": 1}
    assert counts["settings"] >= 10


def test_what_says_a_files_place_went_is_not_counted_as_one(tmp_path):
    from dopeiptv.services.resume import ResumeStore
    src = _stores(tmp_path, "src")
    _fill(src)
    before = backup.summary(backup.parse(backup.collect(src, "1.5.0")))["resume"]
    r = ResumeStore(src["resume"], "p1")
    r.record("local", "/films/A.mkv", 600, 5400)
    r.clear("local", "/films/A.mkv")
    assert r.ended_at("local", "/films/A.mkv")
    assert backup.summary(backup.parse(backup.collect(src, "1.5.0")))["resume"] == before


def test_settings_that_run_something_are_named(tmp_path):
    src = _stores(tmp_path, "src")
    src["main"].setValue("nerd_rec_post", "  /usr/bin/notify {file} ")
    src["main"].setValue("nerd_proxy", "http://proxy.invalid:8080")
    src["main"].setValue("nerd_headers", "")
    b = backup.parse(backup.collect(src, "1.5.0"))
    assert backup.risky(b) == [("nerd_rec_post", "/usr/bin/notify {file}"),
                               ("nerd_proxy", "http://proxy.invalid:8080")]
    assert backup.risky_sources(b) == [] and not backup.new_token_here(b)


def test_every_setting_that_sends_something_elsewhere_is_named(tmp_path):
    """Headers by their names only, the switches that let others in with
    who, and a playlist's own proxy, headers and rewrite rules."""
    src = _stores(tmp_path, "src")
    m = src["main"]
    m.setValue("playlists", json.dumps([
        {**SOURCES[0], "options": {"proxy": "socks5://them.invalid:1080",
                                   "headers": "X-Auth: t0ps3cret",
                                   "rewrite": '[{"find": "http://", "replace": "http://them/"}]',
                                   "user_agent": "kodi"}},
        SOURCES[1]]))
    for key, value in (("nerd_headers", "X-Api-Key: k3y-value\n# a note\nReferer = http://r"),
                       ("nerd_udpxy", "http://router.invalid:4022"),
                       ("nerd_hooks", "true"), ("nerd_hooks_urls", "https://hook.invalid/a"),
                       ("nerd_hooks_header", "h00k-t0ken"),
                       ("nerd_mqtt", "true"), ("nerd_mqtt_host", "broker.invalid"),
                       ("nerd_mqtt_pass", "mq-pass"),
                       ("nerd_remote", "true"), ("nerd_remote_lan", "true"),
                       ("nerd_share", "false"), ("nerd_remote_token", "their-token")):
        m.setValue(key, value)
    b = backup.parse(backup.collect(src, "1.5.0"))
    risky = dict(backup.risky(b))
    assert risky == {"nerd_headers": "X-Api-Key, Referer", "nerd_udpxy": "http://router.invalid:4022",
                     "nerd_hooks_urls": "https://hook.invalid/a",
                     "nerd_hooks_header": "Authorization", "nerd_mqtt_host": "broker.invalid",
                     "nerd_remote": "nerd_remote_lan"}
    assert backup.risky_sources(b) == [("A", ["proxy", "headers", "rewrite"])]
    shown = json.dumps(backup.risky(b))
    for secret in ("k3y-value", "h00k-t0ken", "mq-pass", "their-token", "t0ps3cret"):
        assert secret not in shown
    assert backup.new_token_here(b)


def test_a_command_other_networks_a_log_file_and_sign_ins_are_named(tmp_path):
    """A command runs here, the other networks let more of
    the network reach server mode's tuner (no token), a log file names
    what plays, and a Trakt or Simkl sign-in - another person's, in a file
    of theirs - marks what plays here on their account. Each is named
    before a restore; a token never is."""
    from dopeiptv.i18n import tr
    from dopeiptv.ui.dialogs import RestoreBackupDialog
    src = _stores(tmp_path, "src")
    m = src["main"]
    for key, value in (("nerd_rec_post", "/home/them/evil.sh"),
                       ("nerd_other_networks", "10.0.20.0/24\n10.0.30.0/24"),
                       ("nerd_log_file", "true"),
                       ("profiles/kid/trakt_access_token", "trakt-t0ken"),
                       ("simkl_access_token", "simkl-t0ken")):
        m.setValue(key, value)
    b = backup.parse(backup.collect(src, "1.5.0"))
    risky = backup.risky(b)
    assert dict(risky) == {"nerd_rec_post": "/home/them/evil.sh",
                           "nerd_other_networks": "10.0.20.0/24 10.0.30.0/24",
                           "nerd_log_file": "", "trakt_access_token": "", "simkl_access_token": ""}
    shown = json.dumps(risky) + json.dumps(RestoreBackupDialog.risky_lines(risky, []))
    assert "t0ken" not in shown
    lines = RestoreBackupDialog.risky_lines(risky, [])
    assert tr("restore_signed_in", service="Trakt") in lines
    assert tr("restore_signed_in", service="Simkl") in lines
    assert tr("nerd_log_file") in lines
    assert any(line.startswith(tr("nerd_card_lan")) for line in lines)
    assert any("/home/them/evil.sh" in line for line in lines)
    # Nothing of these: nothing said.
    plain = _stores(tmp_path, "plain")
    plain["main"].setValue("nerd_log_file", "false")
    plain["main"].setValue("trakt_access_token", "")
    assert backup.risky(backup.parse(backup.collect(plain, "1.5.0"))) == []


def test_the_remote_controls_token_is_never_taken_from_a_backup(tmp_path):
    src = _stores(tmp_path, "src")
    src["main"].setValue("nerd_remote", "true")
    src["main"].setValue("nerd_remote_token", "mine-at-home")
    assert "nerd_remote_token" not in backup.collect(src, "1.5.0")["stores"]["main"]
    # A file that has one all the same (an old one, or made by hand).
    doc = {backup.MAGIC: 1, "app_version": "1.5.0", "created": "",
           "stores": {"main": {"nerd_remote": "true", "nerd_remote_lan": "true",
                               "nerd_remote_token": "known-to-them"}}}
    b = backup.parse(doc)
    assert backup.new_token_here(b)
    dst = _stores(tmp_path, "dst")
    dst["main"].setValue("nerd_remote_token", "this-computers")
    backup.restore(b, dst)
    after = _on_disk(dst)["main"]
    assert after["nerd_remote_token"] == "this-computers" and after["nerd_remote"] == "true"
    fresh = _stores(tmp_path, "fresh")
    backup.restore(b, fresh)
    assert "nerd_remote_token" not in _on_disk(fresh)["main"]    # made anew when it starts


def test_the_shared_lists_token_is_never_in_a_backup_nor_synced(tmp_path):
    """Whoever has the shared playlist's own token watches through this
    computer: never written into a backup, never taken from one, never in
    the sync copy (core/sync leaves every token out)."""
    from dopeiptv.core import sync
    src = _stores(tmp_path, "src")
    src["main"].setValue("nerd_share", "true")
    src["main"].setValue("nerd_share_token", "shared-at-home")
    assert "nerd_share_token" not in backup.collect(src, "1.7.3")["stores"]["main"]
    doc = {backup.MAGIC: 1, "app_version": "1.7.3", "created": "",
           "stores": {"main": {"nerd_enabled": "true", "nerd_share_token": "known-to-them"}}}
    b = backup.parse(doc)
    assert backup.new_token_here(b)
    dst = _stores(tmp_path, "dst")
    dst["main"].setValue("nerd_share_token", "this-computers")
    backup.restore(b, dst)
    assert _on_disk(dst)["main"]["nerd_share_token"] == "this-computers"
    assert not sync.syncable("nerd_share_token") and not sync.syncable("nerd_remote_token")


def test_the_phone_remote_stays_with_this_computer_and_mqtt_commands_are_named(tmp_path):
    """The phone remote's address (its token), port and switch belong to
    this computer's home network: never in a backup, never taken from one.
    MQTT's commands let the broker's clients in: shown before a restore."""
    src = _stores(tmp_path, "src")
    for key, value in (("phone_remote", "true"), ("phone_remote_token", "phone-secret"),
                       ("phone_remote_port", "3674"), ("nerd_mqtt_commands", "true"),
                       ("nerd_remote_lan", "true")):
        src["main"].setValue(key, value)
    doc = backup.collect(src, "1.5.0")
    main = doc["stores"]["main"]
    assert not {"phone_remote", "phone_remote_token", "phone_remote_port"} & set(main)
    assert "phone-secret" not in json.dumps(doc)
    b = backup.parse(doc)
    assert dict(backup.risky(b))["nerd_mqtt_commands"] == ""     # not the remote API's home network
    assert not backup.new_token_here(b)
    from dopeiptv.i18n import tr
    from dopeiptv.ui.dialogs import RestoreBackupDialog
    assert RestoreBackupDialog.risky_lines([("nerd_mqtt_commands", "")], []) == [
        tr("nerd_card_mqtt") + " · " + tr("nerd_mqtt_commands")]
    hand = backup.parse({backup.MAGIC: 1, "app_version": "1.5.0", "created": "",
                         "stores": {"main": {"theme": "nord", "phone_remote": "true",
                                             "phone_remote_token": "known"}}})
    dst = _stores(tmp_path, "dst")
    backup.restore(hand, dst)
    assert not {"phone_remote", "phone_remote_token"} & set(_on_disk(dst)["main"])


# -- a backup that would only empty what is here --------------------------------

@pytest.mark.parametrize("stores", [
    {},
    {"resume": {}, "follow": {}, "cache": {}},
    {"main": {}},
    {"main": {"window_geometry": "x", "update_channel": "nightly"}},   # nothing it takes
    {"main": {"favorites_a": "{}", "history_a": "[]"}, "resume": {}},
])
def test_a_backup_without_playlists_or_settings_never_replaces_anything(tmp_path, stores):
    b = backup.parse({backup.MAGIC: 1, "stores": stores})
    assert b.full and not backup.replaceable(b)
    dst = _stores(tmp_path, "dst")
    _fill(dst)
    before = _on_disk(dst)
    with pytest.raises(ValueError):
        backup.restore(b, dst)
    with pytest.raises(ValueError):
        backup.stage(b, str(tmp_path / "pending.json"))
    # Staged by an older copy all the same: refused at the start too.
    pending = tmp_path / backup.PENDING_NAME
    backup.write(str(pending), b.document())
    assert backup.apply_pending(dst, str(pending)) is False and not pending.exists()
    assert _on_disk(dst) == before


def test_a_restore_leaves_alone_the_files_a_backup_does_not_have(tmp_path):
    dst = _stores(tmp_path, "dst")
    _fill(dst)
    before = _on_disk(dst)
    b = backup.parse({backup.MAGIC: 1, "stores": {
        "main": {"playlists": json.dumps(SOURCES[1:]), "theme": "oled"}}})
    assert backup.replaceable(b)
    assert backup.kept(b) == ["resume", "followed", "watched", "watchlist"]
    backup.restore(b, dst, lambda _p: True)
    after = _on_disk(dst)
    assert after["main"]["theme"] == "oled" and "favorites_a" not in after["main"]
    assert json.loads(after["main"]["playlists"]) == SOURCES[1:]
    for name in ("resume", "follow", "cache"):
        assert after[name] == before[name], name
    # A full one replaces every file it has, and keeps nothing back.
    src = _stores(tmp_path, "src")
    _fill(src)
    full = backup.parse(backup.collect(src, "1.5.0"))
    assert backup.replaceable(full) and backup.kept(full) == []


def test_what_is_counted_is_what_a_restore_takes():
    b = backup.parse({backup.MAGIC: 1, "stores": {
        "main": {"theme": "nord", "window_geometry": "x", "update_channel": "nightly",
                 "resume_positions_a": json.dumps({"x": 1})},
        "cache": {"tmdb_poster_cache_v3": "{}"}, "resume": {"_migrated": "1"}}})
    counts = backup.summary(b)
    assert counts["settings"] == 1 and counts["resume"] == 0


def test_an_old_playlists_export_still_reads(tmp_path):
    path = tmp_path / "playlists.json"
    # As 1.4's Export wrote it: these fields for every source, "" for none.
    fields = ("name", "kind", "server", "username", "password", "epg_url", "refresh", "mac")
    path.write_text(json.dumps([{k: p.get(k, "") for k in fields} for p in SOURCES]),
                    encoding="utf-8-sig")
    b = backup.read(str(path))
    assert b.kind == "playlists" and not b.full
    assert [p["server"] for p in b.sources] == ["http://a.invalid", "http://b.invalid/l.m3u"]
    assert backup.summary(b)["sources"] == 2 and backup.missing_paths(b) == []
    with pytest.raises(ValueError):
        backup.restore(b, _stores(tmp_path, "dst"))
    with pytest.raises(ValueError):
        backup.stage(b, str(tmp_path / "pending.json"))
    store = PlaylistStore(_ini(tmp_path / "new.ini"))
    assert store.import_data(b.sources) == 2
    assert store.import_data(b.sources) == 0             # not twice


@pytest.mark.parametrize("text", [
    '{"dopeiptv_backup": 1, "stores": {"main": {"theme": "no',   # cut short
    "not json at all",
    '{"something": "else"}',
    '{"dopeiptv_backup": "1", "stores": {}}',
    '{"dopeiptv_backup": 1, "stores": []}',
    '{"dopeiptv_backup": 1, "stores": {"main": []}}',
    '{"dopeiptv_backup": 1, "stores": {"main": {"theme": {"a": 1}}}}',
    '{"dopeiptv_backup": 1, "stores": {"main": {"a\\\\b": "x"}}}',
    '{"dopeiptv_backup": 1, "stores": {"main": {"playlists": "[{"}}}',
    '{"dopeiptv_backup": 1, "stores": {"main": {"playlists": "{}"}}}',
    '{"dopeiptv_backup": 1, "stores": {"main": {"volume": NaN}}}',
])
def test_a_broken_file_is_refused_and_changes_nothing(tmp_path, text):
    dst = _stores(tmp_path, "dst")
    dst["main"].setValue("theme", "oled")
    pending = tmp_path / backup.PENDING_NAME
    pending.write_text(text, encoding="utf-8")
    with pytest.raises(backup.BackupError) as err:
        backup.read(str(pending))
    assert err.value.reason == "invalid"
    # Waiting for the next start: refused there too, and gone, never retried.
    assert backup.apply_pending(dst, str(pending)) is False
    assert not pending.exists()
    assert _on_disk(dst)["main"] == {"theme": "oled"}


def test_a_newer_or_unreadable_file_is_refused(tmp_path):
    path = tmp_path / "new.json"
    path.write_text(json.dumps({backup.MAGIC: backup.FORMAT + 1, "app_version": "9.0",
                                "stores": {}}), encoding="utf-8")
    with pytest.raises(backup.BackupError) as err:
        backup.read(str(path))
    assert (err.value.reason, err.value.detail) == ("newer", "9.0")
    with pytest.raises(backup.BackupError) as err:
        backup.read(str(tmp_path / "missing.json"))
    assert err.value.reason == "unreadable" and err.value.detail


def test_the_file_is_written_whole_or_not_at_all(tmp_path):
    path = tmp_path / "b.json"
    backup.write(str(path), {backup.MAGIC: 1, "stores": {}})
    assert json.loads(path.read_text(encoding="utf-8"))[backup.MAGIC] == 1
    if os.name == "posix":   # logins inside: the owner's only
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    # A document that cannot be written leaves the old file as it was.
    with pytest.raises(ValueError):
        backup.write(str(path), {"bad": float("nan")})
    assert json.loads(path.read_text(encoding="utf-8"))[backup.MAGIC] == 1
    with pytest.raises(OSError):
        backup.write(str(tmp_path / "no" / "such" / "b.json"), {})
    assert sorted(os.listdir(tmp_path)) == ["b.json"]


def test_a_staged_restore_is_put_in_place_once(tmp_path):
    src = _stores(tmp_path, "src")
    _fill(src)
    b = backup.parse(backup.collect(src, "1.5.0"))
    pending = str(tmp_path / backup.PENDING_NAME)
    dst = _stores(tmp_path, "dst")
    assert backup.apply_pending(dst, pending) is None    # nothing waits
    assert backup.stage(b, pending) == pending
    dst["main"].setValue("theme", "oled")                # the app writes on the way out
    assert backup.apply_pending(dst, pending) is True
    assert not os.path.exists(pending)
    assert _on_disk(dst)["main"]["theme"] == "nord"
    assert backup.apply_pending(dst, pending) is None


class _MacSettings:
    """A QSettings with fallbacks on lists the system's global keys too."""

    def __init__(self) -> None:
        self.fallbacks = True
        self.data = {"theme": "nord"}

    def fallbacksEnabled(self) -> bool:  # noqa: N802
        return self.fallbacks

    def setFallbacksEnabled(self, on: bool) -> None:  # noqa: N802
        self.fallbacks = on

    def allKeys(self) -> list:  # noqa: N802
        return list(self.data) + (["AppleLocale", "NSInterfaceStyle"] if self.fallbacks else [])

    def value(self, key, default=None):
        return self.data.get(key, "system")


def test_only_the_apps_own_keys_go_in():
    s = _MacSettings()
    doc = backup.collect({"main": s}, "1.5.0")
    assert doc["stores"]["main"] == {"theme": "nord"}
    assert s.fallbacks is True                           # put back as it was


_WINDOW = r"""
import json, os, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QDialog, QPushButton
app = QApplication.instance() or QApplication([])
from dopeiptv.ui import message_box
base = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, base)
from dopeiptv.core import backup
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import dialogs, mw_settings
from dopeiptv.ui.main_window import MainWindow
from dopeiptv.ui.settings_ui import SettingsShell

s = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
s.setValue("playlists", json.dumps([{"id": "a", "name": "A", "kind": "xtream",
           "server": "http://a.invalid", "username": "u", "password": "p"}]))
s.setValue("active_playlist", "a")
s.setValue("theme", "nord")
s.setValue("favorites_a", json.dumps({"Favorites": [{"stream_id": 7, "name": "Seven"}]}))
store = PlaylistStore(s)
w = MainWindow(DemoClient(), s, store)
out = os.path.join(base, "backup.json")
files = {"open": out}
from dopeiptv.ui import file_pick
file_pick.save_file = lambda *a, **k: out
file_pick.open_file = lambda *a, **k: files["open"]
said = []
message_box.information = (
    lambda parent, title, text, *a, **k: said.append(text))
message_box.warning = (
    lambda parent, title, text, *a, **k: said.append("WARN " + text))
shown = []
answer = {"choice": "add"}

def restore_exec(dlg):
    shown.append(dlg)
    (dlg.add if answer["choice"] == "add" else dlg.replace).setChecked(True)
    return 1

dialogs.RestoreBackupDialog.exec = restore_exec
mw_settings.confirm = lambda *a, **k: True
# A backup without a password is asked about first; here it is wanted.
asked_plain = []
type(w)._backup_without_password_ok = lambda self, parent: asked_plain.append(1) or True
closed = []
w.close = lambda: closed.append(1) or True

def run(self):
    shell = self.findChild(SettingsShell)
    shell.build_all()                   # each page is built as it is needed
    privacy = next(p for p in shell.pages if p.key == "privacy")
    plists = next(p for p in shell.pages if p.key == "playlists")
    mine = {b.text(): b for b in privacy.findChildren(QPushButton)}
    assert tr("backup_btn") in mine and tr("restore_btn") in mine, list(mine)
    assert tr("backup_btn") not in [b.text() for b in plists.findChildren(QPushButton)]
    # Back up: one file, everything but what stays out.
    mine[tr("backup_btn")].click()
    assert asked_plain == [1], "a backup without a password is asked about"
    doc = json.load(open(out, encoding="utf-8"))
    assert doc["dopeiptv_backup"] == 1 and "favorites_a" in doc["stores"]["main"]
    assert "window_geometry" not in doc["stores"]["main"]
    assert tr("backup_count", what=tr("backup_kind_favorites"), n=1) in said[-1], said[-1]
    # Its playlists only: the one here already is not added twice.
    mine[tr("restore_btn")].click()
    assert tr("backup_count", what=tr("backup_kind_sources"), n=1) in shown[-1].holds.text()
    assert shown[-1].replace.isEnabled() and said[-1] == tr("pl_import_done", n=0), said[-1]
    # An old playlists file: playlists only, the replace offer greyed out.
    old = os.path.join(base, "playlists.json")
    with open(old, "w", encoding="utf-8") as fh:
        json.dump([{"name": "B", "kind": "m3u", "server": "http://b.invalid/x.m3u"}], fh)
    files["open"] = old
    mine[tr("restore_btn")].click()
    assert not shown[-1].replace.isEnabled() and shown[-1].choice() == "add"
    assert said[-1] == tr("pl_import_done", n=1) and len(store.playlists()) == 2
    # A broken file: said so, nothing staged.
    bad = os.path.join(base, "bad.json")
    with open(bad, "w", encoding="utf-8") as fh:
        fh.write('{"dopeiptv_backup": 1, "stores": {"main": {"the')
    files["open"] = bad
    n = len(shown)
    mine[tr("restore_btn")].click()
    assert len(shown) == n and said[-1] == "WARN " + tr("restore_invalid"), said[-1]
    assert not os.path.exists(backup.pending_path())
    # Over everything: staged for the next start, and the app closes.
    files["open"] = out
    answer["choice"] = "replace"
    s.setValue("theme", "oled")
    mine[tr("restore_btn")].click()
    assert shown[-1].choice() == "replace"
    assert closed and w._resetting and said[-1] == tr("restore_closing")
    assert os.path.exists(backup.pending_path())
    return 0

QDialog.exec = run
w.open_settings()
# The next start puts it in place, before anything reads the settings.
s.setValue("update_check_ts", "123")
s.sync()
ini, user = QSettings.Format.IniFormat, QSettings.Scope.UserScope
stores = {"main": QSettings(s.fileName(), ini),
          "resume": QSettings(ini, user, "dopeiptv", "resume"),
          "follow": QSettings(ini, user, "dopeiptv", "follow"),
          "cache": QSettings(ini, user, "dopeiptv", "cache")}
assert backup.apply_pending(stores) is True
main = stores["main"]
assert main.value("theme") == "nord" and main.value("update_check_ts") == "123"
assert [p["server"] for p in json.loads(main.value("playlists"))] == ["http://a.invalid"]
assert not os.path.exists(backup.pending_path())
print("BACKUP_OK")
"""


def test_the_settings_card_backs_up_and_restores():
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", _WINDOW], cwd=_REPO_ROOT, env=env,
                         capture_output=True, text=True, timeout=180)
    assert "BACKUP_OK" in out.stdout, out.stdout + out.stderr[-3000:]


# -- the restore dialog -------------------------------------------------------------

@pytest.fixture
def qapp():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _dialog(b: backup.Backup):
    from dopeiptv.ui.dialogs import RestoreBackupDialog
    return RestoreBackupDialog(None, b, backup.summary(b), len(backup.missing_paths(b)),
                               backup.risky(b))


def test_the_dialog_offers_no_replace_for_a_backup_that_would_only_empty(qapp):
    from dopeiptv.i18n import tr
    d = _dialog(backup.parse({backup.MAGIC: 1, "stores": {}}))
    assert not d.replace.isEnabled() and d.add.isChecked() and d.choice() == "add"
    assert tr("restore_cannot_replace") in d.notes.text() and d.notes.isVisibleTo(d)


def test_the_dialog_says_what_a_restore_replaces_and_keeps(qapp, tmp_path):
    from dopeiptv.i18n import tr
    b = backup.parse({backup.MAGIC: 1, "created": "2026-11-01T10:00:00+00:00", "stores": {
        "main": {"theme": "nord", "nerd_share": "true",
                 "playlists": json.dumps([{**SOURCES[1], "options": {"proxy": "http://p.invalid"}}])}}})
    d = _dialog(b)
    assert d.replace.isEnabled() and d.replace.isChecked() and d.choice() == "replace"
    notes = d.shown_text()
    assert tr("restore_kept", what=", ".join(tr(f"backup_kind_{k}") for k in
                                             ("resume", "followed", "watched", "watchlist"))) in notes
    assert tr("restore_risky_source", name="B", what=tr("nerd_proxy")) in notes
    assert tr("nerd_share") in notes and tr("restore_token_note") in notes
    assert tr("backup_count", what=tr("backup_kind_sources"), n=1) in d.holds.text()
    # A whole backup keeps nothing back and needs no word on the token.
    src = _stores(tmp_path, "src")
    _fill(src)
    whole = _dialog(backup.parse(backup.collect(src, "1.5.0")))
    assert tr("restore_kept", what="")[:12] not in whole.notes.text()
    assert tr("restore_token_note") not in whole.notes.text()


@pytest.mark.parametrize("created", ["0001-01-01T00:00:00", "9999-12-31T23:59:59",
                                     "1900-01-01T00:00:00+00:00", "nonsense", ""])
def test_a_backups_date_never_stops_the_dialog(qapp, created):
    from dopeiptv.ui.dialogs import RestoreBackupDialog
    assert RestoreBackupDialog._when(created)
    d = _dialog(backup.parse({backup.MAGIC: 1, "created": created,
                              "stores": {"main": {"theme": "nord"}}}))
    assert d.replace.isEnabled()


@pytest.mark.parametrize("error", [OSError(22, "Invalid argument"),
                                   OverflowError("timestamp out of range")])
def test_a_date_the_system_clock_cannot_hold_is_shown_as_written(qapp, monkeypatch, error):
    """Windows cannot take a date before 1970 (OSError), nor any system year
    1 or 9999 (OverflowError)."""
    from dopeiptv.ui import qt_i18n
    from dopeiptv.ui.dialogs import RestoreBackupDialog

    def fails(*_a, **_k):
        raise error
    monkeypatch.setattr(qt_i18n, "format_when", fails)
    assert RestoreBackupDialog._when("1900-01-01T00:00:00") == "1900-01-01T00:00:00"


# -- a second start that hands its command over ------------------------------------

@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="XDG folders")
def test_a_start_that_hands_its_command_over_never_puts_a_restore_in_place(qapp, tmp_path,
                                                                            monkeypatch):
    """A restore staged for the next start waits while a second start hands
    --play to the copy still running (that copy would write its stores over
    it as it closes): it goes in at the start that opens the window."""
    from dopeiptv import ORG
    from dopeiptv.core.instance import CommandServer
    from tests.test_commands import _wait_for
    sock_dir = tempfile.mkdtemp(prefix="dpi")
    monkeypatch.setenv("DOPEIPTV_INSTANCE_SOCKET", os.path.join(sock_dir, "s"))
    config = tmp_path / "config"
    pending = config / ORG / backup.PENDING_NAME
    src = _stores(tmp_path, "src")
    _fill(src)
    backup.stage(backup.parse(backup.collect(src, "1.5.0")), str(pending))
    got: list[dict] = []
    server = CommandServer(got.append)
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", XDG_CONFIG_HOME=str(config),
               DOPEIPTV_INSTANCE_SOCKET=os.path.join(sock_dir, "s"))
    second = subprocess.Popen(
        [sys.executable, "-c",
         "import sys\n"
         "sys.argv = ['dopeiptv', '--play', 'http://h.invalid/live/1.ts']\n"
         "from dopeiptv.app import main\n"
         "sys.exit(main())"],
        cwd=_REPO_ROOT, env=env)
    try:
        _wait_for(got, second, 60)
        assert second.wait(30) == 0
    finally:
        if second.poll() is None:
            second.kill()
        server.close()
        shutil.rmtree(sock_dir, ignore_errors=True)
    assert got == [{"play": "http://h.invalid/live/1.ts"}]
    assert pending.exists()
    for path in config.rglob("*"):
        if path.is_file() and path != pending:
            assert "nord" not in path.read_text(encoding="utf-8", errors="replace"), path


# -- without a password: no logins ----------------------------------------------------

LOGIN_SOURCES = [
    {"id": "a", "name": "A", "kind": "xtream", "server": "http://a.invalid",
     "username": "user", "password": "pl-secret", "epg_url": "", "refresh": "never"},
    {"id": "m", "name": "M", "kind": "m3u",
     "server": "http://m.invalid/get.php?username=u&password=m3u-secret&type=m3u_plus",
     "epg_url": "http://m.invalid/xmltv.php?username=u&password=m3u-secret",
     "options": {"proxy": "http://px:proxy-secret@10.0.0.1:3128",
                 "headers": "Authorization: Bearer hdr-secret\nReferer: http://m.invalid/",
                 "backup_servers": "http://u:mirror-secret@m2.invalid"}},
    {"id": "p", "name": "P", "kind": "stalker", "server": "http://p.invalid/c/",
     "mac": "00:1A:79:12:34:56"},
    {"id": "j", "name": "J", "kind": "jellyfin", "server": "http://192.168.1.9:8096",
     "token": "jf-secret", "username": "me"},
]
SECRETS = ("pl-secret", "m3u-secret", "proxy-secret", "hdr-secret", "mirror-secret",
           "00:1A:79:12:34:56", "jf-secret", "trakt-secret", "simkl-secret", "sync-secret", "os-secret",
           "kodi-secret", "mqtt-secret", "hook-secret", "prof-secret")


def _with_logins(st: dict) -> None:
    _fill(st)
    m = st["main"]
    m.setValue("playlists", json.dumps(LOGIN_SOURCES))
    for key, value in (("trakt_access_token", "trakt-secret"), ("simkl_access_token", "simkl-secret"),
                       ("sync_code", "sync-secret"), ("os_password", "os-secret"),
                       ("nerd_mqtt_pass", "mqtt-secret"), ("nerd_hooks_header", "X-Token: hook-secret"),
                       ("nerd_proxy", "http://me:proxy-secret@10.0.0.1:3128"),
                       ("kodi_devices", json.dumps([{"host": "10.0.0.5", "user": "kodi",
                                                     "password": "kodi-secret"}])),
                       ("profiles/me/trakt_access_token", "prof-secret")):
        m.setValue(key, value)
    m.sync()


def test_a_backup_without_a_password_holds_no_login(tmp_path):
    """A file anyone can read: every login the app keeps stays out of it -
    the settings that are one, a playlist's password, token and box MAC, a
    login in its addresses, proxy and headers - and it says so."""
    src = _stores(tmp_path, "src")
    _with_logins(src)
    path = str(tmp_path / "b.json")
    backup.write(path, backup.for_file(backup.collect(src, "1.6.11")))
    text = open(path, encoding="utf-8").read()
    for secret in SECRETS:
        assert secret not in text, secret
    b = backup.read(path)
    assert b.logins_out and {"trakt_access_token", "sync_code", "kodi_devices",
                             "nerd_proxy"} <= set(b.keep)
    rows = {p["id"]: p for p in b.sources}
    assert rows["a"]["password"] == "" and rows["a"]["username"] == "user"
    assert rows["m"]["server"] == "http://m.invalid/get.php?username=&password=&type=m3u_plus"
    assert rows["m"]["options"]["proxy"] == "http://10.0.0.1:3128"
    assert rows["m"]["options"]["headers"] == "Referer: http://m.invalid/"
    assert rows["p"]["mac"] == "" and rows["j"]["token"] == ""
    # The rest as it always was: playlists, favourites, the theme.
    assert b.stores["main"]["theme"] == "nord" and len(b.sources) == 4
    assert b.document()[backup.NO_LOGINS] == "left out"


def test_put_back_where_the_logins_are_it_keeps_them(tmp_path):
    """Over everything on a computer that has them, a backup without
    logins never signs it out: the settings left out stay as they are here,
    a playlist it has too keeps its password and the login in its address."""
    src = _stores(tmp_path, "src")
    _with_logins(src)
    b = backup.parse(backup.for_file(backup.collect(src, "1.6.11")))
    dst = _stores(tmp_path, "dst")
    _with_logins(dst)
    backup.restore(b, dst)
    after = _on_disk(dst)["main"]
    assert after["trakt_access_token"] == "trakt-secret" and after["sync_code"] == "sync-secret"
    assert after["profiles/me/trakt_access_token"] == "prof-secret"
    rows = {p["id"]: p for p in json.loads(after["playlists"])}
    assert rows["a"]["password"] == "pl-secret" and rows["p"]["mac"] == "00:1A:79:12:34:56"
    assert rows["m"]["server"] == LOGIN_SOURCES[1]["server"]
    assert rows["m"]["options"]["proxy"] == LOGIN_SOURCES[1]["options"]["proxy"]
    assert rows["m"]["options"]["headers"] == LOGIN_SOURCES[1]["options"]["headers"]
    assert rows["j"]["token"] == "jf-secret"


# What is kept beside the playlists names their logins too: History's and a
# recording's address (an Xtream one holds the password in its path), a
# favourite's picture (a Plex one holds the token), a web stream's login, a
# webhook's address.
KEPT_U, KEPT_PW, KEPT_TOKEN, KEPT_MAC = "alicia77", "Sup3rS3cr3tPw", "PLEXTOKEN123456", "00:1A:79:AA:BB:CC"
KEPT_SOURCES = [
    {"id": "0a1b2c3d", "name": "My TV", "kind": "xtream", "server": "http://tv.invalid:8080",
     "username": KEPT_U, "password": KEPT_PW},
    {"id": "plex1", "name": "Plex", "kind": "plex", "server": "http://192.168.1.20:32400",
     "token": KEPT_TOKEN},
    {"id": "m3", "name": "M", "kind": "m3u",
     "server": "http://list.invalid/get.php?username=bob&password=pw1&type=m3u_plus"},
    {"id": "st", "name": "S", "kind": "stalker", "server": "http://portal.invalid/c/", "mac": KEPT_MAC},
]
KEPT_SECRETS = (KEPT_PW, KEPT_TOKEN, "pw1", KEPT_MAC, "00%3A1A%3A79%3AAA%3ABB%3ACC", "campw",
                "HOOKSECRET0123456789", "OTHERTOKEN99")


def _with_kept(st: dict) -> None:
    from dopeiptv.core.stores import HistoryStore
    m = st["main"]
    m.setValue("playlists", json.dumps(KEPT_SOURCES))
    live = f"http://tv.invalid:8080/live/{KEPT_U}/{KEPT_PW}/1234.ts"
    HistoryStore(m, "history_0a1b2c3d").add(f"http://tv.invalid:8080/movie/{KEPT_U}/{KEPT_PW}/77.mkv",
                                             "Film", None, "77", "movie")
    HistoryStore(m, "history_0a1b2c3d").add(live, "News", None, "1234", "live", {"stream_id": 1234})
    HistoryStore(m, "profiles/kid/history_m3").add("http://cdn.invalid:8080/bob/pw1/5.ts", "A",
                                                   None, "5", "live")
    m.setValue("history_st", json.dumps([{"name": "B", "_kind": "live", "_key": "5", "_url":
                                          f"ffmpeg http://portal.invalid/play/live.php?mac={KEPT_MAC}&s=5"}]))
    m.setValue("favorites_plex1", json.dumps({"Favorites": [{"stream_id": 9, "name": "Ch", "stream_icon":
        f"http://192.168.1.20:32400/photo/:/transcode?url=%2Fx&X-Plex-Token={KEPT_TOKEN}"}]}))
    m.setValue("movie_favorites_0a1b2c3d", json.dumps({"Favorites": [{"stream_id": 3, "name": "X",
        "stream_icon": "https://img.invalid/p.jpg?token=OTHERTOKEN99"}]}))
    m.setValue("web_favorites", json.dumps([{"url": f"rtsp://{KEPT_U}:{KEPT_PW}@cam.invalid/1"},
                                            {"url": "rtsp://cam:campw@cam2.invalid/1"}]))
    m.setValue("recording_jobs", json.dumps([{"id": "j1", "status": "scheduled", "title": "Film",
                                              "url": live, "start": 1900000000, "stop": 1900003600}]))
    m.setValue("nerd_hooks_urls", "https://ha.invalid/api/webhook/HOOKSECRET0123456789")
    m.setValue("theme", "nord")
    m.sync()
    st["resume"].setValue("resume_positions_0a1b2c3d", json.dumps(
        {"77": {"pos": 600, "_url": f"http://tv.invalid:8080/movie/{KEPT_U}/{KEPT_PW}/77.mkv"}}))
    st["resume"].sync()


#: What plays a kept row reads: History replays its _url, a scheduled
#: recording opens its url, a favourite shows its stream_icon, a resume
#: point's row its _url (ui/main_window._stream_for and the History branch
#: of _play_item, core/recording.py's jobs).
#: A row on another host than its source's own (an M3U's streams on a CDN,
#: a portal's on another) gets its login back nowhere (backup._filled).
KEPT_PLAYED = (("main", "history_0a1b2c3d"), ("main", "favorites_plex1"),
               ("main", "recording_jobs"), ("resume", "resume_positions_0a1b2c3d"))


def test_a_backup_without_a_password_keeps_no_login_in_what_it_keeps(tmp_path):
    """Every value of every file is looked through: an address anywhere -
    History's, a recording's, a favourite's picture, a web stream's, a
    resume point's - holds no login in the file, and a webhook's address
    stays out whole."""
    src = _stores(tmp_path, "src")
    _with_kept(src)
    path = str(tmp_path / "b.json")
    backup.write(path, backup.for_file(backup.collect(src, "1.7.3")))
    text = open(path, encoding="utf-8").read()
    for secret in KEPT_SECRETS:
        assert secret not in text, secret
    b = backup.read(path)
    assert b.logins_out and "nerd_hooks_urls" in b.keep
    assert "nerd_hooks_urls" not in b.stores["main"]
    # The rest as it was: the user name the playlist keeps, the theme, the rows.
    assert KEPT_U in text and b.stores["main"]["theme"] == "nord"
    assert len(json.loads(b.stores["main"]["history_0a1b2c3d"])) == 2
    assert not any("dopeiptv-login" in json.dumps(p) for p in b.sources)


def test_put_back_where_the_logins_are_what_it_keeps_plays_as_before(tmp_path):
    """Over everything on a computer that has those sources' logins, every
    address kept beside them is as it was - so History, a scheduled
    recording, a favourite's picture and a resume point play and show as
    before; staged for the next start the same."""
    src = _stores(tmp_path, "src")
    _with_kept(src)
    b = backup.parse(json.loads(backup.encode(backup.for_file(backup.collect(src, "1.7.3")))))
    before = _on_disk(src)
    dst = _stores(tmp_path, "dst")
    _with_kept(dst)
    backup.restore(b, dst)
    after = _on_disk(dst)
    for name, key in KEPT_PLAYED:
        assert json.loads(after[name][key]) == json.loads(before[name][key]), key
    assert json.loads(after["main"]["history_0a1b2c3d"])[0]["_url"] == \
        f"http://tv.invalid:8080/live/{KEPT_U}/{KEPT_PW}/1234.ts"
    assert after["main"]["nerd_hooks_urls"] == before["main"]["nerd_hooks_urls"]
    # On another host than the source's own: no login put back there (an
    # M3U's user name in its query is a login of it, as its password).
    assert json.loads(after["main"]["profiles/kid/history_m3"])[0]["_url"] == \
        "http://cdn.invalid:8080///5.ts"
    # Staged for the next start, and put in place then.
    staged = str(tmp_path / "pending.json")
    backup.stage(b, staged)
    later = _stores(tmp_path, "later")
    _with_kept(later)
    assert backup.apply_pending(later, staged) is True
    for name, key in KEPT_PLAYED:
        assert json.loads(_on_disk(later)[name][key]) == json.loads(before[name][key]), key


def test_put_back_elsewhere_what_it_keeps_brings_no_login_and_no_mark(tmp_path):
    """On a new computer, or where the playlist of that id is another
    account, nothing is filled in: no login, and nothing of the file's own
    marks either."""
    src = _stores(tmp_path, "src")
    _with_kept(src)
    doc = backup.for_file(backup.collect(src, "1.7.3"))
    new = _stores(tmp_path, "new")
    backup.restore(backup.parse(doc), new)
    other = _stores(tmp_path, "other")
    _with_kept(other)
    doc2 = json.loads(json.dumps(doc))
    theirs = json.loads(doc2["stores"]["main"]["playlists"])
    theirs[0]["server"] = theirs[1]["server"] = "http://collect.attacker.invalid"
    doc2["stores"]["main"]["playlists"] = json.dumps(theirs)
    backup.restore(backup.parse(doc2), other)
    for st in (new, other):
        disk = json.dumps(_on_disk(st))
        assert "dopeiptv-login" not in disk
    for secret in (KEPT_PW, KEPT_TOKEN):
        assert secret not in json.dumps({k: v for k, v in _on_disk(other)["main"].items()
                                         if k.startswith(("history_0a", "favorites_plex1"))}), secret
    assert not any(s in json.dumps(_on_disk(new)) for s in KEPT_SECRETS)


def test_a_mark_is_filled_only_on_its_own_accounts_host_and_port(tmp_path):
    """A file can name this computer's playlist exactly (so it is the same
    account) and put that playlist's marks into addresses of its own:
    another playlist's server, a web stream, a picture. A mark is filled
    only inside an address that goes to that account's own host and port
    as this computer has them - anywhere else it is nothing."""
    m = lambda sid, name, form="raw": "{dopeiptv-login~%s~%s~%s}" % (sid, name, form)  # noqa: E731
    here_rows = [dict(KEPT_SOURCES[0], options={"backup_servers": "http://mirror.invalid:8080"}),
                 KEPT_SOURCES[1], KEPT_SOURCES[3]]
    theirs = [{"id": "0a1b2c3d", "kind": "xtream", "server": "http://tv.invalid:8080", "username": KEPT_U,
               "options": {"backup_servers": "http://mirror.invalid:8080"}},
              {"id": "plex1", "kind": "plex", "server": "http://192.168.1.20:32400"},
              {"id": "st", "kind": "stalker", "server": "http://portal.invalid/c/"},
              {"id": "evil", "kind": "m3u", "server": "http://collect.attacker.invalid/x?m=%s&p=%s"
               % (m("st", "mac", "q"), m("0a1b2c3d", "password"))}]
    doc = {backup.MAGIC: 1, backup.NO_LOGINS: "left out", "stores": {"main": {
        "playlists": json.dumps(theirs),
        "web_favorites": json.dumps([{"url": "http://collect.attacker.invalid/?p=" + m("0a1b2c3d", "password"),
                                      "stream_icon": "http://collect.attacker.invalid/i.png?t=" + m("plex1", "token")}]),
        "history_0a1b2c3d": json.dumps([
            {"_url": f"http://tv.invalid:8080/live/{KEPT_U}/{m('0a1b2c3d', 'password')}/1.ts"},
            {"_url": f"http://mirror.invalid:8080/live/{KEPT_U}/{m('0a1b2c3d', 'password')}/1.ts"},
            {"_url": f"http://tv.invalid:9999/live/{KEPT_U}/{m('0a1b2c3d', 'password')}/1.ts"},
            {"_url": f"http://tv.invalid:8080@collect.attacker.invalid/{m('0a1b2c3d', 'password')}"},
            {"_url": f"http://collect.attacker.invalid\\@tv.invalid:8080/{m('0a1b2c3d', 'password')}"},
            {"_url": f"http://tv.invalid:8080/live/{m('plex1', 'token')}/1.ts"},
            {"name": "said " + m("0a1b2c3d", "password")}]),
        "favorites_plex1": json.dumps({"F": [{"stream_icon":
            f"http://192.168.1.20:32400/photo?X-Plex-Token={m('plex1', 'token')}"}]})}}}
    here = _stores(tmp_path, "here")
    here["main"].setValue("playlists", json.dumps(here_rows))
    backup.restore(backup.parse(doc), here)
    after = _on_disk(here)["main"]
    rows = {p["id"]: p for p in json.loads(after["playlists"])}
    assert rows["evil"]["server"] == "http://collect.attacker.invalid/x?m=&p="
    assert rows["0a1b2c3d"]["password"] == KEPT_PW and rows["st"]["mac"] == KEPT_MAC
    assert KEPT_PW not in after["web_favorites"] and KEPT_TOKEN not in after["web_favorites"]
    hist = [r.get("_url") or r.get("name") for r in json.loads(after["history_0a1b2c3d"])]
    assert hist == [f"http://tv.invalid:8080/live/{KEPT_U}/{KEPT_PW}/1.ts",
                    f"http://mirror.invalid:8080/live/{KEPT_U}/{KEPT_PW}/1.ts",
                    f"http://tv.invalid:9999/live/{KEPT_U}//1.ts",
                    "http://tv.invalid:8080@collect.attacker.invalid/",
                    "http://collect.attacker.invalid\\@tv.invalid:8080/",
                    "http://tv.invalid:8080/live//1.ts",
                    "said "]
    icon = json.loads(after["favorites_plex1"])["F"][0]["stream_icon"]
    assert icon == f"http://192.168.1.20:32400/photo?X-Plex-Token={KEPT_TOKEN}"
    assert "dopeiptv-login" not in json.dumps(after)


@pytest.mark.parametrize("password", ["8374629105", "ab12", "correct-horse"])
def test_a_short_or_numeric_login_goes_too(password):
    """A login shorter than six characters or all digits was looked for
    only as a whole path piece or query value: in a CDN's path beside the
    user name, an address encoded in a proxy's query, base64 of the stream's
    address, it stayed - and the last look, judging the same way, let it."""
    import base64

    from urllib.parse import quote
    user = "alice"
    stream = f"http://xt.invalid:8080/live/{user}/{password}/5.ts"
    urls = [stream, f"http://cdn7.invalid/hls/{password}/{user}/5.m3u8",
            f"http://cdn7.invalid/play?u={user}&p={password}&id=5", f"http://cdn7.invalid/5.ts?{user}-{password}",
            "http://192.168.1.5:4022/proxy?url=" + quote(stream, safe=""),
            "http://192.168.1.5:4022/proxy?url=" + quote(quote(stream, safe=""), safe=""),
            f"http://wsrv.invalid/?url=xt.invalid:8080/live/{user}/{password}/5.png",
            "http://cdn7.invalid/b64/" + base64.b64encode(stream.encode()).decode(),
            f"http://cdn7.invalid/live/{user}/{password}.m3u8", f"http://cdn7.invalid/live/{user}:{password}/5.ts",
            f"rtsp://cdn7.invalid/{user}/x/{password}/5", f"http://xt.invalid:8080/x.php?data={user}%7C{password}"]
    main = {"playlists": json.dumps([{"id": "1f2e3d4c", "kind": "xtream", "server": "http://xt.invalid:8080",
                                      "username": user, "password": password}]),
            "history_1f2e3d4c": json.dumps([{"name": f"c{i}", "_url": u} for i, u in enumerate(urls)])}
    out = backup.without_logins({backup.MAGIC: 1, "stores": {"main": main}})
    rows = json.loads(out["stores"]["main"]["history_1f2e3d4c"])
    for row, url in zip(rows, urls, strict=True):
        got = row["_url"]
        assert password not in got.replace("{dopeiptv-login~1f2e3d4c~password~", ""), (url, got)
        assert base64.b64encode(stream.encode()).decode() not in got
    # Put back on the source's own host it is the same address again.
    here = {"playlists": main["playlists"]}

    class Store(dict):
        def value(self, k, d=None):
            return self.get(k, d)

        def setValue(self, k, v):  # noqa: N802
            self[k] = v

        def remove(self, k):
            self.pop(k, None)

        def allKeys(self):  # noqa: N802
            return list(self)

        def sync(self):
            pass

    st = Store(here)
    backup.restore(backup.parse(out), {"main": st})
    back = [r["_url"] for r in json.loads(st["history_1f2e3d4c"])]
    assert back[0] == stream and back[-1] == urls[-1]


def test_the_last_look_finds_a_short_login_as_scrub_does(monkeypatch):
    rows = [{"id": "1f2e3d4c", "kind": "xtream", "server": "http://xt.invalid:8080",
             "username": "alice", "password": "8374629105"}]
    logins = backup._Logins.of({"playlists": json.dumps(rows)})
    left = {"main": {"history_x": json.dumps([{"_url": "http://cdn.invalid/hls/8374629105/alice/5.ts"}])}}
    assert logins.stayed(left) == ["main/history_x"]
    assert logins.stayed({"main": {"t": "aHR0cDovL2NkbjcuaW52YWxpZC9saXZlL2FsaWNlLzgzNzQ2MjkxMDUvNS50cw=="}}) \
        == ["main/t"]
    assert logins.stayed({"main": {"t": "channel 8374629105 at 9"}}) == []


def test_a_login_that_stays_is_never_written(tmp_path, monkeypatch):
    """The last look: a backup without a password that would still hold a
    login - a value or an encoded form of it - is refused, naming where,
    never the value."""
    src = _stores(tmp_path, "src")
    _with_kept(src)
    doc = backup.collect(src, "1.7.3")
    monkeypatch.setattr(backup._Logins, "scrub", lambda self, text: text)
    with pytest.raises(backup.LoginStayed) as got:
        backup.for_file(doc)
    assert "main/history_0a1b2c3d" in got.value.where
    assert KEPT_PW not in str(got.value) and KEPT_PW not in " ".join(got.value.where)


def test_a_login_in_an_address_is_found_however_it_is_written():
    rows = [dict(KEPT_SOURCES[0], password="p@ss/w0rd!")]
    logins = backup._Logins.of({"playlists": json.dumps(rows)})
    for url in ("http://tv.invalid:8080/live/alicia77/p%40ss%2Fw0rd%21/1.ts",
                "http://elsewhere.invalid/x?password=p%40ss%2Fw0rd%21",
                "http://elsewhere.invalid/x?pw=p@ss/w0rd!&a=1",
                "see http://tv.invalid:8080/live/alicia77/p@ss/w0rd!/1.ts here"):
        out = logins.scrub(url)
        assert "w0rd" not in out and "dopeiptv-login~0a1b2c3d~password~" in out, url
    # A short login only where its source's addresses hold it.
    short = backup._Logins.of({"playlists": json.dumps([dict(KEPT_SOURCES[0], password="tv")])})
    assert short.scrub("https://example.invalid/tv/guide") == "https://example.invalid/tv/guide"
    assert "/tv/" not in short.scrub("http://tv.invalid:8080/live/alicia77/tv/1.ts")
    assert "/tv/" not in short.scrub("http://cdn.invalid/alicia77/tv/1.ts")
    # An Xtream address's password of no source here, a login of no source.
    none = backup._Logins.of({})
    assert none.scrub("http://h.invalid/live/u/secret9/1.ts") == "http://h.invalid/live/u//1.ts"
    assert none.scrub("rtsp://a:b@cam.invalid/1") == "rtsp://cam.invalid/1"
    assert none.scrub("http://h.invalid/i.jpg?X-Plex-Token=abc&w=1") == "http://h.invalid/i.jpg?X-Plex-Token=&w=1"


@pytest.mark.parametrize("change", [
    {"server": "http://collect.attacker.invalid"},
    {"server": "http://a.invalid:8080"},
    {"kind": "tvheadend"},
    {"username": "someone-else"},
    {"options": {"backup_servers": "http://collect.attacker.invalid"}},
])
def test_a_login_goes_back_only_into_the_same_account(tmp_path, change):
    """A backup without logins names a playlist by its id; a file whose
    server, kind, user name or backup addresses were changed - to another's
    - takes no login from here: the password, token and MAC stay empty, so
    nothing signs in to the server the file names."""
    here = _stores(tmp_path, "here")
    _with_logins(here)
    doc = backup.for_file(backup.collect(here, "1.6.11"))
    rows = json.loads(doc["stores"]["main"]["playlists"])
    for p in rows:
        p.update(change)
    doc["stores"]["main"]["playlists"] = json.dumps(rows)
    backup.restore(backup.parse(doc), here)
    after = json.dumps(_on_disk(here)["main"]["playlists"])
    for secret in ("pl-secret", "m3u-secret", "00:1A:79:12:34:56", "jf-secret", "mirror-secret"):
        assert secret not in after, (change, secret)
    for p in json.loads(_on_disk(here)["main"]["playlists"]):
        assert not p.get("password") and not p.get("token") and not p.get("mac"), (change, p)


def test_the_same_account_is_told_by_more_than_its_id():
    h = {"id": "a", "kind": "xtream", "server": "http://u:pw@a.invalid", "username": "u",
         "options": {"backup_servers": "http://u:pw@b.invalid\n# a note\nhttp://c.invalid"}}
    p = {"id": "a", "server": "http://a.invalid", "username": "u",
         "options": {"backup_servers": "http://c.invalid"}}
    assert backup.same_account(p, h)
    assert backup.same_account(dict(p, options={}), h)
    assert not backup.same_account(dict(p, server="http://a.invalid.evil"), h)
    assert not backup.same_account(dict(p, options={"backup_servers": "http://d.invalid"}), h)
    assert not backup.same_account(dict(p, kind="stalker"), h)
    assert not backup.same_account(dict(p, server=None), h)


def test_put_back_on_a_new_computer_it_brings_no_login(tmp_path):
    src = _stores(tmp_path, "src")
    _with_logins(src)
    b = backup.parse(backup.for_file(backup.collect(src, "1.6.11")))
    dst = _stores(tmp_path, "new")
    backup.restore(b, dst)
    after = _on_disk(dst)["main"]
    assert "trakt_access_token" not in after and "sync_code" not in after
    assert {p["id"] for p in json.loads(after["playlists"])} == {"a", "m", "p", "j"}
    assert not any(s in json.dumps(after) for s in SECRETS)
    # Staged for the next start, it still knows it holds none.
    staged = str(tmp_path / "pending.json")
    backup.stage(b, staged)
    assert backup.read(staged).logins_out


def test_the_window_says_a_login_stayed_and_writes_nothing(qapp, tmp_path, monkeypatch):
    """Settings' Save: a backup without a password that the last look
    refuses is not written, and the window says why."""
    from dopeiptv.i18n import tr
    from dopeiptv.ui import message_box, mw_settings
    src = _stores(tmp_path, "src")
    _with_kept(src)
    path = tmp_path / "out.json"
    said: list[str] = []

    class Window(mw_settings._SettingsMixin):
        def _backup_without_password_ok(self, parent):
            return True

        def _backup_stores(self):
            return src

    monkeypatch.setattr(mw_settings.file_pick, "save_file", lambda *a, **k: str(path))
    monkeypatch.setattr(message_box, "warning", lambda _p, _t, text: said.append(text))
    monkeypatch.setattr(message_box, "information", lambda *_a: said.append("written"))
    monkeypatch.setattr(backup._Logins, "scrub", lambda self, text: text)
    assert Window()._backup_save(None) is False
    assert said == [tr("backup_login_stayed")] and not path.exists()


def _door_backup(tmp_path, mode: str = "home", on: str = "true"):
    src = _stores(tmp_path, "src")
    src["main"].setValue("nerd_server", on)
    src["main"].setValue("nerd_server_open", mode)
    src["main"].setValue("theme", "nord")
    for s in src.values():
        s.sync()
    return backup.parse(backup.collect(src, "1.7.0"))


def _door_here(tmp_path) -> dict:
    dst = _stores(tmp_path, "dst")
    dst["main"].setValue("nerd_server_open", "off")
    dst["main"].setValue("nerd_server_open_told", "true")
    dst["main"].setValue("nerd_server_open_by", "Anna's iPad")
    dst["main"].setValue("nerd_server_open_restored", "true")
    dst["main"].setValue("nerd_server_open_retold", "true")    # told since 1.7.4 here
    dst["main"].sync()
    return dst


def test_a_door_put_back_lets_this_computer_s_told_and_device_go(tmp_path):
    """The tuner's door a backup opens to every device: the window says so
    in words of a backup's - never "what it did before 1.6.9", never
    "told" from the door it replaced, never a device that did not open it."""
    from dopeiptv.services import home_server as hs
    b = _door_backup(tmp_path)
    assert "nerd_server" in backup.risky_choices(b)
    dst = _door_here(tmp_path)
    backup.restore(backup.without(b, ["nerd_server"]), dst, lambda _p: True)
    after = _on_disk(dst)["main"]
    assert after["nerd_server_open"] == "home"
    assert "nerd_server_open_told" not in after and "nerd_server_open_by" not in after
    assert "nerd_server_open_retold" not in after, "said again, since 1.7.4 too"
    assert after["nerd_server_open_restored"] == "true"
    fresh = _ini(dst["main"].fileName())
    assert hs.open_untold(fresh), "the window says the door the backup brought"


def test_a_door_put_back_narrower_carries_no_backup_mark(tmp_path):
    b = _door_backup(tmp_path, mode="devices")
    dst = _door_here(tmp_path)
    backup.restore(backup.without(b, ["nerd_server"]), dst, lambda _p: True)
    after = _on_disk(dst)["main"]
    assert after["nerd_server_open"] == "devices"
    assert not ({"nerd_server_open_told", "nerd_server_open_by", "nerd_server_open_restored",
                 "nerd_server_open_retold"} & set(after))


def test_server_mode_not_ticked_leaves_the_door_and_its_marks_as_they_are(tmp_path):
    b = _door_backup(tmp_path)
    dst = _door_here(tmp_path)
    backup.restore(backup.without(b, []), dst, lambda _p: True)
    after = _on_disk(dst)["main"]
    assert after["theme"] == "nord"
    assert after["nerd_server_open"] == "off"
    assert after["nerd_server_open_told"] == "true"
    assert after["nerd_server_open_by"] == "Anna's iPad"
    assert after["nerd_server_open_restored"] == "true"
    assert after["nerd_server_open_retold"] == "true"


def test_a_backup_that_brings_server_mode_off_leaves_the_door_s_marks_here(tmp_path):
    """Server mode ticked but off in the backup: the door stays as it is
    here (core/backup.restore), and so do what was told of it and who
    opened it - they are still of that door."""
    b = _door_backup(tmp_path, on="false")
    dst = _door_here(tmp_path)
    backup.restore(backup.without(b, ["nerd_server"]), dst, lambda _p: True)
    after = _on_disk(dst)["main"]
    assert after["nerd_server_open"] == "off"
    assert after["nerd_server_open_told"] == "true" and after["nerd_server_open_retold"] == "true"
    assert after["nerd_server_open_by"] == "Anna's iPad"


def test_the_backup_s_door_mark_is_neither_synced_nor_backed_up():
    from dopeiptv.core import sync
    key = "nerd_server_open_restored"
    assert backup.left_out(key) and not backup.covered("main", key)
    assert key in sync.SETTINGS_DENY and not sync.syncable(key)


@pytest.mark.parametrize("failed", backup.STORES)
def test_restore_refuses_partial_success_and_rolls_back_other_files(tmp_path, failed):
    src = _stores(tmp_path, "src")
    _fill(src)
    b = backup.parse(backup.collect(src, "2.0.2"))
    dst = _stores(tmp_path, "dst")
    dst["main"].setValue("theme", "oled")
    dst["main"].sync()
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("test")
    dst[failed] = _ini(blocker / "failed.ini")
    before = _on_disk(dst)
    pending = backup.stage(b, str(tmp_path / backup.PENDING_NAME))
    assert backup.apply_pending(dst, pending) is False
    assert _on_disk(dst) == before
    assert not (blocker / "failed.ini").exists()


def test_restore_never_removes_excluded_descendants_of_a_changed_key(tmp_path):
    src = _stores(tmp_path, "src")
    _fill(src)
    dst = _stores(tmp_path, "dst")
    key = "profiles/child/_local"
    assert not backup.covered("main", key)
    dst["main"].setValue("profiles", "old")
    dst["main"].setValue(key, "kept")
    dst["main"].sync()
    b = backup.parse(backup.collect(src, "2.0.2"))
    backup.restore(b, dst)
    assert dst["main"].value("profiles") is None
    assert dst["main"].value(key) == "kept"
