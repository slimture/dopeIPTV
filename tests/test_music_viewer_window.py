"""Who this computer is on the paired home server, in a real window
(offscreen; the server's side stood in for at the link's one request -
ui/mw_music_viewer.py, ui/server_viewer_dialog.py): nobody chosen, nothing
pops up - the server's Playlists and the left column ask -, a profile with
a PIN asked for it, a wrong one said and asked again; chosen, what is that
viewer's shows - playlists, starred songs, the avatar beside PLAYLISTS -
and is changed on the server alone, one change at a time, a playlist a
phone changed meanwhile read again and said; this computer's own playlists
never touched; Now playing's star for a server song; a choice gone on the
server asked for again; a namesake chosen without a question; a server not
reached and one that keeps no playlists."""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import hashlib, json, os, re, sys, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
tmp = tempfile.mkdtemp()
os.environ["XDG_CACHE_HOME"] = os.path.join(tmp, "cache")
from types import SimpleNamespace
from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtTest import QTest
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tmp)
from PyQt6.QtWidgets import QApplication, QMenu
app = QApplication.instance() or QApplication([])

from dopeiptv.core import server_link, server_songs, server_viewer
from dopeiptv.core.profiles import Profile
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import set_language, tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window as mw
from dopeiptv.ui import message_box, profiles_ui, server_viewer_dialog
from dopeiptv.ui import mw_music_server as ms
from dopeiptv.ui.mw_home_server import error_words
from dopeiptv.ui.mw_music_lists import song_id

set_language("en")


def flac(path, fields, seconds=185):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    def block(kind, data, last=False):
        return bytes([kind | (0x80 if last else 0)]) + len(data).to_bytes(3, "big") + data
    info = bytearray(34)
    info[10:18] = ((44100 << 44) | (1 << 41) | (15 << 36) | (44100 * seconds)).to_bytes(8, "big")
    vendor = b"ref"
    body = len(vendor).to_bytes(4, "little") + vendor + len(fields).to_bytes(4, "little")
    for f in fields:
        f = f.encode()
        body += len(f).to_bytes(4, "little") + f
    with open(path, "wb") as fh:
        fh.write(b"fLaC" + block(0, bytes(info)) + block(4, body, last=True))


lib = os.path.join(tmp, "Musik")
for n, title in enumerate(["Första", "Andra"], 1):
    flac(os.path.join(lib, "Kent", "Isola", f"{n:02d} {title}.flac"),
         ["ARTIST=Kent", "ALBUM=Isola", f"TITLE={title}", f"TRACKNUMBER={n}", "DATE=1997"])

SID = "f" * 32
AL1, AL2 = "al_" + "1" * 20, "al_" + "2" * 20
tid = lambda n: "t_" + f"{n:020x}"
albums = [server_songs.AlbumRow(AL1, "Robyn"), server_songs.AlbumRow(AL2, "Bob Hund")]
songs = [server_songs.SongRow(tid(1), AL1, "Honey", "Robyn", "Honey", 1, 1, "2018", 240.0, "flac"),
         server_songs.SongRow(tid(2), AL1, "Missing U", "Robyn", "Honey", 1, 2, "2018", 200.0, "flac"),
         server_songs.SongRow(tid(3), AL2, "Tralala", "Bob Hund", "Omslag", 1, 1, "1996", 180.0, "mp3")]
server_songs.look = lambda p: server_songs.State(False, False, False, 2, 2, 3, stars=True)
server_songs.catalogue = lambda p: server_songs.tracks_of(p.sid, albums, songs)
server_songs.cover = lambda p, t: None


