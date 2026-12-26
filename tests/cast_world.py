"""Pretend Chromecasts that take their time, and who reads the provider's
stream (test_cast_orders.py, test_cast_window_orders.py). Nothing here
touches the network."""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace as NS

URL = "http://192.0.2.9/live/%s.mp4"


class World:
    """Which TV reads which stream, and the most there ever were at once."""

    def __init__(self) -> None:
        self.on: dict[str, str] = {}
        self.most = 0
        self.lock = threading.Lock()
        self.log: list = []

    def play(self, tv: str, url: str) -> None:
        with self.lock:
            self.on[tv] = url
            self.most = max(self.most, len(self.on))
            self.log.append((tv, url[-5:-4]))

    def stop(self, tv: str) -> None:
        with self.lock:
            self.on.pop(tv, None)
            self.log.append((tv, "stop"))


class Media:
    """A receiver's media channel: the app is launched first, the stream is
    read a moment after it was asked for, and a stop with no session yet is
    a stop that never reached it."""

    def __init__(self, world: World, name: str) -> None:
        self.world, self.name, self.n = world, name, 0
        self.status = NS(player_state="UNKNOWN", idle_reason=None, media_session_id=None)
        self.loaded = threading.Event()

    def play_media(self, url, *_a, **_k) -> None:
        self.loaded.clear()

        def land() -> None:
            self.n += 1
            self.status = NS(player_state="PLAYING", idle_reason=None, media_session_id=self.n)
            self.world.play(self.name, url)
            self.loaded.set()
        threading.Timer(0.03, land).start()

    def stop(self) -> None:
        if self.status.media_session_id is None:
            raise RuntimeError("no session")
        self.status = NS(player_state="IDLE", idle_reason="CANCELLED",
                         media_session_id=self.status.media_session_id)
        self.world.stop(self.name)

    def block_until_active(self, timeout=None) -> None:
        self.loaded.wait(timeout)

    def update_status(self) -> None:
        pass

    def register_status_listener(self, *_a) -> None:
        pass


class Chromecast:
    def __init__(self, world: World, name: str) -> None:
        self.name, self.uuid = name, name
        self.media_controller = Media(world, name)
        self.cast_info = NS(host=f"192.0.2.{len(name)}")
        self.socket_client = NS(register_connection_listener=lambda *_a: None)
        self.status = NS(volume_level=0.5, volume_muted=False)
        self.connected = False

    def register_connection_listener(self, *_a) -> None:
        pass

    def wait(self, timeout=None) -> None:
        if not self.connected:
            time.sleep(0.03)
        self.connected = True

    def disconnect(self, timeout=None) -> None:
        self.connected = False
