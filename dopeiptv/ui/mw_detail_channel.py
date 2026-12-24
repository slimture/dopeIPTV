"""The detail column's live channel in the window (``_DetailChannelMixin``;
ui/detail_channel.py draws it, mw_detail.py asks for the guide).

* ``_dc_begin``: a channel shown - its name, its line (its number where the
  lists show numbers, its category, how far back its archive reaches) and,
  until the guide answers, a calm word.
* ``_dc_show``: the guide's answer - what is on now in the card, the
  programmes after it under their days ("Later today", "Tomorrow", the
  weekday), and earlier today's where the channel's archive reaches them;
  each one booked marked (a recording to come, a reminder).
* What its actions do, through the paths the menus already take: Record
  this programme (``_record_programme``: on the air it records what plays,
  one connection), From the start and Watch (``_play_timeshift`` with the
  programme), Favorite (the list's own), Show in the guide (on this
  channel's row), Record and Remind me on a programme to come, its menu on
  Enter or a right click (``_epg_programme_menu``).

Another source's channel (Every source) shows its programmes alone: its
actions are its own source's, from its own menu.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from PyQt6.QtCore import QLocale, QPoint, Qt

from ..core.log import log
from ..core.stores import FAV_DEFAULT_GROUP
from ..i18n import tr
from .category_flags import category_flag
from .channel_list import channel_numbers_shown

#: The programmes of earlier today the archive list shows, newest first.
ARCHIVE_ROWS = 6


def _post_time(post: dict, key: str) -> float:
    when = post.get(key)
    return when.timestamp() if when is not None else 0.0


class _DetailChannelMixin:
    """MainWindow mixin: the column's live channel."""

    #: The channel the card shows, and the guide's answer for it:
    #: (on now, to come, earlier today, of an old guide).
    _dc_item: dict | None = None
    _dc_state: tuple | None = None
    #: The programmes that answer was made of (_show_epg's arguments), looked
    #: at again as one ends and the next begins; and whether the provider may
    #: be asked for more (False for what plays privately).
    _dc_rows: tuple | None = None
    _dc_ask = True

    # -- what it shows -------------------------------------------------------------

    def _dc_begin(self, it: dict) -> None:
        """A channel shown: its name and line; the guide on its way."""
        self._dc_item = it
        self._dc_state = self._dc_rows = None
        self._dc_ask = True
        card = self.channel_card
        card.set_channel(self.channel_display_name(it), self._dc_line(it))
        card.set_now(None)
        self._dc_actions()
        self.prog_list.set_note(tr("status_loading_programme_guide"))

    def _dc_own(self, it: dict | None) -> bool:
        """The source in use's channel - the actions are for it alone."""
        return bool(it) and not it.get("_xs") and it.get("stream_id") is not None

    def _dc_archive_days(self, it: dict | None) -> int:
        if not self._dc_own(it):
            return 0
        try:
            return int(self._timeshift_days(it) or 0)
        except Exception:
            return 0

    def _dc_line(self, it: dict) -> str:
        parts: list[str] = []
        if self._dc_own(it) and channel_numbers_shown(self.settings):
            try:
                n = self._chno_shown(it)
            except Exception:
                n = None
            if n not in (None, "", 0, "0"):
                parts.append(tr("detail_channel_number", n=n))
        cat = self._dc_category(it)
        if cat:
            parts.append(cat)
        days = self._dc_archive_days(it)
        if days:
            parts.append(tr("detail_archive_days_one") if days == 1
                         else tr("detail_archive_days", n=days))
        return " · ".join(parts)

    def _dc_category(self, it: dict) -> str:
        """The channel's category as the sidebar names it (TV alone)."""
        cat = it.get("category_id")
        if cat is None or self.mode != "live" or not self._dc_own(it):
            return ""
        for i in range(self.cat_list.count()):
            item = self.cat_list.item(i)
            d = item.data(Qt.ItemDataRole.UserRole)
            if d is None or isinstance(d, tuple) or str(d) != str(cat):
                continue
            text = item.text()
            head, sep, rest = text.partition("  ")
            if sep and head and not any(ch.isalnum() for ch in head):
                text = rest
            code, label = category_flag(text)
            return (label if code else text).strip()
        return ""

    def _dc_actions(self) -> None:
        it = self._dc_item
        own = self._dc_own(it)
        now = (self._dc_state or (None,))[0]
        fav = None
        if own:
            try:
                fav = bool(self.favs.is_favorite(it.get("stream_id")))
            except Exception:
                fav = None
        self.channel_card.set_actions(
            record=own and now is not None,
            start=own and now is not None and self._dc_archive_days(it) > 0,
            favorite=fav,
            guide=own and self.mode in ("live", "fav"))

    def _dc_show(self, current: dict | None, upcoming: list[dict], past: list[dict],
                 dated: list[dict]) -> None:
        """The guide's answer for the channel shown (mw_detail._show_epg)."""
        self._dc_state = (current, upcoming, past, dated)
        card = self.channel_card
        if current is not None:
            card.set_now(self._dc_now_words(current),
                         current["title"] or tr("detail_unknown_programme"),
                         self._dc_fraction(current), current.get("desc") or "",
                         facts=current.get("facts") or "")
        else:
            card.set_now(None, no_guide=not (upcoming or past or dated))
        self._dc_actions()
        self._dc_render()

    def _dc_now_words(self, post: dict) -> str:
        start, stop = post["start"], post["stop"]
        words = f"{start:%H:%M} – {stop:%H:%M}"
        left = int((stop - datetime.now().astimezone()).total_seconds() // 60) + 1
        if left > 0:
            words += " · " + tr("home_min_left", n=left)
        return words

    @staticmethod
    def _dc_fraction(post: dict) -> float:
        start, stop = post["start"], post["stop"]
        total = (stop - start).total_seconds()
        if total <= 0:
            return 0.0
        done = (datetime.now().astimezone() - start).total_seconds()
        return max(0.0, min(1.0, done / total))

    def _dc_render(self) -> None:
        """The programme list as the guide's answer has it, each booked one
        marked as it is now."""
        state = self._dc_state
        if state is None:
            return
        current, upcoming, past, dated = state
        groups: list[tuple[str, list[dict]]] = []
        if upcoming:
            today = datetime.now().astimezone().date()
            for post in upcoming[:self._epg_upcoming_count()]:
                day = post["start"].date()
                heading = (tr("detail_later_today") if day == today
                           else tr("detail_tomorrow") if day == today + timedelta(days=1)
                           else self._dc_weekday(post["start"]))
                if not groups or groups[-1][0] != heading:
                    groups.append((heading, []))
                groups[-1][1].append(self._dc_row(post, "later"))
        if past:
            groups.append((tr("detail_earlier_archive"),
                           [self._dc_row(p, "past") for p in past[:ARCHIVE_ROWS]]))
        if groups:
            self.prog_list.set_groups(groups)
        elif dated:
            self.prog_list.set_groups(
                [("", [self._dc_row(p, "old", with_date=True) for p in dated[-6:]])],
                note=tr("detail_epg_times_wrong"))
        else:
            self.prog_list.clear()

    @staticmethod
    def _dc_weekday(when: datetime) -> str:
        from .qt_i18n import app_locale
        name = app_locale().dayName(when.isoweekday(), QLocale.FormatType.LongFormat)
        return name[:1].upper() + name[1:]

    def _dc_row(self, post: dict, kind: str, with_date: bool = False) -> dict:
        when = post["start"]
        stamp = (f"{when.day}/{when.month} {when:%H:%M}" if with_date
                 else f"{when:%H:%M}")
        title = post["title"] or tr("detail_unknown_programme")
        if post.get("facts"):
            title = f"{title} · {post['facts']}"
        return {"when": stamp, "title": title,
                "kind": kind, "booked": self._dc_booked(post) if kind == "later" else None,
                "data": post}

    def _dc_booked(self, post: dict) -> str | None:
        """"rec" for a programme a recording to come or running covers,
        "remind" for one with a reminder, else None."""
        it = self._dc_item
        if not self._dc_own(it):
            return None
        sid = it.get("stream_id")
        starts = {round(_post_time(post, "start")), round(post.get("raw_start") or 0)}
        starts.discard(0)
        try:
            for job in getattr(self.rec, "jobs", ()) or ():
                if job.get("status") not in ("scheduled", "recording"):
                    continue
                if str(job.get("stream_key") or "") != str(sid):
                    continue
                at = float(job.get("prog_start") or 0)
                if any(abs(at - s) < 60 for s in starts):
                    return "rec"
        except Exception:
            log.debug("detail: recordings not read for the programme list", exc_info=True)
        rem = getattr(self, "reminders", None)
        if rem is not None:
            try:
                if any(rem.has(sid, s) for s in starts):
                    return "remind"
            except Exception:
                pass
        return None

    def _dc_tick(self) -> None:
        """Each minute: what is on now, how far it got, the minutes left -
        and, as it ends, nothing on until the next one begins."""
        state = self._dc_state
        if state is None:
            return
        current, upcoming = state[0], state[1]
        now = datetime.now().astimezone()
        if (now >= current["stop"] if current is not None
                else bool(upcoming) and now >= upcoming[0]["start"]):
            self._dc_moved_on(now)
            return
        if current is None:
            return
        self.channel_card.set_fraction(self._dc_fraction(current))
        self.channel_card.now_time.setText(self._dc_now_words(current))

    def _dc_moved_on(self, now: datetime) -> None:
        """What was on ended, or the next one began: the programmes at hand
        looked at again. Only once they are used up are there more to get:
        the guide's in memory, else the provider's."""
        state, rows = self._dc_state, self._dc_rows
        if rows is not None and any((p["stop"] or p["start"]) > now for p in state[1]):
            self._show_epg(*rows)
            return
        self._dc_show(None, [], state[2], [])
        it = self._dc_item
        if it is None:
            return
        if it.get("_xs"):
            self._xs_listings(it)
            return
        more = (self._dc_guide_rows(it, now.timestamp() - self._dc_since_today())
                if self.xmltv.is_loaded() else [])
        if any(float(p.get("stop_timestamp") or 0) > now.timestamp() for p in more):
            self._show_epg(more, self._item_key(it))
        elif self._dc_ask:
            self._request_epg(it)

    # -- what its actions do ---------------------------------------------------------

    def _dc_record_now(self) -> None:
        it, state = self._dc_item, self._dc_state
        if not self._dc_own(it) or state is None or state[0] is None:
            return
        self._dc_record(state[0])

    def _dc_record(self, post: dict) -> None:
        it = self._dc_item
        if not self._dc_own(it) or not isinstance(post, dict):
            return
        try:
            self._record_programme(it, post, _post_time(post, "start"), _post_time(post, "stop"))
        except Exception:
            log.exception("detail: the programme was not recorded")
        self._dc_render()

    def _dc_remind(self, post: dict) -> None:
        it = self._dc_item
        if not self._dc_own(it) or not isinstance(post, dict):
            return
        start = _post_time(post, "start")
        if start <= datetime.now().astimezone().timestamp():
            return
        try:
            self._add_reminder(it, {"title": post.get("title"), "start_timestamp": start,
                                    "stop_timestamp": _post_time(post, "stop")})
        except Exception:
            log.exception("detail: no reminder set")
        self._dc_render()

    def _dc_watch(self, post: dict) -> None:
        """A programme of earlier today from the archive."""
        it = self._dc_item
        if not self._dc_archive_days(it) or not isinstance(post, dict):
            return
        self._play_timeshift(it, prog=self._dc_prog(post))

    def _dc_from_start(self) -> None:
        it, state = self._dc_item, self._dc_state
        if not self._dc_archive_days(it) or state is None or state[0] is None:
            return
        # On the air: from its start up to now, on the live timeline.
        self._play_timeshift(it, prog=self._dc_prog(state[0]), from_start=True)

    @staticmethod
    def _dc_prog(post: dict) -> dict:
        """A programme as the archive's path takes it: the guide's own
        times, before the window's guide offset."""
        start = post.get("raw_start") or _post_time(post, "start")
        stop = post.get("raw_stop") or _post_time(post, "stop")
        return {"start_timestamp": float(start), "stop_timestamp": float(stop),
                "title": post.get("title") or ""}

    def _dc_favorite(self, on: bool) -> None:
        it = self._dc_item
        if not self._dc_own(it):
            return
        try:
            if on:
                self._fav_add_many("chan", [it], FAV_DEFAULT_GROUP)
            else:
                self._fav_remove_many("chan", [it])
        except Exception:
            log.exception("detail: the channel's favourite was not changed")
        self._dc_actions()

    def _dc_guide(self) -> None:
        """The guide, on this channel's row."""
        it = self._dc_item
        if not self._dc_own(it):
            return
        self._show_channel_in_guide(it)          # the list menu's own (mw_context)

    def _dc_menu(self, post: dict, at: QPoint) -> None:
        if isinstance(post, dict):
            self._epg_programme_menu(post, at)
            self._dc_render()

    def _dc_now_menu(self, at: QPoint) -> None:
        state = self._dc_state
        if state is not None and state[0] is not None:
            self._dc_menu(state[0], at)

    def _dc_wire(self) -> None:
        """The card's and the list's signals to their actions (mw_build_detail)."""
        card, lst = self.channel_card, self.prog_list
        card.record_clicked.connect(self._dc_record_now)
        card.start_clicked.connect(self._dc_from_start)
        card.favorite_toggled.connect(self._dc_favorite)
        card.guide_clicked.connect(self._dc_guide)
        card.menu_requested.connect(self._dc_now_menu)
        lst.record.connect(self._dc_record)
        lst.remind.connect(self._dc_remind)
        lst.watch.connect(self._dc_watch)
        lst.menu.connect(self._dc_menu)
