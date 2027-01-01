"""The paired TLS API for a looping local channel. Never a provider request."""
from __future__ import annotations

import json
import os
import time
from dataclasses import replace
from http.client import IncompleteRead
from types import SimpleNamespace

import pytest

from dopeiptv.core import optional_tools, privacy, profiles, virtual_channels as vc
from dopeiptv.services import server_rec, server_virtual
from tests import test_server_api as base
from tests.test_server_api import Client, _pair
from tests.test_server_api_rec import _old, rec as recording_server
from tests.test_server_library import _get

served = base.served
rec = recording_server
ROOT = "/api/v1/virtual"
DATA = b"\x00\x00\x00\x18ftypisom" + bytes(range(256)) * 10


def _video(path, title, recorded=False, channel=""):
    _old(path, DATA, {"channel": channel} if channel else None)
    video = vc.inspect(str(path), title, recorded, [str(path.parent)], set(), lambda _: 120)
    assert video is not None
    return video


@pytest.fixture
def tv(rec, tmp_path, monkeypatch):
    home, api, fake, _planned = rec
    settings = api.store.settings
    owner = profiles.PinnedSettings(settings, "me")
    files = tmp_path / "Files"
    files.mkdir()
    settings.setValue("local_dirs", json.dumps([str(files)]))
    now = [int(time.time()) + 0.125]
    monkeypatch.setattr(server_virtual, "time", SimpleNamespace(time=lambda: now[0]))
    first = _video(files / "secret.mp4", "Episode 1")
    second = _video(files / "other.mp4", "Episode 2")
    ch = vc.create("Sunday", (first, second), now=now[0] - 33.25)
    ch = replace(ch, shared=True)
    assert vc.save(owner, [ch])
    token, did = _pair(api)
    return SimpleNamespace(home=home, api=api, rec=fake, settings=settings, owner=owner, now=now,
                           first=first, second=second, ch=ch, token=token, did=did,
                           url=f"{ROOT}/{ch.uid}/{round(ch.start * 1000)}", client=Client(api, token))


def test_opt_in_only_and_guide_has_no_file_paths(tv):
    assert server_virtual.can_share(tv.owner)
    local = replace(tv.ch, shared=False)
    assert vc.save(tv.owner, [local])
    assert '"shared"' not in tv.owner.value(vc.KEY)
    assert vc.load(tv.owner) == [local]
    assert tv.client.call("GET", ROOT)[2]["items"] == []
    assert tv.client.call("HEAD", tv.url)[0] == 404
    assert not vc.save(tv.owner, [replace(tv.ch, shared=1)])
    tv.owner.setValue(vc.KEY, tv.owner.value(vc.KEY).replace('"shuffled":', '"shared": "yes", "shuffled":'))
    assert not vc.load(tv.owner)
    private = vc.create("No", [tv.second])
    assert vc.save(tv.owner, [private, tv.ch])
    status, _, page = tv.client.call("GET", ROOT)
    assert status == 200 and page["now"] == tv.now[0]
    item, = page["items"]
    assert item["name"] == "Sunday" and item["id"] == tv.ch.uid
    assert len(item["guide"]) == 12
    first, second = item["guide"][:2]
    assert first == {"title": "Episode 1", "fmt": "mp4", "start": tv.ch.start, "end": tv.ch.start + 120}
    assert second["start"] == first["end"] and second["title"] == "Episode 2"
    assert all(word not in json.dumps(page) for word in ("secret", "Files", private.uid, "other.mp4"))
    assert vc.save(tv.owner, [replace(tv.ch, name=tv.first.path[-50:],
                                     videos=(replace(tv.first, title="secret.mp4"),))])
    assert "secret" not in str(tv.client.call("GET", ROOT)[2])


