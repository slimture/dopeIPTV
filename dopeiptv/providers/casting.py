"""One front for every kind of receiver: Chromecast, DLNA and Kodi, and
those the window adds (AirPlay on macOS, services/airplay_macos.py).

The window casts through a single object. Each call goes to the manager the
chosen device belongs to - a DLNA renderer carries the " (DLNA)" suffix in
its name, a Kodi " (Kodi)", an added receiver knows its own entries - and
everything the window asks about the running cast (where it has got to, its
state, its volume) is answered by the one running it.

Devices known by their address stand beside those the searches find: the
ones added by hand (providers/cast_devices.py, kept in the settings) and
what answers on the other networks at home (Settings > Home server)
(core/home_net.py, asked by providers/lan_scan.py beside the searches) -
each handed to its own manager, which lists it after every search of its
own and casts to it as to one it found.
"""
from __future__ import annotations

import threading
from typing import Any

from ..core import home_net
from ..core.log import log
from ..i18n import LocalizedError
from . import cast_devices
from .cast_feed import is_loopback
from .cast_turn import CastStopped, CastTurn
from .chromecast import ChromecastManager, _host_of
from .dlna import DlnaManager
from .dlna import host_of as dlna_host_of
from .kodi import KodiDevice, KodiManager


def _encrypted(url: str) -> bool:
    """Whether *url* is a channel the playlist says is encrypted (core/
    stream_extras.py)."""
    if not url:
        return False
    from ..core import stream_extras
    extras = stream_extras.of(url)
    return extras is not None and extras.encrypted


#: Room for a pause unless the settings say otherwise, in gigabytes.
PAUSE_GB = 4.5


