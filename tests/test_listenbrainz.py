"""ListenBrainz (providers/listenbrainz.py, ui/mw_listenbrainz.py): off by
default, only music with an artist and a title, nothing while private or
offline, a listen once half the song or four minutes have played, the
listen's fields and nothing more, and the token kept as a login - masked in
the log, never sent to dopeiptv.org, out of sync and of a backup without a
password."""
from __future__ import annotations

import json
import logging
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from dopeiptv import VERSION  # noqa: E402
from dopeiptv.core import offline, privacy  # noqa: E402
from dopeiptv.providers import listenbrainz as lb  # noqa: E402
from tests import fuzz_util as fz  # noqa: E402

TOKEN = "f2b5c3d4-aaaa-4bbb-8ccc-1234567890ab"
SONG = "srvmusic:" + "a" * 32 + "/al_" + "1" * 20 + "/t_" + "2" * 20 + ".flac"


@pytest.fixture(scope="module")
def app():
    from PyQt6.QtWidgets import QApplication
    yield QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _calm():
    yield
    privacy.set_private(False)
    privacy.playback_stopped()
    offline.set_mode(offline.OFF)


class FakeSettings:
    def __init__(self, **kw):
        self.d = dict(kw)

    def value(self, key, default=None):
        return self.d.get(key, default)

    def setValue(self, key, value):  # noqa: N802
        self.d[key] = value


class FakeSender:
    def __init__(self):
        self.jobs = []

    def put(self, job):
        self.jobs.append(job)


def _row(**kw):
    row = {"_artist": "Robyn", "_title": "Dancing On My Own", "_album": "Body Talk",
           "_seconds": 100.0, "_music": True, "_kind": "local", "name": "Dancing On My Own"}
    row.update(kw)
    return row


def _window(app, **settings):
    from PyQt6.QtCore import QObject

    from dopeiptv.ui.mw_listenbrainz import _ListenBrainzMixin
    w = type("W", (_ListenBrainzMixin, QObject), {})()
    w.settings = FakeSettings(**settings)
    w.pool = None
    w._lb_sender = FakeSender()
    clock = [1000.0]
    w._lb_clock = lambda: clock[0]
    return w, clock


def _on(app, **more):
    return _window(app, listenbrainz_on="true", listenbrainz_token=TOKEN, **more)


def _play(w, clock, seconds, step=5.0):
    end = clock[0] + seconds
    while clock[0] < end:
        clock[0] = min(end, clock[0] + step)
        w._lb_tick()


# -- the rules, pure ---------------------------------------------------------------------------

def test_a_listen_is_half_the_song_or_four_minutes_and_at_least_thirty_seconds():
    assert lb.due_after(100) == 50
    assert lb.due_after(600) == 240                # four minutes come first
    assert lb.due_after(50) == 30 and lb.due_after(20) == 30
    assert lb.due_after(None) == 240               # no length known: four minutes
    assert lb.due_after(480) == 240


def test_only_the_time_it_plays_is_counted():
    li = lb.Listening("local", "k", 0, now=0.0)
    li.track = lb.track("A", "B", length=120)
    li.count(5.0, 10.0)
    li.pause(20.0, True, 10.0)            # 15 s since, at most 10 a stretch
    assert li.played == 15.0
    li.count(500.0, 10.0)                 # paused: nothing
    li.pause(505.0, False, 10.0)
    assert li.played == 15.0
    for t in range(510, 550, 5):
        li.count(float(t), 10.0)
    assert li.played == 15.0 + 40.0 and not li.due()
    li.count(550.0, 10.0)
    assert li.played == 60.0 and li.due()


