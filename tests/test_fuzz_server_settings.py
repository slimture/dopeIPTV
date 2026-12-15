"""Fuzzing what step 5 of the server's API reads from outside
(tests/fuzz_util.py): a PATCH /api/v1/settings body and a POST
/api/v1/sync/join body as the server reads them (services/server_settings
read_changes, read_join - any admin device sends them), and the server's
answers as the desktop reads them (core/server_admin.read_settings, its
devices through core/server_link.read_devices). Each says "not one" with the
error it documents, or gives values of their type and in range - never
another exception, a hang or a RecursionError."""
from __future__ import annotations

import json
import random

from dopeiptv.core import server_admin as sa
from dopeiptv.core import server_link as sl
from dopeiptv.core import sync
from dopeiptv.core.safe_json import deeper_than
from dopeiptv.services import home_server as hs
from dopeiptv.services import server_settings as st
from tests import fuzz_util as fz

NOW = st.Now(port=5004, tuners=0, adult=False, open="devices", open_hosts=("192.168.1.30",),
             metrics=False, xtream=False, sources={"p1": ["7", "9"]}, known=("p1", "p2"),
             pad_before=2, pad_after=5, told=True, open_by="")
PATCHES = [{"tuners": 3, "adult": True, "padding_after": 10},
           {"port": 5005, "open": "home"},
           {"open_hosts": ["192.168.1.30", "10.0.0.7"], "metrics": True, "xtream": False},
           {"sources": [{"id": "p2", "served": True, "categories": ["1", "2"]},
                        {"id": "p1", "served": False}]},
           {"sources": [{"id": "p1", "categories": None}], "padding_before": 0},
           {"open": "off"}]
#: What a stored change's value may be, by its key.
_STORED = {hs.K_PORT, hs.K_TUNERS, hs.K_ADULT, hs.K_METRICS, hs.K_XTREAM, hs.K_SOURCES,
           hs.K_OPEN, hs.K_OPEN_HOSTS, hs.K_OPEN_TOLD, hs.K_OPEN_RETOLD, hs.K_OPEN_BY}


def _doc(data: bytes) -> object:
    try:
        doc = json.loads(data)
    except (ValueError, RecursionError):
        return ...
    return ... if deeper_than(doc) else doc


def test_fuzz_a_settings_patch():
    from dopeiptv.core.series_rules import PAD_AFTER_KEY, PAD_BEFORE_KEY

    def target(data: bytes) -> object:
        doc = _doc(data)
        if doc is ...:
            return None
        plan = st.read_changes(doc, NOW, by="Living room <b>TV</b>\x1b")
        out = plan.changes
        assert set(out) <= _STORED | {PAD_BEFORE_KEY, PAD_AFTER_KEY}, sorted(out)
        assert all(isinstance(v, str) for v in out.values())
        if hs.K_PORT in out:
            assert 1024 <= int(out[hs.K_PORT]) <= 65535
        if hs.K_TUNERS in out:
            assert 0 <= int(out[hs.K_TUNERS]) <= hs.MAX_TUNERS
        if PAD_BEFORE_KEY in out:
            assert 0 <= int(out[PAD_BEFORE_KEY]) <= 30
        if PAD_AFTER_KEY in out:
            assert 0 <= int(out[PAD_AFTER_KEY]) <= 120
        for key in (hs.K_ADULT, hs.K_METRICS, hs.K_XTREAM):
            assert out.get(key, "true") in ("true", "false")
        assert out.get(hs.K_OPEN, "off") in hs.OPEN_MODES
        assert out.get(hs.K_OPEN_TOLD, "") == "", "a device never marks the door told"
        assert out.get(hs.K_OPEN_RETOLD, "") == "", "nor told since 1.7.4"
        assert len(out.get(hs.K_OPEN_BY, "")) <= st.BY_MAX
        assert not (plan.widened and plan.narrowed)
        if hs.K_OPEN_HOSTS in out and out[hs.K_OPEN_HOSTS]:
            good, bad = hs.parse_open_hosts(out[hs.K_OPEN_HOSTS])
            assert not bad and len(good) <= hs.OPEN_HOSTS_MAX
        if hs.K_SOURCES in out:
            served = json.loads(out[hs.K_SOURCES])
            assert served and set(served) <= set(NOW.known)
        return out

    def make(rng: random.Random) -> bytes:
        return fz.json_body(rng, rng.choice(PATCHES))
    fz.fuzz("server-settings-patch", target, make, allowed=(st.Invalid,),
            seeds=[json.dumps(p).encode() for p in PATCHES])


def test_fuzz_a_sync_join():
    code = sync.format_code(bytes(range(32)))
    bodies = [{"code": code}, {"code": code, "stale_ok": True}, {"code": "K7PQM-2XDH9"}]

    def target(data: bytes) -> object:
        doc = _doc(data)
        if doc is ...:
            return None
        raw, stale_ok = st.read_join(doc)
        assert isinstance(raw, bytes) and len(raw) == 32 and isinstance(stale_ok, bool)
        return raw

    def make(rng: random.Random) -> bytes:
        return fz.json_body(rng, rng.choice(bodies))
    fz.fuzz("server-sync-join", target, make, allowed=(st.Invalid,),
            seeds=[json.dumps(b).encode() for b in bodies])


