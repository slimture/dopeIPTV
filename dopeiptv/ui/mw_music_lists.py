"""Music's sort orders and the profile's own local song lists.

Resolve every entry against the current music index. A list never supplies
a playable path, and an unmounted folder does not erase its songs.
"""
from __future__ import annotations

import json
from functools import partial

from PyQt6.QtWidgets import QMenu

from ..core import music, music_lists
from ..core.music_lists import LISTS, song_id
from ..i18n import tr
from . import message_box
from .list_place import PlaceCard

ORDERS = {
    "albums": ("artist", "az", "za", "new", "old"),
    "artists": ("az", "za", "albums"),
    "songs": ("artist", "az", "za", "album", "new", "old", "length"),
    "artist": ("old", "new", "az", "za"),
    "lists": ("az", "za"),
}
LABELS = {"az": "sort_az", "za": "sort_za", "artist": "music_artist",
          "album": "music_album", "albums": "music_albums", "new": "rec_sort_newest",
          "old": "rec_sort_oldest", "length": "rec_sort_longest"}


def ordered(items, order: str):
    """Keep the original order at ties. Undated songs and albums go last."""
    if order in ("az", "za"):
        return sorted(items, key=lambda x: music.sort_key(x.name if isinstance(x, music.Artist)
                                                         else x.title), reverse=order == "za")
    if order == "albums":
        return sorted(items, key=lambda a: -len(a.albums))
    if order == "album":
        return sorted(items, key=lambda t: music.sort_key(t.album))
    if order == "length":
        return sorted(items, key=lambda t: -(t.length or 0))
    if order == "new":
        return sorted(items, key=lambda t: t.year, reverse=True)
    if order == "old":
        return sorted(items, key=lambda t: (not t.year, t.year))
    return items


class MusicLists:
    def _mu_scope(self) -> str:
        return self._mu_open[0] if self._mu_open else self._mu_section()

    def _mu_order(self) -> str:
        scope = self._mu_scope()
        opts = ORDERS.get(scope, ())
        if not opts:
            return ""
        key = self.settings.value("music_sort_" + scope, "")
        return key if key in opts else opts[0]

    def _mu_sort(self, key: str) -> None:
        scope = self._mu_scope()
        if key in ORDERS.get(scope, ()):
            self.settings.setValue("music_sort_" + scope, key)
            self._mu_render()
            self._mu_page.scroll_to_top()

    def _mu_tools(self, page) -> None:
        scope = self._mu_scope()
        options = [(key, tr(LABELS[key])) for key in ORDERS.get(scope, ())]
        if page.header._sort_opts != options:
            page.header.set_sort(options, self._mu_order())
        elif options:
            page.header.set_sort_key(self._mu_order())
        page.show_tool(page.new_list, scope == "lists")

    def _mu_lists(self) -> dict[str, list[str]]:
        if self._profile_kids():
            return {}
        with music_lists.LOCK:
            self._mu_seen_lists = self.settings.value(LISTS, "{}")
            return music_lists.read(self._mu_seen_lists)

    def _mu_store(self, lists: dict[str, list[str]]) -> None:
        if not self._profile_kids():
            with music_lists.LOCK:
                if self.settings.value(LISTS, "{}") == self._mu_seen_lists:
                    self.settings.setValue(LISTS, json.dumps(lists, ensure_ascii=False))
                else:
                    self._show_toast(tr("music_list_changed"))
            self._mu_render()

    def _mu_reload_lists(self) -> None:
        if self._mu_showing() and self._mu_section() == "lists":
            if self.settings.value(LISTS, "{}") != getattr(self, "_mu_seen_lists", ""):
                if self._mu_open and self._mu_open[1] not in self._mu_lists():
                    self._mu_section_picked("lists")
                else:
                    self._mu_render()

    def _mu_list_tracks(self, name: str) -> list[music.Track]:
        return [self._mu_index[k] for k in self._mu_lists().get(name, []) if k in self._mu_index]

    def _mu_list_cards(self, words: str) -> list[PlaceCard]:
        lists = self._mu_lists()
        cards = []
        for name in sorted(lists, key=music.sort_key, reverse=self._mu_order() == "za"):
            if words.casefold() not in name.casefold():
                continue
            songs = [self._mu_index[k] for k in lists[name] if k in self._mu_index]
            n = len(songs)
            cover = self._mu_cover(self._mu_lib.album_of[songs[0].path]) if songs else ""
            cards.append(PlaceCard(key="list:" + name, title=name, image=cover,
                                   line=tr("music_count_songs_one" if n == 1
                                           else "music_count_songs", n=n),
                                   data=("list", name)))
        return cards

    def _mu_name_list(self, tracks=(), *, old: str = "") -> None:
        title = tr("ctx_rename" if old else "pl_dropped_title")
        name, ok = message_box.get_text(self, title, tr("playlist_name"), text=old, max_length=100)
        name = " ".join(name.split())
        if not ok or not name or name == old:
            return
        lists = self._mu_lists()
        if any(name.casefold() == k.casefold() for k in lists):
            message_box.warning(self, title, tr("music_list_exists"))
            return
        if old:
            if old not in lists:
                return
            lists[name] = lists.pop(old)
        else:
            lists[name] = list(dict.fromkeys(song_id(t.path) for t in tracks))
        self._mu_store(lists)
        if self._mu_showing() and self._mu_scope() == "lists":
            self._mu_page.filter.clear()
            self._mu_focus("list:" + name)

    def _mu_delete_list(self, name: str) -> None:
        if message_box.confirm(self, tr("btn_remove"), tr("music_delete_list", name=name),
                               default_yes=False):
            lists = self._mu_lists()
            lists.pop(name, None)
            self._mu_store(lists)

    def _mu_add_list(self, name: str, tracks) -> None:
        lists = self._mu_lists()
        if name in lists:
            lists[name] = list(dict.fromkeys([*lists[name], *(song_id(t.path) for t in tracks)]))
            self._mu_store(lists)
            self._show_toast(tr("music_added_list", name=name))

    def _mu_list_choices(self, menu: QMenu, tracks) -> None:
        menu.addAction(tr("pl_dropped_title") + "…", partial(self._mu_name_list, tracks))
        lists = self._mu_lists()
        if lists:
            menu.addSeparator()
        for name in sorted(lists, key=music.sort_key):
            menu.addAction(name.replace("&", "&&"), partial(self._mu_add_list, name, tracks))

    def _mu_edit_list(self, name: str, path: str, step: int) -> None:
        lists = self._mu_lists()
        rows = lists.get(name, [])
        key = song_id(path)
        if key not in rows:
            return
        i = rows.index(key)
        if step:
            j = i + step
            while 0 <= j < len(rows) and rows[j] not in self._mu_index:
                j += step
            if not 0 <= j < len(rows):
                return
            rows[i], rows[j] = rows[j], rows[i]
        else:
            rows.pop(i)
        self._mu_store(lists)
        if step:
            self._mu_focus("song:" + path)

    def _mu_save_queue(self) -> None:
        self._mu_name_list(self._mu_queued_tracks())

    def _mu_queued_tracks(self):
        tracks = (self._mu_index.get(song_id(row.get("_path") or ""))
                  for row in getattr(self, "_track_queue", []) or [])
        return [track for track in tracks if track is not None]
