"""Hardware decoding as the player asks mpv for it, no Qt.

Settings > Picture and sound offers three choices (``hwdec_mode``):

* ``no`` - the CPU decodes (the default);
* ``auto-copy-safe`` ("On - safe") - the GPU decodes and each frame is
  copied back to memory, then uploaded as an ordinary texture: works with
  any GL context;
* ``auto-safe`` ("On - direct", zero-copy) - the GPU decodes and its frame
  is drawn where it already is, never copied: the least power and memory
  bandwidth, 4K above all.

Direct asks mpv for the safe one after it (``mpv_value``): a libmpv whose
hwdec is a list (0.38's client API, ``LIST_FROM``) tries zero-copy first
and copies back where that cannot start - never the CPU because direct
could not. An older libmpv gets ``auto-safe`` alone, as before.

On Linux, zero-copy through VA-API (Intel, AMD) needs two things the app
hands mpv:

* the GPU's DRM render node, so VA-API opens the device the picture is
  drawn on with no X11 or Wayland connection of its own (``RenderDevice``:
  the node EGL names for the context in use - ``egl_render_node`` - else
  the first ``/dev/dri/renderD*`` that opens). Opened only while hardware
  decoding is chosen, kept open for the render context's life;
* an EGL context: mpv imports VA-API's frames as DMA-BUFs through EGL, and
  Qt draws through GLX on X11 unless asked (``xcb_egl``). Wayland is EGL
  already. ``egl_wanted`` reads it before QApplication.

NVIDIA's zero-copy (NVDEC with CUDA's GL interop) needs neither.

What decodes the picture now, as Settings says it under the choice
(``in_use``: the processor, the GPU copying back, the GPU directly), and a
processor that does not keep up with what plays (``Struggle``: frames
dropped while the app keeps a core or more busy, both for half a minute) -
ui/mw_hwdec_hint.py suggests hardware decoding then, once
(``suggest_wanted``, ``SUGGESTED_KEY``).

Which graphics drivers this computer has, for an error report
(``gpu_drivers``, ``gpu_line``: each render node's kernel driver - amdgpu,
i915, xe, nvidia... - read from sysfs alone, nothing opened): a crash in a
driver's thread is told by the report that names it.
"""
from __future__ import annotations

import ctypes
import glob
import os
import re
import sys
from typing import Any, Callable, Iterable, MutableMapping

from .log import log

OFF = "no"
SAFE = "auto-copy-safe"
DIRECT = "auto-safe"
CHOICES = (OFF, SAFE, DIRECT)
#: The client API of the first libmpv whose hwdec is a list mpv tries in
#: turn (0.38; 0.37 may have had it - not counted on).
LIST_FROM = (2, 3)
#: mpv's hwdec for direct where it takes a list: zero-copy, else copy-back.
DIRECT_THEN_SAFE = f"{DIRECT},{SAFE}"
#: What Qt's X11 plugin is told for direct: EGL instead of GLX.
XCB_GL = "QT_XCB_GL_INTEGRATION"
XCB_EGL = "xcb_egl"
#: A render node's path as the kernel names it - nothing else is opened.
NODE = re.compile(r"/dev/dri/renderD\d{1,4}")

# EGL_EXT_device_query and EGL_EXT_device_drm_render_node.
_EGL_EXTENSIONS = 0x3055
_EGL_DEVICE_EXT = 0x322C
_EGL_DRM_RENDER_NODE_FILE_EXT = 0x3377


def mpv_value(choice: str | None, api: tuple[int, int] | None) -> str:
    """mpv's ``hwdec`` for *choice* (the setting, or DOPEIPTV_HWDEC's own
    value) on a libmpv of client API *api*."""
    value = (choice or "").strip() or OFF
    if value == DIRECT and api is not None and tuple(api) >= LIST_FROM:
        return DIRECT_THEN_SAFE
    return value


