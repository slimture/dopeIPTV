"""The cast window (``CastDialog``): the Chromecasts, DLNA TVs, Kodis and
Apple TVs the search finds, the ones added by their address, the tracks
and the quality to cast with, and the TV cast to last on top and picked
(``last_device``, ``remember_device``, ``last_first``,
``cast_button_text``); what it says when the search found nothing
(``none_found_text``). The casting itself is providers/chromecast.py's,
providers/casting.py's and the window's (ui/mw_cast.py).
"""

from __future__ import annotations

import json

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QLabel, QListWidget,
    QPushButton, QVBoxLayout, QWidget,
)

from ..core.log import log
from ..core.workers import run_async
from ..i18n import LocalizedError, tr
from . import a11y
from ..providers.cast_bridge import normalise_quality, probe_tracks


#: The TV cast to last, for a channel and for a title (a film, an episode, a
#: recording...): the household's, a device's name and nothing more.
LAST_DEVICE_KEY = "cast_last_device"


def _last_devices(settings) -> dict:
    try:
        got = json.loads(str(settings.value(LAST_DEVICE_KEY, "") or "{}"))
    except (TypeError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def last_device(settings, live: bool) -> str:
    """The TV cast to last for a channel (*live*) or a title - else the one
    cast to last at all; "" for none."""
    got = _last_devices(settings)
    return str(got.get("live" if live else "title") or got.get("any") or "")


#: How many devices are known by what they were when last cast to.
KNOWN_MAX = 32


def remember_device(settings, live: bool, name: str, ident: str = "") -> None:
    """*name* is the TV cast to last (for this kind of thing, and at all) -
    and *ident* which device it was (providers/casting.CastHub.ident: its
    kind, its own id, its address), so that another one answering to that
    name later is not taken for it."""
    if not name:
        return
    got = _last_devices(settings)
    got["live" if live else "title"] = name
    got["any"] = name
    if ident:
        ids = got.get("ids")
        ids = dict(ids) if isinstance(ids, dict) else {}
        ids.pop(name, None)
        ids[name] = ident                       # the newest last
        got["ids"] = dict(list(ids.items())[-KNOWN_MAX:])
    settings.setValue(LAST_DEVICE_KEY, json.dumps(got))


def known_ident(settings, name: str) -> str:
    """Which device *name* was when it was last cast to; "" for one never
    cast to (or before the app kept this)."""
    ids = _last_devices(settings).get("ids")
    return str(ids.get(name) or "") if isinstance(ids, dict) else ""


def same_device(known: str, now: str) -> bool:
    """Whether two of CastHub.ident's "kind:id@address" are one device: by
    its own id where it has one - a TV the router gave another address is
    still that TV - else by its address."""
    def parts(ident: str) -> tuple[str, str, str]:
        head, _, address = ident.rpartition("@")
        kind, _, own = head.partition(":")
        return kind, own, address
    k_kind, k_own, k_addr = parts(known)
    n_kind, n_own, n_addr = parts(now)
    if k_kind != n_kind:
        return False
    if k_own or n_own:
        return k_own == n_own
    return k_addr == n_addr


def last_first(names: list[str], last: str) -> list[str]:
    """*names* with *last* at the top - when it is there: a TV that is gone
    is just not offered first."""
    if last and last in names:
        return [last] + [n for n in names if n != last]
    return list(names)


#: The device list's least width: the window's 400 less its margins.
MIN_LIST_W = 364


def cast_button_text(name: str | None) -> str:
    """The cast window's button for the device picked: "Cast to Living room
    TV" (a long name cut), or plain "Cast"."""
    if not name:
        return tr("cast_cast")
    short = name if len(name) <= 30 else name[:29] + "…"
    return tr("cast_cast_to", name=short)


def none_found_text() -> str:
    """What the cast window says when the search found nothing: and why a
    home network split in parts (VLANs) may hide a device, what fixes that
    on the router, and adding it by its address."""
    return "\n\n".join((tr("cast_none_found"), tr("vlan_nothing_found"),
                         tr("cast_none_found_add")))


class CastDialog(QDialog):
    """Scan for Chromecasts, DLNA TVs and Kodis and cast a stream to one."""

    def __init__(self, window: object, url: str, title: str,
                 codecs: list[str] | None = None,
                 audio_index: int = 0, start: float = 0.0,
                 tracks: dict | None = None, probe: bool = True,
                 source: str | None = None, managing: bool = False,
                 chosen: tuple | None = None, live: bool = False,
                 ctx: dict | None = None, quick: str = "") -> None:
        super().__init__(window)
        self.window = window
        # The device picked in the short list (mw_cast._cast_pick): cast to
        # without the window, which comes up only where it has something to
        # say or ask (_trouble).
        self._quick = quick
        # What the window's cast becomes once this is sent (mw_cast's
        # _cast_take); None: the cast that runs is changed (*managing*).
        self.ctx = ctx
        self._gen = -1
        self.url = url
        self.stream_title = title
        # What the player says the channel is, when it happens to be playing here.
        # Only ever used to explain a refusal - never to refuse in advance:
        # AC-3 plays fine on an Ultra or a Google TV.
        self.codecs = codecs or []
        # The audio track the app is playing. If you switched language here,
        # that is the one you meant to send - so the dialog opens on it. Zero
        # is the stream's own default, and leaving it there is what keeps the
        # cast native.
        self.audio_index = audio_index
        # Where to start. The app already asked whether to resume, so this is
        # a decision already made - the TV just has to honour it.
        self.start = start
        self.duration = 0.0
        # A channel, as against a thing with an end. Said outright by whoever
        # opened the dialog, because it cannot be read off the stream: the player
        # answers with the seekable window for a live playlist, and a look
        # measures an archive .ts down to the second. Either number turned a
        # broadcast into a "title" on the television - a name and a bar drawn
        # over the picture, and the default receiver leaves those up for as
        # long as it believes it is playing something with a length.
        self.live = live
        # What the player already knows. Free, and it saves opening the
        # stream a second time on an account that has one connection.
        self.tracks = tracks or {}
        # Whether asking the provider directly is worth anything right now.
        self.probe = probe
        # What the converter should read. The same stream in the format the
        # player uses, which is not always the one the receiver is offered.
        self.source = source or url
        self.audio_list: list[dict] = []
        self.subs_list: list[dict] = []
        # Opened on a cast that is already running: it is here to change
        # something about it, not to start one. Nothing may disturb what is
        # playing - not a rescan, and not a question about resuming, which
        # was answered when the cast began.
        self.managing = managing
        self.chosen = chosen
        self.height, self.fps = 0, 0.0
        # Devices that answer to a name cast to before but are not the
        # device it was then (another id, another address): never picked
        # for the person, and said (_note_stranger).
        self._strangers: set[str] = set()
        # Answers on their way to this window (a search, the tracks, a cast,
        # a stop) and whether it was closed: it goes once both say so (exec).
        self._pending = 0
        self._closed = False
        self._sent: tuple | None = None     # the cast on its way, as it was asked for
        # The stream is being looked into, and a cast asked for meanwhile.
        self._reading = self._cast_after_reading = False
        self.setWindowTitle(tr("cast_title"))
        # The width it starts from on the list, never on the window: a
        # window given a minimum of its own leaves its layout's out, and
        # "Cast to AirPlay (Apple TV)" was cut to its middle on the button.
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 18, 18, 18)
        lay.setSpacing(10)

        self.status = QLabel(tr("cast_scanning"))
        self.status.setWordWrap(True)
        lay.addWidget(self.status)

        self.list = QListWidget()
        self.list.setAccessibleName(tr("cast_title"))         # the TVs to cast to
        self.list.setMinimumWidth(MIN_LIST_W)
        self.list.itemDoubleClicked.connect(lambda _i: self._cast())
        lay.addWidget(self.list, 1)
        # A Kodi that mDNS does not find (another subnet, announcing off), or
        # one whose web server wants a login: added by hand. The window owns
        # that form (ui/mw_cast.py), so the button is there only with it.
        # Made with the window as their parent: shown before they have one,
        # each was a window of its own for a moment - GNOME's pointer spun
        # for seconds as the cast window opened.
        self.kodi_btn = QPushButton(tr("cast_add_kodi"), self)
        self.kodi_btn.clicked.connect(self._add_kodi)
        self.kodi_btn.setVisible(callable(getattr(window, "add_kodi", None)))
        # A Chromecast or a TV the search does not reach (another part of a
        # network split in VLANs): by its address, kept for next time.
        # Opened on one added that way, it offers to forget it.
        self.addr_btn = QPushButton(tr("cast_add_by_address"), self)
        self.addr_btn.clicked.connect(self._add_by_address)
        self.addr_btn.setVisible(callable(getattr(window, "add_cast_device", None)))
        kodi_row = QHBoxLayout()
        kodi_row.addWidget(self.kodi_btn)
        kodi_row.addWidget(self.addr_btn)
        kodi_row.addStretch(1)
        # Where casting's own settings are (the devices added, the buffer
        # kept while casting): Settings › Casting, the window closing first.
        link_text = getattr(window, "settings_link_text", None)
        if callable(link_text):
            settings_btn = QPushButton(link_text("casting"))
            settings_btn.setFlat(True)
            settings_btn.setObjectName("SettingsLink")
            settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            settings_btn.clicked.connect(
                lambda _c=False: (self.reject(), window.open_settings_at("casting")))
            kodi_row.addWidget(settings_btn)
        lay.addLayout(kodi_row)

        # Audio and subtitle choice. Both are honoured by converting the
        # stream here, because the receiver plays whatever the stream hands it
        # and renders no subtitle that is carried inside one - so leaving both
        # on their default is what keeps a cast native.
        self.audio_box = QComboBox()
        self.subs_box = QComboBox()
        # Named after the device it belongs to. The dialog is opened once per
        # thing you cast, so a bare "Older Chromecast" sitting in it reads as
        # a question about this broadcast - something to answer every time -
        # when it is a standing property of the receiver.
        # Named once a device is picked, and not shown before then: it is a
        # question about a particular receiver, and there is no answering it
        # while none is selected.
        # Three tiers, named after what the device IS. Nobody knows their
        # receiver's maximum profile level; everybody knows which one they
        # bought. A checkbox could only say "old or not", which was too
        # blunt in both directions: it sent 720p to a first-generation
        # dongle that decodes 1080p perfectly, and offered an Ultra a
        # ceiling it does not need.
        self.kind_label = QLabel("")
        self.kind_box = QComboBox()
        # Named after the device once one is picked (it shows only then).
        a11y.words_later(self.kind_box)
        for key in ("original", "hd", "oldest"):
            self.kind_box.addItem(tr(f"cast_kind_{key}"), key)
        self.kind_label.hide()
        self.kind_box.hide()
        # Each row in a widget of its own, so a DLNA TV - which plays the
        # stream as it is, with no converter to choose tracks - can hide it.
        self.track_rows: list[QWidget] = []
        for box, label in ((self.audio_box, tr("cast_audio")),
                           (self.subs_box, tr("cast_subtitles"))):
            holder = QWidget()
            row = QHBoxLayout(holder)
            row.setContentsMargins(0, 0, 0, 0)
            cap = QLabel(label)
            cap.setMinimumWidth(80)
            row.addWidget(cap)
            box.setAccessibleName(label)
            box.addItem(tr("cast_reading_tracks"), None)
            box.setEnabled(False)
            row.addWidget(box, 1)
            lay.addWidget(holder)
            self.track_rows.append(holder)
        self.track_note = QLabel(tr("cast_track_note"))
        self.track_note.setWordWrap(True)
        # Dimmed by the theme's own rule; QSS has no "opacity", so the
        # inline style this had was silently ignored.
        self.track_note.setObjectName("DetailMeta")
        self.track_note.hide()
        lay.addWidget(self.track_note)
        # One question, in the words of the problem: nobody thinks "my
        # receiver tops out below fifty frames a second", they think "it
        # stutters on the TV". Remembered per device, and it is a ceiling -
        # an SD or HD channel is already below it and goes over untouched.
        lay.addWidget(self.kind_label)
        lay.addWidget(self.kind_box)
        self.quality_note = QLabel(tr("cast_quality_note"))
        self.quality_note.setWordWrap(True)
        self.quality_note.setObjectName("DetailMeta")
        # Shown with the question, not after it is answered: which receivers
        # this is for is what you need in order to answer it, so hiding it
        # until the box is ticked shows it to the only person who no longer
        # needs it.
        self.quality_note.hide()
        lay.addWidget(self.quality_note)
        self.dlna_note = QLabel(tr("cast_dlna_note"))
        self.dlna_note.setWordWrap(True)
        self.dlna_note.setObjectName("DetailMeta")
        self.dlna_note.hide()
        lay.addWidget(self.dlna_note)
        # AirPlay (macOS): what to do next, built by the receiver itself
        # (services/airplay_macos.py). Apple's AirPlay button is in a window
        # of its own, which nothing here makes or refreshes.
        ap = self._airplay()
        self.airplay_row = ap.dialog_row(self) if ap is not None else None
        if self.airplay_row is not None:
            self.airplay_row.hide()
            lay.addWidget(self.airplay_row)
            found = getattr(ap, "routes_changed", None)
            if found is not None:
                found.connect(self._airplay_found)
        self.kind_box.currentIndexChanged.connect(self._quality_changed)
        self.list.currentItemChanged.connect(
            lambda *_a: self._show_device_quality())
        self.audio_box.currentIndexChanged.connect(self._track_changed)
        self.subs_box.currentIndexChanged.connect(self._track_changed)
        self.subs_box.activated.connect(self._subs_picked)
        self._subs_by_hand = False

        btns = QHBoxLayout()
        self.rescan_btn = QPushButton(tr("cast_rescan"))
        self.cast_btn = QPushButton(tr("cast_cast"), objectName="Primary")
        self.stop_btn = QPushButton(tr("cast_stop"))
        close_btn = QPushButton(tr("common_close"))
        for b in (self.rescan_btn, self.cast_btn, self.stop_btn, close_btn):
            btns.addWidget(b)
        lay.addLayout(btns)

        # The TV picked is named on the button, and Enter casts to it: with
        # the one used last on top and picked, one press.
        self.cast_btn.setDefault(True)
        self.list.currentItemChanged.connect(
            lambda item, *_a: self.cast_btn.setText(
                cast_button_text(item.text() if item is not None else None)))
        self.list.currentItemChanged.connect(lambda *_a: self._note_stranger())
        self.rescan_btn.clicked.connect(self._scan)
        self.cast_btn.clicked.connect(self._cast)
        self.stop_btn.clicked.connect(self._stop)
        close_btn.clicked.connect(self.accept)
        if managing:
            # No discovery: it disconnects every device to start again, and
            # the one in the list is the one currently playing.
            self._show_remembered()
            self._set_status(tr("cast_casting_to",
                                name=getattr(window, "_cast_device", "")))
        elif not (quick and self._at_hand(quick)):
            self._scan()
        self._load_tracks()

    # -- how long the window lives -------------------------------------------

    def exec(self) -> int:
        """Modal as ever; closed, the window goes - once no answer of its
        own is still on its way to it (a cast's answer shows the cast card).
        Kept, every cast window opened stayed a child of the main window
        for the rest of the session: 84 objects each, restyled at every
        theme change (docs/PERFORMANCE.md)."""
        try:
            return super().exec()
        finally:
            self._closed = True
            self._let_go()

    def go(self) -> None:
        """Cast to the device picked in the short list, the window unseen."""
        name = self._quick
        if self._at_hand(name):
            self._show_remembered()
            self._quick_cast(name)
        toast = getattr(self.window, "_show_toast", None)
        if self._quick and callable(toast) and not self._is_airplay(name):
            toast(tr("cast_starting", name=name), 4000)

    def _at_hand(self, name: str) -> bool:
        """A device that can be cast to with no search first."""
        known = getattr(self.window.cast, "at_hand", None)
        return bool(callable(known) and known(name))

    def _quick_cast(self, name: str) -> None:
        if self._is_stranger(name):
            self._strangers.add(name)
        rows = [i for i in range(self.list.count()) if self.list.item(i).text() == name]
        if not rows:
            self.list.insertItem(0, name)
        self.list.setCurrentRow(rows[0] if rows else 0)
        if name in self._strangers:
            self._trouble(tr("cast_other_device", name=name, address=self._hub_says("where", name)))
            return
        self._cast()

    def _trouble(self, text: str) -> None:
        """*text* said in the window - which comes up for it, when the cast
        was picked in the short list."""
        self._set_status(text)
        if self._quick:
            self._quick = ""
            QTimer.singleShot(0, self.exec)

    def done(self, result: int) -> None:
        super().done(result)
        if self._quick:                 # never shown: exec does this for one that was
            self._quick = ""
            self._closed = True
            self._let_go()

    def _later(self, fn, done, fail=None) -> None:
        """*fn* on the pool, *done* or *fail* with its answer here - counted,
        so the window is not deleted under an answer."""
        self._pending += 1

        def settle(cb):
            def run(*args):
                try:
                    if cb is not None:
                        cb(*args)
                finally:
                    self._pending -= 1
                    self._let_go()
            return run
        run_async(self.window.pool, fn, settle(done), settle(fail))

    def _let_go(self) -> None:
        if self._closed and self._pending <= 0:
            from PyQt6 import sip
            if not sip.isdeleted(self):
                self.deleteLater()

    # -- audio / subtitle tracks -------------------------------------------

    def _load_tracks(self) -> None:
        """What is in the stream - from the player if it is playing it, and
        only otherwise from a look into it, which costs a connection."""
        if self.tracks or not self.probe:
            self._fill_tracks(self.tracks)
            return
        self._reading = True

        def done(tracks):
            self._reading = False
            try:
                self._fill_tracks(tracks)
                if self._cast_after_reading:
                    self._cast_after_reading = False
                    self._cast()
            except RuntimeError:
                pass                       # dialog closed while probing

        self._later(lambda: probe_tracks(self.url), done, lambda _msg: done({}))

    @staticmethod
    def _track_label(t: dict) -> str:
        bits = [b for b in (t.get("lang"), t.get("title")) if b]
        bits.append(t.get("codec") or "?")
        return " · ".join(bits)

    def _fill_tracks(self, tracks: dict) -> None:
        self.duration = (0.0 if self.live
                         else float((tracks or {}).get("duration") or 0.0))
        self.height = int((tracks or {}).get("height") or 0)
        self.fps = float((tracks or {}).get("fps") or 0.0)
        audio = (tracks or {}).get("audio") or []
        subs = (tracks or {}).get("subtitle") or []
        # Every subtitle can be offered now. A text one is handed to the
        # receiver as a WebVTT rendition beside the picture, which needs no
        # picture made anew; a picture-based one has to be drawn into the
        # frames, and the cast says when that cannot be done.
        self.audio_list, self.subs_list = audio, subs
        self.audio_box.blockSignals(True)
        self.subs_box.blockSignals(True)
        self.audio_box.clear()
        self.subs_box.clear()
        self.audio_box.addItem(tr("cast_track_default"), None)
        self.subs_box.addItem(tr("cast_subs_off"), None)
        for t in audio:
            self.audio_box.addItem(self._track_label(t), t)
        for t in subs:
            self.subs_box.addItem(self._track_label(t), t)
        # Open on the track the app is playing - but only when that is not
        # the one the stream plays by default anyway. Choosing a track means
        # converting, and a film with seven audio tracks where the player landed on
        # the default one would otherwise be converted for no reason at all,
        # by a choice nobody made.
        chosen = (audio[self.audio_index]
                  if 0 <= self.audio_index < len(audio) else None)
        if chosen and not chosen.get("default") and self.audio_index > 0:
            self.audio_box.setCurrentIndex(self.audio_index + 1)
        # A running cast opens on what it is actually playing.
        if self.chosen:
            cur_a, cur_s = self.chosen
            if cur_a is not None:
                self.audio_box.setCurrentIndex(cur_a.get("index", 0) + 1)
            if cur_s is not None:
                self.subs_box.setCurrentIndex(cur_s.get("index", 0) + 1)
        first = getattr(self.window, "_cast_begins_with", None)
        if not self.managing and callable(first):
            sound, words = first(self.ctx, {"audio": audio, "subtitle": subs})
            if sound is not None and self.audio_index <= 0:
                self.audio_box.setCurrentIndex(sound.get("index", 0) + 1)
            if words is not None:
                self.subs_box.setCurrentIndex(words.get("index", 0) + 1)
        self.audio_box.blockSignals(False)
        self.subs_box.blockSignals(False)
        self._track_changed()
        # A single audio track is no choice at all, and no subtitles means
        # nothing to pick from - leave those boxes out of the way.
        self.audio_box.setEnabled(len(audio) > 1)
        self.subs_box.setEnabled(bool(subs))

    def _quality_key(self, device: str) -> str:
        return f"cast_quality_{device}"

    def _is_dlna(self, name: str | None) -> bool:
        """A device that plays the stream as it is: a DLNA TV or a Kodi."""
        hub = self.window.cast
        as_is = getattr(hub, "plays_as_is", None) or getattr(hub, "is_dlna", None)
        return bool(callable(as_is) and as_is(name))

    def _is_kodi(self, name: str | None) -> bool:
        is_kodi = getattr(self.window.cast, "is_kodi", None)
        return bool(callable(is_kodi) and is_kodi(name))

    def _is_airplay(self, name: str | None) -> bool:
        is_airplay = getattr(self.window.cast, "is_airplay", None)
        return bool(callable(is_airplay) and is_airplay(name))

    def _airplay(self):
        for mgr in getattr(self.window.cast, "added", None) or []:
            if getattr(mgr, "KIND", "") == "airplay":
                return mgr
        return None

    def _airplay_found(self, found: bool) -> None:
        """AVRouteDetector found AirPlay routes after the list was filled:
        the entry is added, never taken away while the dialog is open."""
        ap = self._airplay()
        if not found or ap is None or self.managing:
            return
        try:
            if not self.isVisible():
                return                 # a dialog closed earlier
            names = [self.list.item(i).text() for i in range(self.list.count())]
            for name in ap.entries():
                if name not in names:
                    self.list.insertItem(0, name)
        except RuntimeError:
            pass                       # the dialog is going

    def _show_device_quality(self) -> None:
        """Show what this device is remembered as being."""
        item = self.list.currentItem()
        dlna = item is not None and self._is_dlna(item.text())
        # AirPlay: Apple's menu picks the Apple TV, and its picture tiers are
        # no question - the tracks are chosen as for a Chromecast.
        airplay = item is not None and self._is_airplay(item.text())
        # A TV fetches the stream itself and plays it as it is: the track
        # and picture choices are the converter's.
        for row in self.track_rows:
            row.setVisible(not dlna)
        if dlna:
            self.dlna_note.setText(tr("cast_kodi_note")
                                   if self._is_kodi(item.text())
                                   else tr("cast_dlna_note"))
        self.dlna_note.setVisible(dlna)
        if self.airplay_row is not None:
            self.airplay_row.setVisible(airplay)
        self._track_changed()
        self.kind_label.setVisible(item is not None and not (dlna or airplay))
        self.kind_box.setVisible(item is not None and not (dlna or airplay))
        self.quality_note.setVisible(item is not None and not (dlna or airplay))
        if not item or dlna or airplay:
            return
        want = normalise_quality(str(self.window.settings.value(
            self._quality_key(item.text()), "original") or "original"))
        self.kind_label.setText(tr("cast_device_kind", name=item.text()))
        self.kind_box.setAccessibleName(self.kind_label.text())
        self.kind_box.blockSignals(True)
        at = self.kind_box.findData(want)
        self.kind_box.setCurrentIndex(at if at >= 0 else 0)
        self.kind_box.blockSignals(False)

    def _quality_changed(self) -> None:
        item = self.list.currentItem()
        if not item:
            return
        want = self.kind_box.currentData() or "original"
        self.window.settings.setValue(self._quality_key(item.text()), want)

    def quality(self) -> str:
        item = self.list.currentItem()
        if not item:
            return "original"
        return normalise_quality(str(self.window.settings.value(
            self._quality_key(item.text()), "original") or "original"))

    def _subs_picked(self, _row: int) -> None:
        self._subs_by_hand = True           # not what the window opened on

    def _track_changed(self) -> None:
        item = self.list.currentItem()
        dlna = item is not None and self._is_dlna(item.text())
        self.track_note.setVisible(self._chosen() != (None, None)
                                   and not dlna)

    def _chosen(self) -> tuple[dict | None, dict | None]:
        return self.audio_box.currentData(), self.subs_box.currentData()

    def _set_status(self, text: str) -> None:
        try:
            self.status.setText(text)
        except RuntimeError:
            pass

    # -- which device a name stands for ----------------------------------------

    def _hub_says(self, what: str, name: str | None) -> str:
        fn = getattr(self.window.cast, what, None)
        try:
            return str(fn(name) or "") if callable(fn) and name else ""
        except Exception:
            return ""

    def _is_stranger(self, name: str) -> bool:
        """Whether the device answering to *name* now is another than the
        one cast to under that name before. Anything on the network can
        announce itself as "Living room TV"."""
        known = known_ident(self.window.settings, name)
        now = self._hub_says("ident", name)
        return bool(known and now and not same_device(known, now))

    def _add_device(self, name: str) -> None:
        """*name* in the list, its address in its tooltip: which device the
        name stands for."""
        self.list.addItem(name)
        where = self._hub_says("where", name)
        if where:
            self.list.item(self.list.count() - 1).setToolTip(where)

    def _note_stranger(self) -> None:
        """The device picked is not the one its name was the last time:
        said, with its address, before anything is sent to it."""
        item = self.list.currentItem()
        if item is None or item.text() not in self._strangers:
            return
        self._set_status(tr("cast_other_device", name=item.text(),
                            address=self._hub_says("where", item.text())))

    def _show_remembered(self) -> None:
        """The devices from last time, without asking the network."""
        if self.list.count():
            return
        remembered = self.window.settings.value("cast_devices", "") or ""
        last = last_device(self.window.settings, self.live)
        for name in last_first([n for n in remembered.split("\n") if n], last):
            self._add_device(name)
        # Land on the one that is playing, when there is one.
        active = getattr(self.window, "_cast_device", None)
        for i in range(self.list.count()):
            if self.list.item(i).text() == active:
                self.list.setCurrentRow(i)
                return
        if self.list.count():
            self.list.setCurrentRow(0)

    def _scan(self) -> None:
        # Fill the list from last time's result immediately. Discovery takes
        # several seconds, and staring at an empty box while the device you
        # cast to yesterday is right there is just waiting for nothing. The
        # scan still runs and replaces this the moment it lands.
        self._show_remembered()
        self._set_status(tr("cast_scanning"))
        self.rescan_btn.setEnabled(False)

        def done(names):
            try:
                self.rescan_btn.setEnabled(True)
                keep = getattr(self.window, "_cast_found", None)
                if callable(keep):
                    keep(list(names or []))
                self.list.clear()
                names = list(names or [])
                # A device that answers to a name cast to before but is not
                # the device it was: listed, never picked for the person.
                self._strangers = {n for n in names if self._is_stranger(n)}
                last = last_device(self.window.settings, self.live)
                # The TV used last on top, picked: one press casts to it.
                for name in last_first(names, "" if last in self._strangers else last):
                    self._add_device(name)
                status = (tr("cast_devices_found", n=len(names)) if names
                          else none_found_text())
                if last in self._strangers:
                    status += "\n\n" + tr("cast_other_device", name=last,
                                          address=self._hub_says("where", last))
                self._set_status(status)
                first = next((i for i in range(self.list.count())
                              if self.list.item(i).text() not in self._strangers), -1)
                if first >= 0 and last not in self._strangers:
                    self.list.setCurrentRow(first)
                if self._quick and self._quick in names:
                    self._quick_cast(self._quick)
                elif self._quick:
                    self._trouble(status)
            except RuntimeError:
                pass

        def fail(msg):
            try:
                self.rescan_btn.setEnabled(True)
            except RuntimeError:
                return
            self._trouble(tr("cast_scan_failed", msg=msg))

        self._later(self.window.cast.scan, done, fail)

    def _cast(self) -> None:
        item = self.list.currentItem()
        if not item:
            return
        name = item.text()
        asked = (name, self.audio_box.currentIndex(), self.subs_box.currentIndex(), self._quality_for(name))
        if self._sent == asked:
            # Pressed again while the TV is given it: begun anew, the stream
            # it is about to play would be taken from it.
            log.info("cast: the same cast is on its way - not begun anew")
            return
        if self._reading and (self._quick or not self.live) and not self._is_dlna(name):
            # Its subtitle is chosen by what the look finds, and the account
            # has one connection, which the look holds.
            self._cast_after_reading = True
            self._set_status(tr("cast_starting", name=name))
            return
        # A Kodi whose login would go over plain http: asked first, before
        # the player here lets go of anything (mw_cast._kodi_plain_ask).
        ask = getattr(self.window, "_kodi_plain_ask", None)
        kodi = ask(name) if self._is_kodi(name) and callable(ask) else "send"
        if not kodi:
            self._trouble(tr("cast_err_kodi_plain", name=name))
            return
        self._set_status(tr("cast_starting", name=name))
        ctx = self._ctx()
        if isinstance(ctx, dict) and ctx.get("server") is not None:
            # A channel through the paired home server: on its connection.
            self._cast_through_server(name, kodi, ctx)
            return

        back = self._take()
        # An Apple TV's channel comes from the rewind buffer it plays from
        # here, held before the player lets it go.
        reserve = getattr(self.window, "_cast_reserve_feed", None)
        near = (reserve(ctx, self._tracks_for(name)[1])
                if self._is_airplay(name) and isinstance(ctx, dict) and callable(reserve) else None)
        # Free the provider connection BEFORE the receiver goes for the
        # stream, not after it succeeds. On a single-connection account the
        # old order could not work: the local player still held the one
        # connection, the provider refused the Chromecast's request, and the
        # receiver reported IDLE/ERROR - after which we dutifully stopped
        # local playback, having already lost the cast. Stopping first costs
        # nothing on an account with room to spare.
        stop = getattr(self.window, "stop_local_playback_for_cast", None)
        settle = bool(callable(stop) and stop())

        audio, subs = self._tracks_for(name)
        if self._subs_by_hand and callable(kept := getattr(self.window, "_cast_remember_subs", None)):
            kept(ctx if isinstance(ctx, dict) else {}, subs)
        # A channel with catch-up goes through the converter on purpose, so
        # that pausing it means something. The converter writes the stream to
        # a spool on this machine as it goes; the receiver reads that spool at
        # its own pace, so a pause is simply the television stopping reading
        # while the recording carries on - and play continues on the very next
        # frame. Nothing is asked of the provider at all, which is what every
        # other way of pausing a broadcast foundered on.
        dvr = bool((ctx or {}).get("archive"))
        # Leave everything the strip needs to offer another track later
        # without asking the provider again.
        # A channel watched from the rewind buffer: its pieces, for a
        # receiver fed through a converter here (never its loopback address).
        feed = ctx.get("feed") if isinstance(ctx, dict) else None
        if self._is_airplay(name):
            # An Apple TV plays a channel live, never from a moment gone back
            # to (mw_cast._cast_can_go_back): those pieces are let go.
            if feed is not None:
                self.window._cast_drop_feed(ending=True, ctx=ctx)
            feed = near
            if feed is not None:
                ctx.update(feed=feed, archive_from=None)
        more = {"feed": feed} if feed is not None else {}
        more.update(self._expected(name))
        self._keep_in(ctx, audio, subs)
        quality = self._quality_for(name)
        gen = self._gen

        def work():
            self._wanted(gen)
            drop = getattr(self.window, "_hs_cast_drop", None)
            if callable(drop):
                drop()          # the server's cast the TV read, gone first
            if kodi == "https":
                # "Use HTTPS": that Kodi tried over https first - kept so once
                # it answers, else nothing is sent to it.
                self.window.cast.kodi.use_https(name)
            self._wanted(gen)
            return self.window.cast.cast(name, self.url, self.stream_title,
                                         self.codecs, audio, subs,
                                         self.start, self.duration,
                                         settle, self.source, quality,
                                         self.height, self.fps, dvr, **more)

        self._sent = asked
        self._send(work, back)

    # -- a cast on its way: the window counts it, and says whether it is still
    # wanted when it answers (mw_cast's _cast_turn, _cast_went) ----------------

    def _ctx(self):
        return self.ctx if self.ctx is not None else getattr(self.window, "_cast_ctx", None)

    def _take(self) -> dict | None:
        """This window's cast is sent now. What the TV showed until then."""
        turn = getattr(self.window, "_cast_turn", None)
        if callable(turn):
            self._gen = turn()
        take = getattr(self.window, "_cast_take", None)
        return take(self.ctx) if self.ctx is not None and callable(take) else None

    def _wanted(self, gen: int) -> None:
        if gen != getattr(self.window, "_cast_zap_gen", gen):
            raise LocalizedError("cast_stopped")

    def _send(self, work, back: dict | None) -> None:
        win, gen = self.window, self._gen
        going = getattr(win, "_cast_going", None)
        touched = getattr(win.cast, "touched", None)
        if callable(going):
            going(True)

        def over(fn, *a) -> None:
            if callable(going):
                going(False)
            if gen == self._gen and not (fn is done and self._sent and self._is_airplay(self._sent[0])):
                self._sent = None       # this window closes by itself on AirPlay
            fn(*a)
            again = getattr(win, "_cast_private_again", None)
            if callable(again):
                again(self._ctx())

        def done(n) -> None:
            went = getattr(win, "_cast_went", None)
            if callable(went) and not went(gen):
                if gen == self._gen:
                    self._set_status(tr("cast_stopped"))
                if self._quick:
                    self.reject()
                return
            self._cast_done(n)
            took = getattr(win, "_cast_took", None)
            if self.ctx is not None and callable(took):
                took(self.ctx, self.start)
            if self._quick:
                self.accept()

        def failed(msg) -> None:
            if gen != getattr(win, "_cast_zap_gen", gen):
                if gen == self._gen:
                    self._set_status(msg)
                if self._quick:
                    self.reject()
                return              # stopped, or another cast took its place
            if (back and getattr(win, "_cast_device", None) and touched is not None
                    and touched == win.cast.touched):
                # Nothing reached the TV: what it showed, it shows.
                win._cast_give_back(back)
                self._trouble(tr("cast_failed", msg=msg))
                return
            self._cast_failed(msg)

        self._later(work, lambda *a: over(done, *a), lambda *a: over(failed, *a))

    # The cast strip in the detail pane is the only thing that says a cast
    # is running once this dialog is closed - local playback has stopped,
    # so the player pane is just black.
    def _cast_done(self, n) -> None:
        self._strangers.discard(n)
        remember_device(self.window.settings, self.live, n,
                        self._hub_says("ident", n))
        self._set_status(tr("airplay_pick_window") if self._is_airplay(n)
                         else tr("cast_casting_to", name=n))
        self._banner(n, self.stream_title)
        if self._is_airplay(n):
            # This dialog is modal: while it is open, macOS hands no
            # click to Apple's AirPlay menu and shows that menu behind
            # it. The AirPlay window carries on alone; the cast strip
            # controls the cast from here.
            if not self._quick:
                QTimer.singleShot(0, self.accept)

    def _cast_failed(self, msg) -> None:
        self._trouble(tr("cast_failed", msg=msg))
        self._banner(None, "")

    def _tracks_for(self, name: str) -> tuple:
        """The sound track and subtitle chosen, as device *name* takes them."""
        audio, subs = self._chosen()
        if self._is_dlna(name):
            audio = subs = None         # a TV plays the stream as it is
        return audio, subs

    def _expected(self, name: str) -> dict:
        """The device this name was the last time it was cast to: nothing is
        sent to another one answering to it now (CastHub.cast) - unless it
        is picked here as what it is, its address said (_note_stranger)."""
        expect = "" if name in self._strangers else known_ident(self.window.settings, name)
        return {"expect": expect} if expect else {}

    def _keep_in(self, ctx, audio, subs) -> None:
        if isinstance(ctx, dict):
            ctx.update(url=self.url, source=self.source, codecs=self.codecs,
                       height=self.height, fps=self.fps,
                       audio=audio, subs=subs, duration=self.duration,
                       tracks={"audio": self.audio_list,
                               "subtitle": self.subs_list})

    def _quality_for(self, name: str) -> str:
        return ("original" if self._is_dlna(name) or self._is_airplay(name)
                else self.quality())

    def _cast_through_server(self, name: str, kodi: str, ctx: dict) -> None:
        """A channel through the paired home server (mw_home_cast): its cast
        there first - while the player here still holds the channel, so it
        stays open on its one connection -, then the player here lets go
        and the TV is given the server's address for it. Nothing of the
        provider's is opened here, and no moment is waited for: the server's
        connection to the channel never changes hands."""
        audio, subs = self._tracks_for(name)
        quality = self._quality_for(name)
        more = self._expected(name)
        plan = ctx["server"]
        opener = self.window._hs_cast_open
        titled = not self.live

        def opened(got) -> None:
            back = self._take()
            gen = self._gen
            self.window._hs_cast_took(got, titled)
            ctx["row_url"] = ctx["row_source"] = got.url
            self.url = self.source = got.url
            self._keep_in(ctx, audio, subs)
            stop = getattr(self.window, "stop_local_playback_for_cast", None)
            if callable(stop):
                stop()

            def work():
                self._wanted(gen)
                if titled and self.duration <= 0 and not self._plays_as_is(name):
                    # A Chromecast is told a film's length (the strip moves
                    # within it): one look into the server's file.
                    try:
                        found = probe_tracks(got.url) or {}
                    except Exception:  # noqa: BLE001 - no length is no refusal
                        found = {}
                    self.duration = float(found.get("duration") or 0.0)
                    ctx["duration"] = self.duration
                if kodi == "https":
                    self.window.cast.kodi.use_https(name)
                self._wanted(gen)
                return self.window.cast.cast(name, got.url, self.stream_title,
                                             self.codecs, audio, subs, self.start,
                                             self.duration, False, got.url, quality,
                                             self.height, self.fps, False, **more)

            self._send(work, back)

        def refused(msg) -> None:
            # Nothing changed anywhere: what the TV showed, it shows.
            self._trouble(tr("cast_failed", msg=msg))
            if not getattr(self.window, "_cast_device", None):
                self._banner(None, "")

        self._later(lambda: opener(name, plan), opened, refused)

    def _plays_as_is(self, name: str) -> bool:
        """A DLNA TV or a Kodi plays the address as it is: told no length."""
        return self._is_dlna(name) or self._is_kodi(name)

    def _add_by_address(self) -> None:
        """Add a Chromecast, a TV or a Kodi by its address - or forget the
        one added that way that is chosen."""
        item = self.list.currentItem()
        is_added = getattr(self.window.cast, "is_added", None)
        current = (item.text() if item is not None and callable(is_added)
                   and is_added(item.text()) else None)
        label = self.window.add_cast_device(self, current)
        if label is None:
            return
        # Forgotten: out of the list. Another one added: beside it.
        self._took(label, current, None if label == "" else {label, current})

    def _add_kodi(self) -> None:
        """Add a Kodi by its address, or give a listed one its login."""
        item = self.list.currentItem()
        current = item.text() if item is not None and self._is_kodi(item.text()) else None
        label = self.window.add_kodi(self, current)
        if label is None:
            return
        self._took(label, current,
                   getattr(getattr(self.window.cast, "kodi", None), "devices", None))

    def _took(self, label: str, current: str | None, known) -> None:
        """A device added (or changed, or forgotten: *label* "") from the
        dialog it was opened on (*current*): the list follows, and is kept
        for the next panel. *known*: the names still there, None when not
        known."""
        # The one it was opened on goes when it is forgotten, or now has
        # another name at the same address; a device at a new address is one
        # more, beside it.
        if current and label != current and (known is None or current not in known):
            for i in range(self.list.count()):
                if self.list.item(i).text() == current:
                    self.list.takeItem(i)
                    break
        if label:
            if not any(self.list.item(i).text() == label
                       for i in range(self.list.count())):
                self.list.addItem(label)
            for i in range(self.list.count()):
                if self.list.item(i).text() == label:
                    self.list.setCurrentRow(i)
                    break
        names = [self.list.item(i).text() for i in range(self.list.count())]
        self.window.settings.setValue("cast_devices", "\n".join(names))

    def _banner(self, device: str | None, title: str) -> None:
        show = getattr(self.window, "show_cast_strip", None)
        if callable(show):
            show(device, title)

    def _stop(self) -> None:
        if getattr(self.window, "_cast_device", None):
            # Where the TV got to, kept and told as Stop on the card does.
            for name in ("_save_cast_position", "_cast_reports_end"):
                fn = getattr(self.window, name, None)
                if callable(fn):
                    fn()
        self._banner(None, "")
        self._later(self.window.cast.stop,
                    lambda _: self._set_status(tr("cast_stopped")),
                    lambda msg: self._set_status(tr("cast_stop_failed", msg=msg)))
