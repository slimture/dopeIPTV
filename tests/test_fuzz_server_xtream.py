"""Fuzzing what the home server's Xtream output and /metrics read from
outside (tests/fuzz_util.py): the Xtream output's query and stream path and
a login as a player sends it (services/server_xtream.py, core/server_devices
``login_form`` / ``DeviceStore.by_login``), the numbers it gives channels, a
metrics label (services/server_metrics.py), and what dopeiptvctl prints of
a login or token the server made. Each says "not one" with the error it
documents, or gives values of their type and in range - never another
exception, a hang or a RecursionError."""
from __future__ import annotations

import io
import json
import random
import re

from dopeiptv import ctl
from dopeiptv.core import server_devices as sd
from dopeiptv.services import server_metrics as sm
from dopeiptv.services import server_xtream as sx
from dopeiptv.services import server_xtream_vod as xv
from tests import fuzz_util as fz
from tests.test_server_api import FakeSettings

USER, PASSWORD = "K7PQM2XD", "H9ABCDEFGHJKMNPQRSTU"
QUERY = f"username={USER}&password={PASSWORD}&action=get_live_streams&category_id=12&limit=4"
LIVE = f"/live/{USER}/{PASSWORD}/1234567.ts"
MOVIE = f"/movie/{USER}/{PASSWORD}/1234567.mkv"
IMAGE = f"/images/{USER}/{PASSWORD}/sb/1234567.jpg"


def test_fuzz_an_xtream_query():
    def target(text: str) -> object:
        got = sx.read_query(text)
        assert isinstance(got, dict) and len(got) <= sx.QUERY_FIELDS
        assert all(isinstance(k, str) and len(k) <= 32 and isinstance(v, str)
                   and len(v) <= sx.VALUE_MAX for k, v in got.items())
        return got
    fz.fuzz("xtream-query", target,
            lambda rng: fz.mutate_text(rng, QUERY, tokens=("&", "=", "%", "%ff", "+", ";", "%00")),
            allowed=(sx.Refused,), seeds=[QUERY, "", "&&&", "a=" + "x" * 5000])


def test_fuzz_an_xtream_stream_path():
    def target(text: str) -> object:
        got = sx.read_live(text)
        if got is not None:
            user, password, n = got
            assert all(re.fullmatch(r"[A-Za-z0-9-]{1,64}", part) for part in (user, password))
            assert 1 <= n <= sx.NUMBER_MAX
        assert sx.is_xtream(text) is (text in sx.PATHS or text.startswith(
            (sx.LIVE_PREFIX, sx.MOVIE_PREFIX, sx.SERIES_PREFIX, sx.IMAGES_PREFIX)))
        return got
    fz.fuzz("xtream-live-path", target,
            lambda rng: fz.mutate_text(rng, LIVE, tokens=("/", ".ts", "..", "%2f", "0", "9" * 12)),
            seeds=[LIVE, "/live/", "/live/a/b/0.ts", f"/live/{USER}/{PASSWORD}/99999999999"])


def test_fuzz_a_login_as_a_player_sends_it():
    store = sd.DeviceStore(FakeSettings())
    dev, user, password = store.add_login("TV")

    def target(pair: tuple[str, str]) -> object:
        form = sd.login_form(*pair)
        if form is not None:
            u, p = form
            assert set(p) <= set(sd.LOGIN_ALPHABET)
            if len(p) == sd.SHORT_PASS_LEN:
                assert sd._SHORT_USER.fullmatch(u) and len(u) <= sd.USER_MAX
            else:
                assert len(u) == sd.XTREAM_USER_LEN and len(p) == sd.XTREAM_PASS_LEN
                assert set(u) <= set(sd.LOGIN_ALPHABET)
        found = store.by_login(*pair)
        assert found is None or (found.id == dev.id and form == sd.login_form(user, password))
        return found

    def make(rng: random.Random) -> tuple[str, str]:
        return (fz.mutate_text(rng, user) if rng.random() < 0.7 else user,
                fz.mutate_text(rng, password) if rng.random() < 0.7 else password)
    fz.fuzz("xtream-login", target, make,
            seeds=[(user, password), (user.lower(), password.lower()), ("", ""),
                   (user, password + "\x00")])