def wants_device(value: str | None, platform: str | None = None) -> bool:
    """Whether a render context made now should get the GPU's render node:
    Linux, with any hardware decoding asked for (safe too - direct chosen
    later in the session then works without a new render context)."""
    plat = platform if platform is not None else sys.platform
    v = (value or "").strip()
    return plat.startswith("linux") and v not in ("", OFF)


def egl_wanted(values: Iterable[Any]) -> bool:
    """Any profile's hardware decoding set to direct (*values*: every
    ``hwdec_mode`` the settings hold, the household's and each profile's)."""
    return any(str(v or "").strip() == DIRECT for v in values)


def choose_egl(environ: MutableMapping[str, str], wanted: bool,
               platform: str | None = None) -> bool:
    """Before QApplication: tell Qt's X11 plugin to draw through EGL when
    direct is wanted (Wayland reads none of it). A value the person set is
    theirs, and DOPEIPTV_HWDEC=no turns hardware decoding off anyway."""
    plat = platform if platform is not None else sys.platform
    if not (wanted and plat.startswith("linux")):
        return False
    if environ.get(XCB_GL) or environ.get("DOPEIPTV_HWDEC", "").strip() == OFF:
        return False
    environ[XCB_GL] = XCB_EGL
    return True


def egl_present(loader: Callable[[str], Any] = ctypes.CDLL) -> bool:
    """Whether this system has an EGL to draw through: asking Qt for one
    that is not there would leave it no OpenGL at all."""
    try:
        loader("libEGL.so.1")
        return True
    except OSError:
        return False


def hwdec_values(keys: Iterable[str], value_of: Callable[[str], Any]) -> list[Any]:
    """Every ``hwdec_mode`` among the settings' *keys* (the household's
    and each profile's ``profiles/<id>/hwdec_mode``)."""
    return [value_of(k) for k in keys if k == "hwdec_mode" or k.endswith("/hwdec_mode")]


def egl_render_node(lib: Any = None) -> str | None:
    """The render node of the EGL display current on this thread, as the
    driver names it - None without EGL (GLX), without the extensions, or
    for anything that is not a render node's path."""
    try:
        egl = lib if lib is not None else ctypes.CDLL("libEGL.so.1")
        current = egl.eglGetCurrentDisplay
        current.restype = ctypes.c_void_p
        current.argtypes = []
        dpy = current()
        if not dpy:
            return None
        proc = egl.eglGetProcAddress
        proc.restype = ctypes.c_void_p
        proc.argtypes = [ctypes.c_char_p]
        attrib_addr = proc(b"eglQueryDisplayAttribEXT")
        string_addr = proc(b"eglQueryDeviceStringEXT")
        if not attrib_addr or not string_addr:
            return None
        query_attrib = ctypes.CFUNCTYPE(
            ctypes.c_uint, ctypes.c_void_p, ctypes.c_int,
            ctypes.POINTER(ctypes.c_ssize_t))(attrib_addr)
        query_string = ctypes.CFUNCTYPE(
            ctypes.c_char_p, ctypes.c_void_p, ctypes.c_int)(string_addr)
        device = ctypes.c_ssize_t(0)
        if not query_attrib(dpy, _EGL_DEVICE_EXT, ctypes.byref(device)) or not device.value:
            return None
        dev = ctypes.c_void_p(device.value)
        exts = (query_string(dev, _EGL_EXTENSIONS) or b"").decode("ascii", "replace").split()
        if "EGL_EXT_device_drm_render_node" not in exts:
            return None
        raw = query_string(dev, _EGL_DRM_RENDER_NODE_FILE_EXT)
        path = (raw or b"").decode("ascii", "replace")
        return path if NODE.fullmatch(path) else None
    except Exception as e:      # noqa: BLE001 - only a hint for which GPU
        log.debug("hwdec: EGL named no render node: %s", e)
        return None


#: Where Linux lists each DRM device, and the most render nodes a report
#: names.
SYS_DRM = "/sys/class/drm"
DRIVERS_MAX = 8
_RENDER_NAME = re.compile(r"renderD\d{1,4}")
_DRIVER_NAME = re.compile(r"[A-Za-z0-9_.-]{1,32}")