def test_the_listen_says_only_what_it_should():
    t = lb.track(" Robyn\x00 ", "Dancing\u202e On  My Own", "Body Talk", 201.5)
    assert t == lb.Track("Robyn", "Dancing On My Own", "Body Talk", 201.5)
    now = lb.body(lb.PLAYING_NOW, t, listened_at=123)
    assert now == {"listen_type": "playing_now", "payload": [{"track_metadata": {
        "artist_name": "Robyn", "track_name": "Dancing On My Own", "release_name": "Body Talk",
        "additional_info": {"submission_client": "dopeIPTV", "submission_client_version": VERSION,
                            "duration_ms": 201500}}}]}
    single = lb.body(lb.SINGLE, lb.track("Robyn", "Hang With Me"), listened_at=1700000000)
    (listen,) = single["payload"]
    assert set(listen) == {"listened_at", "track_metadata"}
    assert set(listen["track_metadata"]) == {"artist_name", "track_name", "additional_info"}
    assert set(listen["track_metadata"]["additional_info"]) == {"submission_client",
                                                                "submission_client_version"}
    assert lb.track("", "x") is None and lb.track("x", " ") is None
    assert lb.track("a" * 1000, "b").artist == "a" * lb.FIELD_MAX
    for bad in (-1, 0, float("nan"), float("inf"), 10 ** 9, "100", True):
        assert lb.track("a", "b", length=bad).length is None


def test_only_music_is_ever_told(tmp_path):
    song = str(tmp_path / "a.flac")
    assert lb.what_plays("local", song, {}) == song
    assert lb.what_plays("local", str(tmp_path / "A.MP3"), {}) == str(tmp_path / "A.MP3")
    for kind, key in (("live", 5), ("movie", 7), ("episode", 9), ("vod", 7), ("series", 3),
                      ("radio", "radio:abc"), ("podcast", "podcast:abc"), ("web", "https://y.example"),
                      ("recording", song), ("catchup", 5)):
        assert lb.what_plays(kind, key, _row()) is None, kind
    for key in (str(tmp_path / "film.mkv"), str(tmp_path / "film.mp4"), str(tmp_path / "book.m4b"),
                "a.mp3", "http://h.example/a.mp3", "smb://nas/a.mp3", ""):
        assert lb.what_plays("local", key, _row()) is None, key
    # A song of the home server's: what its row says.
    assert lb.what_plays("local", SONG, _row()) == lb.Track("Robyn", "Dancing On My Own",
                                                            "Body Talk", 100.0)
    assert lb.what_plays("local", SONG, _row(_artist="")) is None
    assert lb.what_plays("local", SONG, _row(_title="?", name="?")) is None


def test_a_files_own_tags_and_never_its_name(monkeypatch):
    from dopeiptv.core import audiotags
    tags = {}
    monkeypatch.setattr(audiotags, "probe",
                        lambda path, want_cover=False: audiotags.Probe(dict(tags), 212.0))
    assert lb.file_track("/m/01 - Robyn - Hang With Me.mp3") is None
    tags.update(artist="Robyn")
    assert lb.file_track("/m/01 - Robyn - Hang With Me.mp3") is None
    tags.update(title="Hang With Me", album="Body Talk")
    assert lb.file_track("/m/x.mp3") == lb.Track("Robyn", "Hang With Me", "Body Talk", 212.0)
    tags.pop("artist")
    tags.update(albumartist="Robyn")
    assert lb.file_track("/m/x.mp3").artist == "Robyn"


def test_the_answers_read():
    assert lb.read_validation({"code": 200, "valid": True, "user_name": " rob\x1b[31m "}) == "rob [31m"
    with pytest.raises(lb.ListenBrainzError) as e:
        lb.read_validation({"code": 200, "valid": False, "message": "Token invalid."})
    assert e.value.reason == lb.TOKEN
    for bad in (None, [], "x", {"valid": "true", "user_name": "a"}, {"valid": True},
                {"valid": True, "user_name": 5}):
        with pytest.raises(lb.ListenBrainzError) as e:
            lb.read_validation(bad)
        assert e.value.reason == lb.ANSWER
    assert lb.read_validation({"valid": True, "user_name": "u" * 500}) == "u" * lb.USER_MAX
    assert lb.read_submission({"status": "ok"})
    assert not any(lb.read_submission(x) for x in (None, {}, {"status": "OK"}, ["ok"], "ok"))


# -- the requests ------------------------------------------------------------------------------

def test_check_token_asks_listenbrainz_alone_with_the_token_in_its_header():
    net = fz.FakeNet(lambda a: json.dumps({"code": 200, "valid": True, "user_name": "rob"}))
    with net:
        assert lb.Client().validate("  " + TOKEN + "\n") == "rob"
    (asked,) = net.calls
    assert asked.method == "GET" and asked.url == "https://api.listenbrainz.org/1/validate-token"
    assert asked.headers["Authorization"] == f"Token {TOKEN}"
    assert asked.headers["User-Agent"] == f"dopeIPTV/{VERSION}"
    assert TOKEN not in asked.url and asked.body == b""
    assert not any(TOKEN in v for k, v in asked.headers.items() if k != "Authorization")


