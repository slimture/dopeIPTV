"""TV mode's input and focus rules (core/tv_input.py, core/tv_nav.py):
LIRC's lines, a pad's evdev events and SDL's buttons and axes become the
same actions - each through its reader, with fakes for lircd, the kernel
and SDL - and an arrow always finds the element it means."""
from __future__ import annotations

import ctypes
import os
import socket
import struct
import tempfile
import threading
import time

from dopeiptv.core import tv_input as ti
from dopeiptv.core import tv_nav


def _until(cond, secs: float = 3.0) -> bool:
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


# -- LIRC ---------------------------------------------------------------------------

def test_lirc_names_map_like_the_kernel():
    assert ti.lirc_action("KEY_OK") == "ok"
    assert ti.lirc_action("key_up") == "up"
    assert ti.lirc_action("OK") == "ok"                 # an old lircd.conf's name
    assert ti.lirc_action("KEY_BACK") == ti.lirc_action("KEY_EXIT") == "back"
    assert ti.lirc_action("KEY_CHANNELUP") == "ch_up"
    assert ti.lirc_action("KEY_RED") == "red"
    assert ti.lirc_action("KEY_BLUE") == "blue"
    assert ti.lirc_action("KEY_5") == ti.lirc_action("KEY_NUMERIC_5") == "digit_5"
    assert ti.lirc_action("KEY_EPG") == "guide"
    assert ti.lirc_action("KEY_POWER") is None
    assert ti.lirc_action("") is None
    assert set(ti.LIRC_KEYS.values()) <= ti.ALL


def test_lirc_lines_and_held_buttons():
    assert ti.lirc_line("0000000000f40bf0 00 KEY_UP devinput") == ("up", 0)
    assert ti.lirc_line("0000000000f40bf0 1a KEY_UP devinput") == ("up", 26)
    assert ti.lirc_line("garbage") is None
    assert ti.lirc_line("00 zz KEY_UP remote") is None
    assert ti.lirc_event("0 00 KEY_OK r") == "ok"
    # A held OK is still one press; a held arrow repeats, once held.
    assert ti.lirc_event("0 05 KEY_OK r") is None
    assert ti.lirc_event("0 01 KEY_DOWN r") is None
    assert ti.lirc_event(f"0 {ti.LIRC_REPEAT_FROM:02x} KEY_DOWN r") == "down"
    assert ti.lirc_event("0 00 KEY_UNKNOWN r") is None


def test_lirc_socket_found_by_env(tmp_path):
    path = str(tmp_path / "lircd")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    try:
        assert ti.lirc_socket({"LIRC_SOCKET_PATH": path}) == path
        assert ti.lirc_socket({"LIRC_SOCKET_PATH": str(tmp_path / "nope")}) in (None, *ti.LIRC_SOCKETS)
    finally:
        srv.close()


