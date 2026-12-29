"""Nerd: the display's refresh rate follows what plays, while a video
fills the screen. No Qt; off by default (Nerd > Player, ``SETTING``).

A film at 23.976 frames a second shown at 60 Hz judders - three frames
shown for one, two for the next. Shown at 23.976 Hz (or 47.95, 119.88), each
frame lasts as long as every other. ``pick`` chooses, among the rates the
screen lists at its current size, the one that is a whole multiple of the
video's frame rate (within ``TOLERANCE``) - the exact one first, then the
nearest to the rate in use; None when the rate in use matches already, or
nothing does. Only the rate changes, never the size.

Where it can be done:

- Linux under X11: xrandr (``parse_xrandr`` reads its list - every name,
  size and rate checked, bounded -; ``Xrandr`` switches an output with an
  argument list, never a shell, only to a mode the output lists). A mode
  that is not put back before the app ends - closed, or crashed - is put
  back at exit (``atexit``) and, should that not run, at the next start
  from a small file beside the settings (``MARKER``, ``restore_left``).
  The window puts it back as it closes (the app leaves without ``atexit``).
- Windows: ChangeDisplaySettingsEx with CDS_FULLSCREEN (``WinDisplay``) - a
  mode Windows itself puts back as the app ends, however it ends; only a
  mode EnumDisplaySettings lists.
- macOS, and Wayland (no client may set a mode there): not done
  (``why_not``), said once.

A switch that fails is said once and not tried again this run (the
window's, ui/mw_refresh.py).
"""
from __future__ import annotations

import atexit
import json
import math
import os
import re
import subprocess
import sys
import threading
from typing import Any, Callable, NamedTuple

from .log import log

#: The setting (Nerd > Player): "true" lets the rate follow the video.
SETTING = "nerd_refresh_match"
#: The file beside the settings that says what to put back after a crash.
MARKER = "refresh-restore.json"
#: A rate matches k x the frame rate within this share of it.
TOLERANCE = 0.005
MULTIPLES = (1, 2, 3, 4, 5)
#: Frame rates taken as a video's own (outside: no picture, a still).
FPS_MIN, FPS_MAX = 10.0, 120.0
OUTPUTS_MAX = 32
MODES_MAX = 512
TEXT_MAX = 256 * 1024
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,31}$")
_MODE = re.compile(r"^(\d{2,5})x(\d{2,5})(i?)$")
_RATE = re.compile(r"^(\d{1,3}\.\d{1,3}|\d{1,3})([*+ ]{0,2})$")

NOT_MAC = "mac"
NOT_WAYLAND = "wayland"
NOT_TOOL = "tool"


class Mode(NamedTuple):
    width: int
    height: int
    rate: float
    text: str = ""          # the rate as the system writes it (xrandr's "23.98")


class Output(NamedTuple):
    name: str
    current: Mode | None
    modes: tuple[Mode, ...]


def fps_ok(fps: Any) -> float | None:
    """A video's frame rate as the player says it, when it is one."""
    try:
        f = float(fps)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if math.isfinite(f) and FPS_MIN <= f <= FPS_MAX else None


def matches(rate: float, fps: float) -> bool:
    return any(abs(rate - k * fps) <= TOLERANCE * k * fps for k in MULTIPLES)


def _error(rate: float, fps: float) -> float:
    return min(abs(rate - k * fps) / (k * fps) for k in MULTIPLES)


def pick(rates: list[float], fps: Any, current: float) -> float | None:
    """The rate to switch to for a video of *fps* - None when *current*
    matches already or none of *rates* does."""
    f = fps_ok(fps)
    if f is None:
        return None
    if current > 0 and matches(current, f):
        return None
    good = [r for r in rates if r > 0 and matches(r, f)]
    if not good:
        return None
    return min(good, key=lambda r: (round(_error(r, f), 4) > 0.0005, abs(r - current), -r))


class Steady:
    """A frame rate the player only estimates (no container's): taken once it has
    stood still - within ``TOLERANCE`` - for ``LOOKS`` looks in a row, so an
    estimate still settling, or one that never does, switches nothing."""

    LOOKS = 3

    def __init__(self) -> None:
        self.value: float | None = None
        self.count = 0

    def feed(self, fps: float) -> float | None:
        if self.value is not None and abs(fps - self.value) <= TOLERANCE * self.value:
            self.count += 1
        else:
            self.value, self.count = fps, 1
        return self.value if self.count >= self.LOOKS else None

    def reset(self) -> None:
        self.value, self.count = None, 0


