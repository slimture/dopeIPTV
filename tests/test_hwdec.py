"""Hardware decoding as the player asks mpv for it (core/hwdec.py): direct
tries copy-back after it where libmpv takes a list, the GPU's render node
handed to the render context on Linux for VA-API's zero-copy - opened only
while hardware decoding is chosen, closed with the context, never a path
that is not a render node's - and Qt told to draw through EGL on X11 when
any profile chose direct."""
from __future__ import annotations

import os

import pytest

from dopeiptv.core import hwdec


def test_direct_tries_copy_back_after_it_where_libmpv_takes_a_list():
    assert hwdec.mpv_value("auto-safe", (2, 6)) == "auto-safe,auto-copy-safe"
    assert hwdec.mpv_value("auto-safe", hwdec.LIST_FROM) == "auto-safe,auto-copy-safe"
    # An older libmpv: direct alone, as before (its hwdec was one value).
    assert hwdec.mpv_value("auto-safe", (2, 2)) == "auto-safe"
    assert hwdec.mpv_value("auto-safe", None) == "auto-safe"
    # The others as they are; nothing chosen is the CPU.
    assert hwdec.mpv_value("auto-copy-safe", (2, 6)) == "auto-copy-safe"
    assert hwdec.mpv_value("no", (2, 6)) == "no"
    assert hwdec.mpv_value("", (2, 6)) == "no"
    assert hwdec.mpv_value(None, (2, 6)) == "no"
    # DOPEIPTV_HWDEC's own value goes through untouched.
    assert hwdec.mpv_value("vaapi", (2, 6)) == "vaapi"


def test_the_render_node_is_wanted_only_for_hardware_decoding_on_linux():
    assert hwdec.wants_device("auto-safe", "linux")
    assert hwdec.wants_device("auto-copy-safe", "linux")    # direct later needs no new context
    assert hwdec.wants_device("vaapi", "linux")
    assert not hwdec.wants_device("no", "linux")
    assert not hwdec.wants_device("", "linux")
    assert not hwdec.wants_device(None, "linux")
    assert not hwdec.wants_device("auto-safe", "darwin")
    assert not hwdec.wants_device("auto-safe", "win32")


def test_any_profile_choosing_direct_asks_qt_for_egl_on_x11():
    keys = ["hwdec_mode", "profiles/me/hwdec_mode", "profiles/kid/hwdec_mode",
            "profiles/me/volume", "nothwdec_mode_x"]
    values = {"hwdec_mode": "no", "profiles/me/hwdec_mode": "auto-copy-safe",
              "profiles/kid/hwdec_mode": "auto-safe"}
    found = hwdec.hwdec_values(keys, lambda k: values.get(k))
    assert sorted(map(str, found)) == ["auto-copy-safe", "auto-safe", "no"]
    assert hwdec.egl_wanted(found)
    assert not hwdec.egl_wanted(["no", "auto-copy-safe", None, ""])

    env: dict[str, str] = {}
    assert hwdec.choose_egl(env, True, "linux") and env == {hwdec.XCB_GL: hwdec.XCB_EGL}
    # Not wanted, not Linux: nothing.
    env = {}
    assert not hwdec.choose_egl(env, False, "linux") and env == {}
    assert not hwdec.choose_egl(env, True, "darwin") and env == {}
    # The person's own choice stays theirs; hardware decoding turned off
    # by the environment asks for nothing.
    env = {hwdec.XCB_GL: "xcb_glx"}
    assert not hwdec.choose_egl(env, True, "linux") and env == {hwdec.XCB_GL: "xcb_glx"}
    env = {"DOPEIPTV_HWDEC": "no"}
    assert not hwdec.choose_egl(env, True, "linux") and hwdec.XCB_GL not in env


def test_egl_is_asked_for_only_where_the_system_has_one():
    assert hwdec.egl_present(lambda name: object())

    def missing(name):
        raise OSError(name)
    assert not hwdec.egl_present(missing)


def test_render_nodes_are_tried_egls_first_and_nothing_else_is_opened():
    listing = lambda pattern: ["/dev/dri/renderD129", "/dev/dri/renderD128",  # noqa: E731
                               "/dev/dri/renderD12x", "/dev/dri/card0"]
    assert hwdec.render_nodes(None, listing) == ["/dev/dri/renderD128", "/dev/dri/renderD129"]
    assert hwdec.render_nodes("/dev/dri/renderD129", listing) == [
        "/dev/dri/renderD129", "/dev/dri/renderD128"]
    # What EGL names is a hint, never a path to open as it stands.
    for odd in ("/etc/passwd", "/dev/dri/card0", "/dev/dri/renderD128/../x", ""):
        assert hwdec.render_nodes(odd, listing) == ["/dev/dri/renderD128", "/dev/dri/renderD129"]


def test_the_device_opens_the_first_node_that_opens_and_closes_once():
    opened: list[tuple[str, int]] = []

    def opener(path, flags):
        opened.append((path, flags))
        if path.endswith("128"):
            raise PermissionError(path)
        return 42

    listing = lambda pattern: ["/dev/dri/renderD128", "/dev/dri/renderD129"]  # noqa: E731
    dev = hwdec.RenderDevice.open("auto-safe", egl_node=lambda: None, listing=listing,
                                  opener=opener, platform="linux")
    assert dev.fd == 42 and dev.path == "/dev/dri/renderD129"
    assert [p for p, _ in opened] == ["/dev/dri/renderD128", "/dev/dri/renderD129"]
    assert all(f & os.O_RDWR for _, f in opened)
    assert dev.params() == {"drm_display_v2": {"crtc_id": -1, "connector_id": -1,
                                               "atomic_request_ptr": None, "render_fd": 42}}
    closed: list[int] = []
    dev.close(closed.append)
    dev.close(closed.append)
    assert closed == [42] and dev.fd is None and dev.params() == {}