def test_a_socket_that_could_be_anyone_s_is_not_taken_for_lircd(tmp_path, monkeypatch):
    """Whatever sends lines on lircd's socket presses TV mode's keys. With
    $LIRC_SOCKET_PATH in a folder everyone can write to, another account
    could put its own socket there while lircd is not running."""
    import stat as st_mod
    import types
    shared = tmp_path / "shared"
    shared.mkdir()
    path = str(shared / "lircd")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    real = os.stat
    owner = {"uid": os.getuid() + 4242, "folder": 0o1777}

    def fake(p, *a, **k):
        got = real(p, *a, **k)
        if str(p) == path:
            return types.SimpleNamespace(st_mode=got.st_mode, st_uid=owner["uid"])
        if str(p) == str(shared):
            return types.SimpleNamespace(st_mode=st_mod.S_IFDIR | owner["folder"], st_uid=0)
        return got
    monkeypatch.setattr(ti.os, "stat", fake)
    try:
        # Another account's, in a folder like /tmp: no.
        assert not ti.lirc_socket_ok(path)
        assert ti.lirc_socket({"LIRC_SOCKET_PATH": path}) in (None, *ti.LIRC_SOCKETS)
        got: list[str] = []
        reader = ti.LircReader(got.append, path)
        reader.RETRY_S = 0.05
        reader.start()
        time.sleep(0.3)
        reader.halt()
        srv.settimeout(0.2)
        srv.listen(1)
        try:
            srv.accept()
            connected = True
        except OSError:
            connected = False
        assert not connected                                 # not even connected to
        # lircd's own account, in a folder only its owner writes to (/run/lirc): yes.
        owner["folder"] = 0o755
        assert ti.lirc_socket_ok(path) and ti.lirc_socket({"LIRC_SOCKET_PATH": path}) == path
        # Root's, or this user's own, wherever it is: yes.
        owner["folder"] = 0o1777
        for uid in (0, os.getuid()):
            owner["uid"] = uid
            assert ti.lirc_socket_ok(path)
        assert not ti.lirc_socket_ok(str(tmp_path / "nope"))
        assert not ti.lirc_socket_ok(str(shared))            # no socket
    finally:
        srv.close()


def test_a_line_that_never_ends_is_not_kept():
    lines, rest = ti.lirc_lines(b"", b"00f4 00 KEY_OK dev\n00f4 00 KEY_")
    assert lines == ["00f4 00 KEY_OK dev"] and rest == b"00f4 00 KEY_"
    lines, rest = ti.lirc_lines(rest, b"RED dev\n")
    assert lines == ["00f4 00 KEY_RED dev"] and rest == b""
    rest = b""
    for _ in range(64):                                      # 256 KiB and no line break
        lines, rest = ti.lirc_lines(rest, b"x" * 4096)
        assert lines == [] and len(rest) <= ti.LIRC_LINE_MAX
    lines, rest = ti.lirc_lines(rest, b"\n00f4 00 KEY_UP dev\n")
    assert [ti.lirc_event(ln) for ln in lines][-1] == "up"


def test_lirc_reader_reads_a_fake_lircd():
    d = tempfile.mkdtemp()
    path = os.path.join(d, "lircd")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen(1)
    got: list[str] = []

    def serve() -> None:
        conn, _ = srv.accept()
        conn.sendall(b"BEGIN\nSIGHUP\nEND\n"                 # a reply, never a key
                     b"0000000000f40bf0 00 KEY_DOWN devinput\n"
                     b"0000000000f40bf0 01 KEY_DOWN devinput\n"
                     b"0000000000f40bf0 00 KEY_OK devinput\n0000000000f4")
        time.sleep(0.1)
        conn.sendall(b"0bf0 00 KEY_RED devinput\n")         # a line in two pieces
        time.sleep(0.5)
        conn.close()

    threading.Thread(target=serve, daemon=True).start()
    reader = ti.LircReader(got.append, path)
    reader.start()
    try:
        assert _until(lambda: got == ["down", "ok", "red"]), got
    finally:
        reader.halt()
        srv.close()


def test_a_halted_reader_hands_on_no_key():
    """TV mode left and on again at once: the old reader, still in its read,
    says nothing of a key the new one hears too (lircd sends every client
    each key) - one press, one action."""
    d = tempfile.mkdtemp()
    path = os.path.join(d, "lircd")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen(1)
    got: list[str] = []
    conns: list[socket.socket] = []

    def serve() -> None:
        conn, _ = srv.accept()
        conns.append(conn)

    threading.Thread(target=serve, daemon=True).start()
    reader = ti.LircReader(got.append, path)
    reader.start()
    try:
        assert _until(lambda: bool(conns))
        conns[0].sendall(b"0000000000f40bf0 00 KEY_UP devinput\n")
        assert _until(lambda: got == ["up"]), got
        reader.halt()
        conns[0].sendall(b"0000000000f40bf0 00 KEY_DOWN devinput\n")
        time.sleep(0.8)
        assert got == ["up"]
    finally:
        reader.halt()
        for c in conns:
            c.close()
        srv.close()