class Home:
    # The server's side of who a device is and what is theirs, as its API says it.
    def __init__(self):
        self.people = [
            {"id": "anna", "name": "Anna", "colour": "green", "emoji": None, "kids": False, "pin": True},
            {"id": "bo", "name": "Bo", "colour": "teal", "emoji": None, "kids": False, "pin": False},
            {"id": "lisa", "name": "Lisa", "colour": "pink", "emoji": "🦊", "kids": True, "pin": False}]
        self.pins = {"anna": "4321"}
        self.chosen = ""
        self.wait = 0
        self.lists = {"anna": {"Morgon": [tid(1), tid(3)], "Star": [tid(2)]},
                      "bo": {"Bos": [tid(3)]}, "lisa": {}}
        self.stars = {"anna": [tid(2)], "bo": [], "lisa": []}
        self.asked = []
        self.fail = ""

    def refuse(self, status, code, **more):
        raise server_link.error_of(status, {"error": {"code": code, "message": code, **more}})

    @staticmethod
    def lid(name):
        return "ml_" + hashlib.sha1(name.encode()).hexdigest()[:20]

    @staticmethod
    def rev(name, tracks):
        return hashlib.sha1(json.dumps([name, tracks]).encode()).hexdigest()[:16]

    def row(self, name, tracks):
        return {"id": self.lid(name), "name": name, "tracks": len(tracks),
                "revision": self.rev(name, tracks), "cover": None}

    def mine(self):
        if not self.chosen:
            self.refuse(409, "no_profile")
        return self.lists[self.chosen], self.stars[self.chosen]

    def named(self, lists, lid, rev):
        name = next((n for n in lists if self.lid(n) == lid), None)
        if name is None:
            self.refuse(404, "not_found")
        if rev != self.rev(name, lists[name]):
            self.refuse(409, "changed")
        return name

    def request(self, paired, method, path, body=None, expected=(200,), **_k):
        route, _, query = path.partition("?")
        args = dict(p.split("=", 1) for p in query.split("&") if "=" in p)
        said = [method, route]
        if route == "/api/v1/viewer" and isinstance(body, dict):
            said.append({"profile": body.get("profile"), "pin": "pin" in body})
        self.asked.append(said)
        if self.fail == "down":
            raise server_link.LinkError(server_link.UNREACHABLE)
        if route == "/api/v1/viewers":
            if self.fail == "old":
                self.refuse(404, "not_found")
            return {"items": self.people, "chosen": self.chosen or None}
        if route == "/api/v1/viewer" and method == "PUT":
            who = next((p for p in self.people if p["id"] == body.get("profile")), None)
            if who is None:
                self.refuse(404, "not_found")
            pin = self.pins.get(who["id"])
            if pin:
                if self.wait:
                    self.refuse(429, "pin_wait", wait=self.wait)
                if "pin" not in body:
                    self.refuse(403, "pin_needed")
                if body["pin"] != pin:
                    self.refuse(403, "pin_wrong", wait=0)
            self.chosen = who["id"]
            return {"profile": who}
        root = "/api/v1/music"
        if not route.startswith(root):
            self.refuse(404, "not_found")
        rest = route[len(root):]
        lists, stars = self.mine()
        if rest == "/playlists" and method == "GET":
            return {"items": [self.row(n, t) for n, t in lists.items()]}
        if rest == "/tracks" and method == "GET":
            name = next((n for n in lists if self.lid(n) == args.get("playlist")), None)
            if name is None:
                self.refuse(404, "not_found")
            return {"items": [{"id": t} for t in lists[name]]}
        if rest == "/playlists" and method == "POST":
            if any(body["name"].casefold() == n.casefold() for n in lists):
                self.refuse(409, "exists")
            lists[body["name"]] = list(body["tracks"])
            return self.row(body["name"], lists[body["name"]])
        if rest.startswith("/playlists/") and method == "PUT":
            name = self.named(lists, rest.rpartition("/")[2], body.get("revision"))
            if any(body["name"].casefold() == n.casefold() for n in lists if n != name):
                self.refuse(409, "exists")
            kept = {(body["name"] if n == name else n): (list(body["tracks"]) if n == name else t)
                    for n, t in lists.items()}
            lists.clear()
            lists.update(kept)
            return self.row(body["name"], lists[body["name"]])
        if rest.startswith("/playlists/") and method == "DELETE":
            del lists[self.named(lists, rest.rpartition("/")[2], args.get("revision"))]
            return None
        if rest == "/favorites" and method == "GET":
            return {"tracks": list(stars)}
        if rest.startswith("/favorites/"):
            t = rest.rpartition("/")[2]
            if t in stars:
                stars.remove(t)
            if method == "PUT":
                stars.insert(0, t)
            return None
        self.refuse(404, "not_found")


home = Home()
server_link.request = home.request


class Relay:
    made = 0

    def music_url(self, t, fmt):
        Relay.made += 1
        return f"http://127.0.0.1:1/k{Relay.made}/{t}.{fmt}"

    def owns(self, url):
        return str(url).startswith("http://127.0.0.1:1/")


