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