# -- game controllers ------------------------------------------------------------------

def test_evdev_buttons_hat_and_stick():
    pad = ti.PadState()
    assert ti.evdev_event(ti.EV_KEY, 0x130, 1, pad) == ["ok"]          # A
    assert ti.evdev_event(ti.EV_KEY, 0x130, 0, pad) == []              # released
    assert ti.evdev_event(ti.EV_KEY, 0x131, 1, pad) == ["back"]        # B
    assert ti.evdev_event(ti.EV_KEY, 0x137, 1, pad) == ["tab_next"]    # right shoulder (#49)
    assert ti.evdev_event(ti.EV_KEY, 0x220, 2, pad) == ["up"]          # D-pad held repeats
    assert ti.evdev_event(ti.EV_KEY, 0x130, 2, pad) == []              # A held does not
    # The hat: once per push, again after it came back.
    assert ti.evdev_event(ti.EV_ABS, ti.ABS_HAT0Y, 1, pad) == ["down"]
    assert ti.evdev_event(ti.EV_ABS, ti.ABS_HAT0Y, 1, pad) == []
    assert ti.evdev_event(ti.EV_ABS, ti.ABS_HAT0Y, 0, pad) == []
    assert ti.evdev_event(ti.EV_ABS, ti.ABS_HAT0Y, -1, pad) == ["up"]
    assert ti.evdev_event(ti.EV_ABS, ti.ABS_HAT0X, -1, pad) == ["left"]
    # A stick with the range the kernel gave: 0..255, centre 128.
    ranges = {ti.ABS_X: (0, 255), ti.ABS_Y: (0, 255)}
    assert ti.evdev_event(ti.EV_ABS, ti.ABS_X, 250, pad, ranges) == ["right"]
    assert ti.evdev_event(ti.EV_ABS, ti.ABS_X, 240, pad, ranges) == []     # still pushed
    assert ti.evdev_event(ti.EV_ABS, ti.ABS_X, 130, pad, ranges) == []     # back
    assert ti.evdev_event(ti.EV_ABS, ti.ABS_X, 250, pad, ranges) == ["right"]
    assert ti.evdev_event(ti.EV_ABS, ti.ABS_Y, 0, pad, ranges) == ["up"]
    assert ti.evdev_event(0x02, 0, 5, pad) == []                         # EV_REL: no
    assert set(ti.EVDEV_BUTTONS.values()) <= ti.ALL


_PROC = """I: Bus=0003 Vendor=046d Product=c52b Version=0111
N: Name="Logitech USB Receiver"
H: Handlers=sysrq kbd leds event3

I: Bus=0003 Vendor=045e Product=028e Version=0110
N: Name="Microsoft X-Box 360 pad"
H: Handlers=event7 js0

"""


def test_gamepads_found_in_proc():
    assert ti.parse_input_devices(_PROC) == [("Microsoft X-Box 360 pad", "/dev/input/event7")]
    assert ti.parse_input_devices(_PROC, "/tmp/x") == [("Microsoft X-Box 360 pad", "/tmp/x/event7")]
    assert ti.parse_input_devices("") == []


def test_only_the_kernel_s_own_handler_names_are_a_pad():
    """A device names itself in /proc/bus/input/devices: nothing it writes
    there is taken for a handler, or leads out of /dev/input."""
    for handlers in ("js0 event/../../../tmp/x", "js0 event7/../../x", "js0 eventx",
                     "jsfoo event7", "js../x event7", "event7", "js0"):
        text = f'N: Name="Pad"\nH: Handlers={handlers}\n\n'
        assert ti.parse_input_devices(text) == [], handlers
    odd = 'N: Name="Pad"\nH: Handlers=js12 event/../x event31\n\n'
    assert ti.parse_input_devices(odd) == [("Pad", "/dev/input/event31")]


