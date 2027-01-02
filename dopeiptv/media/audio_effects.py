"""What the player does to the sound, and the picture music gets.

The visualiser: the player draws the audio (bars, spectrum, wave, scope or
freqs, in the theme's accent) where a music stream has no picture - the
window reads and keeps the choice (``vis_state``, ``vis_choose``). The
ten-band equaliser. Night mode (core/night_mode.py), put on and taken off
the core playing. Even loudness for one's own music (ReplayGain from its
tags, ``set_replaygain``). Each writes to the player only when what it
wants changed.

Mixed into EmbeddedPlayer; it reads the player's attributes.
"""
from __future__ import annotations

from ..core import night_mode
from ..core.log import log
from ..ui.theme import P


def equaliser_of(settings) -> tuple[list[float], bool]:
    """The ten bands the person chose, and whether the equaliser is on."""
    raw = settings.value("eq_gains", "")
    try:
        gains = [float(x) for x in str(raw).split(",")] if raw else []
    except ValueError:
        gains = []
    return (gains + [0.0] * 10)[:10], settings.value("eq_on", "false") == "true"


class AudioEffectsMixin:
    # -- music: visualiser + equaliser ---------------------------------------

    # Ten ISO bands, the shape every graphic equaliser uses.
    EQ_BANDS = (31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)
    EQ_PRESETS = {
        "flat":   (0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
        "bass":   (6, 5, 4, 2, 0, 0, 0, 0, 0, 0),
        "treble": (0, 0, 0, 0, 0, 1, 3, 4, 5, 6),
        "vocal":  (-2, -1, 0, 2, 4, 4, 3, 1, 0, -1),
        "rock":   (4, 3, 1, -1, -2, 0, 2, 3, 4, 4),
    }
    VIS_STYLES = ("bars", "spectrum", "wave", "scope", "freqs")

    # Filled in by the window: reading/writing the user's choices lives
    # there, the drawing lives here.
    open_equaliser = None
    vis_state = None          # () -> (on, style)
    vis_choose = None         # (on, style) -> None
    cover_state = None        # () -> Now playing's cover and words chosen
    cover_choose = None       # (True) -> None: they, not a visualiser

    def _vis_on_get(self) -> bool:
        try:
            return bool(self.vis_state and self.vis_state()[0])
        except Exception:
            return False

    def _vis_style_get(self) -> str:
        try:
            return (self.vis_state and self.vis_state()[1]) or "bars"
        except Exception:
            return "bars"

    def _cover_on_get(self) -> bool:
        try:
            return bool(self.cover_state and self.cover_state())
        except Exception:
            return False

    def _vis_pick(self, style: str | None) -> None:
        if self.vis_choose:
            self.vis_choose(style is not None, style or self._vis_style_get())

    def set_visualiser(self, on: bool, style: str = "bars", *,
                       playing: bool = False) -> None:
        """Show/hide the audio visualiser. A file with real video never gets
        one. The player draws it: a name and a colour, written only when it
        changes.

        *playing*: on the stream playing now (one found to be sound alone,
        or a style picked from the menu), not before the next one loads."""
        m = self.video.mpv
        self._vis_due = style if m is None and on else ""
        if m is None:
            return
        want = (bool(on), style if on else "")
        if getattr(self, "_vis_now", (False, "")) == want:
            return
        try:
            m["visualizer-color"] = P.get("accent", "")
            m["visualizer"] = style if on else "no"
            self._vis_now = want
            card = getattr(self, "_np_card", None)
            if card is not None:
                # The graph owned aid1. Without it the player can report EOF
                # with no audio selected. Re-selecting an unchanged option
                # is a no-op on a second toggle, so explicitly reset it first.
                if not on and playing and card.showing and card.showing.music and not m.aid:
                    m.file_local["aid"] = "no"
                    m.file_local["aid"] = 1
                self._np_place()
        except Exception as e:
            log.debug("visualiser %s failed: %s", "on" if on else "off", e)

    #: Even loudness from a song's own tags.
    REPLAYGAIN_MODES = ("no", "track", "album")

    def set_replaygain(self, mode: str) -> None:
        """Even loudness from the tags of one's own music: "album",
        "track", or "no". Written only when it changes on the core playing:
        a stream that is not one's own song plays without it."""
        if mode not in self.REPLAYGAIN_MODES:
            return
        m = self.video.mpv
        self._rg_due = mode if m is None and mode != "no" else ""
        if m is None:
            return
        now = getattr(self, "_rg_now", None)
        current = now[1] if isinstance(now, tuple) and now[0] == id(m) else "no"
        if current == mode:
            return
        try:
            m["replaygain"] = mode
            self._rg_now = (id(m), mode)
        except Exception as e:
            log.debug("replaygain %s failed: %s", mode, e)

    #: Asked for before there was a core - every first title of a run: what
    #: play() puts on it once it is there (_sync_effects).
    _eq_due: tuple | None = None
    _rg_due = ""

    def _sync_effects(self) -> None:
        """(play(), before the load) The equaliser, the even loudness and the
        visualiser that waited for the core. Nothing is written when nothing waits."""
        if self._eq_due:
            self.set_equaliser(self._eq_due)
        if self._rg_due:
            self.set_replaygain(self._rg_due)
        if self._vis_due:
            self.set_visualiser(True, self._vis_due)

    def set_equaliser(self, gains, enabled: bool = True) -> None:
        """Apply a ten-band equaliser (gains in dB, -12..+12). Disabled or
        all-flat means none at all: the sound goes through untouched."""
        m = self.video.mpv
        self._eq_due = None
        try:
            gains = [max(-12.0, min(12.0, float(g))) for g in gains][:10]
            gains += [0.0] * (10 - len(gains))
        except (TypeError, ValueError):
            return
        if m is None:
            if enabled and any(abs(g) > 0.05 for g in gains):
                self._eq_due = tuple(gains)
            return
        try:
            want = tuple(gains) if enabled else ()
            if getattr(self, "_eq_now", None) == want:
                return                 # already applied: leave the player alone
            self._eq_now = want
            on = enabled and any(abs(g) > 0.05 for g in gains)
            m["equalizer"] = ",".join(f"{g:.1f}" for g in gains) if on else ""
        except Exception as e:
            log.debug("equaliser failed: %s", e)

    #: The visualiser asked for before there was a core, or that the core
    #: before had: for play().
    _vis_due = ""

    def _effects_new_core(self) -> None:
        """(_video_fallback) Another core takes this one's place and has none
        of what this one was given: it waits for the next play()."""
        eq, rg, vis = (getattr(self, n, None) for n in ("_eq_now", "_rg_now", "_vis_now"))
        self._eq_now = self._rg_now = None
        self._vis_now = (False, "")
        if eq and any(abs(g) > 0.05 for g in eq):
            self._eq_due = eq
        if rg and rg[1] != "no":
            self._rg_due = rg[1]
        self._vis_due = vis[1] if vis and vis[0] else ""

    # -- louder than full ------------------------------------------------------

    #: How many times fuller than the volume says it may be made.
    BOOSTS = (1.0, 1.25, 1.5, 2.0)
    BOOST_KEY = "volume_boost"

    def boost(self) -> float:
        try:
            now = float(self._settings.value(self.BOOST_KEY, 1.0) or 1.0)
        except (AttributeError, TypeError, ValueError):
            return 1.0
        return now if now in self.BOOSTS else 1.0

    def set_boost(self, times: float) -> None:
        """For sound too quiet at full volume; kept until it is turned off."""
        if self._settings is not None:
            self._settings.setValue(self.BOOST_KEY, str(times))
        self._apply_boost()

    def _apply_boost(self) -> None:
        m = self.video.mpv
        if m is not None and m["volume-boost"] != self.boost():
            m["volume-boost"] = self.boost()

    def sound_untouched(self) -> bool:
        """What plays goes to an amplifier as it is: nothing here is heard on it."""
        m = self.video.mpv
        try:
            if m is None or not self.current_url:
                return False
            said = str(m["dope-untouched"])
            return said.startswith("sends ")
        except Exception:
            return False

    # -- night mode (the sound) ------------------------------------------------

    def night_mode_on(self) -> bool:
        return self._night_on

    def set_night_mode(self, on: bool) -> None:
        """Night mode on or off, onto the core at once while the stream
        plays on, and kept for every stream after (core/night_mode.py).
        Storing the choice is the caller's
        (toggle_night_mode stores it). Every way of switching it - the
        options menu, the window's key, Settings - comes here, and
        night_mode_changed tells the window, which says so once."""
        self._night_on = bool(on)
        self._sync_night()
        self.night_mode_changed.emit(self._night_on)

    def toggle_night_mode(self) -> bool:
        """The options menu's entry and the window's key: flipped,
        remembered and applied. The new state."""
        on = not self._night_on
        night_mode.store(self._settings, on)
        self.set_night_mode(on)
        return on

    def _night_from_menu(self, _checked: bool = False) -> None:
        self.toggle_night_mode()

    def _sync_night(self) -> None:
        """The core as night mode wants it. Written only when that differs
        from what this core was given: a play() with nothing changed writes
        nothing, and a core created after the choice (its GL surface builds
        it lazily) gets it on its first play(). Never raises."""
        m = self.video.mpv
        if m is None:
            return
        core = self._night_core() if self._night_core is not None else None
        mine = core is m
        given = self._night_now if mine else False
        if given == self._night_on:
            return
        took = night_mode.apply(m, self._night_on)
        import weakref
        try:
            self._night_core = weakref.ref(m)
        except TypeError:
            self._night_core = None
            return
        if took:
            self._night_now = self._night_on
            log.info("night mode %s", "on" if self._night_on else "off")
        else:
            log.warning("night mode not switched - tried again with the next stream")
