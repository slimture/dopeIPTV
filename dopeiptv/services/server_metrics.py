"""The home server's ``/metrics``: Prometheus' text format, for a device with
the ``metrics`` scope - a metrics token the admin made (core/server_devices
``add_metrics``) - on server mode's plain http port (3675) and on its API's
(docs/design/server-api.md, section 11.3; step 6 of its section 17). Off
unless server mode's ``nerd_server_metrics`` is on (the server's page, or
Nerd > Remote and automation > Server mode in the window): 404 then.

**Counts, states and opaque ids alone** (``text``): the tuners and those in
use, the viewers, each served source's connections and limit by its id, the
recordings recording, scheduled and failed, the recordings' disk, the
devices, logins and tokens kept, the event streams open, the build's
version - never a title, a channel's or a device's name, an address, or
anything of a private playback (it is counted as any other, never named).
A source is named by the id the app gave it, a label written as
Prometheus' format escapes it (``label``).

On 3675 the token is taken from ``Authorization: Bearer`` alone, as on the
API (a query is kept in proxies' and servers' logs) - it crosses the home
network in the clear there, and opens nothing but these counts (``serve``:
home addresses only, a Host of the home, no web page, a wrong token counted
towards the address's lock-out, never this computer's). Each address may
ask them METRICS_RATE times a second (METRICS_BURST at once), every address
together METRICS_TOTAL_RATE, on both ports alike (``rate_of``: one budget
per server) - Prometheus scrapes every few seconds at most. The counter of
recordings that failed counts each job once (``Failed``), from the first
scrape on.
"""
from __future__ import annotations

import threading
import time
from typing import Any

from ..core import home_gate, num
from ..core.log import log

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
#: A label's value, at most this long.
LABEL_MAX = 64
#: Failed jobs remembered, so each is counted once.
FAILED_MAX = 4096
#: Each address's scrapes (a second, and at once), and every address's.
METRICS_RATE = 1.0
METRICS_BURST = 10.0
METRICS_TOTAL_RATE = 5.0
METRICS_TOTAL_BURST = 30.0


def label(value: Any) -> str:
    """*value* as a label's value in Prometheus' text format: backslash,
    double quote and a line's end escaped, at most LABEL_MAX characters, no
    other control character."""
    text = "".join(ch for ch in str(value)[:LABEL_MAX] if ch == "\n" or ch >= " ")
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


class Failed:
    """Recordings that failed, each job counted once - a counter that only
    grows through the server's run, whatever the recorder clears."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seen: set[str] = set()
        self._total = 0

    def count(self, jobs: list[Any]) -> int:
        with self._lock:
            for j in jobs[:FAILED_MAX]:
                if not isinstance(j, dict) or j.get("status") != "failed":
                    continue
                jid = str(j.get("id") or "")[:32]
                if jid and jid not in self._seen:
                    if len(self._seen) >= FAILED_MAX:
                        self._seen.clear()
                    self._seen.add(jid)
                    self._total += 1
            return self._total


_FAILED_LOCK = threading.Lock()


def rate_of(home: Any) -> home_gate.RateLimiter:
    """The scrapes' budget of *home* (a HomeServer): one for both its ports,
    made the first time it is asked."""
    with _FAILED_LOCK:
        got = getattr(home, "_metrics_rate", None)
        if not isinstance(got, home_gate.RateLimiter):
            got = home_gate.RateLimiter(rate=METRICS_RATE, burst=METRICS_BURST,
                                        total_rate=METRICS_TOTAL_RATE,
                                        total_burst=METRICS_TOTAL_BURST)
            home._metrics_rate = got
        return got


def _failed_of(api: Any) -> Failed:
    """The counter of *api*'s run (kept on it: a new run counts anew)."""
    with _FAILED_LOCK:
        got = getattr(api, "_metrics_failed", None)
        if not isinstance(got, Failed):
            got = Failed()
            api._metrics_failed = got
        return got


def _metric(out: list[str], name: str, kind: str, help_text: str,
            rows: list[tuple[str, Any]]) -> None:
    out.append(f"# HELP {name} {help_text}")
    out.append(f"# TYPE {name} {kind}")
    for labels, value in rows:
        n = num.number(value, 0, lo=0, hi=1e18)
        shown = str(int(n)) if float(n).is_integer() else repr(float(n))
        out.append(f"{name}{labels} {shown}")