def test_evdev_reader_reads_a_fake_pad(tmp_path):
    proc = tmp_path / "devices"
    proc.write_text(_PROC)
    fifo = tmp_path / "event7"
    os.mkfifo(fifo)
    got: list[str] = []
    reader = ti.EvdevReader(got.append, str(proc), str(tmp_path))
    reader.start()
    try:
        assert _until(lambda: bool(reader._fds))
        ev = struct.Struct("llHHi")
        fd = os.open(fifo, os.O_WRONLY)
        os.write(fd, ev.pack(0, 0, ti.EV_KEY, 0x221, 1) + ev.pack(0, 0, ti.EV_KEY, 0x221, 0)
                 + ev.pack(0, 0, 0, 0, 0)
                 + ev.pack(0, 0, ti.EV_KEY, 0x130, 1) + ev.pack(0, 0, ti.EV_ABS, ti.ABS_HAT0X, 1)
                 + ev.pack(0, 0, ti.EV_ABS, ti.ABS_HAT0X, 0))
        assert _until(lambda: got == ["down", "ok", "right"]), got
        time.sleep(ti.REPEAT_DELAY_S + 0.15)
        assert got == ["down", "ok", "right"], got          # each let go: no repeat
        # Held (#59): the hat down repeats until it comes back; a pad's own
        # value-2 repeat of a direction is not sent on top of it.
        os.write(fd, ev.pack(0, 0, ti.EV_ABS, ti.ABS_HAT0Y, 1)
                 + ev.pack(0, 0, ti.EV_KEY, 0x220, 2))
        assert _until(lambda: got.count("down") >= 4, secs=3.0), got
        assert "up" not in got
        os.write(fd, ev.pack(0, 0, ti.EV_ABS, ti.ABS_HAT0Y, 0))
        time.sleep(0.1)
        held = len(got)
        time.sleep(ti.REPEAT_DELAY_S + 0.2)
        assert len(got) == held, got                         # let go: it stops
        os.close(fd)
    finally:
        reader.halt()


def test_a_held_direction_repeats_and_quickens():
    """#59: a pad sends a held button and a stick's push once; the Repeater
    repeats a direction as a keyboard's held arrow does - after a short
    wait, quicker the longer it is held, never a burst after a late
    wake-up - and nothing else."""
    rep = ti.Repeater()
    rep.press("dpad", "down", 10.0)
    assert abs(rep.wait(10.0) - ti.REPEAT_DELAY_S) < 1e-9
    assert rep.due(10.0 + ti.REPEAT_DELAY_S - 0.01) == []
    assert rep.due(10.0 + ti.REPEAT_DELAY_S) == ["down"]
    first = rep.wait(10.0 + ti.REPEAT_DELAY_S)
    assert abs(first - ti.REPEAT_SLOW_S) < 1e-9
    assert ti.Repeater.step(ti.REPEAT_DELAY_S + ti.REPEAT_RAMP_S + 5) == ti.REPEAT_FAST_S
    assert ti.REPEAT_FAST_S < ti.Repeater.step(ti.REPEAT_DELAY_S + 0.5) < ti.REPEAT_SLOW_S
    # A wake-up a whole second late: one repeat, the next from now.
    late = 10.0 + ti.REPEAT_DELAY_S + 1.0
    assert rep.due(late) == ["down"] and rep.wait(late) > 0
    rep.release("dpad")
    assert rep.due(100.0) == [] and rep.wait(100.0) is None
    # Another action from the same key ends the one before; a button never repeats.
    rep.press("stick", "left", 0.0)
    rep.press("stick", "right", 0.1)
    assert rep.due(1.0) == ["right"]
    for action in ("ok", "back", "tab_next", "tab_prev", "ch_up", "red"):
        r = ti.Repeater()
        r.press("b", action, 0.0)
        assert r.due(9.0) == [] and r.wait(9.0) is None, action
    assert ti.PAD_REPEATS <= ti.REPEATABLE


