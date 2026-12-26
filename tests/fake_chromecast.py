"""A Chromecast that is not there: a server on this computer that speaks
CASTV2 over real TLS, for the tests of providers/castv2.py and what casts
through it. It reads and writes the wire with code of its own (nothing from
castv2), so a mistake there is not made twice.

Its certificate (tests/data/cast_receiver_test_only.pem) signs itself, as a
real device's does; its key is in the repository, guards nothing and is
used here alone.

What it does by default is what the Default Media Receiver does: LAUNCH
starts it, LOAD answers with the status of a new media session, commands
answer with a status to everyone. A test bends it through the attributes.
"""
from __future__ import annotations

import json
import os
import socket
import ssl
import struct
import threading
import time

CERT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "cast_receiver_test_only.pem")
CONNECTION = "urn:x-cast:com.google.cast.tp.connection"
HEARTBEAT = "urn:x-cast:com.google.cast.tp.heartbeat"
RECEIVER = "urn:x-cast:com.google.cast.receiver"
MEDIA = "urn:x-cast:com.google.cast.media"
PLAYER = "CC1AD845"


def varint(n):
    out = b""
    while n >= 128:
        out += bytes([n % 128 + 128])
        n //= 128
    return out + bytes([n])


def frame(source, to, namespace, text):
    body = b"\x08\x00"
    for tag, word in ((0x12, source), (0x1A, to), (0x22, namespace)):
        body += bytes([tag]) + varint(len(word.encode())) + word.encode()
    body += b"\x28\x00\x32" + varint(len(text.encode())) + text.encode()
    return struct.pack(">I", len(body)) + body


def unframe(body):
    """{field number: value}, strictly the fields a sender is to send."""
    at, out = 0, {}

    def number():
        nonlocal at
        value = shift = 0
        while True:
            byte = body[at]
            at += 1
            value += (byte & 127) << shift
            shift += 7
            if byte < 128:
                return value
    while at < len(body):
        tag = number()
        if tag & 7 == 0:
            out[tag >> 3] = number()
        else:
            assert tag & 7 == 2, tag
            size = number()
            out[tag >> 3] = body[at:at + size].decode()
            at += size
    assert set(out) == {1, 2, 3, 4, 5, 6} and out[1] == 0 and out[5] == 0, out
    return out


