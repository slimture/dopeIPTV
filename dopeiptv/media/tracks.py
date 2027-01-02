"""The player's audio and subtitle tracks, and a channel's own settings.

Which subtitle track a stream opens with, and whether it shows: a film or
an episode opens with a track chosen and hidden, so turning subtitles on
is only showing it - a track chosen during playback would drop what is
buffered and ask a slow panel again: seconds of frozen picture (_sub_defaults,
then _apply_sub_rule once the tracks are known). The one-shot choices the
window arms for the next play() (a title's remembered tracks, its subtitle
files, which channel it is), a subtitle file loaded into what plays (a
copy without stray right-to-left marks), the options menu's track entries
(``fill_audio_tracks``, ``fill_sub_tracks``, ``track_label``: the phone
remote's sheet is made of them) and a pick from them. Nerd: a channel's
own settings (core/channel_prefs.py), and the audio delay chosen kept for
the channel or the title playing.

Mixed into EmbeddedPlayer; it reads the player's attributes.
"""
from __future__ import annotations

import hashlib
import os
import re
import time
from collections.abc import Callable
from typing import Any

from ..core import channel_prefs
from ..core.log import log
from ..core.privacy import for_log
from ..i18n import current_language, tr
from .subtitle_text import fixed_bytes


# The tags a subtitle track's language comes as, per app language: ISO
# 639-2 (both forms where they differ) and 639-1.
_SUB_LANG_TAGS = {
    "en": "eng,en", "sv": "swe,sv", "es": "spa,es", "de": "ger,deu,de",
    "fr": "fre,fra,fr", "zh": "chi,zho,zh", "ru": "rus,ru", "th": "tha,th",
    "pt": "por,pt", "it": "ita,it", "nl": "dut,nld,nl", "pl": "pol,pl",
    "hr": "hrv,hr", "sr": "srp,sr", "el": "gre,ell,el", "tr": "tur,tr",
    "uk": "ukr,uk", "id": "ind,id", "vi": "vie,vi", "hi": "hin,hi",
    "ja": "jpn,ja", "ko": "kor,ko", "sw": "swa,sw", "ar": "ara,ar",
    "fa": "per,fas,fa", "he": "heb,he", "ur": "urd,ur",
}


def _language_place(track: dict, langs) -> int | None:
    """How far down *langs*, the person's order, a subtitle *track*'s
    language is; None in none of them. By its language tag, or - a track with
    none - by its title when that is a language's code ("swe"): a provider's
    stream names its track so and tags nothing."""
    tag = track.get("lang") or track.get("title")
    return next((n for n, one in enumerate(langs) if channel_prefs.same_language(tag, (one,))), None)


def _only_signs(track: dict, near: Any) -> bool:
    """Whether a subtitle *track* is marked as forced - by the film, or by
    the name of a file beside it (*near*, beside.Beside)."""
    return bool(track.get("forced") or (near is not None and near.forced(track)))


def _main_captions(subs: list[dict], mode: str, langs) -> dict | None:
    """The captions in the picture (CC1, else the digital Service 1) where
    English is asked for, or "Preferred language" with none chosen: the
    language spoken, in the American channels that have them, and mostly
    sent without a language (#94). Those that name one go by it."""
    if not (channel_prefs.same_language("eng", langs) if langs else mode == "lang"):
        return None
    for codec, title in (("eia_608", "CC1"), ("eia_708", "Service 1")):
        for t in subs:
            if t.get("codec") == codec and t.get("title") == title and not t.get("lang"):
                return t
    return None


def _show_track(player, m, sel: dict | None, pick: dict | None) -> None:
    """*pick* shown - chosen first when another (*sel*) is."""
    if pick is None:
        return
    try:
        if sel is None or sel.get("id") != pick.get("id"):
            from . import second_subtitles
            second_subtitles.clear(player)
            m["sid"] = pick.get("id")
        m["sub-visibility"] = True
    except Exception:
        pass