def test_authenticated_ranges_current_slot_only_no_provider_or_resume(tv, monkeypatch):
    def forbidden(*_args):
        pytest.fail("tried the provider")

    monkeypatch.setattr(tv.home.share, "channels", forbidden)
    assert Client(tv.api).call("GET", ROOT)[0] == 401
    assert Client(tv.api).call("HEAD", tv.url)[0] == 401
    assert "virtual" in tv.client.call("GET", "/api/v1/info")[2]["capabilities"]
    status, headers, _ = tv.client.call("HEAD", tv.url)
    assert status == 200 and headers["Content-Length"] == str(len(DATA))
    assert headers["Accept-Ranges"] == "bytes" and headers["Cache-Control"] == "no-store"
    status, headers, body = _get(tv.api, tv.token, tv.url, {"Range": "bytes=3-5"})
    assert status == 206 and body == DATA[3:6]
    assert headers["Content-Range"] == f"bytes 3-5/{len(DATA)}"
    assert _get(tv.api, tv.token, tv.url)[2] == DATA
    assert _get(tv.api, tv.token, tv.url, {"Range": "bytes=99999-"})[0] == 416
    later = f"{ROOT}/{tv.ch.uid}/{round((tv.ch.start + 120) * 1000)}"
    for bad in (later, tv.url + "?path=secret.mp4", tv.url + "/other.mp4", ROOT + "/../secret.mp4"):
        assert tv.client.call("HEAD", bad)[0] == 404
    assert tv.client.call("POST", ROOT)[0] == 405
    tv.now[0] = tv.ch.start + 120
    assert tv.client.call("HEAD", tv.url)[0] == 404
    assert tv.client.call("HEAD", later)[0] == 200
    assert not any("resume" in key for key in tv.settings.values)


def test_kids_credentials_and_chosen_child_denied_even_with_known_id(tv):
    for token in (_pair(tv.api, kids=True)[0], tv.api.store.add_metrics("metrics")[1]):
        client = Client(tv.api, token)
        assert "virtual" not in client.call("GET", "/api/v1/info")[2].get("capabilities", [])
        assert client.call("GET", ROOT)[0] == client.call("HEAD", tv.url)[0] == 403
    tv.api.store.set_viewer(tv.did, base.KIDS_ID)
    assert tv.client.call("GET", ROOT)[0] == tv.client.call("HEAD", tv.url)[0] == 403


def test_disabling_tool_pin_switch_demo_or_unshare_revokes_open_stream(tv, monkeypatch):
    callbacks = []

    def opened(h, item, head, *, alive, check):
        callbacks.append(alive)
        h._send(200, {})

    monkeypatch.setattr(server_rec, "serve_file", opened)
    assert tv.client.call("HEAD", tv.url)[0] == 200
    alive, = callbacks
    assert alive()
    optional_tools.set_enabled(tv.owner, "virtual", False)
    assert not alive() and not server_virtual.can_share(tv.owner)
    optional_tools.set_enabled(tv.owner, "virtual", True)
    tv.settings.setValue(profiles.K_ACTIVE, base.KIDS_ID)
    assert not alive() and not server_virtual.can_share(tv.owner)
    tv.settings.setValue(profiles.K_ACTIVE, "me")
    tv.settings.setValue("parental_pin_hash", "pin")
    assert not alive() and not server_virtual.can_share(tv.owner)
    tv.settings.remove("parental_pin_hash")
    tv.settings.setValue(profiles.K_LIST, json.dumps([{"id": "me", "pin_hash": "pin"}]))
    assert not alive() and not server_virtual.can_share(tv.owner)
    tv.settings.setValue(profiles.K_LIST, json.dumps(base.PROFILES))
    with monkeypatch.context() as m:
        m.setattr(privacy, "keeping_nothing", lambda: True)
        assert not alive() and not server_virtual.can_share(tv.owner)
    assert vc.save(tv.owner, [replace(tv.ch, shared=False)])
    assert not alive() and tv.client.call("HEAD", tv.url)[0] == 404
    assert vc.save(tv.owner, [tv.ch]) and alive()
    tv.api.store.revoke(tv.did)
    assert not alive()


def test_root_removal_busy_download_replacement_and_link_blocked(tv):
    path = tv.first.path
    raw = tv.settings.value("local_dirs")
    tv.settings.setValue("local_dirs", "[]")
    assert tv.client.call("HEAD", tv.url)[0] == 404
    tv.settings.setValue("local_dirs", raw)
    tv.rec._remuxing.add(path)
    assert tv.client.call("HEAD", tv.url)[0] == 404
    tv.rec._remuxing.clear()
    with open(path + ".dl.json", "w"):
        assert tv.client.call("HEAD", tv.url)[0] == 404
    os.unlink(path + ".dl.json")
    assert tv.client.call("HEAD", tv.url)[0] == 200
    os.replace(tv.second.path, path)
    assert tv.client.call("HEAD", tv.url)[0] == 404
    os.replace(path, tv.second.path)
    os.symlink(tv.second.path, path)
    assert tv.client.call("HEAD", tv.url)[0] == 404