def test_sdl_buttons_and_axes():
    assert ti.sdl_button(0) == "ok"
    assert ti.sdl_button(1) == "back"
    assert ti.sdl_button(11) == "up" and ti.sdl_button(14) == "right"
    assert ti.sdl_button(10) == "tab_next" and ti.sdl_button(9) == "tab_prev"   # #49
    assert ti.sdl_button(99) is None
    pad = ti.PadState()
    assert ti.sdl_axis(ti.SDL_AXIS_LEFTY, 32000, pad) == ["down"]
    assert ti.sdl_axis(ti.SDL_AXIS_LEFTY, 30000, pad) == []
    assert ti.sdl_axis(ti.SDL_AXIS_LEFTY, 0, pad) == []
    assert ti.sdl_axis(ti.SDL_AXIS_LEFTX, -32768, pad) == ["left"]
    assert ti.sdl_axis(ti.SDL_TRIGGER_RIGHT, 32767, pad) == ["fast_forward"]
    assert ti.sdl_axis(3, 32767, pad) == []                              # right stick: nothing
    assert set(ti.SDL_BUTTONS.values()) <= ti.ALL


class _Dev(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("timestamp", ctypes.c_uint32),
                ("which", ctypes.c_int32)]


class _Btn(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("timestamp", ctypes.c_uint32),
                ("which", ctypes.c_int32), ("button", ctypes.c_uint8)]


class _Axis(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("timestamp", ctypes.c_uint32),
                ("which", ctypes.c_int32), ("axis", ctypes.c_uint8),
                ("p1", ctypes.c_uint8), ("p2", ctypes.c_uint8), ("p3", ctypes.c_uint8),
                ("value", ctypes.c_int16)]


class _Event(ctypes.Union):
    _fields_ = [("type", ctypes.c_uint32), ("cdevice", _Dev), ("cbutton", _Btn),
                ("caxis", _Axis)]


class FakeSdl:
    """Just enough of pysdl2 for SdlReader: a queue of events."""
    SDL_INIT_GAMECONTROLLER = 0x2000
    SDL_CONTROLLERAXISMOTION, SDL_CONTROLLERBUTTONDOWN = 0x650, 0x651
    SDL_CONTROLLERBUTTONUP = 0x652
    SDL_CONTROLLERDEVICEADDED, SDL_CONTROLLERDEVICEREMOVED = 0x653, 0x654
    SDL_Event = _Event

    def __init__(self, events) -> None:
        self.events = list(events)
        self.closed = self.quit = False

    def SDL_SetHint(self, *_a):  # noqa: N802 - SDL's names
        return True

    def SDL_Init(self, _flags):  # noqa: N802
        return 0

    def SDL_GetError(self):  # noqa: N802
        return b""

    def SDL_WaitEventTimeout(self, ref, _ms):  # noqa: N802
        if not self.events:
            time.sleep(0.01)
            return 0
        kind, fields = self.events.pop(0)
        ev = ref._obj
        ctypes.memset(ctypes.addressof(ev), 0, ctypes.sizeof(ev))
        part = getattr(ev, kind)
        for k, v in fields.items():
            setattr(part, k, v)
        return 1

    def SDL_GameControllerOpen(self, _which):  # noqa: N802
        return 1

    def SDL_GameControllerGetJoystick(self, c):  # noqa: N802
        return c

    def SDL_JoystickInstanceID(self, _j):  # noqa: N802
        return 0

    def SDL_GameControllerName(self, _c):  # noqa: N802
        return b"Fake pad"

    def SDL_GameControllerClose(self, _c):  # noqa: N802
        self.closed = True

    def SDL_QuitSubSystem(self, _flags):  # noqa: N802
        self.quit = True