def gpu_drivers(root: str = SYS_DRM) -> list[tuple[str, str]]:
    """This computer's render nodes with their kernel drivers, in order:
    [("renderD128", "amdgpu"), ...] - each node's ``device/driver`` link in
    sysfs, nothing opened; a name that is no plain word left out, [] where
    sysfs says nothing (off Linux, a sandbox without it)."""
    try:
        names = [n for n in os.listdir(root) if _RENDER_NAME.fullmatch(n)]
    except OSError:
        return []
    out = []
    for name in sorted(names, key=lambda n: int(n[7:]))[:DRIVERS_MAX]:
        try:
            driver = os.path.basename(os.readlink(os.path.join(root, name, "device", "driver")))
        except OSError:
            continue
        if _DRIVER_NAME.fullmatch(driver):
            out.append((name, driver))
    return out


def gpu_line(found: list[tuple[str, str]] | None = None) -> str:
    """The report's line: "Graphics: amdgpu (renderD128)", or "" where
    none is known."""
    found = gpu_drivers() if found is None else found
    if not found:
        return ""
    return "Graphics: " + ", ".join(f"{driver} ({name})" for name, driver in found)


def render_nodes(first: str | None = None,
                 listing: Callable[[str], list[str]] = glob.glob) -> list[str]:
    """Render nodes to try: EGL's own first, then the rest in order."""
    found = sorted((p for p in listing("/dev/dri/renderD*") if NODE.fullmatch(p)),
                   key=lambda p: int(p.rsplit("D", 1)[1]))
    order = [first] if first and NODE.fullmatch(first) else []
    return order + [p for p in found if p not in order]


class RenderDevice:
    """The GPU's render node, open for one render context: ``params()`` for
    mpv's ``drm_display_v2``, ``close()`` once that context is freed."""

    def __init__(self, fd: int | None = None, path: str = "") -> None:
        self.fd = fd
        self.path = path

    @classmethod
    def open(cls, value: str | None, egl_node: Callable[[], str | None] = egl_render_node,
             listing: Callable[[str], list[str]] = glob.glob,
             opener: Callable[[str, int], int] = os.open,
             platform: str | None = None) -> "RenderDevice":
        """Opened for *value* (mpv's hwdec) where it is wanted, else none.
        Called with the render context's GL context current: EGL names its
        own GPU's node then."""
        if not wants_device(value, platform):
            return cls()
        flags = os.O_RDWR | getattr(os, "O_CLOEXEC", 0)
        for path in render_nodes(egl_node(), listing):
            try:
                fd = opener(path, flags)
            except OSError as e:
                log.debug("hwdec: %s not opened: %s", path, e)
                continue
            log.info("hwdec: VA-API's device for zero-copy: %s", path)
            return cls(fd, path)
        log.info("hwdec: no render node opens here - VA-API's zero-copy is off")
        return cls()

    def params(self) -> dict[str, Any]:
        """The render context's extra parameter, or nothing."""
        if self.fd is None:
            return {}
        return {"drm_display_v2": {"crtc_id": -1, "connector_id": -1,
                                   "atomic_request_ptr": None, "render_fd": self.fd}}

    def close(self, closer: Callable[[int], None] = os.close) -> None:
        fd, self.fd = self.fd, None
        if fd is not None:
            try:
                closer(fd)
            except OSError:
                pass


# -- what decodes now, and a processor that does not keep up ---------------------

#: What Settings says decodes the picture now (``in_use``).
IDLE, CPU, COPY, ZERO_COPY = "idle", "cpu", "copy", "direct"