class CastHub:
    def __init__(self, chromecast: Any = None, dlna: Any = None,
                 kodi: Any = None, settings: Any = None) -> None:
        self.chromecast = chromecast if chromecast is not None \
            else ChromecastManager()
        self.dlna = dlna if dlna is not None else DlnaManager()
        self.kodi = kodi if kodi is not None else KodiManager()
        # Where the devices added by address are kept (cast_devices).
        self.settings = settings
        # What answered on the other networks at the last search.
        self.swept: list[dict] = []
        # Receivers added from above (add_receiver): each answers knows(),
        # entries() and what every manager answers.
        self.added: list[Any] = []
        self._current: Any = self.chromecast
        # One cast at a time over them all, the newest wins.
        self.turn = CastTurn()
        for mgr in (self.chromecast, self.dlna, self.kodi):
            mgr.turn = self.turn

    def add_receiver(self, mgr: Any) -> None:
        self.added.append(mgr)

    def _managers(self) -> tuple[Any, ...]:
        return (self.chromecast, self.dlna, self.kodi, *self.added)

    def is_dlna(self, name: str | None) -> bool:
        return bool(name) and self.dlna.knows(name or "")

    def is_kodi(self, name: str | None) -> bool:
        return bool(name) and self.kodi.knows(name or "")

    def is_airplay(self, name: str | None) -> bool:
        return bool(name) and any(getattr(m, "KIND", "") == "airplay"
                                  and m.knows(name) for m in self.added)

    def plays_as_is(self, name: str | None) -> bool:
        """A device that fetches the stream itself and plays it as it is -
        a DLNA TV or a Kodi: no converter, so no track or picture choice."""
        return self.is_dlna(name) or self.is_kodi(name)

    def ended_elsewhere(self) -> bool:
        """The running cast ended on the device itself (its own remote, or
        another item took over) - a Kodi says so -, or the device stopped
        answering (a Kodi or a DLNA TV switched off)."""
        return bool(getattr(self._current, "gone", False))

    def _for(self, name: str) -> Any:
        for mgr in self.added:
            if mgr.knows(name):
                return mgr
        if self.is_kodi(name):
            return self.kodi
        return self.dlna if self.is_dlna(name) else self.chromecast

    # -- the running cast, from whichever manager runs it ---------------------

    @property
    def active(self) -> Any:
        return self._current.active

    @property
    def state(self) -> str:
        return self._current.state

    @property
    def duration(self) -> float:
        return self._current.duration

    def length(self) -> float:
        """The title's length as the device tells it, 0 when it does not."""
        fn = getattr(self._current, "length", None)
        return float(fn() or 0.0) if callable(fn) else 0.0

    def played_out(self) -> bool:
        """The title was played to its end on the device, which has nothing
        more of it - only a Kodi says so."""
        fn = getattr(self._current, "played_out", None)
        return bool(callable(fn) and fn())

    def leave(self) -> None:
        """The cast is over there: the device left as it is."""
        fn = getattr(self._current, "leave", None)
        if callable(fn):
            fn()

    @property
    def bridge(self) -> Any:
        return self._current.bridge

    def set_room(self, gigabytes: Any) -> None:
        """How much may be made ahead of the TV - how long a pause may be
        (cast_pause_gb in the settings): for the cast that runs too."""
        try:
            room = int(max(0.1, float(gigabytes or PAUSE_GB)) * 10**9)
        except (TypeError, ValueError, OverflowError):
            room = int(PAUSE_GB * 10**9)
        for mgr in self._managers():
            bridge = getattr(mgr, "bridge", None)
            if bridge is not None and hasattr(bridge, "cap"):
                bridge.cap = room

    def connected(self) -> bool:
        """The device is there and says how it is; False where nobody can
        tell."""
        fn = getattr(self._current, "connected", None)
        return bool(callable(fn) and fn())

    def position(self) -> float:
        return self._current.position()

    def bridged(self) -> bool:
        return self._current.bridged()

    def carried(self) -> dict[str, Any]:
        """What the receiver found in the cast it was just given (its
        "tracks", and "subs", the subtitle that goes along) - AirPlay's
        look into the stream; empty for the others, whose tracks the
        window looks up itself."""
        fn = getattr(self._current, "carried", None)
        return dict(fn() or {}) if callable(fn) else {}

    def preparing(self) -> bool:
        """Whether a stream is being readied on this computer for the TV -
        repackaged or converted before it can play there."""
        return bool(getattr(self._current, "preparing", False))

    def volume(self) -> tuple[float, bool]:
        return self._current.volume()

    def set_volume(self, level: float) -> None:
        self._current.set_volume(level)

    def set_muted(self, muted: bool) -> None:
        self._current.set_muted(muted)

    def pause(self) -> None:
        self._current.pause()

    def resume(self) -> None:
        self._current.resume()

    def holds(self) -> tuple[float, float]:
        """The stretch of the title the converter has ready for the TV to
        move within by itself: from, to, in seconds into it."""
        fn = getattr(self._current, "holds", None)
        return fn() if callable(fn) else (0.0, self.position() + 5)

    def show_subtitle(self, track: dict[str, Any] | None) -> bool:
        """Another subtitle, or None for none, on the picture as it plays;
        False where the stream has to be sent again for it."""
        fn = getattr(self._current, "show_subtitle", None)
        return bool(callable(fn) and fn(track))

    def lost_subtitle(self) -> bool:
        """The device did not take the subtitle beside its picture (said
        once): sent again, it goes another way."""
        fn = getattr(self._current, "lost_subtitle", None)
        return bool(callable(fn) and fn())

    def seek(self, seconds: float) -> None:
        self._current.seek(seconds)

    def seek_plays(self) -> bool:
        """A paused picture plays again once it is moved."""
        return bool(getattr(self._current, "SEEK_PLAYS", False))

    def starting(self) -> bool:
        """A cast is on its way to a device."""
        return self.turn.busy()

    def cancel(self) -> None:
        """A cast on its way is not wanted any more: it ends by itself, the
        TV told to stop if it had been given anything. Never waits."""
        self.turn.cancel()

    @property
    def touched(self) -> int:
        """Changes once a cast has done anything to a TV (cast_turn.py)."""
        return self.turn.touched

    def stop(self) -> None:
        with self.turn.ending():
            now = self._current
            now.stop()
            for mgr in self._managers():
                # A cast stopped on its way from one kind of device to another.
                if mgr is not now and getattr(mgr, "active", None) is not None:
                    mgr.stop()

    def shutdown(self) -> None:
        # The one with a cast running goes first. On app close this races
        # the process exit, and tearing down Chromecast discovery must not
        # spend the time the TV's Stop needs.
        self.turn.cancel()
        managers = sorted(self._managers(),
                          key=lambda m: getattr(m, "active", None) is None)
        for mgr in managers:
            try:
                mgr.shutdown()
            except Exception as e:
                log.info("cast: shutting down %s failed (%s)",
                         type(mgr).__name__, e)

    # -- finding devices and casting to one -----------------------------------

    # -- devices known by their address -------------------------------------

    def stored(self) -> list[cast_devices.Added]:
        """The Chromecasts and TVs added by address."""
        return cast_devices.load(self.settings)

    def _hand_out(self, attach: bool = True) -> dict[str, list[str]]:
        """The devices added by address and those found on the other
        networks, each to its manager: {"cc", "dlna", "kodi"} -> their names.
        *attach* False: the Chromecasts wait for the scan about to start,
        which makes their device objects."""
        known = [d.as_found() for d in self.stored()] + list(self.swept)
        names: dict[str, list[str]] = {"cc": [], "dlna": [], "kodi": []}
        hosts = [d for d in known if d["kind"] == "chromecast"]
        tvs = [d["renderer"] for d in known if d["kind"] == "dlna" and d.get("renderer")]
        kodis = [KodiDevice(name=str(d.get("name") or d["host"]), host=str(d["host"]),
                            port=int(d.get("port") or 8080))
                 for d in known if d["kind"] == "kodi"]
        for key, mgr, method, items in (("cc", self.chromecast, "set_hosts", hosts),
                                        ("dlna", self.dlna, "set_extra", tvs),
                                        ("kodi", self.kodi, "set_extra", kodis)):
            give = getattr(mgr, method, None)
            if not callable(give):
                continue
            try:
                names[key] = list(give(items) if attach or key != "cc"
                                  else give(items, attach=False))
            except Exception as e:
                log.info("cast: %s by address not listed (%s)", key, e)
        return names

    def _cc_labels(self) -> dict | None:
        """The Chromecasts by the names the list shows them by (two of one
        name carry their address), or None when the manager does not say."""
        labels = getattr(self.chromecast, "labels", None)
        if callable(labels):
            return dict(labels())
        devices = getattr(self.chromecast, "devices", None)
        return {c.name: c for c in list(devices)} if isinstance(devices, list) else None

    def speakers(self) -> set[str]:
        """The names listed now that say they have no screen."""
        return {n for n, c in (self._cc_labels() or {}).items()
                if getattr(getattr(c, "cast_info", None), "sound_only", False)}

    # -- which device it is -----------------------------------------------------

    def _found(self, name: str | None) -> tuple[str, str, str]:
        """(kind, its own id, its address) of the device *name* is in the
        list now; ("", "", "") when it is not there, or is one the system
        picks (an Apple TV)."""
        if not name or any(m.knows(name) for m in self.added):
            return "", "", ""
        kodi = getattr(self.kodi, "devices", None)
        if isinstance(kodi, dict) and name in kodi:
            d = kodi[name]
            return "kodi", str(d.port), str(d.host)
        tvs = getattr(self.dlna, "renderers", None)
        if isinstance(tvs, dict) and name in tvs:
            r = tvs[name]
            return "dlna", str(r.udn or ""), dlna_host_of(r.location)
        cc = (self._cc_labels() or {}).get(name)
        if cc is not None:
            return "chromecast", str(getattr(cc, "uuid", "") or ""), _host_of(cc)
        return "", "", ""

    def at_hand(self, name: str | None) -> bool:
        """Whether *name* can be cast to with no search first: met in this
        run, or one the system finds itself (an Apple TV)."""
        return bool(name) and (any(m.knows(name) for m in self.added) or bool(self._found(name)[0]))

    def where(self, name: str | None) -> str:
        """The address of the device *name* is ("192.168.1.20"), for the
        person to see which device a name stands for; "" when not known."""
        return self._found(name)[2]

    def ident(self, name: str | None) -> str:
        """What tells the device *name* is from another that takes its
        name: its kind, its own id and its address
        ("chromecast:<uuid>@192.168.1.20"). "" when not known. Anything on
        the network can announce itself under a familiar name; it cannot
        have been at that address with that id the last time."""
        kind, own, address = self._found(name)
        return f"{kind}:{own}@{address}" if kind and address else ""

    def _listed(self, key: str) -> set[str] | None:
        """The names a manager lists now, or None when it does not say."""
        if key == "cc":
            labels = self._cc_labels()
            return set(labels) if labels is not None else None
        table = getattr(self.dlna, "renderers", None) if key == "dlna" \
            else getattr(self.kodi, "devices", None)
        return set(table.copy()) if isinstance(table, dict) else None

    def _label(self, dev: dict) -> str:
        """The name a device known by its address has in the list now (a
        copy of each list is read: a scan may be changing it)."""
        if dev["kind"] == "dlna":
            loc = getattr(dev.get("renderer"), "location", "") or dev.get("location", "")
            renderers = list((getattr(self.dlna, "renderers", None) or {}).items())
            return next((n for n, r in renderers if r.location == loc), "")
        if dev["kind"] == "chromecast":
            labels = self._cc_labels() or {}
            return next((label for label, c in labels.items()
                         if _host_of(c) == dev["host"]), "")
        return ""

    def added_key(self, name: str | None) -> str:
        """The key of the device added by address that is *name* in the
        list, or "" for any other."""
        if not name:
            return ""
        for d in self.stored():
            if self._label(d.as_found()) == name:
                return d.key
        return ""

    def is_added(self, name: str | None) -> bool:
        return bool(self.added_key(name))

    def add_by_address(self, text: str, kind: str = "auto") -> str:
        """(worker thread) Find out what is at the address typed, keep it,
        and return its name in the list. A Kodi is kept with the other Kodis
        (its login is asked there). LocalizedError when nothing of that
        kind answers, or for a Kodi that wants a login."""
        got = cast_devices.detect(text, kind)
        if got["kind"] == "kodi":
            if got.get("login"):
                raise LocalizedError("cast_addr_kodi_login")
            return str(self.kodi.add(got["host"], int(got["port"]), name=got["name"]))
        dev = cast_devices.Added.from_found(got)
        if dev is None:
            raise LocalizedError("cast_addr_nothing", address=text.strip())
        cast_devices.remember(self.settings, dev)
        self._hand_out()
        return self._label(dev.as_found()) or dev.name

    def forget_added(self, key: str) -> bool:
        """Stop keeping a device added by address (by its key): it leaves
        the list unless a search finds it again."""
        if not cast_devices.forget(self.settings, key):
            return False
        # Handed out without it, its manager lists it no more.
        self._hand_out()
        log.info("cast: a device added by address is forgotten")
        return True

    def scan(self) -> list[str]:
        """Chromecasts, DLNA renderers and Kodis, looked for side by side -
        each search takes seconds, and none waits for the others. Those
        known by their address are listed with them, and the other
        networks at home are asked at the same time."""
        hosts = home_net.configured()
        if not hosts:
            self.swept = []             # the list emptied
        self._hand_out(attach=False)
        found: dict[str, list[str]] = {"cc": [], "dlna": [], "kodi": []}
        far: dict[str, list[dict] | None] = {"got": None}

        def chromecasts() -> None:
            try:
                found["cc"] = self.chromecast.scan()
            except Exception as e:
                log.info("cast: looking for Chromecasts failed (%s)", e)

        def renderers() -> None:
            try:
                found["dlna"] = self.dlna.scan()
            except Exception as e:
                log.info("dlna: looking for TVs failed (%s)", e)

        def kodis() -> None:
            try:
                found["kodi"] = self.kodi.scan()
            except Exception as e:
                log.info("kodi: looking for Kodi failed (%s)", e)

        def other_networks() -> None:
            if not hosts:
                return
            from . import lan_scan
            try:
                far["got"] = lan_scan.scan_cast(hosts)
            except Exception as e:
                log.info("cast: asking the other networks failed (%s)", e)

        threads = [threading.Thread(target=fn, daemon=True)
                   for fn in (chromecasts, renderers, kodis, other_networks)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        if far["got"] is not None:
            self.swept = list(far["got"])
            for key, names in self._hand_out().items():
                found[key] += [n for n in names if n not in found[key]]
                # One the last sweep found and this one did not is gone.
                still = self._listed(key)
                if still is not None:
                    found[key] = [n for n in found[key] if n in still]
        added = [n for m in self.added for n in m.entries()]
        return added + found["cc"] + found["dlna"] + found["kodi"]

    def cast(self, device_name: str, url: str, title: str,
             *args: Any, **kwargs: Any) -> str:
        """*expect* (a keyword): the device this name was the last time it
        was cast to (``ident``). When the one answering to the name now is
        another - another id, another address - nothing is sent to it: the
        person picks it knowingly, with its address in sight (the cast
        window), or not at all."""
        with self.turn.take(lambda: self._current.bridge.stop()):
            try:
                took = self._cast(device_name, url, title, args, kwargs)
            except Exception as e:
                if self.turn.stopped() and not isinstance(e, CastStopped):
                    raise CastStopped() from e
                raise
            return took

    def _cast(self, device_name: str, url: str, title: str,
              args: tuple[Any, ...], kwargs: dict[str, Any]) -> str:
        mgr = self._for(device_name)
        # Before anything changes: an encrypted channel reaches a TV only as
        # the pieces of the buffer the app decrypts it into, through a
        # converter here (a Chromecast's) - never its address, which a TV, a
        # Kodi or an Apple TV would play as it is (core/decrypt_here.py).
        source_of = kwargs.get("source", args[6] if len(args) > 6 else None)
        if _encrypted(str(source_of or "")) or _encrypted(url):
            if (kwargs.get("feed") is None or not getattr(mgr, "TAKES_FEED", False)
                    or self.is_airplay(device_name)):
                log.info("cast: an encrypted channel goes to %s only from the app's decrypted "
                         "buffer, through a Chromecast's converter - not cast", device_name)
                raise LocalizedError("cast_err_clearkey")
        expect = str(kwargs.pop("expect", "") or "")
        if expect:
            now = self.ident(device_name)
            find = getattr(mgr, "find", None)
            if not now and callable(find):
                find(device_name)       # not met in this run yet: looked for
                now = self.ident(device_name)
            if not now:
                # Nobody to compare with: never a search of the cast's own,
                # which takes whoever answers to the name by then.
                log.info("cast: %s was not found - nothing sent", device_name)
                raise LocalizedError("cast_err_not_found", name=device_name)
            if now != expect:
                log.warning("cast: %s is not the device it was (%s) - nothing sent to it",
                            device_name, self.where(device_name))
                raise LocalizedError("cast_other_device", name=device_name,
                                     address=self.where(device_name))
        for other in self._managers():
            if other is mgr or getattr(other, "active", None) is None:
                continue
            # One cast at a time: moving it to another kind of device ends
            # it on the old one, or two TVs would play the same channel.
            log.info("cast: moving to %s - stopping the cast on the other "
                     "kind of device", device_name)
            try:
                # Not stop(): that would end this very cast as well.
                with self.turn.stopping():
                    getattr(other, "let_go", other.stop)()
                self.turn.touched += 1
            except Exception as e:
                log.info("cast: stopping the old cast failed (%s)", e)
        self._current = mgr
        self.turn.check()
        if not getattr(mgr, "TAKES_FEED", False):
            # A TV or a Kodi plays an address as it is: the pieces of an
            # archive or the rewind buffer are a converter's to read - and
            # the buffer's own address is this computer's, which no TV
            # reaches.
            feed = kwargs.pop("feed", None)
            # source: a keyword, or the seventh after the title (the
            # managers' order: codecs, audio, subs, start, duration,
            # settle, source, ...).
            source = kwargs.get("source", args[6] if len(args) > 6 else None)
            if feed is not None and (
                    is_loopback(url) or is_loopback(str(source or ""))):
                log.info("cast: %s cannot be fed the rewind buffer - its "
                         "address is this computer's", device_name)
                raise LocalizedError("cast_err_no_address")
        return mgr.cast(device_name, url, title, *args, **kwargs)

    def waiting_for_route(self) -> bool:
        """AirPlay: the Apple TV not picked yet, or not playing the stream
        yet (what the cast strip says meanwhile)."""
        fn = getattr(self._current, "waiting_for_route", None)
        return bool(callable(fn) and fn())

    def takes_feed(self, name: str | None) -> bool:
        """Whether *name*'s kind of receiver reads a cast_feed.Feed (the
        converter here does), rather than an address as it is."""
        return bool(name) and bool(getattr(self._for(name or ""), "TAKES_FEED",
                                           False))
