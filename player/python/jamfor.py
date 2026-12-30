"""The same disturbances against dopeplayer, mpv and VLC, and what the viewer notices.

    cargo build --release --lib && python3 python/jamfor.py [-n 3] [-s dopeplayer,mpv] [disturbance ...]

From round two on dopeplayer gets one more line: the same channel again, with what it remembers from the
round before. mpv and VLC are loaded from the computer if they are there. They are only a reference and are
never shipped. The channel is made up: every picture carries its number, so that all are measured on what is shown.
MINNE is the channel memory and VAL is dope_set for dopeplayer, and VISA prints everything.

KANAL=h264 or hevc gives 1080p25 at 6 Mbit/s, SEKUNDER is how long each test is, and KANALER a
folder where they are saved until next time. The disturbances "resa: train" and others are python/resa.py, with FRO
as the seed.
"""
import ctypes as c
import json
import math
import os
import socket
import statistics
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

import resa

ROOT = Path(__file__).resolve().parent.parent
KANAL = os.environ.get("KANAL")
W, H, FPS, BLOCK = (1920, 1080, 25, 120) if KANAL else (640, 360, 25, 40)
SECONDS = int(os.environ.get("SEKUNDER", 40))
LENGTH, RATE = SECONDS + 24, 6_000_000 if KANAL else 2_000_000
ROUND = 4096  # This is how far the number in the picture reaches.
STOP = 0.12  # This long without a new picture is a stall.


