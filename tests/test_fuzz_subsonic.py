"""Fuzzing what the home server's Subsonic output reads from outside and
writes back (tests/fuzz_util.py, services/server_subsonic.py): a request's
query or form body, its method's name, an API key as a music app sends it
(core/server_devices ``key_form`` / ``DeviceStore.by_key``), a count asked,
and words from a song's tags in the XML and JSON it answers. Each says "not
one" with the error it documents, or gives values of their type and in
range - and an answer that always reads back as what was meant."""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET

from dopeiptv.core import server_devices as sd
from dopeiptv.services import server_subsonic as ss
from tests import fuzz_util as fz
from tests.test_server_api import FakeSettings

KEY = "K7PQ-M2XD-H9AB-CDEF-GHJK-MNPQ-RSTU"
QUERY = f"apiKey={KEY}&f=json&id=t_0123456789abcdef&size=200&offset=10&type=newest"


def test_fuzz_a_subsonic_query():
    def target(text: str) -> object:
        got = ss.read_params(text)
        assert isinstance(got, dict) and len(got) <= ss.FIELDS
        assert all(isinstance(k, str) and len(k) <= 32 and isinstance(v, str)
                   and len(v) <= ss.VALUE_MAX for k, v in got.items())
        for name in ("size", "offset", "songCount"):
            assert 0 <= ss.count(got, name, 10) <= ss.COUNT_MAX
        return got
    fz.fuzz("subsonic-query", target,
            lambda rng: fz.mutate_text(rng, QUERY, tokens=("&", "=", "%", "%ff", "+", ";", "%00")),
            allowed=(ss.Refused,), seeds=[QUERY, "", "&&&", "a=" + "x" * 5000, "a=%e2%82"])


def test_fuzz_a_subsonic_method_s_name():
    def target(path: str) -> object:
        got = ss.method_of(path)
        assert got is None or re.fullmatch(r"[A-Za-z0-9]{1,40}", got)
        return got
    fz.fuzz("subsonic-method", target,
            lambda rng: fz.mutate_text(rng, "/rest/getAlbumList2.view", tokens=("/", ".", "%2e")),
            seeds=["/rest/ping", "/rest/", "/rest/a.view.view"])


def test_fuzz_a_music_app_s_key():
    settings = FakeSettings()
    store = sd.DeviceStore(settings)
    dev, key = store.add_key("Phone")

    def target(text: str) -> object:
        form = sd.key_form(text)
        assert form is None or (len(form) == sd.KEY_LEN and set(form) <= set(sd.LOGIN_ALPHABET))
        found = store.by_key(text)
        assert found is None or (found.id == dev.id and form == key.replace("-", ""))
        return form
    fz.fuzz("subsonic-key", target,
            lambda rng: fz.mutate_text(rng, rng.choice((KEY, key)), tokens=("-", " ", "\t", "0")),
            seeds=[KEY, key, key.lower(), "", "-" * 200])


def test_fuzz_words_from_tags_in_the_answer():
    def target(text: str) -> object:
        payload = {"album": {"name": text, "year": 1999, "song": [
            {"title": text, "track": None}, {"title": "x"}], "genre": [text]}}
        body, _ctype = ss.render(ss.envelope(payload), "xml")
        root = ET.fromstring(body)
        album = root.find("{http://subsonic.org/restapi}album")
        kept = ss._NOT_XML.sub("", text)
        assert album is not None and album.get("name") == kept
        assert album.find("{http://subsonic.org/restapi}genre").text in (kept, None)
        assert album.find("{http://subsonic.org/restapi}song").get("track") is None
        body, _ctype = ss.render(ss.envelope(payload), "json")
        got = json.loads(body)["subsonic-response"]["album"]
        assert got["name"] == text.encode("utf-8", "replace").decode("utf-8")
        assert "track" not in got["song"][0]
        return body
    fz.fuzz("subsonic-words", target,
            lambda rng: fz.mutate_text(rng, 'Ané & <Friends> "live"',
                                       tokens=("<", "&", "\"", "'", "]]>", "\r\n", "\x00")),
            seeds=["", "<!DOCTYPE x>", "&amp;", "\ud800", "\U0001F600 \ufffe"])