def test_sdl_reader_with_a_fake_sdl():
    s = FakeSdl
    sdl = FakeSdl([
        ("cdevice", {"type": s.SDL_CONTROLLERDEVICEADDED, "which": 0}),
        ("cbutton", {"type": s.SDL_CONTROLLERBUTTONDOWN, "which": 0, "button": 12}),
        ("cbutton", {"type": s.SDL_CONTROLLERBUTTONUP, "which": 0, "button": 12}),
        ("caxis", {"type": s.SDL_CONTROLLERAXISMOTION, "which": 0, "axis": 0, "value": 32000}),
        ("caxis", {"type": s.SDL_CONTROLLERAXISMOTION, "which": 0, "axis": 0, "value": 31000}),
        ("caxis", {"type": s.SDL_CONTROLLERAXISMOTION, "which": 0, "axis": 0, "value": 0}),
        ("cbutton", {"type": s.SDL_CONTROLLERBUTTONDOWN, "which": 0, "button": 1}),
    ])
    got: list[str] = []
    reader = ti.SdlReader(got.append, sdl)
    reader.start()
    try:
        assert _until(lambda: got == ["down", "right", "back"]), got
        time.sleep(ti.REPEAT_DELAY_S + 0.15)
        assert got == ["down", "right", "back"], got        # each let go: no repeat
    finally:
        reader.halt()
        reader.join(2)
    assert sdl.closed and sdl.quit


def test_sdl_a_held_d_pad_and_stick_repeat_until_let_go():
    """#59: a held D-pad button and a pushed stick go on through a list; let
    go, they stop. Each repeat is said to be one (InputHub.repeat), so over
    the picture it changes the channel once (ui/mw_tv.py)."""
    s = FakeSdl
    sdl = FakeSdl([
        ("cdevice", {"type": s.SDL_CONTROLLERDEVICEADDED, "which": 0}),
        ("cbutton", {"type": s.SDL_CONTROLLERBUTTONDOWN, "which": 0, "button": 12}),
    ])
    got: list[tuple[str, bool]] = []
    reader = ti.SdlReader(lambda a: got.append((a, reader.repeat)), sdl)
    reader.start()
    try:
        assert _until(lambda: len(got) >= 4, secs=3.0), got
        assert got[0] == ("down", False) and all(g == ("down", True) for g in got[1:])
        sdl.events.append(("cbutton", {"type": s.SDL_CONTROLLERBUTTONUP, "which": 0, "button": 12}))
        time.sleep(0.15)
        held = len(got)
        time.sleep(ti.REPEAT_DELAY_S + 0.2)
        assert len(got) == held, got
        got.clear()
        sdl.events.append(("caxis", {"type": s.SDL_CONTROLLERAXISMOTION, "which": 0,
                                     "axis": 1, "value": -32000}))
        assert _until(lambda: len(got) >= 3, secs=3.0), got
        assert {a for a, _r in got} == {"up"}
        sdl.events.append(("caxis", {"type": s.SDL_CONTROLLERAXISMOTION, "which": 0,
                                     "axis": 1, "value": -1000}))
        time.sleep(0.15)
        held = len(got)
        time.sleep(ti.REPEAT_DELAY_S + 0.2)
        assert len(got) == held, got
        # The shoulders act once however long they are held (#58).
        got.clear()
        sdl.events.append(("cbutton", {"type": s.SDL_CONTROLLERBUTTONDOWN, "which": 0, "button": 10}))
        time.sleep(ti.REPEAT_DELAY_S + 0.4)
        assert got == [("tab_next", False)], got
    finally:
        reader.halt()
        reader.join(2)


def test_the_hub_says_whether_an_action_is_a_repeat():
    hub = ti.InputHub(lambda _a: None)
    reader = ti._Reader(lambda _a: None, "t")
    seen: list[tuple[str, bool]] = []
    hub._emit = lambda a: seen.append((a, hub.repeat))
    took = hub._from(reader)
    took("down")
    reader.repeat = True
    took("down")
    assert seen == [("down", False), ("down", True)]