def _set_forced_only(m, on: bool) -> None:
    """Show only the forced subtitle events, or everything."""
    try:
        m["sub-forced-events-only"] = on
    except Exception:
        pass


_SUB_FIX_MAX_BYTES = 20 * 1024 * 1024


#: What one line of text at least looks like, in the formats that are read as text.
_CUE = re.compile(rb"-->|^\s*Dialogue:|\{\d+\}\{\d*\}", re.M | re.I)


def _holds_subtitles(path: str) -> bool:
    """False for a file with no line to show: empty, or a web page saved under
    a subtitle's name. The player finds that out only once it has let go of
    the subtitle that showed. True where it cannot be told."""
    if not path.lower().endswith((".srt", ".vtt", ".ass", ".ssa")):
        return True
    try:
        if os.path.getsize(path) > _SUB_FIX_MAX_BYTES:
            return True
        with open(path, "rb") as fh:
            return _CUE.search(fh.read().replace(b"\0", b"")) is not None      # UTF-16 too
    except OSError:
        return True


#: A copy of a subtitle file not written again for so many days goes: each
#: play of the film writes its own anew.
_COPY_DAYS = 30
_COPY_DIR = re.compile(r"[0-9a-f]{12}")


def sweep_subtitle_copies(now: float | None = None) -> int:
    """The copies ``_subtitle_to_load`` made that are older than
    ``_COPY_DAYS`` taken away, how many: they name what was watched, and
    nothing else took them. Only files in folders of its own names, no link
    followed. Off the window's thread."""
    from ..core.app_folders import cache
    base = os.path.join(cache() or "", "subtitles")
    oldest = (time.time() if now is None else now) - _COPY_DAYS * 86400
    gone = 0
    try:
        folders = [e.path for e in os.scandir(base)
                   if _COPY_DIR.fullmatch(e.name) and e.is_dir(follow_symlinks=False)]
    except OSError:
        return 0
    for folder in folders:
        try:
            for e in list(os.scandir(folder)):
                if e.is_file(follow_symlinks=False) \
                        and e.stat(follow_symlinks=False).st_mtime < oldest:
                    os.unlink(e.path)
                    gone += 1
            os.rmdir(folder)
        except OSError:
            continue                    # one newer in it, or not ours to take
    return gone


def _subtitle_to_load(path: str, unsaid: Callable[[], bool] | None = None) -> str:
    """*path*, or a copy of it without the right-to-left marks a file
    translated from Arabic or Hebrew can keep around every line
    (subtitle_text.py). The copy goes to the cache under the same file
    name, so the player still reads a language from it. *unsaid*: whether
    nothing may be written or logged, for a caller who knows which playback
    it is for (media/beside.py); else whether what plays now is private."""
    try:
        if os.path.getsize(path) > _SUB_FIX_MAX_BYTES:
            return path
        with open(path, "rb") as fh:
            fixed = fixed_bytes(fh.read())
    except OSError:
        return path
    from ..core.app_folders import cache
    base = cache()
    if fixed is None or not base:
        return path
    from ..core.privacy import playing_private
    if (unsaid() if unsaid is not None else playing_private()):
        # A copy in the cache would say what was watched: the file as it is.
        return path
    key = hashlib.sha1(os.path.abspath(path).encode(
        "utf-8", "surrogateescape")).hexdigest()[:12]
    folder = os.path.join(base, "subtitles", key)
    copy = os.path.join(folder, os.path.basename(path))
    try:
        os.makedirs(folder, exist_ok=True)
        with open(copy, "wb") as fh:
            fh.write(fixed)
    except OSError as e:
        log.info("subtitle: no fixed copy of %s: %s", for_log(path), e)
        return path
    log.info("subtitle: right-to-left marks taken out of %s",
             for_log(os.path.basename(path)))
    return copy