# -- X11: xrandr -------------------------------------------------------------------------

def parse_xrandr(text: Any) -> dict[str, Output]:
    """``xrandr --query``'s connected outputs, each with the modes it lists
    and the one in use (its rate marked *), read as from outside."""
    if not isinstance(text, str):
        return {}
    out: dict[str, Output] = {}
    name: str | None = None
    current: Mode | None = None
    modes: list[Mode] = []

    def close() -> None:
        if name is not None and len(out) < OUTPUTS_MAX:
            out[name] = Output(name, current, tuple(modes[:MODES_MAX]))
    for line in text[:TEXT_MAX].splitlines()[:5000]:
        if not line.startswith((" ", "\t")):
            close()
            name, current, modes = None, None, []
            words = line.split()
            if len(words) >= 2 and words[1] == "connected" and _NAME.match(words[0]):
                name = words[0]
            continue
        if name is None:
            continue
        words = line.split()
        m = _MODE.match(words[0]) if words else None
        if m is None or m.group(3):
            continue                # interlaced, or no mode line
        w, h = int(m.group(1)), int(m.group(2))
        if not (16 <= w <= 99999 and 16 <= h <= 99999):
            continue
        tail = words[1:65]
        # "+" may stand alone after a rate ("60.00 +").
        merged: list[str] = []
        for wd in tail:
            if wd in ("+", "*") and merged:
                merged[-1] += wd
            else:
                merged.append(wd)
        for wd in merged:
            r = _RATE.match(wd)
            if r is None:
                continue
            rate = float(r.group(1))
            if not 10.0 <= rate <= 500.0:
                continue
            mode = Mode(w, h, rate, r.group(1))
            if len(modes) < MODES_MAX:
                modes.append(mode)
            if "*" in r.group(2):
                current = mode
    close()
    return out


Runner = Callable[[list[str], float], tuple[int, str]]


def _run(argv: list[str], timeout: float) -> tuple[int, str]:
    from .xdg import system_env
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=timeout, check=False, env=system_env())
    except (OSError, subprocess.SubprocessError) as e:
        return -1, str(e)
    return done.returncode, done.stdout.decode("utf-8", "replace")