# The channel: the number in the top row, and a known pattern below.
def expected(n):
    n %= ROUND
    y, x = np.mgrid[1:H // BLOCK, 0:W // BLOCK]
    return 128 + 90 * np.sin(x * 0.7 + y * 1.1 + n * 0.05)


def bits(n):
    n %= ROUND
    value = n << 4 | (n ^ n >> 4 ^ n >> 8 ^ 9) & 15
    return [value >> i & 1 for i in range(16)]


def make(path):
    command = ["ffmpeg", "-v", "error", "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
               "-f", "lavfi", "-i", "sine=440:r=48000", "-t", str(LENGTH), "-pix_fmt", "yuv420p", "-color_range", "tv",
               "-c:v", "libx264", "-preset", "fast", "-g", "50", "-keyint_min", "50", "-sc_threshold", "0", "-bf", "2",
               "-b:v", "1500k", "-maxrate", "1500k", "-bufsize", "750k", "-c:a", "aac", "-b:a", "128k",
               "-muxrate", str(RATE), "-f", "mpegts", str(path)]
    if KANAL:  # Noise, so that the picture is as heavy as a real one.
        at = command.index("-c:v")
        coder = ["libx265", "-x265-params", "log-level=1:keyint=50:min-keyint=50:scenecut=0:open-gop=0"] if KANAL == "hevc" else ["libx264"]
        command[at:command.index("-c:a")] = ["-vf", "noise=alls=14:allf=t", "-c:v", *coder, "-preset", "veryfast", "-g", "50", "-keyint_min", "50",
                                             "-sc_threshold", "0", "-bf", "2", "-b:v", "5300k", "-maxrate", "5300k", "-bufsize", "3000k"]
    with subprocess.Popen(command, stdin=subprocess.PIPE) as ffmpeg:
        for n in range(LENGTH * FPS):
            grid = np.vstack([np.array(bits(n)) * 255, expected(n)]).astype(np.uint8)
            ffmpeg.stdin.write(np.kron(grid, np.ones((BLOCK, BLOCK), np.uint8)).tobytes())
        ffmpeg.stdin.close()
    if ffmpeg.returncode:
        sys.exit("ffmpeg gick inte")


def nearest(grid, last):
    """The number from the pattern when it cannot be read: the picture moves although it is damaged.
    Only near the previous picture, because the pattern repeats every 125 pictures."""
    if last is None:
        return None
    near = range(max(last - 5, 0), min(last + 56, LENGTH * FPS))
    wrong = [np.median(abs(grid[1:] - expected(n))) for n in near]
    return near[int(np.argmin(wrong))] if min(wrong) < 10 else None


def read(gray, limited=False, last=None):
    """The number of the picture, and whether it is broken. None when neither the number nor the pattern can be read."""
    half = BLOCK // 2
    gray = gray[half - 4:]
    rows = np.stack([gray[i * BLOCK:i * BLOCK + 8].mean(0) for i in range(H // BLOCK)])
    grid = np.stack([rows[:, i * BLOCK + half - 4:i * BLOCK + half + 4].mean(1) for i in range(W // BLOCK)], 1)
    grid = (grid - 16) * 255 / 219 if limited else grid
    value = sum(int(v > 128) << i for i, v in enumerate(grid[0]))
    n = value >> 4
    if bits(n) != [value >> i & 1 for i in range(16)] or n >= LENGTH * FPS:
        n = nearest(grid, last)
        return None if n is None else (n, True)
    return n, int((abs(grid[1:] - expected(n)) > 40).sum()) > 3


# The disturbances. t is seconds since the first connection and since is when this
# connection came. The answer is how much of the channel is available, or None
# when the connection is closed. A new connection starts at the broadcast's t.
def jerky(t, every, still):
    at = t % every
    return t - at + every - still if at > every - still else t


def real(t):
    points = [(0, 3.2), (2, 1.2), (2.2, 10), (5, 13.3), (10, 12.8), (15, 8.2), (20, 9), (25, 8.4), (40, 9.8), (99, 9.8)]
    return t + float(np.interp(t, *zip(*points)))


def cut(t, since, lead, at):
    return None if since < at <= t else t + lead


KINDS = {  # name: (head start, what is available, when the server refuses)
    "jämn": (0, lambda t, s: t, None),
    "ryckig 0,9 s var 3:e": (0, lambda t, s: jerky(t, 3, 0.9), None),
    "ryckig 1,4 s, 1 s försprång": (1, lambda t, s: jerky(t, 5, 1.4) + 1, None),
    "ryckig 2 s, 5 s försprång": (5, lambda t, s: jerky(t, 5, 2) + 5, None),
    "3 % för långsam": (0.5, lambda t, s: s + (t - s) * 0.97 + 0.5, None),
    "tyst 2 s en gång": (0.5, lambda t, s: 8.5 if 8 < t < 10 else t + 0.5, None),
    "allt värre": (0.3, lambda t, s: jerky(t, 4, min(t / 16, 1.6)) + 0.3, None),
    "riktig kanal": (9.8, lambda t, s: real(t), None),
    "bryts, 1 s försprång": (1, lambda t, s: cut(t, s, 1, 12), None),
    "bryts, 5 s försprång": (5, lambda t, s: cut(t, s, 5, 12), None),
    "bryts var 8:e s, 5 s försprång": (5, lambda t, s: cut(t, s, 5, (s // 8 + 1) * 8), None),
    "tyst för gott, 5 s försprång": (5, lambda t, s: 17 if s < 12 <= t else t + 5, None),
    "tyst för gott, 9 s försprång": (9, lambda t, s: 21 if s < 12 <= t else t + 9, None),
    "bryts, nekar 3 s, 5 s försprång": (5, lambda t, s: cut(t, s, 5, 12), (12, 15)),
    "bryts, nekar 8 s, 5 s försprång": (5, lambda t, s: cut(t, s, 5, 12), (12, 20)),
    "trasiga paket, 2 s försprång": (2, lambda t, s: t + 2, None),
}
KINDS |= {f"resa: {mode}": (2, lambda t, s: t + 2, None) for mode in resa.MODES}
BROKEN = "trasiga paket, 2 s försprång"


def damaged(data):
    """Every four seconds three packets disappear, and a fourth gets the wrong content."""
    data = bytearray(data)
    second = RATE // 8 // 188 * 188
    for at in range(second * 6, len(data) - second, second * 4):
        found = [p for p in range(at, at + second, 188) if (data[p + 1] & 31) << 8 | data[p + 2] == 256][20:24]
        data[found[3] + 60:found[3] + 100] = bytes(range(40))
        for p in found[:3]:  # Empty ones instead, so that the time per byte stays the same.
            data[p:p + 188] = b"\x47\x1f\xff\x10" + b"\xff" * 184
    return bytes(data)


class Server:
    """A channel for one viewer. Notes when it was taken, and how many read at the same time."""

    def __init__(self, data, kind):
        self.data, self.kind = data, KINDS[kind]
        self.socket = socket.create_server(("127.0.0.1", 0))
        self.begun, self.open, self.most, self.asked = None, [], 0, []
        self.link = resa.Link(resa.Journey.of(kind[6:], int(os.environ.get("FRO", 1)))) if kind.startswith("resa: ") else None
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while True:
            client, _ = self.socket.accept()
            threading.Thread(target=self.answer, args=(client,), daemon=True).start()

    def gone(self, client):
        try:
            return client.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT) == b""
        except BlockingIOError:
            return False
        except OSError:
            return True

    def reset(self, client):
        client.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))

    def answer(self, client):
        lead, clock, refuses = self.kind
        link = self.link
        try:
            if link:  # The journey is in the server, so that all players get the same one.
                client.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 64 << 10)
                if not self.begun:
                    link.start = time.monotonic()
                while (part := link.journey.part(link.now())).new == resa.WAITS and not self.gone(client):
                    time.sleep(0.01)
                time.sleep(part.delay)
                if part.new != resa.OPENS:
                    return self.reset(client)
            request = b""
            while b"\r\n\r\n" not in request:
                part = client.recv(4096)
                if not part:
                    return
                request += part
            now = time.monotonic()
            self.begun = self.begun or now
            began = link.now() if link else 0
            since = now - self.begun
            self.asked.append(round(since, 2))
            if refuses and refuses[0] <= since < refuses[1]:
                client.sendall(b"HTTP/1.1 503 Upptaget\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            self.open = [o for o in self.open if not self.gone(o)] + [client]
            self.most = max(self.most, len(self.open))
            client.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\nConnection: close\r\n\r\n")
            byte = lambda seconds: min(int(seconds * RATE / 8), len(self.data)) // 188 * 188
            at = byte(since)
            while not self.gone(client):
                there = clock(time.monotonic() - self.begun, since)
                if there is None:
                    return
                until = byte(there)
                if link:
                    if (fate := link.fate(began)) == resa.BREAKS:
                        return self.reset(client)
                    until = min(until, at + link.room() // 188 * 188) if fate == resa.KEEPS else at
                if until > at:
                    client.sendall(self.data[at:until])
                    if link:
                        link.took(until - at)
                    at = until
                time.sleep(0.01)
        except OSError:
            pass
        finally:
            if client in self.open:
                self.open.remove(client)
            client.close()


# The players. Each one calls show with the luma of every picture it shows.
def dope(address, show, over):
    os.environ.setdefault("DOPEPLAYER_LIB", str(ROOT / "target/release/libdopeplayer.so"))
    import dopeplayer

    class Frame(c.Structure):
        _fields_ = [("plane", c.POINTER(c.c_uint8) * 3), ("stride", c.c_int32 * 3), ("width", c.c_int32), ("height", c.c_int32),
                    ("rest", c.c_int32 * 4)]
    lib = dopeplayer._lib
    lib.dope_next_frame.argtypes = [c.c_void_p, c.POINTER(Frame), c.POINTER(c.c_int32)]
    player = dopeplayer.Player("null_finns_inte")  # Then it pretends to have an audio device.
    if memory := os.environ.get("MINNE"):
        player.set("memory", memory)
    for pair in filter(None, os.environ.get("VAL", "").split(",")):
        player.set(*pair.split("="))
    player.open(address)
    frame, wait = Frame(), c.c_int32()
    while not over():
        if lib.dope_next_frame(player._p, c.byref(frame), c.byref(wait)):
            luma = np.ctypeslib.as_array(frame.plane[0], (frame.height, frame.stride[0]))[:, :W]
            show(luma, True)
        else:
            time.sleep(min(max(wait.value, 1), 5) / 1000)
    return [text for _, text in player.events()] + [f"minne: {player.memory}"]


# What dopeIPTV sets for a channel with default settings (media/embedded.py and media/video_surface.py).
APP = {"user-agent": "dopeIPTV/1.0", "keep-open": "yes", "cache": "yes", "cache-secs": "10", "cache-on-disk": "no",
       "demuxer-max-back-bytes": "50MiB", "hwdec": "no"}


def mpv(address, show, over, app=False):
    lib = c.CDLL("libmpv.so.2")
    p, s = c.c_void_p, c.c_char_p
    for name, result, *arguments in [
            ("mpv_create", p), ("mpv_initialize", c.c_int, p), ("mpv_set_option_string", c.c_int, p, s, s),
            ("mpv_command", c.c_int, p, c.POINTER(s)), ("mpv_get_property_string", p, p, s), ("mpv_free", None, p),
            ("mpv_render_context_create", c.c_int, c.POINTER(p), p, p), ("mpv_render_context_update", c.c_uint64, p),
            ("mpv_render_context_render", c.c_int, p, p), ("mpv_render_context_report_swap", None, p),
            ("mpv_render_context_set_update_callback", None, p, p, p)]:
        function = getattr(lib, name)
        function.restype, function.argtypes = result, arguments

    class Param(c.Structure):
        _fields_ = [("type", c.c_int), ("data", c.c_void_p)]
    core = lib.mpv_create()
    for name, value in {"vo": "libmpv", "ao": "null", **(APP if app else {})}.items():
        if lib.mpv_set_option_string(core, name.encode(), value.encode()) < 0:
            raise ValueError(name)
    lib.mpv_initialize(core)
    render, new = p(), threading.Event()
    made = (Param * 2)(Param(1, c.cast(c.c_char_p(b"sw"), p)), Param(0, None))
    if lib.mpv_render_context_create(c.byref(render), core, made) < 0:
        raise OSError("mpv ritar inte")
    callback = c.CFUNCTYPE(None, p)(lambda _: new.set())
    lib.mpv_render_context_set_update_callback(render, c.cast(callback, p), None)

    def load():
        lib.mpv_set_option_string(core, b"pause", b"no")  # keep-open pauses when it ends, and the app starts again.
        lib.mpv_command(core, (s * 3)(b"loadfile", address.encode(), None))

    def value(name):
        found = lib.mpv_get_property_string(core, name)
        text = c.string_at(found) if found else b""
        lib.mpv_free(found)
        return text

    def watch():
        """Like the app: again after 0.3 s when it ended and after 12 s of standing still, twice and then every 15 s."""
        idle, tries, last = None, 0, -99
        while not over():
            time.sleep(0.05)
            now = time.monotonic()
            ended = value(b"eof-reached") == b"yes" or value(b"idle-active") == b"yes"
            idle = (idle or now) if value(b"core-idle") == b"yes" else None
            if ended or idle and now - idle > 12:
                tries = tries if now - last < 20 else 0
                time.sleep(0.3 if tries < 2 else 15)
                tries, last, idle = tries + 1 if tries < 2 else 0, now, None
                load()
                time.sleep(0.5)
    load()
    if app:
        threading.Thread(target=watch, daemon=True).start()
    picture = np.zeros((H, W, 4), np.uint8)
    size, stride = (c.c_int * 2)(W, H), c.c_size_t(W * 4)
    draw = (Param * 5)(Param(17, c.cast(size, p)), Param(18, c.cast(c.c_char_p(b"rgb0"), p)), Param(19, c.cast(c.pointer(stride), p)),
                       Param(20, picture.ctypes.data), Param(0, None))
    while not over():
        if new.wait(0.05):
            new.clear()
            if lib.mpv_render_context_update(render) & 1:
                lib.mpv_render_context_render(render, draw)
                lib.mpv_render_context_report_swap(render)
                show(picture[:, :, 1])
    return []


def vlc(address, show, over):
    lib = c.CDLL("libvlc.so.5")
    p, s = c.c_void_p, c.c_char_p
    for name, result, *arguments in [
            ("libvlc_new", p, c.c_int, c.POINTER(s)), ("libvlc_media_new_location", p, p, s),
            ("libvlc_media_player_new_from_media", p, p), ("libvlc_media_player_play", c.c_int, p),
            ("libvlc_video_set_callbacks", None, p, p, p, p, p),
            ("libvlc_video_set_format", None, p, s, c.c_uint, c.c_uint, c.c_uint)]:
        function = getattr(lib, name)
        function.restype, function.argtypes = result, arguments
    options = [b"--quiet", b"--aout=adummy", b"--no-video-title-show"]
    core = lib.libvlc_new(len(options), (s * len(options))(*options))
    player = lib.libvlc_media_player_new_from_media(lib.libvlc_media_new_location(core, address.encode()))
    picture = np.zeros((H, W, 4), np.uint8)

    @c.CFUNCTYPE(p, p, c.POINTER(p))
    def lock(_, planes):
        planes[0] = picture.ctypes.data

    @c.CFUNCTYPE(None, p, p)
    def display(_, __):
        show(picture[:, :, 1])
    lib.libvlc_video_set_callbacks(player, c.cast(lock, p), None, c.cast(display, p), None)
    lib.libvlc_video_set_format(player, b"RV32", W, H, W * 4)
    lib.libvlc_media_player_play(player)
    while not over():
        time.sleep(0.05)
    return []


AGAIN = "dopeplayer, nästa gång"
PLAYERS = {"dopeplayer": dope, "mpv": mpv, "mpv i dopeIPTV": lambda *a: mpv(*a, app=True), "VLC": vlc}


def one(film, player, kind):
    """One player and one disturbance. Writes the result as JSON."""
    data = Path(film).read_bytes()
    server = Server(damaged(data) if kind == BROKEN else data, kind)
    shown, late = [], [0.0]

    def lag():
        """The longest time the computer made us wait: then the measurement is uncertain."""
        while True:
            at = time.monotonic()
            time.sleep(0.01)
            late[0] = max(late[0], time.monotonic() - at - 0.01)
    threading.Thread(target=lag, daemon=True).start()
    start = time.monotonic()
    over = lambda: time.monotonic() - (server.begun or start) > SECONDS
    newest = [None]

    def show(gray, limited=False):
        at, seen = time.monotonic(), read(gray, limited, newest[0])
        newest[0] = seen[0] if seen else newest[0]
        shown.append((at, seen))
    log = PLAYERS[player](f"http://127.0.0.1:{server.socket.getsockname()[1]}/1.ts", show, over)
    end = (server.begun or start) + SECONDS
    # A picture that is redrawn does not count as new.
    news, last = [], None
    for at, seen in shown:
        if seen and at < end:
            number = seen[0] if last is None else last + (seen[0] - last + ROUND // 2) % ROUND - ROUND // 2
            if number != last:
                last = number
                news.append((at, number, seen[1]))
    if not news:
        result = {"first": None, "stops": 1, "still": SECONDS, "behind": None, "skipped": 0, "broken": 0}
    else:
        times = [n[0] for n in news] + [end]
        gaps = [(a - news[0][0], b - a) for a, b in zip(times, times[1:]) if b - a > STOP]
        behind = [at - server.begun + server.kind[0] - n / FPS for at, n, _ in news if at > end - 2]
        steps = [b[1] - a[1] for a, b in zip(news, news[1:])]
        result = {
            "first": (news[0][0] - start) * 1000, "stops": len(gaps), "still": sum(g for _, g in gaps),
            "behind": statistics.median(behind) if behind else None,
            "skipped": sum(d - 1 for d in steps if d > 1) / FPS, "again": -sum(d for d in steps if d < 0) / FPS,
            "broken": sum(b for _, _, b in news), "gaps": [(round(a, 1), round(b, 2)) for a, b in gaps]}
    if server.link:  # What was wrong with the network just before each stall.
        begun = news[0][0] - server.link.start if news else 0
        result["why"] = [server.link.journey.blame(begun + at) for at, _ in result.get("gaps", [])]
    result |= {"open": server.most, "asked": server.asked, "late": late[0], "log": log}
    print("\n" + json.dumps(result), flush=True)
    os._exit(0)  # mpv and VLC must not be left hanging.


def main():
    arguments = sys.argv[1:]
    if arguments[:1] == ["--en"]:
        return one(*arguments[1:])
    count, players = 1, list(PLAYERS)
    while arguments[:1] and arguments[0] in ("-n", "-s"):
        if arguments[0] == "-n":
            count = int(arguments[1])
        else:
            players = arguments[1].split(",")
        arguments = arguments[2:]
    kinds = [k for k in KINDS if any(a in k for a in arguments) or not arguments and not k.startswith("resa")]
    found = {}
    with tempfile.TemporaryDirectory() as folder:
        film = Path(os.environ.get("KANALER", folder)) / f"kanal-{KANAL or 'liten'}-{LENGTH}.ts"
        if not film.exists():
            new = film.with_suffix(".ny")
            make(new)
            new.rename(film)
        film = str(film)
        for _ in range(count):
            def start(kind, player, **more):
                return subprocess.Popen([sys.executable, __file__, "--en", film, player, kind], stdout=subprocess.PIPE,
                                        stderr=None if "VISA" in os.environ else subprocess.DEVNULL, text=True, env=os.environ | more)
            runs = {}
            for k in kinds:
                for p in players:
                    runs[k, p] = start(k, p)
                    if p == "dopeplayer" and (k, p) in found:
                        last = found.get((k, AGAIN), found[k, p])[-1]["log"][-1]
                        runs[k, AGAIN] = start(k, p, MINNE=last.removeprefix("minne: "))
            for key, run in runs.items():
                try:
                    out = run.communicate(timeout=SECONDS + 60)[0]
                    found.setdefault(key, []).append(json.loads(out.strip().splitlines()[-1]))
                except (subprocess.TimeoutExpired, IndexError, ValueError):
                    run.kill()
                    print("gick inte:", *key, file=sys.stderr)
    middle = lambda runs, name: statistics.median([math.inf if r[name] is None else r[name] for r in runs])
    number = lambda value, digits: "–" if value == math.inf else f"{value:.{digits}f}".replace(".", ",")
    print("| Störning | Spelare | Stopp | Still, s | Första, ms | Efter, s | Överhoppat, s | Trasiga bilder |\n|---|---|---|---|---|---|---|---|")
    columns = ("stops", 0), ("still", 1), ("first", 0), ("behind", 1), ("skipped", 1), ("broken", 0)
    for (kind, player), runs in sorted(found.items(), key=lambda f: (kinds.index(f[0][0]), [*players[:1], AGAIN, *players[1:]].index(f[0][1]))):
        print(f"| {kind} | {player} |", " | ".join(number(middle(runs, n), d) for n, d in columns), "|")
    for (kind, player), runs in found.items():
        if kind.startswith("resa"):
            for n, r in enumerate(runs):
                print(f"{kind}, {player}, varv {n + 1}: stopp vid", ", ".join(f"{at:.0f} s ({length:.1f} s, {why})" for (at, length), why in zip(r["gaps"], r["why"])) or "ingenting")
    print("\nSom mest väntade ett prov på datorn", f"{max(r['late'] for runs in found.values() for r in runs) * 1000:.0f} ms")
    for key, runs in found.items():
        if max(r["open"] for r in runs) > 1:
            print("fler än en förbindelse:", *key)
        for r in runs if "VISA" in os.environ else []:
            print(*key, {k: v for k, v in r.items() if k != "log"}, *r["log"], sep="\n    ")


main()