def test_fuzz_numbers_of_the_server_s_own():
    def target(keys: list[str]) -> object:
        got = sx.numbered(keys)
        assert set(got) == set(keys)
        assert len(set(got.values())) == len(got)
        assert all(1 <= n <= sx.NUMBER_MAX for n in got.values())
        assert sx.numbered(list(reversed(keys))) == got, "the same whatever the order"
        return got

    def make(rng: random.Random) -> list[str]:
        return [fz.mutate_text(rng, f"p{rng.randrange(3)}\x1f{rng.randrange(100)}", n=1)
                for _ in range(rng.randrange(1, 60))]
    fz.fuzz("xtream-numbers", target, make, seeds=[["a\x1f1", "a\x1f1", "b\x1f2"], []])


def test_fuzz_a_metrics_label():
    def target(text: str) -> object:
        got = sm.label(text)
        assert len(got) <= 2 * sm.LABEL_MAX
        assert "\n" not in got and not any(ord(c) < 32 for c in got)
        unescaped = got.replace("\\\\", "").replace('\\"', "").replace("\\n", "")
        assert '"' not in unescaped and "\\" not in unescaped
        return got
    fz.fuzz("metrics-label", target, lambda rng: fz.mutate_text(rng, 'a1b2c3d4"\\\n'),
            seeds=["a1b2c3d4", '"', "\\", "\n" * 80])


MADE_XTREAM = {"device": {"id": "d_7f3a9c2e1b4d5a60", "name": "TV", "kind": "xtream"},
               "username": USER, "password": PASSWORD, "port": 3675, "on": True}
MADE_METRICS = {"device": {"id": "d_7f3a9c2e1b4d5a61", "name": "P", "kind": "metrics"},
                "token": "dpt1_" + "A" * 43, "port": 3675, "on": False}


def test_fuzz_what_dopeiptvctl_prints_of_logins():
    """An answer of any shape is "does not read" (CtlError) or lines with
    no control character in them - never another exception."""
    def target(data: bytes) -> object:
        try:
            doc = json.loads(data)
        except (ValueError, RecursionError):
            return None
        from dopeiptv.core.safe_json import deeper_than
        if deeper_than(doc):
            return None
        out = io.StringIO()
        for show in (lambda: ctl.show_login(doc, "xtream", out),
                     lambda: ctl.show_login(doc, "metrics", out)):
            try:
                show()
            except ctl.CtlError:
                pass
        text = out.getvalue()
        assert not any(ord(c) < 32 and c != "\n" for c in text), text[:200]
        return text

    def make(rng: random.Random) -> bytes:
        return fz.json_body(rng, rng.choice((MADE_XTREAM, MADE_METRICS)))
    fz.fuzz("dopeiptvctl-logins-print", target, make,
            seeds=[json.dumps(MADE_XTREAM).encode(), json.dumps(MADE_METRICS).encode()])


LOGIN_BODY = {"kind": "xtream", "name": "Living room TiviMate", "kids": True,
              "profile": "k1d5a0b1"}


