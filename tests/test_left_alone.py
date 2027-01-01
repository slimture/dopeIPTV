"""The picture host left alone by the app run from source on a Mac
(core/dest_guard.LEFT_ALONE): macOS ends the app for it."""
from __future__ import annotations

import socket
import sys

import pytest

from dopeiptv.core import dest_guard, net_adapter, net_route
from dopeiptv.core._lazy_requests import requests
from dopeiptv.core.workers import LogoLoader
from dopeiptv.services import server_lineup

URL = "https://i.ibb.co/abc/poster.jpg"


@pytest.fixture
def mac(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    looked: list = []

    def look(host, *a, **k):
        looked.append(host)
        raise OSError("no network in a test")
    monkeypatch.setattr(socket, "getaddrinfo", look)
    return looked


def test_nothing_reaches_it_not_even_a_question_for_its_name(mac):
    for get in (requests.get, net_adapter.getter(net_route.Route())):
        with pytest.raises(requests.exceptions.ConnectionError):
            get(URL, timeout=1)
    assert server_lineup.fetch({"kind": "m3u", "server": ""}, URL) is None
    assert mac == []


def test_another_host_is_asked_as_before(mac):
    with pytest.raises(requests.exceptions.ConnectionError):
        requests.get("https://pictures.example/p.jpg", timeout=1)
    assert mac == ["pictures.example"]


def test_its_pictures_give_way_to_another_source(mac):
    loader = LogoLoader.__new__(LogoLoader)
    loader.dead, loader.dead_hosts, loader._host_strikes = {}, {}, {}
    assert loader.is_dead(URL) and loader.is_dead("https://I.IBB.CO:443/x.png")
    assert not loader.is_dead("https://notibb.co/x.png")


@pytest.mark.parametrize("platform,frozen", [("linux", False), ("win32", False), ("darwin", True)])
def test_only_from_source_on_a_mac(monkeypatch, platform, frozen):
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    assert not dest_guard.left_alone("i.ibb.co")