def test_hub_quiet_without_anything(tmp_path, monkeypatch):
    monkeypatch.setattr(ti, "lirc_socket", lambda env=None: None)
    monkeypatch.setattr(ti, "sdl_module", lambda: None)
    hub = ti.InputHub(lambda _a: None, str(tmp_path / "no-proc"))
    assert hub.start() == []
    hub.stop()
    assert ti.digit("digit_7") == 7 and ti.digit("ok") is None


# -- focus moves ---------------------------------------------------------------------

def test_nearest_element_each_way():
    # Two rows of three tiles, a tab bar above.
    tabs = [(0.0, 0.0, 100.0, 40.0), (120.0, 0.0, 100.0, 40.0)]
    row1 = [(0.0, 100.0, 200.0, 100.0), (220.0, 100.0, 200.0, 100.0), (440.0, 100.0, 200.0, 100.0)]
    row2 = [(0.0, 260.0, 200.0, 100.0), (220.0, 260.0, 200.0, 100.0), (440.0, 260.0, 200.0, 100.0)]
    cands = tabs + row1 + row2
    assert tv_nav.pick(row1[0], cands, "right") == cands.index(row1[1])
    assert tv_nav.pick(row1[1], cands, "left") == cands.index(row1[0])
    assert tv_nav.pick(row1[1], cands, "down") == cands.index(row2[1])
    assert tv_nav.pick(row2[2], cands, "up") == cands.index(row1[2])
    assert tv_nav.pick(row1[0], cands, "up") == cands.index(tabs[0])
    assert tv_nav.pick(row1[2], cands, "right") is None
    assert tv_nav.pick(row2[0], cands, "down") is None
    # The row first: a far tile in the row beats a near one below it.
    assert tv_nav.pick(row1[0], [row1[2], (210.0, 210.0, 50.0, 50.0)], "right") == 0


def test_grid_steps_and_edges():
    # 10 cells, 4 to a row: 0-3, 4-7, 8-9.
    assert tv_nav.grid_step(0, 10, 4, "right") == 1
    assert tv_nav.grid_step(3, 10, 4, "right") is None
    assert tv_nav.grid_step(4, 10, 4, "left") is None
    assert tv_nav.grid_step(5, 10, 4, "up") == 1
    assert tv_nav.grid_step(1, 10, 4, "up") is None
    assert tv_nav.grid_step(6, 10, 4, "down") == 9       # into the short last row
    assert tv_nav.grid_step(9, 10, 4, "down") is None
    assert tv_nav.grid_step(9, 10, 4, "right") is None
    assert tv_nav.grid_step(0, 0, 4, "down") is None


def test_a_pad_reaches_favorite_and_search_without_a_keyboard():
    """#44: a pad has no red or yellow key - the stick clicks are them, on
    SDL and evdev alike, and the triggers wind on both."""
    from dopeiptv.core import tv_input as ti
    assert ti.sdl_button(7) == "red" and ti.sdl_button(8) == "yellow"
    assert ti.EVDEV_BUTTONS[0x13d] == "red" and ti.EVDEV_BUTTONS[0x13e] == "yellow"
    colours = {"red", "green", "yellow", "blue"}
    sdl = set(ti.SDL_BUTTONS.values()) | {"fast_forward", "rewind"}
    for name, got in (("sdl", sdl), ("evdev", set(ti.EVDEV_BUTTONS.values()))):
        # Green is the guide, blue the options: every colour has a button.
        reach = got | ({"green"} if "guide" in got else set()) | ({"blue"} if "menu" in got else set())
        assert colours <= reach, name
        assert {"rewind", "fast_forward"} <= got, name
    pad = ti.PadState()
    assert ti.sdl_axis(ti.SDL_TRIGGER_LEFT, 32767, pad) == ["rewind"]