class Xrandr:
    """An X11 display's outputs, switched by xrandr and put back."""

    def __init__(self, xrandr: str, marker: str = "", run: Runner = _run) -> None:
        self.xrandr = xrandr
        self.marker = marker
        self.run = run
        self._lock = threading.Lock()
        self._before: dict[str, Mode] = {}
        self._atexit = False

    def outputs(self) -> dict[str, Output]:
        # --current: the X server's own list, no output probed again (a
        # probe freezes the picture a moment on some drivers).
        code, text = self.run([self.xrandr, "--query", "--current"], 10.0)
        return parse_xrandr(text) if code == 0 else {}

    def _set(self, output: str, mode: Mode) -> bool:
        if not _NAME.match(output):
            return False
        code, _t = self.run([self.xrandr, "--output", output, "--mode",
                             f"{mode.width}x{mode.height}", "--rate", mode.text or f"{mode.rate:.2f}"],
                            15.0)
        return code == 0

    def follow(self, output: str, fps: Any) -> Mode | None | bool:
        """*output* at the rate *fps* wants: the mode switched to, None when
        nothing needed changing, False when the switch failed."""
        outs = self.outputs()
        out = outs.get(output) if isinstance(output, str) else None
        if out is None or out.current is None:
            return None
        cur = out.current
        before = self._before.get(output, cur)
        same = [m for m in out.modes if (m.width, m.height) == (cur.width, cur.height)]
        rate = pick([m.rate for m in same], fps, cur.rate)
        if rate is None:
            return None
        target = next(m for m in same if m.rate == rate)
        with self._lock:
            if output not in self._before:
                self._before[output] = before
                self._write_marker()
            if not self._atexit:
                atexit.register(self.restore)
                self._atexit = True
        if not self._set(output, target):
            log.warning("refresh rate: %s could not be set to %s Hz", output, target.text)
            return False
        log.info("refresh rate: %s at %s Hz for a video at %.3f frames a second",
                 output, target.text, fps_ok(fps) or 0.0)
        return target

    @property
    def changed(self) -> bool:
        return bool(self._before)

    def restore(self) -> None:
        """Every output switched put back as it was."""
        with self._lock:
            before, self._before = dict(self._before), {}
        for output, mode in before.items():
            if self._set(output, mode):
                log.info("refresh rate: %s back at %s Hz", output, mode.text)
            else:
                log.warning("refresh rate: %s could not be put back", output)
        self._clear_marker()

    def _write_marker(self) -> None:
        if not self.marker:
            return
        data = [{"output": o, "width": m.width, "height": m.height, "rate": m.text or str(m.rate)}
                for o, m in self._before.items()]
        try:
            fd = os.open(self.marker, os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                         | getattr(os, "O_NOFOLLOW", 0), 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
        except OSError as e:
            log.debug("refresh rate: what to put back not written: %s", e)

    def _clear_marker(self) -> None:
        if self.marker:
            try:
                os.remove(self.marker)
            except OSError:
                pass


def read_marker(path: str) -> list[tuple[str, Mode]]:
    """What a run that ended without putting it back left (read as from
    outside): [(output, mode)]."""
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.loads(fh.read(64 * 1024))
    except (OSError, ValueError):
        return []
    out: list[tuple[str, Mode]] = []
    for e in raw[:OUTPUTS_MAX] if isinstance(raw, list) else []:
        if not isinstance(e, dict) or not isinstance(e.get("output"), str):
            continue
        name, rate = e["output"], str(e.get("rate") or "")
        w, h = e.get("width"), e.get("height")
        if (not _NAME.match(name) or not _RATE.match(rate) or not isinstance(w, int)
                or not isinstance(h, int) or isinstance(w, bool) or isinstance(h, bool)
                or not (16 <= w <= 99999 and 16 <= h <= 99999)):
            continue
        out.append((name, Mode(w, h, float(rate), rate)))
    return out


def restore_left(marker: str, xrandr: str, run: Runner = _run) -> int:
    """At the start: a mode the last run left switched put back - only to a
    mode the output lists - and the file gone. How many were put back."""
    if not marker or not os.path.exists(marker):
        return 0
    left = read_marker(marker)
    try:
        os.remove(marker)
    except OSError:
        pass
    if not left or not xrandr:
        return 0
    x = Xrandr(xrandr, "", run)
    outs = x.outputs()
    done = 0
    for name, mode in left:
        out = outs.get(name)
        if out is None or not any(m.text == mode.text and (m.width, m.height) == (mode.width, mode.height)
                                  for m in out.modes):
            continue
        if x._set(name, mode):
            done += 1
            log.info("refresh rate: %s put back at %s Hz, as the last run left it switched",
                     name, mode.text)
    return done


# -- Windows: ChangeDisplaySettingsEx ---------------------------------------------------

def windows_rate(hz: int) -> float:
    """Windows names 23.976, 29.97, 59.94... by their whole part."""
    return (hz + 1) * 1000.0 / 1001.0 if hz in (23, 29, 47, 59, 71, 119) else float(hz)


def devmode_type() -> Any:
    """DEVMODEW, the display form (its names as UTF-16 code units, so its
    size is Windows' 220 bytes on any system)."""
    import ctypes

    class DEVMODEW(ctypes.Structure):
        _fields_ = [("dmDeviceName", ctypes.c_uint16 * 32), ("dmSpecVersion", ctypes.c_uint16),
                    ("dmDriverVersion", ctypes.c_uint16), ("dmSize", ctypes.c_uint16),
                    ("dmDriverExtra", ctypes.c_uint16), ("dmFields", ctypes.c_uint32),
                    ("dmPositionX", ctypes.c_int32), ("dmPositionY", ctypes.c_int32),
                    ("dmDisplayOrientation", ctypes.c_uint32),
                    ("dmDisplayFixedOutput", ctypes.c_uint32),
                    ("dmColor", ctypes.c_int16), ("dmDuplex", ctypes.c_int16),
                    ("dmYResolution", ctypes.c_int16), ("dmTTOption", ctypes.c_int16),
                    ("dmCollate", ctypes.c_int16), ("dmFormName", ctypes.c_uint16 * 32),
                    ("dmLogPixels", ctypes.c_uint16), ("dmBitsPerPel", ctypes.c_uint32),
                    ("dmPelsWidth", ctypes.c_uint32), ("dmPelsHeight", ctypes.c_uint32),
                    ("dmDisplayFlags", ctypes.c_uint32), ("dmDisplayFrequency", ctypes.c_uint32),
                    ("dmICMMethod", ctypes.c_uint32), ("dmICMIntent", ctypes.c_uint32),
                    ("dmMediaType", ctypes.c_uint32), ("dmDitherType", ctypes.c_uint32),
                    ("dmReserved1", ctypes.c_uint32), ("dmReserved2", ctypes.c_uint32),
                    ("dmPanningWidth", ctypes.c_uint32), ("dmPanningHeight", ctypes.c_uint32)]
    return DEVMODEW


class WinDisplay:
    """A Windows display's rate, switched for this run alone (CDS_FULLSCREEN:
    Windows puts it back as the app ends, however it ends) and put back."""

    ENUM_CURRENT = 0xFFFFFFFF
    CDS_FULLSCREEN = 0x4
    DM_BITSPERPEL, DM_PELSWIDTH, DM_PELSHEIGHT, DM_DISPLAYFREQUENCY = 0x40000, 0x80000, 0x100000, 0x400000

    def __init__(self, api: Any = None) -> None:
        if api is None:
            import ctypes
            api = ctypes.windll.user32       # type: ignore[attr-defined]
        self.api = api
        self._dm = devmode_type()
        self._changed: set[str] = set()

    def _mode(self, device: str, n: int) -> Any:
        import ctypes
        dm = self._dm()
        dm.dmSize = ctypes.sizeof(dm)
        return dm if self.api.EnumDisplaySettingsW(device, n, ctypes.byref(dm)) else None

    def follow(self, device: str, fps: Any) -> Mode | None | bool:
        import ctypes
        cur = self._mode(device, self.ENUM_CURRENT)
        if cur is None:
            return None
        same: dict[float, Any] = {}
        for n in range(2000):
            dm = self._mode(device, n)
            if dm is None:
                break
            if ((dm.dmPelsWidth, dm.dmPelsHeight, dm.dmBitsPerPel)
                    == (cur.dmPelsWidth, cur.dmPelsHeight, cur.dmBitsPerPel)):
                same[windows_rate(dm.dmDisplayFrequency)] = dm
        rate = pick(list(same), fps, windows_rate(cur.dmDisplayFrequency))
        if rate is None:
            return None
        dm = same[rate]
        dm.dmFields = self.DM_PELSWIDTH | self.DM_PELSHEIGHT | self.DM_DISPLAYFREQUENCY | self.DM_BITSPERPEL
        got = self.api.ChangeDisplaySettingsExW(device, ctypes.byref(dm), None,
                                                self.CDS_FULLSCREEN, None)
        if got != 0:
            log.warning("refresh rate: the display could not be set to %d Hz (%d)",
                        dm.dmDisplayFrequency, got)
            return False
        self._changed.add(device)
        log.info("refresh rate: the display at %d Hz for a video at %.3f frames a second",
                 dm.dmDisplayFrequency, fps_ok(fps) or 0.0)
        return Mode(int(dm.dmPelsWidth), int(dm.dmPelsHeight), rate, str(dm.dmDisplayFrequency))

    @property
    def changed(self) -> bool:
        return bool(self._changed)

    def restore(self) -> None:
        for device in list(self._changed):
            self.api.ChangeDisplaySettingsExW(device, None, None, 0, None)
        self._changed.clear()


def why_not(platform: str = sys.platform, qt_platform: str = "",
            env: dict | None = None, xrandr: str | None = "") -> str:
    """"" where the rate can follow the video here, else why not: macOS,
    Wayland, or no xrandr."""
    where: Any = os.environ if env is None else env
    if platform == "darwin":
        return NOT_MAC
    if platform.startswith("win"):
        return ""
    if (qt_platform != "xcb" or where.get("WAYLAND_DISPLAY")
            or str(where.get("XDG_SESSION_TYPE") or "").lower() == "wayland"):
        return NOT_WAYLAND
    return "" if xrandr else NOT_TOOL