# The questions the person is asked, answered here: which profile, a PIN, a
# name, a yes - and every warning and passing word kept.
shown, picks, pins_asked, pin_answers, warnings, texts, toasts = [], [], [], [], [], [], []


def fake_exec(self):
    shown.append([[t.profile.name, t.current, t.accessibleDescription()] for t in self.tiles])
    want = picks.pop(0)
    if want is None:
        self.reject()
        return 0
    next(t for t in self.tiles if t.profile.name == want).click()
    return self.result()


def fake_pin(parent, title, text, longest=12):
    pins_asked.append([title, text])
    return pin_answers.pop(0)


server_viewer_dialog.ViewerDialog.exec = fake_exec
profiles_ui.ask_pin = fake_pin
message_box.warning = lambda parent, title, text: warnings.append([title, text])
message_box.get_text = lambda parent, title, label, text="", **k: texts.pop(0)
message_box.confirm = lambda *a, **k: True

s = QSettings(os.path.join(tmp, "s.ini"), QSettings.Format.IniFormat)
s.setValue("local_dirs", json.dumps([lib]))
store = PlaylistStore(s)
w = mw.MainWindow(DemoClient(), s, store)
if w.player is None:
    print("SKIP: no embedded player here")
    sys.exit(0)
w.show()
out = {}


def pump(n=10):
    for _ in range(n):
        app.processEvents()
        time.sleep(0.01)


def until(cond, secs=20.0):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if cond():
            return True
        pump(3)
    return bool(cond())


def settle():
    # Every change sent and its answer in.
    until(lambda: not w._mu_book_busy and not w.__dict__.get("_mu_book_ops") and not w._mu_who_busy)
    pump(5)


pump(20)
plays = []


def play(url, title, *a, **k):
    plays.append([url, title])
    w.player.current_url = url
    return True


w.player.play = play
w.player.set_replaygain = lambda mode: None
w.wake.acquire = lambda *a, **k: None
w._show_toast = lambda words, *a, **k: toasts.append(words)
paired = SimpleNamespace(sid=SID, name="NAS", kids=False, may=lambda scope: scope == "watch")
relay = Relay()
w._hs_paired = lambda: paired
w._hs_relay_for = lambda _p: relay
w._hs_relay = relay
w._hs_hold_relay = lambda: None
w._apply_sidebar_chrome(False)
KEY = "home_server_viewer"
# A PIN kept would stand alone as a value; within a token or a time of the
# settings' own ("...17975043210") its digits are chance, not a PIN.
kept_alone = lambda pin, text: re.search(rf"(?<![0-9A-Za-z]){pin}(?![0-9A-Za-z])", text) is not None

w._show_place("music")
page, libs, side = w._mu_page, w._mu_side_libs, w._mu_side_lists
until(lambda: w._mu_lib is not None and len(w._mu_tracks) == 2 and libs.isVisible())
w._mu_library_pick(ms.SERVER)
until(lambda: w._mu_at == ms.SERVER and len(page.view.items()) == 2)
until(lambda: w._mu_who_state == "ask")
pump(5)
shelf = w._mu_shelf(ms.SERVER)
track = lambda n: next(t for t in shelf.tracks if tid(n) in t.path)
path = lambda n: track(n).path
key = lambda n: song_id(path(n))
rows = lambda: [side.item(i).text() for i in range(side.count())]
cards = lambda: [c.title for c in page.view.items()]
note = lambda: [page.note.text(), page.note_btn.isVisible() and page.note_btn.text()]
calls = lambda: [a for a in home.asked if a[1] == "/api/v1/viewer"]
sent = lambda: len([a for a in home.asked if a[0] != "GET"])

# Nobody is chosen: nothing pops up - the Playlists and the left column ask.
w._mu_section_picked("lists")
pump(5)
out["nobody"] = [page.header.switch.keys(), cards(), note(), rows(), w._mu_side_who.isVisible(),
                 w._mu_side_add.isVisible(), page.new_list.isVisible(), list(shown), list(pins_asked),
                 w.settings.value(KEY, ""),
                 sorted({a[1] for a in home.asked if "/viewer" in a[1] or "/music" in a[1]}), sent(),
                 w._mu_who_known(), w._mu_who_words()]
w._mu_section_picked("songs")
out["nobody_songs"] = [page.view.stars_shown(), cards()]
w._mu_section_picked("lists")

