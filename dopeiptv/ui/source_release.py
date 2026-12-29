"""Verify that a failed live play has let go before trying another source.

Capture before detaching the buffer. Begin once, then poll ready on the
window's thread. A timeout is a refusal. Neither a Stop signal nor an
empty current_url confirms that the provider connection has ended.
"""
from __future__ import annotations

import os
from typing import Any

from ..core.connections import StreamReader


def _bridge(core: Any) -> Any:
    """Only our local bridge can say when its upstream has closed."""
    proxy = core["http-proxy"]
    if proxy == "":
        return None
    from ..core import net_bridge
    bridge = net_bridge.bridge_at(proxy)
    if bridge is None or bridge._up is not None:
        raise ValueError("unverified upstream proxy")
    return bridge


def _alone(session: Any) -> bool:
    return session.held is False and session.recording is False and session.any_private is False


def _finished(session: Any) -> bool:
    draining = session._draining
    return session.ingest.alive is False and (draining is None or draining.alive is False)


class Release:
    def __init__(self, player: Any) -> None:
        self._player = player
        self._generation = player._play_gen
        self._core = player.video.mpv
        self._bridge = _bridge(self._core)
        self._pool = player._dvr_pool
        self._session = session = player._dvr
        self._reader = session.ingest if session is not None else None
        self._draining = session._draining if session is not None else None
        self._begun = False

    def _same(self) -> bool:
        p, m = self._player, self._core
        return (p.video.mpv is m and p._play_gen == self._generation
                and not p._stopping and not getattr(p, "_hook_one_way", False)
                and m["stream-record"] == "" and _bridge(m) is self._bridge
                and p._dvr_pool is self._pool and (self._pool is None or self._pool.shared is False))

    def _ended(self) -> bool:
        p, s, m = self._player, self._session, self._core
        if not self._same() or p._dvr is not s:
            return False
        if s is not None:
            # A local read error while the ingest reconnects is not a
            # provider failure. A separate decrypting process or external
            # proxy can also outlive the reader.
            from ..core import nerd
            n = nerd.current()
            if (s.ingest is not self._reader or s.state not in ("failed", "stopped")
                    or not _alone(s) or getattr(self._reader._extras, "encrypted", False)
                    or (n.on and n.flag("nerd_proxy_player", True) and n.proxy(nerd.source(), s.url))):
                return False
        if self._bridge is None and any(os.environ.get(k) for k in (
                "HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy")):
            return False
        return (m.idle_active is True and m.path is None) or m.eof_reached is True

    def begin(self) -> bool:
        """Stop a file kept open at EOF. Never emit the user's Stop signal."""
        try:
            if self._begun or not self._ended():
                return False
            if self._core.path is not None:
                # As in EmbeddedPlayer.stop, blank before the player tears down
                # video output. A late Wayland repaint must be harmless.
                self._player.video.set_blank(True)
                self._core.command("stop")
            if self._session is not None:
                self._player._end_dvr()
            self._begun = True
            return True
        except Exception:
            return False

    def ready(self) -> bool:
        """No waiting here. Recheck even after a successful poll."""
        try:
            if not self._begun or not self._same() or self._player._dvr is not None:
                return False
            if self._core.idle_active is not True or self._core.path is not None:
                return False
            # Older requests can outlive entries in both the DVR pool
            # and the bridge cache. A job marked done is not proof of EOF.
            if StreamReader.any_running():
                return False
            if self._bridge is not None and self._bridge.busy != 0:
                return False
            s = self._session
            if self._draining is not None and self._draining.alive is not False:
                return False
            if s is not None and (s.streaming is not False or s.ingest is not self._reader
                                  or not _alone(s) or not _finished(s)):
                return False
            # A preceding rapid zap may still be draining another buffer.
            return self._pool is None or all(_finished(old) for old in self._pool.sessions)
        except Exception:
            return False


def capture(player: Any) -> Release | None:
    """Capture only terminal plays with observable owners of the stream."""
    try:
        release = Release(player)
        return release if release._ended() else None
    except Exception:
        return None