def test_a_pads_family_by_sdl_or_by_its_name():
    """#44: which pad's buttons TV mode names - SDL's own word first, else
    the name; one that tells neither laid out as an Xbox pad (Steam Input's
    pads are)."""
    from dopeiptv.core import tv_input as ti
    assert ti.pad_family("whatever", 4) == ti.PLAYSTATION
    assert ti.pad_family("Xbox pad", 5) == ti.NINTENDO        # SDL's word wins
    assert ti.pad_family("Sony Interactive Entertainment DualSense Wireless Controller") == ti.PLAYSTATION
    assert ti.pad_family("Wireless Controller") == ti.PLAYSTATION   # a DualShock 4's name
    assert ti.pad_family("Nintendo Switch Pro Controller") == ti.NINTENDO
    assert ti.pad_family("Microsoft X-Box 360 pad") == ti.XBOX
    assert ti.pad_family("Steam Virtual Gamepad") == ti.XBOX
    assert ti.pad_family("", "nonsense") == ti.XBOX
    for fam in ti.PADS:
        labels = ti.pad_labels(fam)
        assert set(labels) == {"red", "green", "yellow", "blue", "tab_prev", "tab_next"}
        assert all(labels.values())
    assert ti.pad_labels("") == {} and ti.pad_labels("keyboard") == {}
    assert ti.pad_labels(ti.PLAYSTATION)["red"] == "L3"


def test_the_hub_says_which_pad_an_action_came_from(monkeypatch):
    from dopeiptv.core import tv_input as ti

    class Sony(FakeSdl):
        def SDL_GameControllerGetType(self, _c):  # noqa: N802 - SDL's name
            return 7                                    # a PS5 pad

    s = Sony
    sdl = Sony([
        ("cdevice", {"type": s.SDL_CONTROLLERDEVICEADDED, "which": 0}),
        ("cbutton", {"type": s.SDL_CONTROLLERBUTTONDOWN, "which": 0, "button": 7}),
    ])
    monkeypatch.setattr(ti, "lirc_socket", lambda env=None: None)
    monkeypatch.setattr(ti, "sdl_module", lambda: sdl)
    got: list[tuple[str, str]] = []
    hub: ti.InputHub

    def emit(action):
        got.append((action, hub.last))

    hub = ti.InputHub(emit, "/nonexistent")
    assert hub.last == ""
    assert hub.start() == ["tv-sdl"]
    try:
        assert _until(lambda: got == [("red", ti.PLAYSTATION)]), got
    finally:
        hub.stop()


def test_a_pads_shoulders_are_the_tabs_and_the_channel_over_the_picture():
    """#49: LB/RB are a pad's own actions - the tabs on the page, channel
    down and up over the picture; a remote's Ch+/- and Page Up/Down stay
    the channel's, and the triggers wind as before."""
    from dopeiptv.core import tv_input as ti
    assert ti.EVDEV_BUTTONS[0x136] == "tab_prev" and ti.EVDEV_BUTTONS[0x137] == "tab_next"
    assert ti.SDL_BUTTONS[9] == "tab_prev" and ti.SDL_BUTTONS[10] == "tab_next"
    assert {"tab_prev", "tab_next"} <= ti.ALL and {"tab_prev", "tab_next"} <= ti.REPEATABLE
    assert ti.OVER_PICTURE == {"tab_prev": "ch_down", "tab_next": "ch_up"}
    assert ti.lirc_action("KEY_CHANNELUP") == "ch_up" and ti.lirc_action("KEY_PAGEDOWN") == "ch_down"
    assert ti.EVDEV_BUTTONS[0x138] == "rewind" and ti.EVDEV_BUTTONS[0x139] == "fast_forward"
    assert ti.remote_action("tab_next") == "tab_next"
    assert ti.pad_labels(ti.XBOX)["tab_prev"] == "LB" and ti.pad_labels(ti.PLAYSTATION)["tab_next"] == "R1"