def text(home: Any, api: Any) -> str:
    """The metrics of *home* (a HomeServer) and its *api* (an ApiServer), as
    Prometheus reads them."""
    from .. import __version__
    st = home.restream.status()
    chans = st.get("channels") or []
    per: dict[str, int] = {}
    for ch in chans:
        pid = str(ch.get("source") or "")
        per[pid] = per.get(pid, 0) + 1
    served = [str(p["id"]) for p in home.served()]
    jobs: list[Any] = []
    disk = None
    if api is not None:
        try:
            jobs, disk = api._look_jobs()
        except Exception as e:  # noqa: BLE001 - the rest is said all the same
            log.debug("server: the metrics' recordings not read: %s", type(e).__name__)
    states = [str(j.get("status") or "") for j in jobs[:FAILED_MAX] if isinstance(j, dict)]
    devices = api.store.devices() if api is not None else []
    out: list[str] = []
    _metric(out, "dopeiptv_tuners", "gauge", "Channels the server may stream at once.",
            [("", st.get("tuners") or 0)])
    _metric(out, "dopeiptv_tuners_in_use", "gauge", "Provider connections the server holds.",
            [("", st.get("in_use") or 0)])
    _metric(out, "dopeiptv_channels_streaming", "gauge", "Channels the server streams now.",
            [("", sum(1 for ch in chans if ch.get("state") != "file"))])
    _metric(out, "dopeiptv_viewers", "gauge", "Devices watching through the server.",
            [("", sum(len(ch.get("viewers") or []) for ch in chans))])
    _metric(out, "dopeiptv_source_connections", "gauge",
            "Connections to a served source the server holds, by the source's id.",
            [(f'{{source="{label(pid)}"}}', per.get(pid, 0)) for pid in served])
    _metric(out, "dopeiptv_source_limit", "gauge",
            "Channels a served source allows at once, by the source's id.",
            [(f'{{source="{label(pid)}"}}', home.limit(pid)) for pid in served])
    _metric(out, "dopeiptv_recordings_active", "gauge", "Recordings the server records now.",
            [("", states.count("recording"))])
    _metric(out, "dopeiptv_recordings_scheduled", "gauge",
            "Recordings scheduled, waiting for room among them.",
            [("", states.count("scheduled"))])
    _metric(out, "dopeiptv_recordings_failed_total", "counter",
            "Recordings that failed since the server started.",
            [("", _failed_of(api).count(jobs) if api is not None else 0)])
    if disk:
        _metric(out, "dopeiptv_disk_free_bytes", "gauge", "Free space where recordings go.",
                [('{volume="recordings"}', disk.get("free") or 0)])
        _metric(out, "dopeiptv_disk_total_bytes", "gauge", "Size of where recordings go.",
                [('{volume="recordings"}', disk.get("total") or 0)])
    _metric(out, "dopeiptv_devices_paired", "gauge", "Devices paired with the server.",
            [("", sum(1 for d in devices if d.kind not in ("xtream", "metrics", "subsonic")))])
    _metric(out, "dopeiptv_xtream_logins", "gauge", "Xtream logins kept.",
            [("", sum(1 for d in devices if d.kind == "xtream"))])
    _metric(out, "dopeiptv_metrics_tokens", "gauge", "Metrics tokens kept.",
            [("", sum(1 for d in devices if d.kind == "metrics"))])
    _metric(out, "dopeiptv_subsonic_keys", "gauge", "Music apps' API keys kept.",
            [("", sum(1 for d in devices if d.kind == "subsonic"))])
    if api is not None:
        _metric(out, "dopeiptv_event_streams", "gauge", "Event streams open.",
                [("", api.events.streams())])
    _metric(out, "dopeiptv_build_info", "gauge", "The server's version.",
            [(f'{{version="{label(__version__)}",kind="{label(home.mark)}"}}', 1)])
    return "\n".join(out) + "\n"


def serve(handler: Any, server: Any, method: str, who: str) -> None:
    """``GET /metrics`` on server mode's plain http port (3675), from
    services/home_server.py's handler: off - 404; then no web page, a Host
    of the home, the token from ``Authorization: Bearer`` alone and the
    ``metrics`` scope; a wrong token counted towards the address's
    lock-out (the caller looked whether it is shut out first)."""
    if method not in ("GET", "HEAD"):
        handler._text(405, "use GET", {"Allow": "GET, HEAD"})
        return
    api = server.api
    if not getattr(server.config, "metrics", False):
        handler._text(404, "not found")
        return
    if home_gate.cross_site(handler.headers):
        handler._text(403, "not for a web page")
        return
    if not home_gate.host_ok(handler.headers.get("Host")):
        server.refused_name(handler.headers.get("Host"))
        handler._text(403, "ask the server by this computer's address")
        return
    if not rate_of(server).allow(who):
        handler._text(429, "asked too often - try again in a moment", {"Retry-After": "5"})
        return
    if api is None:
        handler._text(503, "the server's API is off - its tokens with it",
                      {"Retry-After": "60"})
        return
    from .server_api import bearer
    token = bearer(handler.headers)
    dev = api.store.by_token(token) if token else None
    if dev is None:
        if token:
            home_gate.wrong_token(server.limiter, who, handler.headers,
                                  here=home_gate.this_computer(who),
                                  said="server: an address on the network kept guessing a "
                                       "metrics token")
            time.sleep(0.25)
        handler._text(401, "a metrics token is needed (Authorization: Bearer)",
                      {"WWW-Authenticate": 'Bearer realm="dopeIPTV"'})
        return
    if not dev.may("metrics"):
        handler._text(403, "this token does not open the metrics")
        return
    api.store.saw(dev.id)
    handler._send(200, text(server, api).encode("utf-8"), CONTENT_TYPE)
