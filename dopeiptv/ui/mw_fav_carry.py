"""Favourite channels carried to a source that has none (MainWindow mixin;
services/fav_carry.py works out what).

Each source keeps its own favourites, so one the person adds - a new
provider, a second account - starts with none. After its login, once its
lists are in (``WAIT_MS``), a source with no favourites of its own - no
channel, film or series - while another source has favourite channels is
looked at once: that source's favourites found among this one's channels, on
a worker, from the list its client holds (the list cache: no request of its
own while the copy is fresh), as its lists show them - none of a hidden
category, none hidden by hand. With any found, a decision card: "Nordic has
31 of your 34 favourite channels from Pirat. Copy them?". Copy files them in
the same folders, each folder's icon, colour and lock with it
(``_fav_carry_take``); dismissed, nothing is copied.

Asked once per source and profile, whatever the answer (``fav_carry.KEY``, a
profile's own); never for a kids profile, the demo, or a source that does not
load TV. Nothing leaves the computer."""

from __future__ import annotations

from typing import Any

from PyQt6 import sip
from PyQt6.QtCore import QTimer

from ..core import profiles, source_load
from ..core.log import log
from .mw_source_label import source_name
from ..core.stores import FAV_DEFAULT_GROUP, FavoriteStore
from ..core.workers import run_async
from ..i18n import tr
from ..services import fav_carry

#: After a login the source's lists are read first (refresh_playlist): the
#: look waits until they are in and its client holds them.
WAIT_MS = 45_000


def offer_text(plan: fav_carry.Plan, source: str, other: str) -> str:
    """The card's words: one channel, all of them, or some of them."""
    if plan.total == 1:
        return tr("fav_carry_offer_one", source=source, other=other)
    if plan.matched == plan.total:
        return tr("fav_carry_offer_all", source=source, total=plan.total, other=other)
    return tr("fav_carry_offer", source=source, found=plan.matched, total=plan.total,
              other=other)


class _FavCarryMixin:
    """MainWindow mixin: a source with no favourites offered another's."""

    _fav_carry_gen = 0

    def _fav_carry_soon(self, pl: Any) -> None:
        """After source *pl*'s login: looked at once its lists are in."""
        pid = str(pl.get("id") or "") if isinstance(pl, dict) else ""
        if not pid:
            return
        self._fav_carry_gen += 1
        gen = self._fav_carry_gen
        QTimer.singleShot(WAIT_MS, lambda: self._fav_carry_look(pid, gen))

    def _fav_carry_from(self, pid: str) -> str | None:
        """The source whose favourite channels to offer source *pid* (the
        one in use): None unless *pid* has no favourites at all, was never
        asked about, loads TV, and another source has favourite channels -
        never for a kids profile or the demo."""
        if self._own_source_id() != pid or self._profile_kids():
            return None
        if source_load.LIVE in self._load_off():
            return None
        if pid in fav_carry.offered(self.settings.value(fav_carry.KEY, "")):
            return None
        for attr in ("favs", "movie_favs", "series_favs"):
            store = getattr(self, attr, None)
            if store is None or any(store.groups.values()):
                return None
        own = self._own(self.settings)
        counts = []
        for other in self._mitt_other_ids():
            try:
                counts.append((other, len(FavoriteStore(own, f"favorites_{other}").items())))
            except Exception:
                continue
        return fav_carry.pick_source(counts)

    def _fav_carry_look(self, pid: str, gen: int) -> None:
        if sip.isdeleted(self) or gen != self._fav_carry_gen:
            return
        other = self._fav_carry_from(pid)
        if other is None:
            return
        client, prof = self.client, profiles.active_id()
        src = FavoriteStore(self._own(self.settings), f"favorites_{other}")
        groups = {g: list(items) for g, items in src.groups.items()}
        excluded = self.overrides.excluded_ids(source_load.LIVE, include_locked=False)
        hidden = self._channel_hidden

        def job() -> tuple[int, fav_carry.Plan]:
            rows = [r for r in (client.live_streams(None) or []) if isinstance(r, dict)]
            shown = [r for r in rows if str(r.get("category_id")) not in excluded
                     and not hidden(r, source_load.LIVE)]
            return len(rows), fav_carry.plan(groups, shown)

        def done(got: tuple[int, fav_carry.Plan]) -> None:
            if (sip.isdeleted(self) or gen != self._fav_carry_gen or self.client is not client
                    or profiles.active_id() != prof):
                return
            read, plan = got
            # No list read: asked another time. None found: nothing to say.
            if not read or not plan.matched or self._fav_carry_from(pid) != other:
                return
            self.settings.setValue(fav_carry.KEY,
                                   fav_carry.with_offered(self.settings.value(fav_carry.KEY, ""),
                                                          pid))
            names = {str(p.get("id")): source_name(p) for p in self.playlist_store.playlists()}
            log.info("favourites: %d of %d favourite channels of another source found in "
                     "the one in use - offered", plan.matched, plan.total)
            self._show_action_toast(
                offer_text(plan, names.get(pid, ""), names.get(other, "")),
                0, lambda: self._fav_carry_take(pid, other, prof, plan),
                label=tr("fav_carry_copy"), decide=True, key=f"fav_carry:{pid}")

        run_async(self.pool, job, done, lambda _e=None: None)

    def _fav_carry_take(self, pid: str, other: str, prof: str, plan: fav_carry.Plan) -> None:
        """The card's Copy: *plan*'s channels filed in source *pid*'s
        favourites for profile *prof*, in the folders they were in, each
        folder's icon, colour and lock as source *other* keeps them."""
        if profiles.active_id() != prof:
            return                  # another person's now: never theirs to fill
        own = profiles.pinned(self.settings, prof)
        here = self._own_source_id() == pid
        dst = self.favs if here and self.favs is not None else \
            FavoriteStore(own, f"favorites_{pid}")
        src = FavoriteStore(own, f"favorites_{other}")
        added = dst.add_all(plan.found)
        locked = src.locked_groups()
        for name in plan.found:
            if name == FAV_DEFAULT_GROUP:
                continue
            look, mine = src.group_look(name), dst.group_look(name)
            if (look.icon or look.accent) and not (mine.icon or mine.accent):
                dst.set_group_look(name, icon=look.icon or None, accent=look.accent or None)
            if name in locked and not dst.is_locked(name):
                dst.set_group_locked(name, True)
        log.info("favourites: %d channel(s) copied from another source", added)
        if here:
            self._fav_folders_changed()
            self.list_model.refresh_all()
        self._flash_status(tr("fav_carry_done_one") if added == 1
                           else tr("fav_carry_done", n=added), 8000)