# The window of them closed: nothing changes.
picks.append(None)
QTest.mouseClick(page.note_btn, Qt.MouseButton.LeftButton)
until(lambda: len(shown) == 1)
pump(5)
out["closed"] = [shown[0], w._mu_who_state, home.chosen, calls()]

# Anna while wrong tries make her PIN wait: said, nobody chosen.
home.wait = 30
picks.append("Anna")
pin_answers.append("4321")
QTest.mouseClick(side.viewport(), Qt.MouseButton.LeftButton,
                 pos=side.visualItemRect(side.item(0)).center())
until(lambda: len(warnings) == 1)
pump(5)
out["wait"] = [warnings[-1], w._mu_who_state, home.chosen, side.currentRow()]
home.wait = 0

# Anna: her PIN asked for, a wrong one said and asked again, then she is chosen.
picks.append("Anna")
pin_answers.extend(["0000", "4321"])
w._mu_who_choose()
until(lambda: w._mu_who_state == "ready")
pump(5)
w.settings.sync()
with open(os.path.join(tmp, "s.ini"), encoding="utf-8", errors="replace") as fh:
    kept_file = fh.read()
out["chosen"] = [len(shown), list(pins_asked), warnings[1:], home.chosen, w.settings.value(KEY, ""),
                 calls(), w._mu_who_words(), w._mu_who_known(), kept_alone("4321", kept_file),
                 kept_alone("0000", kept_file)]

# What is hers shows: her playlists (the old phones' "Star" is her stars), the avatar.
out["hers"] = [cards(), rows(), w._mu_side_who.isVisible(), w._mu_side_who.accessibleName(),
               w._mu_side_who.toolTip(), w._mu_side_add.isVisible(), page.new_list.isVisible(),
               note(), not w._mu_side_who.icon().isNull()]
w._mu_side_pick(side.item(1))
pump(5)
out["morgon"] = [cards(), list(w._mu_open), side.currentRow(), page.head.isVisible()]
w._mu_side_pick(side.item(0))
pump(5)
out["starred"] = [cards(), list(w._mu_open)]
w._mu_section_picked("songs")
pump(5)
out["songs"] = [page.view.stars_shown(), sorted(page.view.favorites) == [key(2)]]

# Settings' row hears of a change.
told = []
w._mu_who_wanted(lambda: told.append(1))

# A star shows at once and is sent; one taken away the same.
n = sent()
w._mu_toggle_star(path(1))
out["star_at_once"] = [key(1) in w._mu_stars(), key(1) in page.view.favorites]
settle()
w._mu_toggle_star(path(2))
settle()
out["stars"] = [list(home.stars["anna"]), w._mu_stars() == [key(1)],
                sorted(page.view.favorites) == [key(1)], sent() - n, len(told) >= 2]
w._mu_who_wanted(None)
heard = len(told)

# A playlist made, filled, renamed - on the server.
w._mu_section_picked("lists")
texts.append(("  Kväll ", True))
page.new_list.click()
settle()
view = page.view
out["made"] = [list(home.lists["anna"]), rows(),
               view.currentIndex().isValid() and view.items()[view.currentIndex().row()].title]
w._mu_add_list("Kväll", [track(3), track(3)])
settle()
texts.append(("Natt", True))
w._mu_name_list(old="Kväll")
settle()
out["renamed"] = [list(home.lists["anna"].get("Natt") or ()), "Kväll" in home.lists["anna"], rows(),
                  toasts[-1], list(w._mu_lists())]

# A name another has, and the old phones' own: refused here, nothing sent.
n, was = sent(), len(warnings)
for name in ("morgon", "Star"):
    texts.append((name, True))
    w._mu_name_list()
settle()
out["taken"] = [sent() - n, warnings[was:]]

# A song moved up, one taken out, a playlist removed.
w._mu_edit_list("Morgon", path(3), -1)
settle()
moved = list(home.lists["anna"]["Morgon"])
w._mu_edit_list("Morgon", path(1), 0)
settle()
w._mu_delete_list("Natt")
settle()
out["edited"] = [moved, list(home.lists["anna"]["Morgon"]), list(home.lists["anna"]), rows()]