@pytest.mark.parametrize("value,platform", [("no", "linux"), ("auto-safe", "darwin"),
                                            ("", "linux")])
def test_no_device_without_hardware_decoding_on_linux(value, platform):
    def opener(path, flags):
        raise AssertionError("nothing is opened")
    dev = hwdec.RenderDevice.open(value, egl_node=lambda: "/dev/dri/renderD128",
                                  listing=lambda p: ["/dev/dri/renderD128"],
                                  opener=opener, platform=platform)
    assert dev.fd is None and dev.params() == {}


def test_no_node_that_opens_is_no_device():
    def opener(path, flags):
        raise FileNotFoundError(path)
    dev = hwdec.RenderDevice.open("auto-safe", egl_node=lambda: None,
                                  listing=lambda p: ["/dev/dri/renderD128"],
                                  opener=opener, platform="linux")
    assert dev.fd is None and dev.params() == {}


class _FakeEgl:
    """libEGL's few calls egl_render_node makes."""

    def __init__(self, display=0):
        import ctypes

        class _Fn:
            def __init__(self, fn):
                self.fn, self.restype, self.argtypes = fn, None, None

            def __call__(self, *a):
                return self.fn(*a)

        self.eglGetCurrentDisplay = _Fn(lambda: display)
        self.eglGetProcAddress = _Fn(lambda name: 0)
        self._ctypes = ctypes


def test_no_egl_display_names_no_node():
    # Drawing through GLX (X11 without xcb_egl): no current EGL display.
    assert hwdec.egl_render_node(_FakeEgl(display=0)) is None
    # A display without the query extensions: none either.
    assert hwdec.egl_render_node(_FakeEgl(display=1234)) is None


def test_a_render_context_that_refuses_the_node_is_made_without_it(monkeypatch):
    from dopeiptv.media import video_surface as vs

    made: list[dict] = []

    class _Ctx:
        def __init__(self, core, api, **kw):
            made.append(kw)
            if "drm_display_v2" in kw:
                raise RuntimeError("not with this")

    class _Lib:
        MpvRenderContext = _Ctx

    monkeypatch.setattr(vs, "_libmpv", _Lib)
    closed: list[int] = []

    class _Dev(hwdec.RenderDevice):
        def close(self, closer=closed.append):
            super().close(closer)

    device, ctx = vs.make_render_context("core", "proc", "auto-safe",
                                         open_device=lambda choice: _Dev(7, "/dev/dri/renderD128"))
    assert isinstance(ctx, _Ctx) and device.fd is None and closed == [7]
    assert [sorted(kw) for kw in made] == [["drm_display_v2", "opengl_init_params"],
                                           ["opengl_init_params"]]
    # Without a node it raises as it always did.
    made.clear()

    class _Bad:
        def __init__(self, *a, **kw):
            raise RuntimeError("no GL")

    monkeypatch.setattr(_Lib, "MpvRenderContext", _Bad)
    with pytest.raises(RuntimeError):
        vs.make_render_context("core", "proc", "no", open_device=lambda c: hwdec.RenderDevice())


def test_the_node_goes_to_the_render_context_and_stays_open_with_it(monkeypatch):
    from dopeiptv.media import video_surface as vs

    seen: list[dict] = []

    class _Lib:
        class MpvRenderContext:
            def __init__(self, core, api, **kw):
                seen.append(kw)

    monkeypatch.setattr(vs, "_libmpv", _Lib)
    closed: list[int] = []

    class _Dev(hwdec.RenderDevice):
        def close(self, closer=closed.append):
            super().close(closer)

    device, _ctx = vs.make_render_context("core", "proc", "auto-safe",
                                          open_device=lambda c: _Dev(9, "/dev/dri/renderD128"))
    assert seen[0]["drm_display_v2"]["render_fd"] == 9
    assert device.fd == 9 and closed == []          # the caller closes it with the context


def test_the_surface_plays_with_the_env_over_the_setting(monkeypatch):
    from dopeiptv.media import video_surface as vs

    class _Owner:
        hwdec_pref = "auto-safe"

    monkeypatch.delenv("DOPEIPTV_HWDEC", raising=False)
    assert vs.hwdec_choice(_Owner()) == "auto-safe"
    assert vs.hwdec_choice(object()) == "no"
    monkeypatch.setenv("DOPEIPTV_HWDEC", "vaapi-copy")
    assert vs.hwdec_choice(_Owner()) == "vaapi-copy"


def test_the_app_chooses_egl_before_qt_starts():
    # Qt's X11 plugin reads QT_XCB_GL_INTEGRATION as QApplication connects:
    # chosen after it, it would do nothing.
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "dopeiptv", "app.py"), encoding="utf-8") as fh:
        src = fh.read()
    choose = src.index("hwdec.choose_egl(os.environ, True)")
    assert src.index('os.environ["QT_QPA_PLATFORM"] = "xcb"') < choose
    assert choose < src.index("app = QApplication(")
    assert "hwdec.egl_present()" in src[choose - 200:choose]