def in_use(current: Any, has_picture: bool) -> tuple[str, str]:
    """(what decodes the picture now, mpv's name for it) from mpv's
    ``hwdec-current``: ``IDLE`` with no picture playing or before mpv
    says, ``CPU`` for software, ``COPY`` for a GPU that copies back
    (``vaapi-copy``, ``nvdec-copy``...), ``ZERO_COPY`` for one that keeps
    the frame where it decoded it (``vaapi``, ``nvdec``, ``videotoolbox``,
    ``d3d11va``...)."""
    if not has_picture or current is None:
        return IDLE, ""
    name = str(current).strip()
    if name in ("", "no"):
        return CPU, ""
    name = name[:40]
    return (COPY if name.endswith("-copy") else ZERO_COPY), name


#: Kept once the person has been told the processor did not keep up: told
#: once, whatever they answered. This computer's (never synced or backed up,
#: like ``hwdec_mode`` itself).
SUGGESTED_KEY = "hwdec_suggested"
#: Codecs a GPU of the last decade decodes; anything else (a codec no GPU
#: has, an image) is never a reason to suggest it.
GPU_CODECS = frozenset({"h264", "hevc", "h265", "vp9", "av1", "mpeg2video", "vc1"})


def suggest_wanted(mode: Any, environ: MutableMapping[str, str] | dict, suggested: Any) -> bool:
    """Whether to watch for a processor that does not keep up: hardware
    decoding off (``mode``, unset is off), not chosen by the environment
    (``DOPEIPTV_HWDEC``), and not told before (``suggested``)."""
    if environ.get("DOPEIPTV_HWDEC"):
        return False
    if str(mode or OFF).strip() != OFF:
        return False
    return str(suggested or "").strip().lower() not in ("1", "true", "yes")


class Struggle:
    """Whether the processor keeps up with what plays, from the player's
    numbers once every few seconds (``feed``): True once per stream when,
    for ``WINDOW_S`` of steady playing after ``GRACE_S`` (a start, a seek,
    a pause, a buffering), software decoding of a codec a GPU decodes
    dropped at least ``SHARE`` of its frames (and ``MIN_DROPS``) while the
    app kept at least ``MIN_CORES`` of the processor busy. Both, because
    frames are dropped for other reasons too - a window the compositor
    stopped drawing, a slow screen - and those leave the processor idle;
    a processor that cannot decode fast enough is busy."""

    GRACE_S = 15.0
    WINDOW_S = 30.0
    SHARE = 0.10
    MIN_DROPS = 30
    MIN_CORES = 1.0
    FPS = 25.0          # when the stream says none

    def __init__(self) -> None:
        self.told = False
        self.reset()

    def reset(self) -> None:
        """Another stream: start over (and say it again for that one only
        if ``told`` is cleared - the window tells it once ever)."""
        self._since: float | None = None
        self._samples: list[tuple[float, int, float]] = []

    def feed(self, now: float, drops: Any, cpu_s: float, *, playing: bool,
             software: bool, codec: Any, fps: Any = None) -> bool:
        if self.told:
            return False
        try:
            n = int(drops)
        except (TypeError, ValueError):
            n = -1
        name = str(codec or "").strip().lower()
        if not (playing and software and name in GPU_CODECS) or n < 0:
            self.reset()
            return False
        if self._since is None:
            self._since = now
        if now - self._since < self.GRACE_S:
            self._samples.clear()
            return False
        if self._samples and (n < self._samples[-1][1] or cpu_s < self._samples[-1][2]):
            self._samples.clear()               # a counter started over
        self._samples.append((now, n, cpu_s))
        while len(self._samples) > 1 and now - self._samples[0][0] > self.WINDOW_S:
            self._samples.pop(0)
        t0, n0, c0 = self._samples[0]
        span = now - t0
        if span < self.WINDOW_S * 0.9:
            return False
        try:
            rate = float(fps)
        except (TypeError, ValueError):
            rate = 0.0
        if not 1.0 <= rate <= 240.0:
            rate = self.FPS
        dropped = n - n0
        if dropped < max(self.MIN_DROPS, self.SHARE * rate * span):
            return False
        if (cpu_s - c0) / span < self.MIN_CORES:
            return False
        self.told = True
        return True
