"""What the paired home server plays, on TV mode's Home (ui/tv_mode.py's
HomeScreen): the broadcasts this computer may join, as a shelf of their
own - OK joins through the window's own path, as Join on the card in the
picture's place does (ui/mw_home_activity.py), so a remote, a pad, LIRC
and the phone remote's keys reach it alike, and what is joined plays as
anything else in TV mode, full screen.

Asked only while TV mode's Home shows; never for a kids profile, offline,
or without a paired server that lets this computer watch. The tile's
picture is the channel's logo as this computer's own lists have it -
nothing is fetched for it that the lists would not fetch.
"""
from __future__ import annotations

from typing import Any, Callable

from ..i18n import tr
from .mw_home_activity import _broadcasts, _viewers


def tv_key(ch: Any) -> tuple:
    """What makes a broadcast the same tile from one answer to the next."""
    return (ch.source, ch.stream, ch.follow, ch.media, ch.fmt)


class _HomeTvMixin:
    def _hs_tv_server(self) -> Any:
        """The paired server TV mode's Home may show, else None."""
        p = self._hs_paired()
        if (p is None or self.player is None or self._offline()
                or not self._hs_activity_allowed(p)):
            return None
        return p

    def _hs_tv_rows(self, done: Callable[[Any], None]) -> None:
        """*done* is handed (the shelf's title, [(broadcast, line, said)])
        - the server's broadcasts this computer may join, each with its
        line under the tile and what a screen reader says of it - or None:
        no shelf. The answer comes off the window's thread."""
        from ..core import server_link as sl
        p = self._hs_tv_server()
        if p is None:
            done(None)
            return
        stamp = self._hsw_stamp()

        def back(st: Any) -> None:
            if st is None or not self._hsw_same(stamp) or self._hs_tv_server() != p:
                done(None)
                return
            rows = list(_broadcasts(st))
            live = self._hsw_cur
            if live and self._hsw_owns_player():
                # What this computer plays of the server's already.
                rows = [ch for ch in rows if ch.media
                        or (ch.source, ch.stream) != (live.source, live.stream)]
            out = []
            for ch in rows:
                if not self._hs_can_join(p, ch):
                    continue
                who = _viewers(ch, standalone=True)
                out.append((ch, ch.programme or who,
                            tr("onb_list_sep").join(filter(None, (ch.programme, who)))))
            done((f"{tr('hs_title')} · {p.name}", out))

        self._hsw_job(lambda: sl.activity(p), back, lambda _e: back(None))

    def _hs_tv_join(self, ch: Any) -> None:
        """A tile's OK: what the server plays, joined here."""
        p = self._hs_tv_server()
        if p is None or not self._hs_can_join(p, ch):
            return
        stamp = self._hsw_stamp()

        def current() -> bool:
            return (self._hsw_same(stamp) and bool(getattr(self, "_tv_on", False))
                    and self._hs_tv_server() == p)

        self._hs_join_channel(p, ch, current)

    def _hs_tv_logo(self, ch: Any, then: Callable[[str], None]) -> None:
        """A live broadcast's logo as this computer's lists have it, handed
        to *then* when there is one (a film's or episode's: none)."""
        if getattr(ch, "media", "") or not ch.source or not ch.stream:
            return

        def found(rows: dict) -> None:
            row = rows.get(ch.stream)
            url = row.get("stream_icon") if isinstance(row, dict) else None
            if isinstance(url, str) and url:
                then(url)

        self._hsw_shown(ch.source, found)