# A phone changed the playlist meanwhile: said, read again, and then it fits.
home.lists["anna"]["Morgon"] = [tid(3), tid(2)]
n = len(toasts)
w._mu_add_list("Morgon", [track(1)])
settle()
out["stale"] = [toasts[n:], list(home.lists["anna"]["Morgon"]), w._mu_lists()["Morgon"] == [key(3), key(2)]]
w._mu_add_list("Morgon", [track(1)])
settle()
out["again"] = [toasts[-1], list(home.lists["anna"]["Morgon"])]

# Add to playlist offers the playlists of the song's own library.
def offered(tracks):
    m = QMenu()
    w._mu_list_choices(m, tracks)
    return [a.text() for a in m.actions() if a.text()]


own_track = next(t for t in w._mu_shelf(ms.OWN).tracks if t.title == "Första")
out["offered"] = [offered([track(1)]), offered([own_track])]

# This computer's own are never touched, and show with its library.
w._mu_library_pick(ms.OWN)
pump(5)
out["own"] = [w._mu_lists(), w._mu_stars(), rows(), w._mu_side_who.isVisible(),
              w.settings.value("music_lists", "{}"), w.settings.value("music_stars", "[]"),
              w._mu_all_stars() == [key(1)]]
w._mu_library_pick(ms.SERVER)
until(lambda: w._mu_at == ms.SERVER and bool(page.view.items()))
settle()

# A song of the server's plays: its star and Add to playlist are hers.
w._mu_section_picked("albums")
pump(5)
w._mu_activate(next(c for c in page.view.items() if c.title == "Honey"))
page.head.play.emit()
pump(10)
np = w.player.now_playing()
controls = w.player._np_card.controls
out["now"] = [np.title, np.stars, key(1) in np.favorites, controls.star.isVisible(),
              controls.add.isVisible(), [r.key for r in np.songs]]
w._mu_player_action("star", -1)
settle()
np = w.player.now_playing()
out["now_star"] = [list(home.stars["anna"]), key(1) in np.favorites, np.stars]
n = sent()
controls.tracks.star.emit(0)        # a song to come shows the server's mark, no star
settle()
out["coming"] = [sent() - n, list(home.stars["anna"])]

# The choice is gone on the server (her PIN changed there): asked for again.
home.chosen = ""
n = len(toasts)
w._mu_toggle_star(path(3))
settle()
np = w.player.now_playing()
out["gone"] = [toasts[n:], w._mu_who_state, w._mu_stars(), w._mu_lists(), np.stars,
               list(home.stars["anna"]), len(shown), w._mu_who_known(), w._mu_who_words()]
w._mu_section_picked("lists")
pump(5)
out["gone_lists"] = [cards(), note(), rows(), w._mu_side_who.isVisible(), len(told) == heard]

# Another profile of this computer's, the namesake of one there: no question.
w.settings.remove(KEY)
w._profile = lambda: Profile("p2", "bo")
w._profile_many = lambda: True
asked, pinned = len(shown), len(pins_asked)
w._mu_who_look()
until(lambda: w._mu_who_state == "ready")
settle()
out["namesake"] = [home.chosen, w.settings.value(KEY, ""), rows(), len(shown) - asked,
                   len(pins_asked) - pinned, calls()[-1], w._mu_who_words(), cards()]

# The server not reached: its playlists say so, nothing else does.
home.fail = "down"
n = len(toasts)
w._mu_who_reset(w._mu_who_key())
w._mu_who_look(force=True)
until(lambda: w._mu_who_state == "error")
pump(5)
out["down"] = [note(), toasts[n:], "lists" in page.header.switch.keys(), rows(),
               note()[0] == error_words("unreachable")]

# A server that keeps nothing by profile: no playlists at all.
home.fail = "old"
w._mu_who_reset(w._mu_who_key())
w._mu_who_look(force=True)
until(lambda: w._mu_who_state == "none")
pump(5)
out["old"] = [page.header.switch.keys(), w._mu_section(), side.isVisible(),
              w._mu_side_title.isVisible(), page.new_list.isVisible()]
home.fail = ""

