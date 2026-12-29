"""Teletext and DVB subtitles in the player (core/teletext_subs.py).

Their entries in the subtitle menu ("Swedish - teletext 199", "Finnish -
DVB subtitles"), the teletext page chosen per channel and the preferred
subtitle language picking one.

Mixed into EmbeddedPlayer; it reads the player's attributes.
"""
from __future__ import annotations

from PyQt6.QtCore import QLocale

from ..core import channel_prefs, privacy
from ..core import teletext as ttx
from ..core import teletext_subs as tsubs
from ..i18n import tr

#: The languages with a word of their own in the app (Settings' list).
_WORDS = ("swe", "eng", "nor", "dan", "fin", "ger", "fre", "spa", "ita",
          "por", "pol", "ara", "tur")


def language_label(code: str) -> str:
    """A track's language as the menu names it: the app's own word where it
    has one, else the language in its own words, else the code."""
    code = channel_prefs.lang(code)
    if not code:
        return tr("sub_lang_unknown")
    for main in _WORDS:
        if code in channel_prefs.spellings(main):
            return tr(f"lang_{main}")
    two = next((s for s in channel_prefs.spellings(code) if len(s) == 2), "")
    if two:
        loc = QLocale(two)
        name = loc.nativeLanguageName() if loc.language() != QLocale.Language.C else ""
        if name:
            return name[:1].upper() + name[1:]
    return code.upper()


def choice_label(c: tsubs.Choice) -> str:
    """"Swedish - teletext 199", "Swedish - teletext", "Finnish - DVB
    subtitles", and "(hard of hearing)" after one for them."""
    lang = language_label(c.lang)
    if c.kind == tsubs.DVBSUB:
        text = tr("sub_dvb", lang=lang)
    elif c.page is not None:
        text = tr("sub_ttx_page", lang=lang, page=ttx.page_text(c.page))
    else:
        text = tr("sub_ttx", lang=lang)
    return f"{text} ({tr('sub_hoh')})" if c.hoh else text


class TeletextSubsMixin:
    _ttx_pending = False
    _ttx_live = False
    _ttx_tracks: list[dict] = []
    _ttx_current: tsubs.Choice | None = None
    _ttx_store: tsubs.PageStore | None = None
    # The window's teletext viewer (None: not offered) and its key's text.
    open_teletext = None
    teletext_key = None

    # -- each stream ----------------------------------------------------------

    def _ttx_reset(self, live: bool = False) -> None:
        """A stream starts (or stops): what was known of the last one goes."""
        self._ttx_pending = True
        self._ttx_live = live
        self._ttx_tracks = []
        self._ttx_current = None

    def _ttx_langs(self) -> list[str]:
        """The subtitle languages asked for, the channel's own first."""
        s = self._settings
        out = []
        own = (getattr(self, "_chan_own", None) or {}).get("slang")
        if own and own != channel_prefs.SUB_OFF:
            out.append(str(own))
        elif self._ttx_live and s is not None and str(s.value("sub_live", "true")) == "false":
            return out              # live channels open without subtitles
        if s is not None and (own or s.value("sub_mode", "auto") == "lang"):
            out += [x for x in (s.value("sub_lang", "") or "",
                                s.value("sub_lang2", "") or "") if x]
        return out

    def _ttx_page_store(self) -> tsubs.PageStore:
        if self._ttx_store is None:
            self._ttx_store = tsubs.PageStore(self._settings)
        return self._ttx_store

    # -- the tracks known -----------------------------------------------------

    def _ttx_poll(self, m) -> None:
        """(the position poll) Once the stream's tracks are known: its
        teletext and DVB subtitle tracks, and the one this channel or
        language plays."""
        try:
            tracks = m.track_list or []
        except Exception:
            return
        if not tracks:
            return
        self._ttx_pending = False
        self._ttx_tracks = [t for t in tracks
                            if t.get("type") == "sub" and tsubs.track_kind(t)]
        if self._ttx_tracks:
            self._ttx_apply()

    def _ttx_apply(self) -> None:
        """The channel's own teletext page, or one in the language asked for
        (live, where no other subtitle in it was picked), shown."""
        m = self.video.mpv
        options = tsubs.choices(self._ttx_tracks)
        if m is None or not options:
            return
        choice = self._ttx_page_store().find(self._chan_key, options)
        langs = self._ttx_langs()
        if choice is None and self._ttx_live and langs \
                and not self._ttx_other_sub_in(m, langs):
            choice = tsubs.pick(options, langs)
        if choice is not None:
            self._ttx_play(choice, remember=False)
            return
        try:
            sid = m.sid
        except Exception:
            return
        # One the player picked itself.
        self._ttx_current = next((c for c in options if c.kind == tsubs.TELETEXT and c.track == sid),
                                 self._ttx_current)

    def _ttx_other_sub_in(self, m, langs: list[str]) -> bool:
        """The player picked a subtitle track of another kind in one of *langs*."""
        try:
            tracks = m.track_list or []
        except Exception:
            return False
        for t in tracks:
            if t.get("type") != "sub" or not t.get("selected") or tsubs.track_kind(t) \
                    == tsubs.TELETEXT:
                continue
            tl = channel_prefs.lang(t.get("lang"))
            if any(tl and tl in channel_prefs.spellings(x) for x in langs):
                return True
        return False

    def _ttx_play(self, choice: tsubs.Choice, remember: bool) -> None:
        """Show *choice*, the track selected only when it is another."""
        m = self.video.mpv
        if m is None:
            return
        from . import second_subtitles
        second_subtitles.clear(self)
        try:
            current = m.sid
        except Exception:
            current = None
        if current != choice.track:
            self._set_mpv("sid", choice.track)
        from .tracks import _set_forced_only
        _set_forced_only(m, False)
        self._set_mpv("sub-visibility", True)
        self._ttx_current = choice
        if remember and self._chan_key and choice.kind == tsubs.TELETEXT \
                and not privacy.playing_private():
            # A channel's page says it was watched: not kept for a private
            # playback (it shows for this one all the same).
            self._ttx_page_store().put(self._chan_key, choice)

    def _ttx_forget(self) -> None:
        """Subtitles off or another track picked by hand: the channel's
        teletext page goes."""
        if self._ttx_current is not None and self._chan_key \
                and not privacy.playing_private():
            self._ttx_page_store().forget(self._chan_key)
        self._ttx_current = None

    # -- the subtitle menu ----------------------------------------------------

    def _ttx_add_entry(self, menu, track: dict, shown: bool) -> bool:
        """*track*'s entry by language and page; False when it is neither
        teletext nor a DVB subtitle."""
        choice = tsubs.choice(track)
        if choice is None:
            return False
        act = menu.addAction(choice_label(choice))
        act.setCheckable(True)
        act.setChecked(bool(track.get("selected")) and shown)
        act.triggered.connect(lambda _c=False, ch=choice: self._ttx_pick(ch))
        return True

    def _ttx_pick(self, choice: tsubs.Choice) -> None:
        """Picked in the menu: shown, and its page kept for the channel."""
        self._ttx_play(choice, remember=True)
        self.track_selected.emit("sid", choice.track)
