"""A provider that counts its connections: one line of JSON (its port), then
an answer per line on stdin - drop (every stream ended), reset (the count
begun anew), state. argv: a folder with ch1.ts, ch2.ts and ch3.ts."""
import json
import os
import select
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DATA = {n: open(os.path.join(sys.argv[1], f"ch{n}.ts"), "rb").read() for n in (1, 2, 3)}
SECONDS = 20            # what each file lasts


class Provider(ThreadingHTTPServer):
    daemon_threads = True
    lock = threading.Lock()
    now: dict = {}
    log: list = []
    peak = count = dropped = 0


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        s = self.server
        channel = int(self.path.split("/")[-1].split(".")[0])
        who = "client" if "/direct/" in self.path else "server"
        with s.lock:
            s.count += 1
            me, dropped = s.count, s.dropped
            s.now[me] = (who, channel)
            s.peak = max(s.peak, len(s.now))
            s.log.append(["open", who, channel, len(s.now)])
        try:
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
            self.end_headers()
            data = DATA[channel]
            whole = len(data) - len(data) % 1880
            rate, began, at, sent = len(data) / SECONDS, time.monotonic(), 0, 0
            while dropped == s.dropped:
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
                s.now.pop(me)
                s.log.append(["close", who, channel, len(s.now)])
            self.close_connection = True


server = Provider(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
print(json.dumps({"port": server.server_address[1]}), flush=True)
for line in sys.stdin:
    with server.lock:
        if line.strip() == "drop":
            server.dropped += 1
        if line.strip() == "reset":
            server.peak = len(server.now)
            server.log.clear()
        print(json.dumps({"peak": server.peak, "now": list(server.now.values()),
                          "log": server.log}), flush=True)
os._exit(0)
