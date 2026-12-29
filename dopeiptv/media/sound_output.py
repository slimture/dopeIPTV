"""Where the sound goes, and how loud each channel plays - the player's side.

The options menu's "Sound output", in the sound's group: System default and
the devices the player lists (core/sound_output.py), the one in force checked; a
pick is kept for this computer and put on the core at once - the player opens the
new output itself. Every play() gives a core the device chosen when it has
not had it yet (``_sync_device``: nothing written while it is the system's
default and always was); a device that is not there now gives way to the
system's default, said once (``sound_device_gone``).

The volume per channel (core/channel_volume.py): a live channel plays at the
general level plus its own offset (``_volume_for_stream``, from play()); the
person's change of the volume - the slider, the keys, the phone remote, the
system's media controls, all through ``_set_volume`` - is that channel's
offset just after switching to it from another, else the general level's
(``_volume_kept``). Nothing applied from or kept of a private playback, nor
while the switch is off. The level shown is always what plays.

Mixed into EmbeddedPlayer; it reads the player's attributes.
"""
from __future__ import annotations

import time
import weakref

from ..core import channel_volume, privacy, sound_output
from ..core.log import log
from ..i18n import tr


class SoundOutputMixin:
    def _sound_init(self, general: int) -> None:
        # The device this core was given, and the core (a weak reference):
        # a new core is given it afresh, an unchanged one nothing.
        self._dev_core = None
        self._dev_given = sound_output.AUTO
        self._dev_gone_told: set[str] = set()
        # The volume per channel: the general level, the channel the level
        # shown was worked out for (None: none of its own), the last live
        # channel played, and until when a change is that channel's.
        self._vol_general = channel_volume.clamp_level(general)
        self._vol_chan: str | None = None
        self._vol_last_chan: str | None = None
        self._vol_learn_until = 0.0
        self._vol_applying = False
        self._vol_store = None
        self._vol_armed: str | None = None      # a station's, for the next play()
        # Television, music or the radio (core/channel_volume.LEVEL_KEYS):
        # what the level is of, and the next play()'s.
        self._vol_kind = self._vol_kind_armed = channel_volume.TV

    # -- the output ------------------------------------------------------------------

    def _sync_device(self, m) -> None:
        """The core as the output chosen wants it: written only when it
        differs from what this core was given; a device not there now gives
        way to the system's default, said once. Never raises."""
        if m is None:
            return
        SoundOutputMixin._hear_soundless(self, m)
        try:
            want = sound_output.chosen(self._settings)
            core = self._dev_core() if self._dev_core is not None else None
            given = self._dev_given if core is m else sound_output.AUTO
            if want != sound_output.AUTO:
                now = sound_output.renamed(want, m.audio_device_list)
                if now != want:
                    want = sound_output.store(self._settings, now)
            if want != sound_output.AUTO \
                    and not sound_output.present(want, m.audio_device_list):
                if want not in self._dev_gone_told:
                    self._dev_gone_told.add(want)
                    log.info("sound output: the device chosen is not here - the system's "
                             "default plays")
                    self.sound_device_gone.emit()
                want = sound_output.AUTO
            if want != given:
                m["audio-device"] = want
            self._dev_core = weakref.ref(m)
            self._dev_given = want
        except Exception as e:
            log.debug("sound output not set: %s", e)

    def _hear_soundless(self, m) -> None:
        """Told once by each core when no output at all could be opened, and for
        each stream whose sound is of a format the player has not."""
        observe = getattr(m, "observe_property", None)
        if not callable(observe) or getattr(self, "_soundless_core", lambda: None)() is m:
            return
        me = weakref.ref(self)

        def changed(_name, value) -> None:          # the player's thread
            player = me()
            if value and player is not None and not getattr(player, "_soundless_said", False):
                # Once: the player begins its wait anew with every channel.
                player._soundless_said = True
                try:
                    player.sound_missing.emit()
                except (RuntimeError, AttributeError):
                    pass

        def unplayable(_name, value) -> None:       # the player's thread
            player = me()
            if value and player is not None:
                try:
                    player.sound_unplayable.emit(str(value))
                except (RuntimeError, AttributeError):
                    pass
        try:
            observe("dope-soundless", changed)
            observe("dope-mute-format", unplayable)
            self._soundless_core = weakref.ref(m)
        except Exception as e:
            log.debug("a missing sound output is not followed: %s", e)

    def set_sound_output(self, name: str) -> None:
        """The menu's pick: kept for this computer, onto the core at once."""
        name = sound_output.store(self._settings, name)
        self._dev_gone_told.discard(name)
        log.info("sound output: %s", "the system's default" if name == sound_output.AUTO
                 else "a device of its own")
        self._sync_device(self.video.mpv)

    def fill_sound_outputs(self, menu) -> None:
        """The options menu's "Sound output": System default and the player's
        devices, the one in force checked."""
        m = self.video.mpv
        if m is None:
            return
        try:
            listed = sound_output.devices(m.audio_device_list)
        except Exception:
            listed = []
        from .menus import submenu
        sub = submenu(menu, tr("opt_sound_output"))
        want = sound_output.chosen(self._settings)
        here = want == sound_output.AUTO or any(n == want for n, _d in listed)
        default = sub.addAction(tr("opt_sound_default"))
        default.setCheckable(True)
        default.setChecked(not here or want == sound_output.AUTO)
        default.triggered.connect(lambda _c=False: self.set_sound_output(sound_output.AUTO))
        if listed:
            sub.addSeparator()
        for name, text in listed:
            # A device's own words: "&" is a word, not Qt's shortcut mark.
            a = sub.addAction(text.replace("&", "&&"))
            a.setCheckable(True)
            a.setChecked(name == want)
            a.triggered.connect(lambda _c=False, n=name: self.set_sound_output(n))

    # -- the volume per channel ------------------------------------------------------

    def _vol_kept_here(self) -> bool:
        """Whether channels keep a volume of their own now: the switch on,
        and what plays not private (nor the demo's, kept nowhere)."""
        return (channel_volume.enabled(self._settings) and not privacy.playing_private()
                and not privacy.keeping_nothing())

    def _vol_offsets(self):
        if self._vol_store is None:
            self._vol_store = channel_volume.ChannelVolume(self._settings)
        return self._vol_store

    def set_sound_kind(self, kind: str) -> None:
        """Arm what the next play() is to the volume: television, one's own
        music or the radio (core/channel_volume.LEVEL_KEYS), each at a level
        of its own. One-shot, as set_channel; none armed is television."""
        self._vol_kind_armed = kind if kind in channel_volume.LEVEL_KEYS else channel_volume.TV

    def set_station(self, key: str | None) -> None:
        """Arm which radio station the next play() is, for a volume of its
        own (core/channel_volume.station_key) - its volume alone: a station
        is no channel to Nerd's settings, teletext or stream information.
        One-shot, as set_channel."""
        self._vol_armed = channel_volume.station_key(key)

    def _volume_for_stream(self) -> None:
        """play(): the level the stream about to play gets - a live channel
        or a radio station its own (the general level and its offset), anything else the
        general level - shown on the sliders; and whether a change soon is
        the channel's (switched to from another channel or station)."""
        station, self._vol_armed = self._vol_armed, None
        kind = self._vol_kind_armed
        self._vol_kind_armed = channel_volume.TV
        same = kind == self._vol_kind
        self._vol_kind = kind
        if self._settings is not None and (not same or kind != channel_volume.TV):
            # Its own level - as stored: music beside a video moves it too
            # (ui/mw_side_music.py).
            self._vol_general = channel_volume.general(self._settings, kind)
        chan = (self._chan_key or station) if self._vol_kept_here() else None
        if chan is None:
            self._vol_learn_until = 0.0
        elif same and self._vol_last_chan is not None and chan != self._vol_last_chan:
            self._vol_learn_until = time.monotonic() + channel_volume.ADJUST_S
        self._vol_last_chan = chan
        self._vol_chan = chan
        try:
            offset = self._vol_offsets().offset(chan)
        except Exception as e:
            log.debug("volume per channel not read: %s", e)
            offset = 0
        self._show_volume(channel_volume.level(self._vol_general, offset))

    def _show_volume(self, level: int) -> None:
        """*level* on the sliders - while muted, kept for the unmute - with
        their signals on, so whoever follows the volume hears it, but not
        taken as the person's change (_set_volume)."""
        if getattr(self, "_muted", False):
            self._vol_before_mute = level
            return
        self._vol_applying = True
        try:
            for s in (self.vol, self.fs_vol):
                if s.value() != level:
                    s.setValue(level)
        finally:
            self._vol_applying = False

    def _volume_kept(self, value: int) -> None:
        """The person set the volume to *value*: the channel's offset or the
        general level, as core/channel_volume.split says; the general level
        stored as ``volume``."""
        chan = (self._vol_chan if self.current_url is not None and self._vol_kept_here()
                else None)
        if chan is None:
            self._vol_general = channel_volume.clamp_level(value)
        else:
            try:
                store = self._vol_offsets()
                old = store.offset(chan)
                learn = time.monotonic() < self._vol_learn_until
                self._vol_general, off = channel_volume.split(self._vol_general, old, value, learn)
                if off != old:
                    store.put(chan, off)
            except Exception as e:
                log.debug("volume per channel not kept: %s", e)
                self._vol_general = channel_volume.clamp_level(value)
        if self._settings is not None:
            self._settings.setValue(
                channel_volume.LEVEL_KEYS[self._vol_kind],
                int(self._vol_general))