class Chromecast:
    def __init__(self, port=0):
        self.level, self.muted = 0.4, False
        self.app = None                 # (appId, sessionId, transportId, namespaces)
        self.media = None               # the status of what plays
        self.sessions = 0
        self.launches = 0
        self.got = []                   # (namespace, to, data) of every message but PING/PONG
        self.pings = self.pongs = 0
        # How it is bent.
        self.answers_pings = True
        self.delay = 0.0                # before every answer
        self.chop = 0                   # this many bytes at a time
        self.launch_error = ""
        self.load = "PLAYING"           # LOAD_FAILED, LOAD_CANCELLED, INVALID_REQUEST, SILENT
        self.tracks = []
        self.plays = None               # called with every LOAD, on a thread of its own
        self.mute_kinds = set()         # requests never answered
        self.conns = []
        self.connections = 0
        self._lock = threading.RLock()
        self._ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._ctx.load_cert_chain(CERT)
        self._listen(port)

    def _listen(self, port):
        self.server = socket.create_server(("127.0.0.1", port))
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self._accept, args=(self.server,), daemon=True).start()

    # -- steered by the test ----------------------------------------------------------

    def kinds(self, namespace=None):
        with self._lock:
            return [d.get("type") for ns, _to, d in self.got if namespace in (None, ns)]

    def last(self, kind):
        with self._lock:
            return next(d for _ns, _to, d in reversed(self.got) if d.get("type") == kind)

    def drop(self):
        """Every connection cut, as by a restarted router."""
        with self._lock:
            conns, self.conns = self.conns, []
        for c in conns:
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def off(self):
        try:
            self.server.shutdown(socket.SHUT_RDWR)      # or accept() keeps the port
        except OSError:
            pass
        self.server.close()
        self.drop()

    def on(self):
        self._listen(self.port)

    close = off

    def raw(self, data):
        with self._lock:
            for c in list(self.conns):
                try:
                    c.sendall(data)
                except OSError:
                    pass

    def say(self, source, namespace, data, to="*"):
        self.raw(frame(source, to, namespace, json.dumps(data)))

    def told(self, **more):
        """A media status nobody asked for."""
        with self._lock:
            self.media.update(more)
            self.say(self.app[2], MEDIA, self._media(0))

    def start_app(self, app=PLAYER, namespaces=(MEDIA,)):
        """Another sender (or this one) starts *app*: the one before is gone."""
        with self._lock:
            old, self.media = self.app, None
            self.launches += 1
            self.app = (app, f"session-{self.launches}", f"web-{self.launches}", namespaces)
            if old:
                self.say(old[2], CONNECTION, {"type": "CLOSE"})
            self.say("receiver-0", RECEIVER, self._status(0))

    def new_media(self, url, **more):
        self.sessions += 1
        self.media = {"mediaSessionId": self.sessions, "playerState": "PLAYING", "currentTime": 0,
                      "supportedMediaCommands": 15, "playbackRate": 1,
                      "media": {"contentId": url, "streamType": "BUFFERED", "duration": 60.0,
                                "metadata": {}, "tracks": list(self.tracks)}, **more}

    # -- the protocol ---------------------------------------------------------------------

    def _status(self, number):
        apps = []
        if self.app:
            apps = [{"appId": self.app[0], "sessionId": self.app[1], "transportId": self.app[2],
                     "displayName": "x", "namespaces": [{"name": n} for n in self.app[3]]}]
        return {"type": "RECEIVER_STATUS", "requestId": number, "status": {
            "applications": apps, "volume": {"level": self.level, "muted": self.muted}}}

    def _media(self, number):
        return {"type": "MEDIA_STATUS", "requestId": number,
                "status": [self.media] if self.media else []}

    def _accept(self, server):
        while True:
            try:
                plain, _who = server.accept()
            except OSError:
                return
            threading.Thread(target=self._talk, args=(plain,), daemon=True).start()

    def _talk(self, plain):
        try:
            sock = self._ctx.wrap_socket(plain, server_side=True)
            sock.settimeout(60)         # reading never keeps another thread from writing
            with self._lock:
                self.conns.append(sock)
                self.connections += 1
            open_to = set()
            read = sock.makefile("rb")
            while True:
                head = read.read(4)
                if len(head) < 4:
                    return
                msg = unframe(read.read(struct.unpack(">I", head)[0]))
                self._answer(sock, open_to, msg[2], msg[3], msg[4], json.loads(msg[6]))
        except (OSError, ValueError):
            pass
        finally:
            plain.close()

    def _reply(self, sock, source, to, namespace, data):
        if self.delay:
            time.sleep(self.delay)
        out = frame(source, to, namespace, json.dumps(data))
        with self._lock:
            step = self.chop or len(out)
            for i in range(0, len(out), step):
                sock.sendall(out[i:i + step])

    def _answer(self, sock, open_to, source, to, ns, data):
        kind, number = data.get("type"), data.get("requestId", 0)
        if ns == HEARTBEAT:
            if kind == "PING":
                self.pings += 1
                if self.answers_pings:
                    self._reply(sock, to, source, ns, {"type": "PONG"})
            else:
                self.pongs += 1
            return
        with self._lock:
            self.got.append((ns, to, data))
        if ns == CONNECTION:
            (open_to.add if kind == "CONNECT" else open_to.discard)(to)
            return
        # As a real one: nobody is answered who did not CONNECT first.
        if to not in open_to or kind in self.mute_kinds:
            return
        if ns == RECEIVER:
            if kind == "LAUNCH":
                if self.launch_error:
                    return self._reply(sock, to, source, ns, {
                        "type": "LAUNCH_ERROR", "requestId": number, "reason": self.launch_error})
                self.start_app(data["appId"])
            elif kind == "SET_VOLUME":
                self.level = data["volume"].get("level", self.level)
                self.muted = data["volume"].get("muted", self.muted)
            elif kind == "STOP":
                self.start_app("E8C28D3C", ("urn:x-cast:com.google.cast.sse",))
            return self._reply(sock, to, source, ns, self._status(number))
        if ns != MEDIA or not self.app or to != self.app[2]:
            return None
        if kind == "LOAD":
            if self.load == "SILENT":
                return None
            if self.load != "PLAYING":
                return self._reply(sock, to, source, ns, {"type": self.load, "requestId": number,
                                                          "detailedErrorCode": 905})
            if self.media:
                self.told(playerState="IDLE", idleReason="INTERRUPTED")
            self.new_media(data["media"]["contentId"], currentTime=data.get("currentTime", 0))
            self.media["media"]["streamType"] = data["media"]["streamType"]
            if self.plays:
                self.media["playerState"] = "BUFFERING"
                threading.Thread(target=self.plays, args=(data,), daemon=True).start()
        elif kind != "GET_STATUS":
            if not self.media or data.get("mediaSessionId") != self.media["mediaSessionId"]:
                return self._reply(sock, to, source, ns, {
                    "type": "INVALID_REQUEST", "requestId": number, "reason": "INVALID_MEDIA_SESSION_ID"})
            if kind in ("PLAY", "PAUSE"):
                self.media["playerState"] = "PLAYING" if kind == "PLAY" else "PAUSED"
            elif kind == "SEEK":
                self.media["currentTime"] = data["currentTime"]
            elif kind == "EDIT_TRACKS_INFO":
                self.media["activeTrackIds"] = data["activeTrackIds"]
            elif kind == "STOP":
                self.media.update(playerState="IDLE", idleReason="CANCELLED")
                self._reply(sock, to, source, ns, self._media(number))
                self.media = None
                return None
        return self._reply(sock, to, source, ns, self._media(number))