# The window of them itself: tiles, the one in use marked, arrows and Enter.
people = server_viewer.read_viewers({"items": home.people}).items
dlg = server_viewer_dialog.ViewerDialog(w, "Home server · NAS", people, "bo")
dlg.show()
pump(5)
focus = lambda: next((t.profile.name for t in dlg.tiles if t.hasFocus()), "")
first = focus()
QTest.keyClick(dlg, Qt.Key.Key_Right)
right = focus()
QTest.keyClick(dlg, Qt.Key.Key_Left)
QTest.keyClick(dlg, Qt.Key.Key_Left)
left = focus()
QTest.keyClick(dlg, Qt.Key.Key_Return)
out["dialog"] = [[[t.accessibleName(), t.accessibleDescription()] for t in dlg.tiles],
                 first, right, left, dlg.picked.name, dlg.result(), dlg.intro.text(),
                 dlg.windowTitle()]
print("RESULT " + json.dumps(out))
"""

SID = "f" * 32
CHOOSE = "Choose who you are…"
NONE = "Choose who you are on the home server to see your playlists and favorite songs."


def _tid(n: int) -> str:
    return "t_" + f"{n:020x}"


@pytest.fixture(scope="module")
def seen():
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""))
    r = subprocess.run([sys.executable, "-c", _CHILD], env=env, capture_output=True,
                       text=True, timeout=240, cwd=ROOT)
    if "SKIP:" in r.stdout:
        pytest.skip("no embedded player here")
    line = next((x for x in r.stdout.splitlines() if x.startswith("RESULT ")), None)
    assert line, r.stdout[-3000:] + r.stderr[-6000:]
    return json.loads(line[len("RESULT "):])


def test_nobody_chosen_nothing_pops_up_and_the_playlists_ask(seen):
    (sections, cards, note, rows, avatar, add, new_list, shown, pins, kept, asked, sent,
     known, words) = seen["nobody"]
    assert sections == ["albums", "artists", "songs", "lists", "queue"]
    assert cards == [] and note == [NONE, CHOOSE]
    assert rows == [CHOOSE] and not avatar and not add and not new_list
    assert shown == [] and pins == [], "nothing asks by itself"
    assert kept == "" and asked == ["/api/v1/viewers"] and sent == 0
    assert known and words == ""
    stars, songs = seen["nobody_songs"]
    assert not stars and len(songs) == 3


def test_the_window_of_them_closed_changes_nothing(seen):
    tiles, state, chosen, calls = seen["closed"]
    assert tiles == [["Anna", False, "PIN"], ["Bo", False, ""], ["Lisa", False, "Kids"]]
    assert state == "ask" and chosen == "" and calls == []


def test_a_pin_that_has_to_wait_is_said_and_nobody_is_chosen(seen):
    (title, text), state, chosen, row = seen["wait"]
    assert title == "Anna" and text == "Too many wrong tries. Try again in 30 s."
    assert state == "ask" and chosen == "" and row == -1


def test_a_pin_is_asked_for_and_a_wrong_one_asked_again(seen):
    (windows, pins, warned, chosen, kept, calls, words, known, pin_kept,
     wrong_kept) = seen["chosen"]
    assert windows == 3
    assert pins == [["Anna", "Enter the PIN for Anna:"]] * 3
    assert warned == [["Anna", "Wrong PIN."]]
    assert chosen == "anna" and kept == f"{SID}:anna" and words == "Anna" and known
    assert calls == [["PUT", "/api/v1/viewer", {"profile": "anna", "pin": True}]] * 3
    assert not pin_kept and not wrong_kept, "a PIN is never kept"


def test_what_is_the_viewer_s_shows(seen):
    cards, rows, avatar, name, tip, add, new_list, note, drawn = seen["hers"]
    assert cards == ["★ Favorite songs", "Morgon"], "the old phones' Star is her stars"
    assert rows == ["Favorite songs", "Morgon"]
    assert avatar and drawn and add and new_list
    assert name == tip == "You are Anna on the home server. Select to change."
    assert note == ["", False]
    cards, opened, row, head = seen["morgon"]
    assert cards == ["Honey", "Tralala"] and opened == ["list", "Morgon"] and row == 1 and head
    cards, opened = seen["starred"]
    assert cards == ["Missing U"] and opened == ["list", ""]
    assert seen["songs"] == [True, True]


def test_a_star_shows_at_once_and_is_kept_on_the_server(seen):
    assert seen["star_at_once"] == [True, True]
    stars, mine, drawn, sent, told = seen["stars"]
    assert stars == [_tid(1)] and mine and drawn and sent == 2
    assert told, "Settings' row hears of what changes"


def test_a_playlist_is_made_filled_and_renamed_there(seen):
    names, rows, current = seen["made"]
    assert names == ["Morgon", "Star", "Kväll"], "its name as one line"
    assert rows == ["Favorite songs", "Kväll", "Morgon"] and current == "Kväll"
    songs, old, rows, toast, mine = seen["renamed"]
    assert songs == [_tid(3)] and not old, "a song once, however often it is added"
    assert rows == ["Favorite songs", "Morgon", "Natt"] and mine == ["Morgon", "Natt"]
    assert toast == "Added to “Kväll”"


def test_a_name_taken_is_refused_here(seen):
    sent, warned = seen["taken"]
    assert sent == 0
    assert [w[1] for w in warned] == ["A playlist with that name already exists."] * 2


def test_songs_are_moved_and_taken_out_and_a_playlist_removed(seen):
    moved, after, names, rows = seen["edited"]
    assert moved == [_tid(3), _tid(1)] and after == [_tid(3)]
    assert names == ["Morgon", "Star"] and rows == ["Favorite songs", "Morgon"]


def test_a_playlist_changed_meanwhile_is_said_and_read_again(seen):
    toasts, there, read = seen["stale"]
    assert toasts == ["The playlist changed on another device. Please try again."]
    assert there == [_tid(3), _tid(2)] and read, "nothing of the phone's change is lost"
    toast, there = seen["again"]
    assert toast == "Added to “Morgon”" and there == [_tid(3), _tid(2), _tid(1)]


def test_each_library_s_playlists_are_its_own(seen):
    server, own = seen["offered"]
    assert server == ["New playlist…", "Morgon"] and own == ["New playlist…"]
    lists, stars, rows, avatar, kept_lists, kept_stars, every = seen["own"]
    assert lists == {} and stars == [] and rows == ["Favorite songs"] and not avatar
    assert kept_lists == "{}" and kept_stars == "[]", "this computer's own are never touched"
    assert every


def test_now_playing_s_star_is_the_viewer_s(seen):
    title, stars, starred, star, add, coming = seen["now"]
    assert title == "Honey" and stars and starred and star and add and coming == [""]
    there, starred, stars = seen["now_star"]
    assert there == [] and not starred and stars
    sent, there = seen["coming"]
    assert sent == 0 and there == [], "the server's mark is no star"


def test_a_choice_gone_on_the_server_is_asked_for_again(seen):
    toasts, state, stars, lists, np_stars, there, windows, known, words = seen["gone"]
    assert toasts == [NONE] and state == "ask" and stars == [] and lists == {}
    assert not np_stars and there == [] and windows == 3, "nothing pops up"
    assert known and words == ""
    cards, note, rows, avatar, quiet = seen["gone_lists"]
    assert cards == [] and note == [NONE, CHOOSE] and rows == [CHOOSE] and not avatar
    assert quiet, "Settings' row is told nothing once it went"


def test_a_namesake_without_a_pin_is_chosen_without_a_question(seen):
    chosen, kept, rows, windows, pins, call, words, cards = seen["namesake"]
    assert chosen == "bo" and kept == f"{SID}:bo" and words == "Bo"
    assert windows == 0 and pins == 0
    assert call == ["PUT", "/api/v1/viewer", {"profile": "bo", "pin": False}]
    assert rows == ["Favorite songs", "Bos"] and cards == ["★ Favorite songs", "Bos"]


def test_a_server_not_reached_says_so_where_its_playlists_are(seen):
    note, toasts, lists, rows, words = seen["down"]
    assert note == ["The server does not answer there.", False] and words
    assert toasts == [] and lists and rows == []


def test_a_server_that_keeps_nothing_by_profile_has_no_playlists(seen):
    sections, section, side, title, new_list = seen["old"]
    assert sections == ["albums", "artists", "songs", "queue"] and section == "albums"
    assert not side and not title and not new_list


def test_the_window_of_them_is_driven_by_the_keys(seen):
    tiles, first, right, left, picked, result, intro, title = seen["dialog"]
    assert tiles == [["Anna", "PIN"], ["Bo", "In use"], ["Lisa", "Kids"]]
    assert first == "Bo", "it opens on the one in use"
    assert right == "Lisa" and left == "Anna" and picked == "Anna" and result == 1
    assert title == "Who are you on the home server?"
    assert intro == ("Home server · NAS keeps playlists and favorite songs for each profile "
                     "of the household. Choose yours.")