def test_fuzz_a_login_a_body_asks_for(tmp_path):
    """What an admin device's ``POST /api/v1/devices`` - or the server's
    page's ``api/logins`` - asks to make (services/server_api.new_credential):
    a login or a token of the kind and kids profile it may be, or ValueError
    (server_devices.Full among them) - never another exception, never a
    device of another kind or scope."""
    from dopeiptv.services import home_server as hs
    from dopeiptv.services import server_api as sa
    from tests.test_server_api import PROFILES

    class Home:
        config = hs.Config(port=3675, xtream=True)
        port = 3675
    settings = FakeSettings()
    settings.values["profiles_list"] = json.dumps(PROFILES)
    store = sd.DeviceStore(settings)
    api = sa.ApiServer(Home(), store, "3f9c0b5e8d2a41c7b6e0f1a2d3c4b5a6", str(tmp_path), rounds=1)

    def target(data: bytes) -> object:
        try:
            body = json.loads(data)
        except (ValueError, RecursionError):
            return None
        from dopeiptv.core.safe_json import deeper_than
        if deeper_than(body) or not isinstance(body, dict):
            return None
        for d in store.devices():
            store.revoke(d.id)
        made = api.new_credential(body.get("kind"), body.get("name"), body.get("kids", False),
                                  body.get("profile", ""))
        dev = store.get(made["device"]["id"])
        assert dev is not None and dev.kind in ("xtream", "metrics", "subsonic")
        assert dev.scopes == ((dev.kind,)) and len(dev.name) <= sd.NAME_MAX
        assert not dev.kids or (dev.kind == "xtream" and dev.profile == "k1d5a0b1")
        if dev.kind == "xtream":
            assert store.by_login(made["username"], made["password"]).id == dev.id
        elif dev.kind == "subsonic":
            assert store.by_key(made["key"]).id == dev.id
        else:
            assert store.by_token(made["token"]).id == dev.id
        return made
    fz.fuzz("server-new-credential", target, lambda rng: fz.json_body(rng, LOGIN_BODY),
            allowed=(ValueError,), seeds=[json.dumps(LOGIN_BODY).encode(),
                                          json.dumps({"kind": "metrics"}).encode(),
                                          json.dumps({"kind": "subsonic"}).encode()])


def test_fuzz_a_film_s_episode_s_and_picture_s_path():
    def target(text: str) -> object:
        got = xv.read_play(text)
        if got is not None:
            kind, user, password, n = got
            assert kind in ("movie", "series")
            assert all(re.fullmatch(r"[A-Za-z0-9-]{1,64}", part) for part in (user, password))
            assert len(user) <= 64 and len(password) <= 64 and 1 <= n <= sx.NUMBER_MAX
        pic = xv.read_image(text)
        if pic is not None:
            user, password, which, n = pic
            assert which in ("f", "fb", "s", "sb", "e") and 1 <= n <= sx.NUMBER_MAX
            assert all(re.fullmatch(r"[A-Za-z0-9-]{1,64}", part) for part in (user, password))
        return got, pic
    fz.fuzz("xtream-vod-path", target,
            lambda rng: fz.mutate_text(rng, rng.choice((MOVIE, IMAGE)),
                                       tokens=("/", ".jpg", ".mkv", "..", "%2f", "0", "9" * 12,
                                               "series", "e", "\x00")),
            seeds=[MOVIE, IMAGE, "/movie/", "/series/a/b/0.mp4", "/images/a/b/x/1.jpg",
                   f"/movie/{USER}/{PASSWORD}/99999999999.mkv",
                   "/series/living-room-tv/K7MP-4RXT/12.mkv",
                   "/images/living-room-tv/K7MP-4RXT/e/12.jpg"])


def test_fuzz_an_episode_s_number():
    def target(n: int) -> object:
        got = xv.unpack(n)
        if got is not None:
            series, season, place = got
            assert 1 <= series <= xv.SERIES_MAX and 0 <= season <= xv.SEASON_NONE
            assert 0 <= place <= xv.PLACE_MAX and xv.pack(series, season, place) == n
        return got
    fz.fuzz("xtream-episode-number", target,
            lambda rng: rng.choice((rng.randrange(-5, 2 ** 32), xv.EPISODE_MARK + rng.randrange(
                0, xv.EPISODE_MARK), rng.randrange(0, 2 ** 64))),
            seeds=[0, 1, xv.EPISODE_MARK, 2 ** 31 - 1, 2 ** 31, -1])


def test_fuzz_numbers_within_a_most():
    def target(job: tuple[list[str], int]) -> object:
        keys, most = job
        got = xv.numbered_in(keys, most)
        assert len(got) == min(len(set(keys)), most)
        assert len(set(got.values())) == len(got)
        assert all(1 <= n <= most for n in got.values())
        return got

    def make(rng: random.Random) -> tuple[list[str], int]:
        return ([fz.mutate_text(rng, "p1\x1f123") for _ in range(rng.randrange(0, 60))],
                rng.randrange(1, 50))
    fz.fuzz("xtream-numbered-in", target, make, seeds=[([], 1), (["a"] * 5, 1)])