def test_a_listen_sent_is_the_body_and_nothing_else():
    net = fz.FakeNet(lambda a: json.dumps({"status": "ok"}))
    t = lb.track("Robyn", "Hang With Me", "Body Talk", 259)
    with net:
        lb.Client().submit(TOKEN, lb.SINGLE, t, 1700000000)
    (asked,) = net.calls
    assert asked.method == "POST" and asked.url == "https://api.listenbrainz.org/1/submit-listens"
    assert json.loads(asked.body) == lb.body(lb.SINGLE, t, 1700000000)
    assert asked.headers["Content-Type"] == "application/json"
    assert TOKEN not in asked.url and TOKEN.encode() not in asked.body


@pytest.mark.parametrize("answer, reason", [
    ((401, b'{"code": 401}'), lb.TOKEN), ((400, b"{}"), lb.TOKEN), ((429, b"{}"), lb.BUSY),
    ((503, b"down"), lb.NETWORK), ((302, {"Location": "https://evil.example/"}, b""), lb.ANSWER),
    ((200, b"<html>"), lb.ANSWER), ((200, b"[" * 5000 + b"]" * 5000), lb.ANSWER),
    ((200, b'{"x": "' + b"a" * (lb.ANSWER_MAX + 10) + b'"}'), lb.ANSWER),
    ((200, b'{"status": "no"}'), lb.ANSWER)])
def test_what_does_not_go_through_says_why(answer, reason):
    net = fz.FakeNet(lambda a: answer)
    with net, pytest.raises(lb.ListenBrainzError) as e:
        lb.Client().submit(TOKEN, lb.PLAYING_NOW, lb.track("a", "b"))
    assert e.value.reason == reason
    assert len(net.calls) == 1                     # a redirect is never followed


def test_offline_or_without_a_token_nothing_is_asked():
    net = fz.FakeNet(lambda a: b'{"status": "ok"}')
    with net:
        for bad in ("", "short", "has space in it", "x" * 200):
            with pytest.raises(lb.ListenBrainzError) as e:
                lb.Client().validate(bad)
            assert e.value.reason == lb.TOKEN
        offline.set_mode(offline.HAND)
        with pytest.raises(lb.ListenBrainzError) as e:
            lb.Client().submit(TOKEN, lb.SINGLE, lb.track("a", "b"), 1)
        assert e.value.reason == lb.OFFLINE
    assert net.calls == []


def test_the_token_never_reaches_the_log(caplog):
    from dopeiptv.core import log as app_log
    token = "Zq9-unique-listenbrainz-t0ken"
    net = fz.FakeNet(lambda a: (401, b"{}"))
    sender = lb.Sender()
    with net, caplog.at_level(logging.DEBUG, logger="dopeiptv"):
        assert not sender.send(lb.Job(token, lb.SINGLE, lb.track("a", "b"), "local", SONG, 1))
        assert not sender.send(lb.Job(token, lb.SINGLE, lb.track("a", "b"), "local", SONG, 1))
    assert token not in caplog.text and "token" in caplog.text
    assert caplog.text.count("not sent") == 2 and len(net.calls) == 2
    assert token not in app_log.redact(f"Authorization: Token {token} and {token}")


def test_the_sender_asks_again_as_it_sends():
    net = fz.FakeNet(lambda a: b'{"status": "ok"}')
    sender = lb.Sender()
    job = lb.Job(TOKEN, lb.SINGLE, lb.track("a", "b"), "local", SONG, 1)
    with net:
        privacy.set_private(True)
        assert not sender.send(job)
        privacy.set_private(False)
        offline.set_mode(offline.HAND)
        assert not sender.send(job)
        offline.set_mode(offline.OFF)
        assert net.calls == []
        assert sender.send(job)
    assert len(net.calls) == 1


# -- the window --------------------------------------------------------------------------------

def test_off_by_default_nothing_is_sent(app):
    for settings in ({}, {"listenbrainz_token": TOKEN},
                     {"listenbrainz_on": "true"}, {"listenbrainz_on": "true",
                                                   "listenbrainz_token": "not a token"}):
        w, clock = _window(app, **settings)
        w._lb_started(SONG, "x", _row(), "local")
        _play(w, clock, 300)
        w._lb_end()
        assert w._lb_sender.jobs == [] and w._lb_listening is None, settings


