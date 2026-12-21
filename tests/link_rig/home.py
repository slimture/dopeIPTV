"""A real home server for one provider: one line of JSON (its port and a
pairing code), then alive until its stdin ends. argv: the provider's port."""
import json
import os
import sys
import tempfile
from pathlib import Path

from tests import test_server_sessions as t


class Client(t.FakeClient):
    def live_url(self, sid, fmt="ts"):
        return f"{self.base}/live/{sid}.ts"


class Provider:
    server_address = ("127.0.0.1", int(sys.argv[1]))


t.FakeClient = Client
home, api, host, pool = t._start(Path(tempfile.mkdtemp()), Provider)
home.restream.grace = 8.0
print(json.dumps({"port": api.port,
                  "code": api.new_pairing(("watch",), False, by="t").code}), flush=True)
sys.stdin.read()
os._exit(0)