def test_descriptor_checked_after_open_not_just_before(tv, monkeypatch):
    real = server_rec.serve_file

    def swap(h, item, *args, **kwargs):
        os.replace(tv.second.path, item.path)
        os.utime(item.path, ns=(tv.first.modified, tv.first.modified))
        real(h, item, *args, **kwargs)

    monkeypatch.setattr(server_rec, "serve_file", swap)
    assert tv.client.call("HEAD", tv.url)[0] == 404


def test_unshare_interrupts_an_active_tls_response(tv, monkeypatch):
    write = server_rec.write_media

    def unshare(h, data):
        write(h, data)
        assert vc.save(tv.owner, [replace(tv.ch, shared=False)])

    monkeypatch.setattr(server_rec, "CHUNK", 128)
    monkeypatch.setattr(server_rec, "ALIVE_S", 0)
    monkeypatch.setattr(server_rec, "write_media", unshare)
    with pytest.raises(IncompleteRead) as error:
        _get(tv.api, tv.token, tv.url)
    assert error.value.partial == DATA[:128]


def test_permissions_changed_while_waiting_for_the_host(tv, monkeypatch):
    read = server_rec.recorder_state

    def switch(ctx):
        tv.settings.setValue(profiles.K_ACTIVE, base.KIDS_ID)
        return read(ctx)

    def revoke(ctx):
        tv.api.store.revoke(tv.did)
        return read(ctx)

    monkeypatch.setattr(server_rec, "recorder_state", switch)
    assert tv.client.call("GET", ROOT)[2]["items"] == []
    tv.settings.setValue(profiles.K_ACTIVE, "me")
    monkeypatch.setattr(server_rec, "recorder_state", revoke)
    assert tv.client.call("HEAD", tv.url)[0] == 404


def test_no_recorder_allows_only_local_files_outside_recordings(tv, monkeypatch):
    monkeypatch.delattr(tv.home.host, "rec_call")
    tv.settings.setValue("recordings_dir", tv.rec.root)
    assert tv.client.call("HEAD", tv.url)[0] == 200
    tv.settings.setValue("recordings_dir", os.path.dirname(tv.first.path))
    assert tv.client.call("HEAD", tv.url)[0] == 404


def test_recording_uses_existing_visibility_without_opening_a_source(tv, tmp_path, monkeypatch):
    video = _video(tmp_path / "recordings" / "recorded.mp4", "News", True, "One")
    assert vc.save(tv.owner, [replace(tv.ch, videos=(video,))])
    with monkeypatch.context() as m:
        m.setattr(tv.home.share, "channels", lambda _: pytest.fail("tried the provider"))
        assert tv.client.call("HEAD", tv.url)[0] == 404
        assert tv.client.call("GET", ROOT)[2]["items"] == []
    tv.home.lineup()  # An independent request has loaded the source's channels.
    monkeypatch.setattr(tv.home.share, "channels", lambda _: pytest.fail("tried the provider"))
    assert tv.client.call("HEAD", tv.url)[0] == 404, "the device may not see the recordings"
    tv.api.store.set_recordings(tv.did, True)
    assert tv.client.call("HEAD", tv.url)[0] == 200
    from dopeiptv.core.recording import RecordingManager
    for hidden, status in ((True, 404), (False, 200)):
        assert RecordingManager.__new__(RecordingManager).set_hidden(video.path, hidden)
        assert tv.client.call("HEAD", tv.url)[0] == status
    tv.rec.jobs.append({"status": "recording", "path": video.path})
    assert tv.client.call("HEAD", tv.url)[0] == 404
    tv.rec.jobs.clear()
    monkeypatch.setattr(tv.home.host, "filters", lambda _: ({"1"}, set(), {}))
    assert tv.client.call("HEAD", tv.url)[0] == 404
    assert tv.client.call("GET", ROOT)[2]["items"] == []
    tv.settings.setValue("local_dirs", json.dumps([tv.rec.root]))
    assert vc.save(tv.owner, [replace(tv.ch, videos=(replace(video, recording=False),))])
    assert tv.client.call("HEAD", tv.url)[0] == 404
    assert Client(tv.api, _pair(tv.api, "admin")[0]).call("HEAD", tv.url)[0] == 200