def test_a_song_is_told_as_it_starts_and_listened_to_once_half_has_played(app):
    w, clock = _on(app)
    w._lb_started(SONG, "Dancing On My Own", _row(), "local")
    (now,) = w._lb_sender.jobs
    assert now.listen_type == lb.PLAYING_NOW and now.token == TOKEN and now.listened_at is None
    assert now.track == lb.Track("Robyn", "Dancing On My Own", "Body Talk", 100.0)
    _play(w, clock, 45)
    assert len(w._lb_sender.jobs) == 1
    w._lb_paused(True)
    clock[0] += 600                         # paused ten minutes: not listening
    w._lb_paused(False)
    assert len(w._lb_sender.jobs) == 1
    _play(w, clock, 5)
    _, single = w._lb_sender.jobs
    assert single.listen_type == lb.SINGLE and isinstance(single.listened_at, int)
    _play(w, clock, 300)
    w._lb_end()
    assert len(w._lb_sender.jobs) == 2      # once


def test_a_song_stopped_early_is_no_listen(app):
    w, clock = _on(app)
    w._lb_started(SONG, "x", _row(_seconds=400.0), "local")
    _play(w, clock, 120)
    w._lb_end()
    _play(w, clock, 300)
    assert [j.listen_type for j in w._lb_sender.jobs] == [lb.PLAYING_NOW]
    # The next song ends the one before, with its last seconds counted.
    w._lb_started(SONG, "x", _row(_seconds=60.0), "local")
    _play(w, clock, 29)
    w._lb_started(SONG, "x", _row(), "local")
    assert [j.listen_type for j in w._lb_sender.jobs] == [lb.PLAYING_NOW] * 3
    w._lb_paused(False)
    _play(w, clock, 49)
    clock[0] += 1.0
    w._lb_end()                              # stopped right at half: its last second counts
    assert [j.listen_type for j in w._lb_sender.jobs][-1] == lb.SINGLE


def test_nothing_that_is_not_music(app):
    w, clock = _on(app)
    for kind, key in (("live", 5), ("movie", 7), ("episode", 9), ("radio", "radio:x"),
                      ("podcast", "podcast:x"), ("web", "https://www.youtube.com/watch?v=x"),
                      ("local", "/films/a.mkv")):
        w._lb_started(key, "x", _row(), kind)
        _play(w, clock, 300)
    w._lb_started(SONG, "x", _row(), "live", True)      # an archive's catch-up: never
    assert w._lb_sender.jobs == []


def test_a_private_playback_sends_nothing_to_its_end(app):
    w, clock = _on(app)
    privacy.set_private(True)
    w._lb_started(SONG, "x", _row(), "local")
    _play(w, clock, 300)
    assert w._lb_sender.jobs == []
    # Begun private and private viewing turned off meanwhile: still nothing.
    privacy.playback_started("local", SONG)
    privacy.set_private(False)
    w._lb_started(SONG, "x", _row(), "local")
    _play(w, clock, 300)
    assert w._lb_sender.jobs == []
    privacy.playback_stopped()
    # Turned on halfway through: nothing more of that song, though it ends.
    w._lb_started(SONG, "x", _row(), "local")
    assert len(w._lb_sender.jobs) == 1
    _play(w, clock, 20)
    privacy.set_private(True)
    _play(w, clock, 5)
    privacy.set_private(False)
    _play(w, clock, 300)
    w._lb_end()
    assert [j.listen_type for j in w._lb_sender.jobs] == [lb.PLAYING_NOW]


def test_offline_sends_nothing(app):
    w, clock = _on(app)
    offline.set_mode(offline.HAND)
    w._lb_started(SONG, "x", _row(), "local")
    _play(w, clock, 300)
    assert w._lb_sender.jobs == []
    offline.set_mode(offline.OFF)
    w._lb_started(SONG, "x", _row(), "local")
    _play(w, clock, 10)
    offline.set_mode(offline.HAND)
    _play(w, clock, 300)
    assert [j.listen_type for j in w._lb_sender.jobs] == [lb.PLAYING_NOW]


