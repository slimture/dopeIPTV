"""Films and episodes from a provider that goes away in the middle, in the
window on a real desktop; a line of JSON per scene. argv: the clips' folder,
the scene."""
import json
import locale
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CLIPS, SCENE = sys.argv[1:3]
provider = subprocess.Popen([sys.executable, os.path.join(HERE, "provider.py"), CLIPS],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
base = f"http://127.0.0.1:{json.loads(provider.stdout.readline())['port']}"


def ask(word="state"):
    provider.stdin.write(word + "\n")
    provider.stdin.flush()
    return json.loads(provider.stdout.readline())


from PyQt6.QtCore import QSettings  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tempfile.mkdtemp())
app = QApplication([])
locale.setlocale(locale.LC_NUMERIC, "C")
from dopeiptv.core.stores import PlaylistStore  # noqa: E402
from dopeiptv.providers.client import DemoClient  # noqa: E402
from dopeiptv.ui import main_window as mw  # noqa: E402

settings = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
w = mw.MainWindow(DemoClient(), settings, PlaylistStore(settings))
w.show()
asked = []
w._choice_dialog = lambda title, *a, **k: asked.append(title)
started = []
start = w._start_playback
w._start_playback = lambda url, title, *a, **k: (started.append(title), start(url, title, *a, **k))[1]


def spin(seconds, until=None):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not (until and until()):
        app.processEvents()
        time.sleep(0.005)
    return bool(until and until())


def get(name):
    try:
        return getattr(w.player.video.mpv, name)
    except Exception:
        return None


def at():
    return get("time_pos") or 0


def say(**k):
    print(json.dumps({"scene": SCENE, "key": w._playing_key, "asked": asked, "started": started,
                      **k, **ask()}), flush=True)


def film(n):
    w._start_playback(f"{base}/film/{n}.mp4", f"Film{n}", None, f"f{n}", "movie",
                      item={"stream_id": f"f{n}", "name": f"Film{n}"})


EPISODES = [{"id": n, "name": f"Ep{n}", "container_extension": "mp4", "season": 1,
             "episode_num": n} for n in (1, 2)]


def episode(n):
    w.series_ctx = {"series_id": 9, "name": "Show"}
    w._ep_queue_override, w._ep_index_override = EPISODES, n - 1
    w._start_playback(f"{base}/film/{n}.mp4", f"Ep{n}", None, n, "episode", item=EPISODES[n - 1])


w.client.episode_url = lambda i, ext="mp4": f"{base}/film/{i}.mp4"
spin(1)
if SCENE in ("film", "episode"):
    film(1) if SCENE == "film" else episode(1)
    spin(15, lambda: at() > 3)
    ask("down")
    fell = spin(40, lambda: w.player.at_drop())
    where = at()
    if SCENE == "film":
        spin(2)
    ask("up")
    if SCENE == "episode":
        w.player.toggle_pause()         # Play pressed, before the first try: at once
        at_once = bool(started[1:])
    spin(20, lambda: w.player.current_url and not w.player.at_drop() and at() >= where - 3)
    back = at()
    say(at_once=SCENE == "film" or at_once, fell=fell, where=where, at=back, plays=spin(10, lambda: at() > back + 1))
    if SCENE == "episode":
        started.clear()
        w.player.video.mpv.command("seek", get("duration") - 3, "absolute")
        spin(15, lambda: started)
        SCENE = "end"
        say()
else:
    film(1)
    spin(15, lambda: at() > 2)
    ask("reset")
    for _ in range(2):
        w._start_playback(f"{base}/direct/1.ts", "C1", None, 1, "live",
                          item={"name": "C1", "stream_id": 5, "category_id": "demo-x"})
        spin(8, lambda: at() > 0 and not get("core_idle"))
        spin(1)
        log = ask()["log"]
        film(2)
        spin(8, lambda: at() > 1)
    say(live=log)
provider.kill()
os._exit(0)
