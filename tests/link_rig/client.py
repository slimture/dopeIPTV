"""The window as a device of the home server's, on a real desktop: its scenes
played one after another, a line of JSON each. argv: the clips' folder, the
scene."""
import json
import locale
import os
import signal
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CLIPS, SCENE = sys.argv[1:3]


def started(name, *args):
    p = subprocess.Popen([sys.executable, os.path.join(HERE, name), *args],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                         env=dict(os.environ, QT_QPA_PLATFORM="offscreen"))
    return p, json.loads(p.stdout.readline())


provider, at = started("provider.py", CLIPS)
home, server = started("home.py", str(at["port"]))


def ask(word="state"):
    provider.stdin.write(word + "\n")
    provider.stdin.flush()
    return json.loads(provider.stdout.readline())


from PyQt6.QtCore import QSettings  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tempfile.mkdtemp())
app = QApplication([])
locale.setlocale(locale.LC_NUMERIC, "C")
from dopeiptv.core import connections, server_link as sl  # noqa: E402
from dopeiptv.core.stores import PlaylistStore  # noqa: E402
from dopeiptv.providers.client import DemoClient  # noqa: E402
from dopeiptv.ui import main_window as mw  # noqa: E402


class Client(DemoClient):
    max_connections = 1

    def loops(self, _sid):
        return False

    def live_url(self, sid, fmt="ts"):
        return f"http://127.0.0.1:{at['port']}/direct/{sid}.ts"


settings = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
# A source with an account, as a provider's is: the window asks the server
# which of its sources are on it before a play (mw_home_activity's
# ``_hs_check_account``), and keeps the answer a minute.
store = PlaylistStore(settings)
store.add({"id": "p1", "name": "P", "server": "http://provider.invalid:8080",
           "username": "u1", "password": "not-a-real-one"})
w = mw.MainWindow(Client(), settings, store)
w.show()
paired = sl.pair(f"127.0.0.1:{server['port']}", server["code"], "Mac", rounds=1000)
if SCENE == "elsewhere":
    # Its own address is another device's by now and refuses; the server
    # answers at another of its addresses.
    import dataclasses
    import socket
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        other = taken.getsockname()[1]
    paired = dataclasses.replace(paired, port=other, away=sl.Away(
        "0" * 16 + ".dopeiptv.invalid", ((sl.HOME, "127.0.0.1", server["port"]),)))
w._hs_paired = lambda: paired
w._hs_served = lambda: {"p1"}
w._hs_sources_soon = lambda force=False: None
w._conn_source = lambda: "p1"
w._conn_cap = lambda a: 1
real = connections.is_network
connections.is_network = lambda u: "direct" in str(u) or real(u)
w._choice_dialog = lambda *a, **k: None


def spin(seconds, until=None):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not (until and until()):
        app.processEvents()
        time.sleep(0.005)


def position():
    try:
        return w.player.video.mpv.time_pos or 0
    except Exception:
        return 0


def play(n):
    w._start_playback(w.client.live_url(n), f"C{n}", None, n, "live",
                      item={"name": f"C{n}", "stream_id": n, "category_id": "demo-x"})


def moving():
    before = position()
    spin(1)
    return position() - before > 0.4


def said(name, wait):
    """*name*'s end: what plays within *wait* seconds, and how many
    connections the provider ever had meanwhile."""
    end, plays = time.monotonic() + wait, False
    spin(1.5)
    now = ask()
    # What was held plays on for a moment after its server is gone: it plays
    # once somebody reads the provider again.
    while not (plays and now["now"]) and time.monotonic() < end:
        plays = moving()
        now = ask()
    print(json.dumps({"scene": name, "plays": plays, "key": w._playing_key, **now}), flush=True)
    ask("reset")


spin(1.5)
ask("reset")
play(1)
said("first", 12)
if SCENE == "zap":
    play(2)
    said("one", 12)
    for n in (3, 1, 2, 3):
        play(n)
        spin(0.15)
    said("quick", 12)
    ask("drop")
    said("dropped", 12)
elif SCENE == "frozen":
    home.send_signal(signal.SIGSTOP)
    spin(1)
    play(3)
    spin(3)
    home.send_signal(signal.SIGCONT)
    said("frozen", 14)
elif SCENE == "elsewhere":
    # The way to the server gives no answer for a while (as a timeout does);
    # the server lives and holds the channel. Another channel asked for then
    # is not opened beside it (the question it asks is left unanswered here).
    connect = sl._connect

    def no_answer(host, port, *a, **k):
        if port == server["port"]:
            raise sl.LinkError(sl.UNREACHABLE)
        return connect(host, port, *a, **k)
    sl._connect = no_answer
    play(2)
    spin(8)
    print(json.dumps({"scene": "elsewhere", "key": w._playing_key, **ask()}), flush=True)
elif SCENE == "late":
    # The server's program ends when the account's answer is no longer fresh
    # (a minute after the channel started): the reconnect asks it again first.
    assert w._hs_accounts, "the account was asked"
    w._hs_accounts = (w._hs_accounts[0], 0.0, *w._hs_accounts[2:])
    home.kill()
    home.wait()
    said("late", 14)
elif SCENE == "dead":
    home.kill()
    home.wait()
    said("killed", 14)
    play(3)
    said("without", 8)
provider.kill()
home.kill()
os._exit(0)
