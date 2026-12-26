"""An encrypted channel decrypted here, no Qt.

A ClearKey stream (its keys from the playlist or its key server, core/
stream_extras.py) is read by the app's own player beside the one on the
screen (core/own_stream.py), its picture and sound copied unchanged -
decrypted - into MPEG-TS, and that is what the rewind buffer takes in place
of a provider's answer (``opener``: an Ingest's). So such a channel rewinds,
records from the buffer and is cast from it to a Chromecast like any other -
on the one connection that copy holds; the player on the screen plays the
buffer and needs no key at all. A scheduled recording reads it the same way
(its own connection, core/own_recorder.py). Server mode still hands no such
channel to another device (services/share.kept_out).

Its address is an alias through the app's bridge (core/net_bridge.py), the
channel's own headers and the person's added there; one picture quality is
picked from the manifest by the bridge (core/manifest_pick.py, the person's
cap). Its keys never leave the app's own process, and no program is started.

Without its keys, or with a DRM nothing here opens, the channel plays as
before, straight from its server and with no rewind buffer (``ready``). So
does a finished file (a static DASH manifest, an HLS playlist that ends -
core/stream_extras.on_demand): the buffer takes a stream to go on, and
opened a 60-second clip again from its start as it ended, the picture
standing still; straight from its server it seeks and has its length.
Whether it is one is read before it plays (``wants_look``: its manifest,
once)."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .log import log


def ready(url: str) -> bool:
    """Whether *url* is an encrypted channel the app decrypts into the
    rewind buffer: ClearKey with its keys at hand (no DRM nothing here
    opens), an http(s) address, a player there to do it."""
    from . import own_convert, stream_extras
    extras = stream_extras.of(url)
    if extras is None or not extras.encrypted or extras.protected:
        return False
    if not str(url).lower().startswith(("http://", "https://")):
        return False
    # A finished file plays straight from its server (the module's docstring).
    if stream_extras.on_demand(url):
        return False
    return bool(stream_extras.keys_for(url, extras)) and own_convert.available()


def wants_look(url: str) -> bool:
    """Whether *url*'s manifest is to be read before it plays: a stream the
    app would decrypt into the buffer (``ready``) whose kind is not known -
    a finished file plays straight from its server instead
    (core/stream_extras.look_on_demand, on a worker)."""
    from . import stream_extras
    return not stream_extras.kind_known(url) and ready(url)


#: Why the buffer gives an encrypted channel up (NotAStream's words): the
#: copy of it held nothing - the player plays it as before.
NOT_DECRYPTED = "an encrypted stream the app could not read"


def headers_of(src: dict | None, url: str, extras: Any) -> tuple[dict[str, str], str]:
    """(the headers the bridge adds, the user agent sent): the
    channel's own (its playlist's), the person's own over them, as the
    player and a recording send them (core/stream_extras.merged)."""
    from . import agent_fallback, nerd, stream_extras
    from .dvr_ingest import USER_AGENT
    n = nerd.current()
    theirs = extras.header_dict() if extras is not None and extras.http else {}
    headers = stream_extras.merged(n.headers(src) if n.on else {}, theirs)
    named = next((v for k, v in headers.items() if k.lower() == "user-agent"), "")
    headers = {k: v for k, v in headers.items() if k.lower() != "user-agent"}
    agent = ((n.own_user_agent(src) if n.on else "") or named
             or (n.user_agent(src, url) if n.on else agent_fallback.agent(url, USER_AGENT)))
    return headers, agent


def open_stream(src: dict | None, url: str) -> Any:
    """(an Ingest opener's answer) the decrypted MPEG-TS of the stream at
    *url*, read as a provider's answer is (core/own_stream.Copied).
    NotAStream when it cannot be read so - at once, or as it ends without a
    byte: its keys or its stream could not be read. On a first try the
    buffer then gives the channel up and the player plays it as before
    (core/dvr_pool's refusal); after a stream it is a failed try like any."""
    from . import manifest_pick, nerd, offline, own_convert, own_stream, stream_extras
    from .dvr_ingest import NotAStream
    from .restream import NO_PRIVATE_WAY
    if offline.stream_refusal(url):
        raise NotAStream("offline mode: not on the internet")
    extras = stream_extras.of(url, use=True)
    keys = stream_extras.keys_for(url, extras)
    if not keys:
        raise NotAStream(NOT_DECRYPTED)
    headers, agent = headers_of(src, url, extras)
    try:
        # What the player plays: within the person's cap.
        got = own_stream.open_copy(src, url, headers, agent,
                                   manifest_pick.picker(nerd.current().hls_cap()), tuple(keys))
    except own_stream.NoWay as e:
        raise NotAStream(NO_PRIVATE_WAY) from e
    except own_convert.Failed as e:
        log.info("decrypt here: not begun (%s)", e)
        raise NotAStream(NOT_DECRYPTED) from e
    log.info("decrypt here: a channel read by the app's own player through the bridge")
    return _Decrypted(got)


class _Decrypted:
    """A copy that says NotAStream when it ended without a byte."""

    raw = None

    def __init__(self, copy: Any) -> None:
        self._copy = copy
        self.raise_for_status, self.close = copy.raise_for_status, copy.close

    def iter_content(self, size: int) -> Any:
        from .dvr_ingest import NotAStream
        yield from self._copy.iter_content(size)
        if self._copy.refused:
            raise NotAStream(NOT_DECRYPTED)


def opener(src: dict | None, then: Callable[..., Any]) -> Callable[..., Any]:
    """An Ingest opener for source *src*: an encrypted channel the app
    decrypts (``ready``) read through ``open_stream``, every other one by
    *then* as before."""
    def open_it(url: str, **kw: Any) -> Any:
        if ready(url):
            return open_stream(src, url)
        return then(url, **kw)
    return open_it
