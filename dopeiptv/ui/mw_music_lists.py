"""Music's sort orders and its playlists and starred songs: the profile's
own of this computer's library, and of the paired home server's library
those of the viewer this profile is there (ui/mw_music_viewer.py) - never
mixed: a playlist holds the songs of its own library alone, and what is
asked goes by the songs' own library, else by the one shown (``_mu_of_server``).

Resolve every entry against the current music index. A list never supplies
a playable path, and an unmounted folder does not erase its songs.
"""
from __future__ import annotations

import json
from functools import partial

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QListWidgetItem, QMenu

from ..core import music, music_lists
from ..core.music_lists import LISTS, song_id
from ..i18n import tr
from ..media.control_icons import _control_icon
from . import message_box
from .list_place import PlaceCard
from .mw_music_server import OWN, SERVER, server_song
from .mw_music_viewer import WHO_ROW, avatar_icon
from .theme import P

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
        page.show_tool(page.new_list, scope == "lists"
                       and (self._mu_at == OWN or self._mu_who_on()))

    def _mu_of_server(self, tracks=()) -> bool:
        """Whether what is asked is of the server's library: the songs' own
        says, else the library shown."""
        first = next(iter(tracks), None)
        return server_song(first.path) if first is not None else self._mu_at != OWN

    def _mu_has_stars(self) -> bool:
        """Whether the library shown has ★ Favorite songs."""
        if self._profile_kids():
            return False
        return self._mu_at == OWN or self._mu_stars_kept()

    def _mu_lists_offered(self) -> bool:
        """Whether the library shown has Playlists: this computer's always,
        the server's unless it keeps none."""
        return self._mu_at == OWN or self._mu_who_state != "none"

    def _mu_lists(self, at: str | None = None) -> dict[str, list[str]]:
        """The playlists of the library *at* (the one shown)."""
        if self._profile_kids():
            return {}
        if (at or self._mu_at) != OWN:
            return self._mu_srv_lists()
        with music_lists.LOCK:
            self._mu_seen_lists = self.settings.value(LISTS, "{}")
            lists = music_lists.read(self._mu_seen_lists)
            lists.pop(music_lists.LEGACY_STARS, None)
            return lists

    def _mu_store(self, lists: dict[str, list[str]]) -> None:
        if not self._profile_kids():
            with music_lists.LOCK:
                if self.settings.value(LISTS, "{}") == self._mu_seen_lists:
                    old = music_lists.read(self._mu_seen_lists)
                    if music_lists.LEGACY_STARS in old:
                        lists[music_lists.LEGACY_STARS] = old[music_lists.LEGACY_STARS]
                    self.settings.setValue(LISTS, json.dumps(lists, ensure_ascii=False))
                else:
                    self._show_toast(tr("music_list_changed"))
            self._mu_render()

    def _mu_reload_lists(self) -> None:
        showing = self._mu_showing() and not self._profile_kids()
        now = self.player.now_playing() if self.player is not None else None
        if not showing and not (now and now.music):
            self._mu_list_timer.stop()
            return
        changed = (self.settings.value(music_lists.STARS, "[]") != getattr(self, "_mu_seen_stars", "")
                   or self.settings.value(LISTS, "{}") != getattr(self, "_mu_seen_star_lists", ""))
        if changed:
            stars = frozenset(self._mu_stars(OWN))
            if showing and self._mu_at == OWN:
                self._mu_page.view.set_favorites(stars)
            if now and now.music:
                self._np_update(favorites=frozenset(self._mu_all_stars()))
        # The server's are read when its library shows and after a change
        # (mw_music_viewer): nothing of it is watched here.
        showing = showing and self._mu_at == OWN
        if showing and (changed or self.settings.value(LISTS, "{}") != getattr(self, "_mu_seen_lists", "")):
            if self._mu_section() != "lists":
                self._mu_side_refresh()
            elif self._mu_open and self._mu_open[1] and self._mu_open[1] not in self._mu_lists():
                self._mu_section_picked("lists")
            else:
                self._mu_render()

    def _mu_side_refresh(self) -> None:
        """Only rebuild when the names, sort direction, language or colours change."""
        side = getattr(self, "_mu_side_lists", None)
        if side is None:
            return
        self._show_sidebar_lists()
        self._mu_side_libs_refresh()
        # The playlists of the library shown: the server's are its viewer's,
        # none while nobody is chosen there - the column asks who then.
        shown, ask = self._mu_side_who_refresh()
        kids = self._profile_kids()
        shown, ask = shown and not kids, ask and not kids
        self._mu_side_title.setVisible(shown or ask)
        self._mu_side_add.setVisible(shown)
        side.setVisible(shown or ask)
        title, add, stars = tr("menu_playlists"), tr("pl_dropped_title"), tr("music_favorite_songs")
        if self._mu_side_title.text() != title.upper():
            self._mu_side_title.setText(title.upper())
        if not shown:
            # Nobody is chosen on the server: one row that asks who.
            words = tr("hs_viewer_choose") if ask else ""
            signature = (self._mu_at, words, P["accent"])
            if getattr(self, "_mu_side_signature", None) != signature:
                self._mu_side_signature = signature
                side.clear()
                if ask:
                    row = QListWidgetItem(avatar_icon(None), words, side)
                    row.setData(Qt.ItemDataRole.UserRole, WHO_ROW)
            side.setCurrentRow(-1)
            return
        names = sorted(self._mu_lists(), key=music.sort_key,
                       reverse=self.settings.value("music_sort_lists") == "za")
        starred = self._mu_has_stars()
        signature = (self._mu_at, names, starred, title, add, stars, P["text2"], P["accent"])
        if getattr(self, "_mu_side_signature", None) != signature:
            self._mu_side_signature = signature
            side.setAccessibleName(title)
            self._mu_side_add.setAccessibleName(add)
            self._mu_side_add.setToolTip(add)
            self._mu_side_add.setIcon(_control_icon("playlist_add", P["text2"]))
            note = self._nav_icon("music", 16)
            star = _control_icon("starred", P["accent"])
            side.clear()
            for name in [*([""] if starred else []), *names]:
                row = QListWidgetItem(note if name else star, name or stars, side)
                row.setData(Qt.ItemDataRole.UserRole, name)
        active = self._mu_open
        current = -1
        if active and active[0] == "list":
            if not active[1]:
                current = 0 if starred else -1
            elif active[1] in names:
                current = int(starred) + names.index(active[1])
        if side.currentRow() != current:
            side.setCurrentRow(current)

    def _mu_stars(self, at: str | None = None) -> list[str]:
        """The starred songs of the library *at* (the one shown)."""
        if self._profile_kids():
            return []
        if (at or self._mu_at) != OWN:
            return self._mu_srv_stars()
        with music_lists.LOCK:
            self._mu_seen_stars = self.settings.value(music_lists.STARS, "[]")
            self._mu_seen_star_lists = self.settings.value(LISTS, "{}")
            return music_lists.favorites(self._mu_seen_stars, music_lists.read(self._mu_seen_star_lists))

    def _mu_toggle_star(self, path: str) -> None:
        if not path or self._profile_kids():
            return
        if server_song(path):
            self._mu_srv_star(path)         # the viewer's on the server
            return
        ref = song_id(path)
        with music_lists.LOCK:
            want = ref not in self._mu_stars(OWN)
            saved = music_lists.set_star(self.settings, music_lists.STARS, ref, want)
        if not saved:
            self._show_toast(tr("music_stars_full", n=music_lists.STARS_MAX))
        self._mu_reload_lists()

    def _mu_list_tracks(self, name: str) -> list[music.Track]:
        keys = self._mu_lists().get(name, []) if name else self._mu_stars()
        return [self._mu_index[k] for k in keys if k in self._mu_index]

    def _mu_list_cards(self, words: str) -> list[PlaceCard]:
        lists = self._mu_lists()
        cards = []
        names = sorted(lists, key=music.sort_key, reverse=self._mu_order() == "za")
        # Empty names are invalid for custom playlists. Reserve that key for
        # Favorites so neither a translation nor a user's list can collide.
        if self._mu_has_stars():
            lists[""] = self._mu_stars()
            names.insert(0, "")
        for name in names:
            title = name or "★ " + tr("music_favorite_songs")
            if words.casefold() not in title.casefold():
                continue
            songs = [self._mu_index[k] for k in lists[name] if k in self._mu_index]
            n = len(songs)
            cover = self._mu_cover(self._mu_lib.album_of[songs[0].path]) if songs else ""
            cards.append(PlaceCard(key="list:" + name, title=title, image=cover,
                                   line=tr("music_count_songs_one" if n == 1
                                           else "music_count_songs", n=n),
                                   data=("list", name)))
        return cards

    def _mu_name_list(self, tracks=(), *, old: str = "") -> None:
        if self._mu_of_server(tracks):
            self._mu_srv_name_list(tracks, old)
            return
        title = tr("ctx_rename" if old else "pl_dropped_title")
        name, ok = message_box.get_text(self, title, tr("playlist_name"), text=old, max_length=100)
        name = " ".join(name.split())
        if not ok or not name or name == old:
            return
        lists = self._mu_lists(OWN)
        if name == music_lists.LEGACY_STARS or any(name.casefold() == k.casefold() for k in lists):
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
        if self._mu_at != OWN:
            self._mu_srv_delete_list(name)
            return
        if message_box.confirm(self, tr("btn_remove"), tr("music_delete_list", name=name),
                               default_yes=False):
            lists = self._mu_lists(OWN)
            lists.pop(name, None)
            self._mu_store(lists)

    def _mu_add_list(self, name: str, tracks) -> None:
        if self._mu_of_server(tracks):
            self._mu_srv_add_list(name, tracks)
            return
        lists = self._mu_lists(OWN)
        if name in lists:
            lists[name] = list(dict.fromkeys([*lists[name], *(song_id(t.path) for t in tracks)]))
            self._mu_store(lists)
            self._show_toast(tr("music_added_list", name=name))

    def _mu_list_choices(self, menu: QMenu, tracks) -> None:
        """New playlist… and the playlists of the songs' own library."""
        menu.addAction(tr("pl_dropped_title") + "…", partial(self._mu_name_list, tracks))
        lists = self._mu_lists(SERVER if self._mu_of_server(tracks) else OWN)
        if lists:
            menu.addSeparator()
        for name in sorted(lists, key=music.sort_key):
            menu.addAction(name.replace("&", "&&"), partial(self._mu_add_list, name, tracks))

    def _mu_edit_list(self, name: str, path: str, step: int) -> None:
        if server_song(path):
            self._mu_srv_edit_list(name, path, step)
            return
        lists = self._mu_lists(OWN)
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
        """The queue's songs a playlist can keep: this computer's own."""
        own = self._mu_shelf(OWN).index
        tracks = (own.get(song_id(row.get("_path") or ""))
                  for row in getattr(self, "_track_queue", []) or [])
        return [track for track in tracks if track is not None]