def shown_title(t: dict) -> str:
    """A track's own title as the menus show it - none for an external track
    that is no file of this computer's (its external-filename an address,
    or not told): the player names it by the address's last part, which for a web
    page's sound yt-dlp found (core/ytdlp.resolve) holds its tokens and the
    person's own IP address. A subtitle file the person added keeps its."""
    if t.get("external") and "://" in str(t.get("external-filename") or "://"):
        return ""
    return t.get("title") or ""


def _delay_key(channel: str) -> str:
    """Where the audio delay of a stream that is no channel (a film, a
    file) is kept (Nerd) - and where a channel's was, before it moved into
    its own settings (core/channel_prefs.py)."""
    return channel_prefs.legacy_key(channel)


class TracksMixin:
    _second_sid: int | None = None
    _beside: Any = None         # the subtitle files beside what plays (beside.Beside)
    _subs_folder = ""                       # where one was last picked

    def _beside_over(self) -> None:
        """Nothing more is looked for beside what played (media/beside.py)."""
        near, self._beside = self._beside, None
        if near is not None:
            near.over()

    def _sub_defaults(self, mode: str, live: bool, set_opt) -> None:
        """The subtitle track a stream opens with, and whether it shows.

        A subtitle track chosen during playback could cost a
        seek: it drops what it has buffered and asks for the stream again
        from a little earlier - on a film from a slow panel, five seconds or
        more of frozen picture each time subtitles were turned on. So a film
        or an episode opens with a track chosen even when none is to show,
        hidden: it is read along with the rest, and turning subtitles on is
        only showing it. Whether the setting shows it is decided once the
        tracks are known (_apply_sub_rule). A live channel cannot be sought
        - choosing a track later costs nothing there - and opens as before.
        """
        m = self.video.mpv
        s = self._settings
        langs = [x for x in (s.value("sub_lang", "") or "",
                             s.value("sub_lang2", "") or "") if x]
        self._sub_rule = None
        preferred = self._preferred_sub_langs(langs) if not live else []
        if live or mode == "forced":
            set_opt("sub-visibility", True)
            if mode == "off":
                set_opt("sid", "no")
                _set_forced_only(m, False)
                return
            set_opt("sid", "auto")
            # A primary + optional fallback language: the player's slang takes a
            # comma-separated priority list, so "swe,eng" means prefer
            # Swedish subs but fall back to English when absent - each
            # language every way a stream tags it ("swe", "sv"). "On (the
            # player's default)" takes the languages chosen too, as the player's
            # own default does: a language picked under it was ignored, and
            # easy to miss that it was. "Only forced" too: the signs of an
            # English film in the language chosen, not in the film's own.
            set_opt("slang", ",".join(channel_prefs.all_spellings(langs)))
            _set_forced_only(m, mode == "forced")
            if mode == "lang" or (mode == "auto" and langs):
                # A track tagged by its name alone ("swe" as its title, no
                # language) the player's slang never finds: the rule does.
                # Captions come with the first words said, after any silence.
                self._arm_sub_rule((mode, channel_prefs.all_spellings(langs)),
                                   self.CAPTIONS_WAIT_S)
            elif mode == "forced" and langs and not live:
                # The player knows a track marked so inside the film; a file
                # beside it only the app, by its name.
                self._arm_sub_rule((mode, channel_prefs.all_spellings(langs)))
            return
        set_opt("sid", "auto")
        # The track picked is the one most likely to be turned on: the
        # languages asked for, then the one turned on last, then the app's
        # own. Picking another later is the slow part. In "auto" a track
        # the file flags still shows (_apply_sub_rule).
        set_opt("slang", ",".join(preferred))
        _set_forced_only(m, False)
        set_opt("sub-visibility", False)
        if mode != "off":
            self._arm_sub_rule((mode, channel_prefs.all_spellings(langs)))

    #: How long after play() the rule waits for subtitle tracks: a stream's
    #: own (an HLS rendition, a TS's DVB or teletext subtitles) often come
    #: after its picture and sound, and the rule decided on the first look.
    SUB_RULE_WAIT_S = 20.0
    #: And on a live channel, whose captions are found once they are sent.
    CAPTIONS_WAIT_S = 120.0

    def _arm_sub_rule(self, rule: tuple | None, wait: float = SUB_RULE_WAIT_S) -> None:
        self._sub_rule = rule
        self._sub_rule_until = time.monotonic() + wait

    def _own_subtitles(self, own: dict, live: bool, set_opt) -> None:
        """Nerd: a channel's own subtitle choice, over what _sub_defaults
        just chose - "off", or a language first in line (the app's own
        after it). Its catch-up opens like a film: a track chosen, hidden,
        shown once the tracks say it is in that language (_apply_sub_rule)."""
        s = self._settings
        langs = [x for x in (s.value("sub_lang", "") or "",
                             s.value("sub_lang2", "") or "") if x]
        if live:
            also = langs if s.value("sub_mode", "auto") == "lang" else []
        else:
            also = self._preferred_sub_langs(langs)
        for prop, value in channel_prefs.subtitle_props(own, live, also):
            set_opt(prop, value)
        _set_forced_only(self.video.mpv, False)
        self._arm_sub_rule(channel_prefs.subtitle_rule(own, live))

    def _preferred_sub_langs(self, langs: list[str]) -> list[str]:
        """The languages a film's hidden track is chosen by: those asked
        for in Settings, the one turned on last, the app's language."""
        s = self._settings
        last = (s.value("sub_last_lang", "") or "") if s else ""
        out: list[str] = []
        for value in (*langs, last,
                      _SUB_LANG_TAGS.get(current_language(), "")):
            for tag in str(value).split(","):
                for spelled in channel_prefs.spellings(tag) or [tag.strip().lower()]:
                    if spelled and spelled not in out:
                        out.append(spelled)
        return out

    def _apply_sub_rule(self, m) -> None:
        """The stream's tracks are known: show the track chosen hidden at
        the start if the setting would have chosen it itself - one the file
        flags default or forced, or (by language) one in a language asked
        for. The same tracks the player showed before tracks were chosen hidden.

        In "auto" a track in a language chosen in Settings comes first - the
        first language before the fallback, whatever order the tracks are in -
        as the player's own default has it; else the one the file flags - taken, once,
        at the very start, what the player itself picked before. A track tagged by
        its name alone ("swe" as its title) counts as that language
        (_in_language). Subtitle tracks that come after the picture and
        sound are waited for a while (SUB_RULE_WAIT_S) before the rule
        gives up on the stream."""
        try:
            tracks = m.track_list or []
        except Exception:
            return
        if not tracks:
            return                        # not loaded yet: the next poll
        rule = self._sub_rule
        if rule is None:
            return
        mode, langs = rule
        subs = [t for t in tracks if t.get("type") == "sub"]
        if not subs and time.monotonic() < getattr(self, "_sub_rule_until", 0.0):
            return                        # its subtitles may come later
        near = self._beside
        if near is not None and near.awaited(subs):
            return                        # the files beside it: a moment more
        self._sub_rule = None
        from . import second_subtitles
        subs = second_subtitles.primary_only(m, subs)
        sel = next((t for t in subs if t.get("selected")), None)
        if near is not None:
            subs = near.choosable(subs)
        if mode == "forced":
            # One marked so in the film is the player's own to choose, unless
            # a file beside it is in a language wanted more.
            signs = [(at, near is None or not near.forced(t), n) for n, t in enumerate(subs)
                     if _only_signs(t, near) and (at := _language_place(t, langs)) is not None]
            best = min(signs, key=lambda s: (s[0], not s[1], s[2]), default=None)
            if best is not None and not best[1]:
                _show_track(self, m, sel, subs[best[2]])
            return
        # The first in the language wanted most. Only the signs in a better
        # one ("forced") are no reason to pass by all that is said.
        spoken = [(at, n) for n, t in enumerate(subs) if (at := _language_place(t, langs)) is not None]
        spoken = [p for p in spoken if p is spoken[0] or not _only_signs(subs[p[1]], near)]
        wanted = subs[min(spoken)[1]] if spoken else None
        place = _language_place(sel, langs) if sel is not None else None
        if place is not None and (not spoken or place <= min(spoken)[0]):
            wanted = sel                  # the one chosen is in that language already
        if wanted is None:
            wanted = _main_captions(subs, mode, langs)
        flagged = (next((t for t in subs if t.get("default")), None)
                   or next((t for t in subs if t.get("forced")), None))
        if mode == "auto":
            if wanted is None and near is not None:
                wanted = near.best(subs)
            _show_track(self, m, sel, wanted or flagged)
            return
        if mode == "lang" and wanted is not None and wanted is not sel:
            _show_track(self, m, sel, wanted)
            return
        if sel is None:
            # A hidden track is no chosen one to the app's player.
            _show_track(self, m, None, flagged)
            return
        if (sel.get("default") or sel.get("forced")
                or (mode == "lang" and wanted is sel)):
            try:
                m["sub-visibility"] = True
            except Exception:
                pass

    def set_track_prefs(self, aid=None, sid=None) -> None:
        """Arm one-shot audio/subtitle track ids for the next play() - the
        window passes a title's remembered choices here right before
        replaying/resuming it. Cleared by play() whether applied or not."""
        self._pref_aid = aid
        self._pref_sid = sid

    def set_channel(self, ckey: str | None) -> None:
        """Arm which channel the next play() is - its source's id and its
        stream's id (core/channel_prefs.channel_key); None for anything else.
        Nerd plays it with the settings of its own and keeps its audio delay
        there. Consumed by play(), whether it is a channel or not."""
        self._chan_armed = ckey or None

    def _prefs_store(self):
        if self._chan_store is None:
            self._chan_store = channel_prefs.ChannelPrefs(self._settings)
        return self._chan_store

    def _channel_own(self, chan: str | None, stream: str | None = None) -> dict:
        """The settings of its own channel *chan* plays with: {} for none,
        for anything that is no channel, and while Nerd is off (kept, not
        applied). A delay kept the old way for *stream* moves in. Never
        raises: a bad stored value must not stop a channel from playing."""
        if not chan or self._settings is None:
            return {}
        try:
            if not channel_prefs.enabled():
                return {}
            return self._prefs_store().get(
                chan, legacy=_delay_key(stream) if stream else None)
        except Exception as e:
            log.debug("channel settings of %s not read: %s", chan, e)
            return {}

    def channel_prefs_changed(self, chan: str | None) -> None:
        """The channel playing now got new settings of its own (its dialog):
        put in force as a Settings change is - the picture and the delay at
        once; the tracks it plays may wait for its next start."""
        m = self.video.mpv
        if (not chan or chan != self._chan_key or m is None
                or self.current_url is None):
            return
        self._chan_own = self._channel_own(chan)
        self.apply_default_options()
        if self._delay_chan == chan:
            try:
                value = channel_prefs.delay(self._chan_own.get("adelay"))
                m["audio-delay"] = value
                self._delay_set = bool(value)
            except Exception as e:
                log.debug("audio delay of %s not set: %s", chan, e)

    def set_sub_files(self, paths: list[str]) -> None:
        """Arm subtitle files for the next play() - one fetched or picked
        for this title before comes back with it. One-shot, like the track
        choices."""
        self._pref_sub_files = [str(p) for p in paths if p]

    def set_web_file(self, audio: str = "", headers: dict[str, str] | None = None) -> None:
        """Arm the next play() of a web page the window asked yt-dlp for
        (core/ytdlp.resolve): *audio*,
        the sound's own address where yt-dlp picked it apart from the
        picture - played as an external track of that file alone, looked at
        as the picture's address is -, and the *headers* yt-dlp says its
        server wants (embedded.web_file_options). One-shot, taken by the next
        play() whatever it opens, used only for a web page; neither address
        is ever written to the log."""
        self._web_armed = (str(audio or ""), dict(headers or {}))

    def add_subtitle(self, path: str, title: str = "", lang: str = "") -> bool:
        """Load a subtitle file into what is playing and show it."""
        m = self.video.mpv
        if m is None or not self.current_url:
            return False
        if not _holds_subtitles(str(path)):
            log.warning("sub-add %s: no subtitles in it", for_log(path))
            return False
        try:
            m.command("sub-add", _subtitle_to_load(str(path)), "select",
                      title or "", lang or "")
        except Exception as e:
            log.warning("sub-add %s failed: %s", for_log(path), e)
            return False
        from . import second_subtitles
        second_subtitles.clear(self)
        self._sub_rule = None
        # Loaded: from here on it is only about showing it, which must not
        # turn a loaded subtitle into a failure.
        _set_forced_only(m, False)
        try:
            m["sub-visibility"] = True
        except Exception as e:
            log.debug("sub-visibility after sub-add failed: %s", e)
        self.subtitle_added.emit(str(path))
        return True

    def _load_subtitle_file(self) -> None:
        from ..ui import file_pick
        from . import beside
        # The film's own folder; for a stream where the last one was picked.
        if beside.is_here(self.current_url):
            start = os.path.dirname(str(self.current_url))
        else:
            start = self._subs_folder or os.path.expanduser("~")
        path = file_pick.open_file(
            self.window(), tr("subs_pick_title"), start,
            tr("opt_subtitles") + " (*.srt *.ass *.ssa *.vtt *.ttml *.dfxp)")
        if path:
            self._subs_folder = os.path.dirname(path)
        if path and not self.add_subtitle(path):
            self.set_overlay_info(tr("subs_file_failed"))

    def _remember_delay(self, value: float) -> None:
        """The audio delay chosen. Nerd: kept for the channel playing - not
        for a private playback, which keeps nothing of what is played (a
        channel's own delay says it was watched), though private viewing
        ended before it did: then it holds for this stream only, and the
        next start sets the delay back (without Nerd, a reconnect of it does
        not)."""
        from ..core.privacy import playing_private
        if playing_private():
            self._delay_set = abs(value) >= 0.001
            if not (getattr(self, "_delay_chan", None) or getattr(self, "_delay_key", None)):
                # Without Nerd, over a reconnect as any title's - and, in
                # memory alone as it is, forgotten as it is stopped.
                self._delay_of, self._delay_private = getattr(self, "_delay_now", ""), True
            return
        chan = getattr(self, "_delay_chan", None)
        if chan and self._settings is not None:
            try:
                self._chan_own = self._prefs_store().set_delay(chan, value)
                self._delay_set = bool(channel_prefs.delay(value))
            except Exception as e:
                log.debug("audio delay of %s not kept: %s", chan, e)
            return
        key = getattr(self, "_delay_key", None)
        if key and self._settings is not None:
            self._delay_set = abs(value) >= 0.001
            if abs(value) < 0.001:
                self._settings.remove(key)
            else:
                self._settings.setValue(key, f"{value:g}")
            return
        # Without Nerd: this title's alone, kept over a reconnect of it.
        self._delay_private = False
        self._delay_set, self._delay_of = abs(value) >= 0.001, getattr(self, "_delay_now", "")

    def _tracks_of(self, kind: str) -> list[dict]:
        m = self.video.mpv
        if m is None:
            return []
        try:
            return [t for t in (m.track_list or []) if t.get("type") == kind]
        except Exception:
            return []

    @staticmethod
    def track_label(t: dict, own_title: bool = True) -> str:
        """A track as the menus name it: its language and title, and whether
        it is forced or a file of its own. *own_title* False: without the
        track's own title, which can name what plays (a file's tracks) - the
        phone remote's sheet while it plays privately. An external track from
        an address is never named by it (shown_title)."""
        parts = [t.get("lang") or "", shown_title(t) if own_title else ""]
        label = " ".join(p for p in parts if p).strip() or tr("player_track_n", n=t.get("id"))
        marks = [tr(key) for flag, key in (("forced", "player_track_forced"),
                                          ("external", "player_track_external")) if t.get(flag)]
        return f"{label} ({', '.join(marks)})" if marks else label

    def fill_audio_tracks(self, menu, own_titles: bool = True) -> None:
        """The audio tracks as the options menu lists them, the one playing
        checked; each picked through _pick_track (the phone remote's sheet
        is made of the same entries). *own_titles*: as track_label's."""
        for t in self._tracks_of("audio"):
            act = menu.addAction(self.track_label(t, own_titles))
            act.setCheckable(True)
            act.setChecked(bool(t.get("selected")))
            act.triggered.connect(
                lambda _c=False, tid=t.get("id"): self._pick_track("aid", tid))

    def fill_sub_tracks(self, menu, own_titles: bool = True) -> list[dict]:
        """Off and the subtitle tracks as the options menu lists them -
        teletext and DVB subtitles by language and page - the one shown
        checked; returns the tracks. *own_titles*: as track_label's."""
        from . import second_subtitles
        m = self.video.mpv
        off = menu.addAction(tr("opt_off"))
        off.setCheckable(True)
        sub_tracks = second_subtitles.primary_only(m, self._tracks_of("sub"))
        # A track chosen hidden (_sub_defaults) is off, as far as anyone
        # watching can tell.
        try:
            shown = bool(m["sub-visibility"]) if m else False
        except Exception:
            shown = True
        off.setChecked(not (shown and any(t.get("selected") for t in sub_tracks)))
        off.triggered.connect(lambda _c=False: self._pick_track("sid", "no"))
        for t in sub_tracks:
            if self._ttx_add_entry(menu, t, shown):
                continue
            act = menu.addAction(self.track_label(t, own_titles))
            act.setCheckable(True)
            act.setChecked(bool(t.get("selected")) and shown)
            act.triggered.connect(
                lambda _c=False, tid=t.get("id"): self._pick_track("sid", tid))
        return sub_tracks

    def _pick_track(self, prop: str, tid) -> None:
        """User picked an audio/subtitle track from the options menu: apply
        it and announce the choice so the window can remember it per title.

        Subtitles go off by hiding the track, not by letting it go, and on by
        showing it: choosing a track is what could drop the buffer and
        ask the provider again (_sub_defaults), so it happens only when the
        track asked for is another one."""
        if prop == "sid":
            from . import second_subtitles
            self._sub_rule = None
            self._ttx_forget()
        if prop != "sid":
            self._set_mpv(prop, tid)
        elif tid == "no":
            second_subtitles.clear(self)
            self._set_mpv("sub-visibility", False)
        else:
            m = self.video.mpv
            try:
                current = m.sid if m is not None else None
            except Exception:
                current = None
            if current != tid:
                second_subtitles.clear(self)
                self._set_mpv("sid", tid)
            self._remember_sub_lang(m, tid)
            # Picked on purpose: all of it, whatever "forced only" says.
            if m is not None:
                _set_forced_only(m, False)
            # A stream opened with subtitles off leaves them hidden.
            self._set_mpv("sub-visibility", True)
        self.track_selected.emit(prop, tid)

    def _remember_sub_lang(self, m, tid) -> None:
        """The language of a subtitle turned on by hand: the next film opens
        with a track in it chosen, hidden, so turning it on is instant. Not
        from a private playback: it would say what language was watched."""
        from ..core.privacy import playing_private
        if m is None or not self._settings or playing_private():
            return
        try:
            track = next((t for t in (m.track_list or [])
                          if t.get("type") == "sub" and t.get("id") == tid),
                         None)
        except Exception:
            return
        lang = str((track or {}).get("lang") or "").strip().lower()
        if lang and lang not in ("und", "unknown"):
            self._settings.setValue("sub_last_lang", lang)