def test_a_files_tags_read_off_the_windows_thread(app, monkeypatch, tmp_path):
    from dopeiptv.core import audiotags
    from dopeiptv.ui import mw_listenbrainz as mlb
    ran = []

    def run_async(pool, fn, done, fail, *args):
        ran.append(fn)
        done(fn(*args))
    monkeypatch.setattr(mlb, "run_async", run_async)
    tags = {"artist": "Robyn", "title": "Hang With Me"}
    monkeypatch.setattr(audiotags, "probe",
                        lambda path, want_cover=False: audiotags.Probe(dict(tags), 70.0))
    w, clock = _on(app)
    song = str(tmp_path / "x.mp3")
    w._lb_started(song, "x", {"_path": song, "_kind": "local"}, "local")
    assert ran == [lb.file_track]
    (now,) = w._lb_sender.jobs
    assert now.track == lb.Track("Robyn", "Hang With Me", "", 70.0) and now.key == song
    _play(w, clock, 35)
    assert [j.listen_type for j in w._lb_sender.jobs] == [lb.PLAYING_NOW, lb.SINGLE]
    tags.pop("title")                       # no title of its own: not told at all
    w._lb_started(song, "x", {"_path": song}, "local")
    _play(w, clock, 300)
    assert len(w._lb_sender.jobs) == 2 and w._lb_listening is None


def test_the_card_off_by_default_and_its_commit(app):
    from PyQt6.QtWidgets import QDialog, QLineEdit

    from dopeiptv.ui.settings_follow import ShownControls
    from dopeiptv.ui.settings_ui import SettingsPage, ToggleSwitch
    w, _clock = _window(app)
    page, parent = SettingsPage("integrations", "Integrations", ""), QDialog()
    page.setParent(parent)
    ctx = SimpleNamespace(own=lambda: None, soon=None, shown=ShownControls(w.settings))
    commit = w._build_listenbrainz_card(page, ctx)
    (switch,) = page.findChildren(ToggleSwitch)
    (field,) = page.findChildren(QLineEdit)
    assert not switch.isChecked() and field.echoMode() == QLineEdit.EchoMode.Password
    put = []
    commit(lambda k, v: put.append((k, v)))
    assert put == []                         # nothing changed: nothing written
    switch.setChecked(True)
    field.setText(f"  {TOKEN} ")
    commit(lambda k, v: put.append((k, v)))
    assert put == [("listenbrainz_on", "true"), ("listenbrainz_token", TOKEN)]


# -- a login like the others -------------------------------------------------------------------

def test_the_token_is_a_profiles_own_login(tmp_path):
    from PyQt6.QtCore import QSettings

    from dopeiptv.core import backup, profiles, restore_words, site_out, sync
    for key in (lb.ON_KEY, lb.TOKEN_KEY, lb.USER_KEY):
        assert profiles.is_own(key), key
        assert not sync.syncable(key), key
    assert lb.TOKEN_KEY in backup.LOGIN_SETTINGS and lb.TOKEN_KEY in backup.SIGN_INS
    assert lb.TOKEN_KEY in restore_words.SWITCHES
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    s.setValue(f"profiles/kid/{lb.TOKEN_KEY}", TOKEN)
    s.setValue(f"profiles/kid/{lb.USER_KEY}", "rob")
    s.sync()
    logins = site_out.account_logins(s)
    assert TOKEN in logins and "rob" not in logins


def test_a_backup_holds_it_only_with_a_password_and_names_it(tmp_path):
    from PyQt6.QtCore import QSettings

    from dopeiptv.core import backup
    from dopeiptv.i18n import tr
    from dopeiptv.ui.dialogs import RestoreBackupDialog
    src = {name: QSettings(str(tmp_path / f"src-{name}.ini"), QSettings.Format.IniFormat)
           for name in backup.STORES}
    m = src["main"]
    m.setValue("theme", "nord")
    m.setValue(f"profiles/me/{lb.TOKEN_KEY}", TOKEN)
    m.setValue(f"profiles/me/{lb.ON_KEY}", "true")
    m.setValue(f"profiles/me/{lb.USER_KEY}", "rob")
    m.sync()
    doc = backup.collect(src, VERSION)
    path = str(tmp_path / "b.json")
    backup.write(path, backup.for_file(doc))
    assert TOKEN not in open(path, encoding="utf-8").read()
    b = backup.parse(doc)
    risky = backup.risky(b)
    assert (lb.TOKEN_KEY, "") in risky
    lines = RestoreBackupDialog.risky_lines(risky, [])
    assert tr("restore_listenbrainz") in lines and TOKEN not in json.dumps(lines)
    # Unticked, this computer's own sign-in stays, its switch and name with it.
    assert backup._WITH[lb.TOKEN_KEY] == (lb.ON_KEY, lb.USER_KEY)
    got = backup.without(b)
    assert not any(k.endswith(lb.TOKEN_KEY) or k.endswith(lb.ON_KEY)
                   for k in got.stores["main"])


