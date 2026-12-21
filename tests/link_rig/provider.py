"""A provider that counts its connections: one line of JSON (its port), then
an answer per line on stdin - drop (every stream ended), down (and nothing
answered) until up, reset (the count begun anew), state. argv: a folder with
ch1.ts, ch2.ts and ch3.ts, and film.mp4 for /film/<n>.mp4."""
import json
import os
import select
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DATA = {n: open(os.path.join(sys.argv[1], f"ch{n}.ts"), "rb").read() for n in (1, 2, 3)}
SECONDS = 20            # what each file lasts
FILM = os.path.join(sys.argv[1], "film.mp4")
FILM = open(FILM, "rb").read() if os.path.exists(FILM) else b""


class Provider(ThreadingHTTPServer):
    daemon_threads = True
    lock = threading.Lock()
    now: dict = {}
    log: list = []
    peak = count = dropped = 0
    down = False


def left(conn):
    """Whether the reader of *conn* has closed it."""
    try:
        return bool(select.select([conn], [], [], 0)[0]) and not conn.recv(1, socket.MSG_PEEK)
    except (OSError, ValueError):
        return True


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        s = self.server
        self.close_connection = True
        if s.down:
            return
        channel = int(self.path.split("/")[-1].split(".")[0])
        who = "client" if "/direct/" in self.path else "server"
        with s.lock:
            s.count += 1
            me, dropped = s.count, s.dropped
            # One its reader closed before this one came is closed, whether
            # or not its thread has had a turn to see it.
            for n, (w, c, conn) in list(s.now.items()):
                if left(conn):
                    del s.now[n]
                    s.log.append(["close", w, c, len(s.now)])
            s.now[me] = (who, channel, self.connection)
            s.peak = max(s.peak, len(s.now))
            s.log.append(["open", who, channel, len(s.now)])
        try:
            film = self.path.startswith("/film/")
            data = FILM if film else DATA[channel]
            whole = len(data) - len(data) % 1880
            rate, began, at, sent = len(data) / SECONDS, time.monotonic(), 0, 0
            asked = self.headers.get("Range")
            if film and asked:
                at = int(asked.partition("=")[2].partition("-")[0])
                rate = len(data) / 120
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {at}-{len(data) - 1}/{len(data)}")
            else:
                self.send_response(200)
            if film:
                self.send_header("Content-Length", str(len(data) - at))
                self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Type", "video/mp4" if film else "video/mp2t")
            self.end_headers()
            while film and dropped == s.dropped and at < len(data):
                self.wfile.write(data[at:at + 1880])
                at, sent = at + 1880, sent + 1880
                wait = max(0.0, began - 3 + sent / rate - time.monotonic())
                if select.select([self.connection], [], [], wait)[0] and not self.connection.recv(1):
                    break
            while not film and dropped == s.dropped:
                self.wfile.write(data[at:at + 1880])
                at, sent = (at + 1880) % whole, sent + 1880
                # A second ahead, then as fast as it plays; gone with the reader.
                wait = max(0.005, began - 1 + sent / rate - time.monotonic())
                if select.select([self.connection], [], [], wait)[0] and not self.connection.recv(1):
                    break
        except OSError:
            pass
        finally:
            with s.lock:
                if s.now.pop(me, None):
                    s.log.append(["close", who, channel, len(s.now)])
            self.close_connection = True


server = Provider(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
print(json.dumps({"port": server.server_address[1]}), flush=True)
for line in sys.stdin:
    with server.lock:
        if line.strip() in ("drop", "down"):
            server.dropped += 1
        if line.strip() in ("down", "up"):
            server.down = line.strip() == "down"
        if line.strip() == "reset":
            server.peak = len(server.now)
            server.log.clear()
        print(json.dumps({"peak": server.peak, "now": [x[:2] for x in server.now.values()],
                          "log": server.log}), flush=True)
os._exit(0)