SETTINGS = {
    "settings": [
        {"key": "tuners", "group": "watching", "type": "integer", "value": 0, "min": 0,
         "max": 64, "auto": 2},
        {"key": "adult", "group": "watching", "type": "boolean", "value": False},
        {"key": "sources", "group": "watching", "type": "sources", "max_items": 200,
         "value": [{"id": "a1b2c3d4", "name": "Example", "kind": "xtream", "served": True},
                   {"id": "b2c3d4e5", "name": "Other", "kind": "m3u", "served": False}]},
        {"key": "padding_before", "group": "recording", "type": "integer", "value": 2,
         "min": 0, "max": 30, "unit": "minutes"},
        {"key": "padding_after", "group": "recording", "type": "integer", "value": 5,
         "min": 0, "max": 120, "unit": "minutes"},
        {"key": "open", "group": "outputs", "type": "choice", "value": "devices",
         "choices": ["off", "devices", "home"]},
        {"key": "open_hosts", "group": "outputs", "type": "addresses",
         "value": ["192.168.1.30"], "max_items": 32},
        {"key": "metrics", "group": "outputs", "type": "boolean", "value": False},
        {"key": "xtream", "group": "outputs", "type": "boolean", "value": True},
        {"key": "web", "group": "outputs", "type": "boolean", "value": False},
        {"key": "name", "group": "system", "type": "text", "value": "dopeIPTV",
         "read_only": True},
        {"key": "port", "group": "system", "type": "integer", "value": 5004, "min": 1024,
         "max": 65535},
        {"key": "api_port", "group": "system", "type": "integer", "value": 3676,
         "read_only": True},
        {"key": "vpn_networks", "group": "system", "type": "networks",
         "value": ["192.168.77.0/24"], "read_only": True}],
    "warnings": [{"code": "open_devices", "message": "…", "hosts": ["192.168.1.30"]},
                 {"code": "open_home", "message": "…", "networks": ["192.168.1.0/24"]}],
    "sync": {"can_join": False, "on": False, "why": "window_runs"}}
DEVICES = {"items": [{"id": "d_7f3a9c2e1b4d5a60", "name": "TV", "kind": "apple-tv",
                      "scopes": ["watch"], "kids": False, "seen": "2026-12-06"},
                     {"id": "d_0123456789abcdef", "name": "MacBook", "kind": "desktop",
                      "scopes": ["admin"], "kids": False, "seen": ""}],
           "next": None, "total": 2}


def _plain(t: str) -> None:
    assert isinstance(t, str) and not any(ord(c) < 32 or ord(c) == 0x7F for c in t), t[:80]


def test_fuzz_the_server_s_settings_and_devices_as_the_desktop_reads_them():
    def target(data: bytes) -> object:
        doc = _doc(data)
        if doc is ...:
            return None
        out: list[object] = []
        try:
            got = sa.read_settings(doc)
        except sl.LinkError:
            got = None
        if got is not None:
            out.append(got)
            assert len(got.rows) <= len(sa.KNOWN) and len(got.warnings) <= 8
            assert got.why in sa.CODES or got.why == ""
            for key, row in got.rows.items():
                assert key == row.key and key in sa.KNOWN and row.type == sa.KNOWN[key]
                assert row.group in sa.GROUPS
                if row.type == "integer":
                    least, most = sa.LIMITS[key]
                    assert row.lo is not None and row.hi is not None
                    assert least <= row.lo <= row.value <= row.hi <= most
                elif row.type == "boolean":
                    assert isinstance(row.value, bool)
                elif row.type == "choice":
                    assert row.value in sa.OPEN_MODES
                elif row.type == "text":
                    _plain(row.value)
                elif row.type in ("addresses", "networks"):
                    assert len(row.value) <= sa.NETWORKS_MAX
                    for a in row.value:
                        _plain(a)
                elif row.type == "sources":
                    assert len(row.value) <= sa.SOURCES_MAX
                    assert len({s.id for s in row.value}) == len(row.value)
                    for s in row.value:
                        _plain(s.name)
                        _plain(s.kind)
                        assert isinstance(s.served, bool)
                assert row.auto is None or 0 <= row.auto <= 10 ** 4
            for w in got.warnings:
                key, values = sa.warning_words(w)
                assert key and all(isinstance(v, str) for v in values.values())
        try:
            devices, _next = sl.read_devices(doc)
            out.append(devices)
            for d in devices:
                _plain(d.name)
        except sl.LinkError:
            pass
        return out

    def make(rng: random.Random) -> bytes:
        return fz.json_body(rng, rng.choice([SETTINGS, DEVICES]))
    fz.fuzz("desktop-server-settings", target, make,
            seeds=[json.dumps(SETTINGS).encode(), json.dumps(DEVICES).encode()])