# -- music beside a video (ui/mw_side_music.py) ------------------------------------------------

SIDE = "srvmusic:" + "b" * 32 + "/al_" + "3" * 20 + "/t_" + "4" * 20 + ".flac"


def test_a_song_beside_a_video_is_followed_on_its_own(app):
    """The player's song and the one beside a video each their own listen:
    the player's ending leaves the other counting."""
    w, clock = _on(app)
    w._lb_started(SONG, "x", _row(), "local")
    w._lb_side_song(SIDE, _row(_title="Hang With Me", name="Hang With Me"))
    assert [j.listen_type for j in w._lb_sender.jobs] == [lb.PLAYING_NOW, lb.PLAYING_NOW]
    assert w._lb_sender.jobs[1].track.title == "Hang With Me"
    w._lb_end()                              # the player's song stopped
    assert w._lb_listening is None and w._lb_side_listening is not None
    _play(w, clock, 55)
    singles = [j for j in w._lb_sender.jobs if j.listen_type == lb.SINGLE]
    assert [j.track.title for j in singles] == ["Hang With Me"]
    w._lb_side_paused(True)                  # paused beside the video: not listening
    w._lb_end(side=True)
    assert w._lb_side_listening is None and len(singles) == 1


def test_a_song_moved_beside_a_video_keeps_its_listen(app):
    """A video over a song: the song goes on beside it, and its listen with
    it - not told as playing again, the seconds before the move counted."""
    w, clock = _on(app)
    w._lb_started(SONG, "x", _row(), "local")
    _play(w, clock, 30)
    w._lb_side_song(SONG, _row(), carry=True)
    w._lb_started("/films/film.mkv", "Film", {"name": "Film"}, "local")   # the video's own start
    assert w._lb_listening is None and w._lb_side_listening is not None
    assert [j.listen_type for j in w._lb_sender.jobs] == [lb.PLAYING_NOW]
    _play(w, clock, 25)                      # 55 s of a 100 s song in all
    assert [j.listen_type for j in w._lb_sender.jobs] == [lb.PLAYING_NOW, lb.SINGLE]


def test_a_song_back_in_the_player_keeps_its_listen(app):
    """The video gone, the song beside it goes back into the player: its
    listen with it - not told as playing again, the seconds on both sides of
    the move counted as one listen, told once."""
    w, clock = _on(app)
    w._lb_side_song(SONG, _row())
    _play(w, clock, 30)
    cur = w._lb_side_listening
    w._lb_side_away()
    assert w._lb_side_listening is None
    w._lb_started(SONG, "x", _row(), "local")       # the player's start of it
    assert w._lb_listening is cur and w._lb_coming_back is None
    assert [j.listen_type for j in w._lb_sender.jobs] == [lb.PLAYING_NOW]
    _play(w, clock, 25)                             # 55 s of a 100 s song in all
    assert [j.listen_type for j in w._lb_sender.jobs] == [lb.PLAYING_NOW, lb.SINGLE]
    # Another song started in the player meanwhile: a listen of its own.
    w._lb_side_song(SIDE, _row(_title="Hang With Me", name="Hang With Me"))
    other = w._lb_side_listening
    w._lb_side_away()
    w._lb_started(SONG, "x", _row(), "local")
    assert w._lb_listening is not other and w._lb_coming_back is None


def test_a_song_beside_a_video_is_not_told_while_viewing_privately(app, monkeypatch):
    w, clock = _on(app)
    monkeypatch.setattr(lb, "allowed", lambda kind, key: False)
    w._lb_side_song(SIDE, _row())
    _play(w, clock, 120)
    w._lb_end(side=True)
    assert w._lb_sender.jobs == []
