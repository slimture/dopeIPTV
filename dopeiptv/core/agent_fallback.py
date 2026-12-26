"""VLC's user agent for a stream's server that turns dopeIPTV's away, no Qt
(#77).

Some servers - a public playlist's among them - answer 403 to an app they
do not know and play for VLC. When a stream's request went out with the
app's own user agent (``DEFAULT``: the person set none of their own, nor did
its playlist) and the server answered 403, that server is put on trial
(``refused``): its next request says it is VLC (``OTHER``). Let in
(``answered``), the server keeps VLC's for the rest of the run - the player,
the rewind buffer, a recording, a download and server mode's restream all
send it there (``agent``). Refused again, it gets the app's own back and is
never tried again this run, so a refusal that is not about the user agent
costs one request more and nothing else.

A server is its scheme, host and port (``server_of``) - never a path, a
query or a login. What is learnt lives in memory alone, for this run, at
most ``MAX_SERVERS`` of them; the log names no address. ``try_other`` is the
one request of its own: the stream's address asked once with VLC's user
agent, its status alone read and the connection closed at once - what the
window's look at a failed stream (providers/diagnostics.py) does when the
player, not the app, met the 403."""
from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Any, Callable
from urllib.parse import urlsplit

from .log import log

#: The app's own user agent - what core/nerd.py calls DEFAULT_UA.
DEFAULT = "dopeIPTV/1.0"
#: The one tried in its place: Nerd's VLC preset (core/nerd.UA_PRESETS).
OTHER = "VLC/3.0.21 LibVLC/3.0.21"
#: Servers remembered at once; the oldest goes first.
MAX_SERVERS = 256

TRIAL, CHOSEN, REFUSED = "trial", "chosen", "refused"

_LOCK = threading.Lock()
_STATE: OrderedDict[tuple[str, str, int], str] = OrderedDict()
_PORTS = {"http": 80, "https": 443}


def server_of(url: Any) -> tuple[str, str, int] | None:
    """(scheme, host, port) of an http(s) address that is no address on
    this computer - None for anything else."""
    if not isinstance(url, str) or not url:
        return None
    try:
        parts = urlsplit(url.strip())
        scheme = parts.scheme.lower()
        host = (parts.hostname or "").lower().rstrip(".")
        port = parts.port or _PORTS.get(scheme, 0)
    except ValueError:
        return None
    if scheme not in _PORTS or not host or _on_this_computer(host):
        return None
    return scheme, host, port


def _on_this_computer(host: str) -> bool:
    """The app's own servers (the rewind buffer's, AceStream's engine) are
    never a provider that turns anyone away."""
    return host in ("localhost", "::1") or host.startswith("127.") or host.endswith(".localhost")


def _get(server: tuple[str, str, int]) -> str:
    return _STATE.get(server, "")


def _put(server: tuple[str, str, int], state: str) -> None:
    _STATE[server] = state
    _STATE.move_to_end(server)
    while len(_STATE) > MAX_SERVERS:
        _STATE.popitem(last=False)


def agent_for(url: Any) -> str:
    """VLC's user agent for *url*'s server when it is on trial or chosen,
    else "" - the caller's own choice goes then."""
    server = server_of(url)
    if server is None:
        return ""
    with _LOCK:
        return OTHER if _get(server) in (TRIAL, CHOSEN) else ""


def agent(url: Any, default: str = DEFAULT) -> str:
    """The user agent the app sends to *url* when nobody chose one."""
    return agent_for(url) or default


def chosen(url: Any) -> bool:
    server = server_of(url)
    if server is None:
        return False
    with _LOCK:
        return _get(server) == CHOSEN


def choose(url: Any) -> None:
    """VLC's for *url*'s server from now on, as the app that opened this
    window found out (core/window_handoff.py)."""
    server = server_of(url)
    if server is not None:
        with _LOCK:
            _put(server, CHOSEN)


def refused(url: Any, sent: Any) -> bool:
    """*url* answered 403 to a request that said *sent*. True when its server
    is put on trial now - the caller asks again, and ``agent`` gives VLC's.
    With VLC's on trial refused too, the server gets the app's own back for
    the run."""
    server = server_of(url)
    if server is None or not isinstance(sent, str):
        return False
    with _LOCK:
        state = _get(server)
        if sent == DEFAULT and not state:
            _put(server, TRIAL)
            log.info("user agent: a stream's server answered 403 to dopeIPTV's "
                     "- asking it once more as VLC")
            return True
        if sent == OTHER and state == TRIAL:
            _put(server, REFUSED)
            log.info("user agent: refused as VLC too - dopeIPTV's own again, "
                     "not tried again this run")
    return False


def answered(url: Any, sent: Any) -> None:
    """*url* let a request that said *sent* in (a 2xx status): VLC's on trial
    is kept for its server for the run."""
    server = server_of(url)
    if server is None or sent != OTHER:
        return
    with _LOCK:
        if _get(server) == TRIAL:
            _put(server, CHOSEN)
            log.info("user agent: let in as VLC - VLC's for that server "
                     "until the app closes")


def failed(url: Any) -> None:
    """A trial that could not be told - the server did not answer at all:
    the app's own again, not tried again this run."""
    server = server_of(url)
    if server is None:
        return
    with _LOCK:
        if _get(server) == TRIAL:
            _put(server, REFUSED)


def try_other(url: Any, headers: dict[str, str] | None = None,
              get: Callable[..., Any] | None = None) -> bool:
    """*url* answered 403 to dopeIPTV's user agent: asked once as VLC, with
    the channel's other *headers*. True when it was let in and its server
    keeps VLC's. One request, never more per server and run; its body is
    never read."""
    if not refused(url, DEFAULT):
        return False
    if get is None:
        from ._lazy_requests import requests
        get = requests.get
    sent = {k: v for k, v in (headers or {}).items() if k.lower() != "user-agent"}
    sent["User-Agent"] = OTHER
    try:
        r = get(url, stream=True, timeout=(4, 4), headers=sent)
    except Exception as e:
        log.debug("user agent: the try as VLC did not answer: %s", type(e).__name__)
        failed(url)
        return False
    try:
        code = getattr(r, "status_code", None)
    finally:
        try:
            r.close()
        except Exception:
            pass
    if isinstance(code, int) and 200 <= code < 300:
        answered(url, OTHER)
        return True
    if code == 403:
        refused(url, OTHER)
    else:
        failed(url)
    return False


def forget() -> None:
    """Everything learnt - the tests'."""
    with _LOCK:
        _STATE.clear()
