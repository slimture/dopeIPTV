"""dopeplayer from Python, through include/dopeplayer.h. Requires only ctypes.

    player = Player()
    player.open("http://...")
    while player.wait_frame(): ...      # in a thread of its own: tell the window
    painter.draw(player, fbo, w, h)     # in the window's thread, with OpenGL current
"""
import ctypes as c
import ctypes.util
import os
import sys
import time

API = 1

GET_PROC = c.CFUNCTYPE(c.c_void_p, c.c_void_p, c.c_char_p)


class State(c.Structure):
    """See dope_state. Times below zero are unknown."""
    _fields_ = [
        ("position", c.c_double), ("duration", c.c_double),
        ("open", c.c_int32), ("paused", c.c_int32), ("can_seek", c.c_int32), ("ended", c.c_int32),
        ("first_frame_ms", c.c_int32),
        ("shown", c.c_uint64), ("dropped", c.c_uint64), ("damaged", c.c_uint64),
        ("stalls", c.c_uint64), ("reconnects", c.c_uint64),
    ]


AUDIO, TEXT, SECOND_TEXT, AUTO, OFF = 1, 2, 3, -1, -2
TAGS = ("title", "artist", "album", "album-artist", "composer", "genre", "date", "track", "disc", "comment", "lyrics", "station")


class Track(c.Structure):
    """See dope_track. The texts are bytes in UTF-8."""
    _fields_ = [
        ("id", c.c_int64), ("kind", c.c_int32), ("selected", c.c_int32), ("is_default", c.c_int32),
        ("forced", c.c_int32), ("hearing_impaired", c.c_int32), ("described", c.c_int32), ("second", c.c_int32),
        ("codec", c.c_char * 20), ("language", c.c_char * 20), ("name", c.c_char * 128),
    ]


class Chapter(c.Structure):
    """See dope_chapter. The end is below zero when unknown."""
    _fields_ = [("start", c.c_double), ("end", c.c_double), ("title", c.c_char * 240)]


class Media(c.Structure):
    """See dope_media. Zero is unknown."""
    _fields_ = [(name, c.c_int32) for name in (
        "has_video", "has_audio", "waiting", "failed", "width", "height", "aspect_w", "aspect_h",
        "rate_num", "rate_den", "interlaced", "channels", "sample_rate", "hdr")] + [
        ("buffered", c.c_double), ("video_codec", c.c_char * 20)]


class Output(c.Structure):
    """See dope_output. The texts are bytes in UTF-8."""
    _fields_ = [("channels", c.c_int32), ("is_default", c.c_int32), ("id", c.c_char * 256), ("name", c.c_char * 128)]


class Info(c.Structure):
    """See dope_info. av_sync is NaN when unknown, and zero is unknown for the others.
    Then comes the latest picture, and last how the stream is encrypted, see dopeplayer.h."""
    _fields_ = [
        ("av_sync", c.c_double), ("video_bitrate", c.c_int64), ("net_speed", c.c_int64),
        ("container", c.c_char * 20), ("reserved", c.c_int32),
        *[(name, c.c_int32) for name in ("depth", "sampling", "matrix", "primaries", "transfer", "range", "dolby_vision", "atmos",
                                            "protection", "license", "license_code", "reserved2")],
        ("protection_level", c.c_char * 8),
    ]


# protection in Info is bits, and license is one of the others.
SYSTEM_CLEARKEY, SYSTEM_WIDEVINE, SYSTEM_PLAYREADY, SYSTEM_FAIRPLAY, SYSTEM_UNKNOWN, SYSTEM_COMMON = (1 << n for n in range(6))
LICENSE_NONE, LICENSE_GRANTED, LICENSE_UNREADABLE, LICENSE_REFUSED, LICENSE_SILENT, LICENSE_WRONG, LICENSE_MISSING, LICENSE_UNSUPPORTED, LICENSE_FORBIDDEN = range(9)


class Load(c.Structure):
    """See dope_load. load is 0 when unknown, and strain is a DOPE_STRAIN."""
    _fields_ = [("load", c.c_double), ("picture_ms", c.c_double), ("interval_ms", c.c_double), ("skipped", c.c_uint64)] + [
        (name, c.c_int32) for name in ("skipped_lately", "strain", "cores", "on_card")] + [
        ("coarse", c.c_uint64), ("coarse_lately", c.c_int32), ("reserved", c.c_int32)]


class Try(c.Structure):
    """See dope_try. state is a TRY_, and the texts are bytes in UTF-8."""
    _fields_ = [("state", c.c_int32), ("compared", c.c_int32)] + [
        (name, c.c_double) for name in ("card_ms", "software_ms", "interval_ms")] + [
        ("card", c.c_char * 128), ("driver", c.c_char * 128), ("why", c.c_char * 256)]


TRY_NONE, TRY_WORKING, TRY_GOOD, TRY_SLOW, TRY_WRONG, TRY_UNSUPPORTED, TRY_NO_CARD, TRY_NOT_NOW, TRY_NO_ANSWER = range(9)


class Recording(c.Structure):
    """See dope_recording. state: 0 none, 1 waiting, 2 recording, 3 finished, 4 error. started is below
    zero when it cannot be known, and reason is a DOPE_REASON."""
    _fields_ = [("state", c.c_int32), ("omitted", c.c_int32), ("seconds", c.c_double)] + [
        (name, c.c_int64) for name in ("bytes", "reconnects", "joined", "skipped", "dropped")] + [
        ("started", c.c_double), ("missing", c.c_int64), ("reason", c.c_int32), ("reserved", c.c_int32)]


class Contents(c.Structure):
    """See dope_contents."""
    _fields_ = [("seconds", c.c_double), ("count", c.c_int32), ("reserved", c.c_int32),
                ("container", c.c_char * 20), ("error", c.c_char * 236),
                ("reason", c.c_int32), ("reserved2", c.c_int32)]


class Content(c.Structure):
    """See dope_content. Zero and empty are unknown."""
    _fields_ = [(name, c.c_int32) for name in (
        "kind", "is_default", "forced", "hearing_impaired", "described", "width", "height", "aspect_w", "aspect_h",
        "turn", "hdr", "sample_rate", "channels", "text_number")] + [
        ("rate", c.c_double), ("codec", c.c_char * 20), ("format", c.c_char * 40), ("language", c.c_char * 20),
        ("name", c.c_char * 128), ("layer", c.c_int32), ("audio_number", c.c_int32),
        ("atmos", c.c_int32), ("reserved", c.c_int32)]


class ShowNumbers(c.Structure):
    """See dope_show_numbers."""
    _fields_ = [("shown", c.c_uint64), ("drawn", c.c_uint64)] + [
        (name, c.c_double) for name in ("waiting_ms", "longest_ms", "late_ms", "lock_ms", "draw_ms", "swap_ms", "upload_ms")] + [
        ("running", c.c_int32), ("reserved", c.c_int32)]


WRITE = c.CFUNCTYPE(c.c_int32, c.c_void_p, c.c_char_p, c.c_void_p, c.c_size_t)
READ = c.CFUNCTYPE(c.c_int64, c.c_void_p, c.c_void_p, c.c_size_t)


class Job(c.Structure):
    """See dope_job."""
    _fields_ = [
        ("addresses", c.POINTER(c.c_char_p)), ("count", c.c_int32), ("start", c.c_double), ("read", READ),
        ("path", c.c_char_p), ("write", WRITE), ("user", c.c_void_p),
    ]


NAMES = {"win32": "dopeplayer.dll", "darwin": "libdopeplayer.dylib"}


def _load():
    path = os.environ.get("DOPEPLAYER_LIB") or ctypes.util.find_library("dopeplayer") or NAMES.get(sys.platform, "libdopeplayer.so")
    lib = c.CDLL(path)
    player, gl, show, text = c.c_void_p, c.c_void_p, c.c_void_p, c.c_char_p
    for name, result, *arguments in [
        ("dope_api", c.c_int32),
        ("dope_new", player, text),
        ("dope_free", None, player),
        ("dope_set", c.c_int32, player, text, text),
        ("dope_open", c.c_int32, player, text),
        ("dope_stop", None, player),
        ("dope_pause", None, player, c.c_int32),
        ("dope_seek", c.c_int32, player, c.c_double),
        ("dope_step", c.c_int32, player, c.c_int32),
        ("dope_repeat", c.c_int32, player, c.c_double, c.c_double),
        ("dope_chapters", c.c_int32, player, c.POINTER(Chapter), c.c_int32),
        ("dope_still", c.c_void_p, player, c.c_int32, c.POINTER(c.c_size_t)),
        ("dope_still_free", None, c.c_void_p, c.c_size_t),
        ("dope_get_window", c.c_int32, player, c.POINTER(c.c_double), c.POINTER(c.c_double)),
        ("dope_get_buffer", c.c_int32, player, c.POINTER(c.c_double), c.POINTER(c.c_double)),
        ("dope_record", c.c_int32, player, text),
        ("dope_record_open", c.c_int32, player, text, text),
        ("dope_record_from", c.c_int32, player, text, c.c_double),
        ("dope_record_job", c.c_int32, player, c.POINTER(Job), c.c_size_t),
        ("dope_look", c.c_int32, player, text, c.POINTER(Contents), c.c_size_t, c.POINTER(Content), c.c_size_t, c.c_int32),
        ("dope_picture", c.c_void_p, player, text, c.c_double, c.c_int32, c.POINTER(c.c_size_t)),
        ("dope_recorded", c.c_int64, player),
        ("dope_get_recording", None, player, c.POINTER(Recording), c.c_size_t),
        ("dope_record_error", c.c_size_t, player, text, c.c_size_t),
        ("dope_volume", None, player, c.c_double),
        ("dope_tag", c.c_size_t, player, text, text, c.c_size_t),
        ("dope_cover", c.c_void_p, player, c.POINTER(c.c_size_t)),
        ("dope_scope", c.c_int32, player, c.POINTER(c.c_float), c.c_int32, c.POINTER(c.c_float), c.c_int32),
        ("dope_next", c.c_int32, player, text),
        ("dope_passed", c.c_int64, player),
        ("dope_wait_frame", c.c_int32, player, c.c_int32),
        ("dope_tracks", c.c_int32, player, c.POINTER(Track), c.c_int32),
        ("dope_track_atmos", c.c_int32, player, c.c_int64),
        ("dope_outputs", c.c_int32, c.POINTER(Output), c.c_int32),
        ("dope_choose", c.c_int32, player, c.c_int32, c.c_int64),
        ("dope_add_text", c.c_int64, player, text, text, text),
        ("dope_overlay", c.c_int32, player, *[c.c_int32] * 6, c.c_void_p),
        ("dope_get_state", None, player, c.POINTER(State)),
        ("dope_get_media", None, player, c.POINTER(Media)),
        ("dope_get_info", None, player, c.POINTER(Info), c.c_size_t),
        ("dope_get_load", None, player, c.POINTER(Load), c.c_size_t),
        ("dope_try_card", c.c_int32, player),
        ("dope_get_try", None, player, c.POINTER(Try), c.c_size_t),
        ("dope_error", c.c_size_t, player, text, c.c_size_t),
        ("dope_reason", c.c_int32, player),
        ("dope_fault", c.c_int32, player),
        ("dope_get_memory", c.c_size_t, player, text, c.c_size_t),
        ("dope_fairplay_link", c.c_size_t, player, text, c.c_size_t),
        ("dope_event", c.c_uint64, player, c.c_uint64, text, c.c_size_t),
        ("dope_gl_new", gl, GET_PROC, c.c_void_p, text, c.c_size_t),
        ("dope_gl_draw", None, gl, player, c.c_uint32, c.c_int32, c.c_int32, c.c_int32),
        ("dope_swapped", None, player),
        ("dope_gl_hdr", None, gl, c.c_int32),
        ("dope_gl_free", None, gl),
        *{
            "darwin": [("dope_show_mac", show, c.c_void_p, text, c.c_size_t), ("dope_show_metal", show, c.c_void_p, text, c.c_size_t)],
            "win32": [("dope_show_windows", show, c.c_void_p, text, c.c_size_t)],
            "linux": [("dope_show_x11", show, text, c.c_uint64, text, c.c_size_t), ("dope_show_wayland", show, c.c_void_p, c.c_void_p, text, c.c_size_t)],
        }.get(sys.platform, []),
        ("dope_show_window", c.c_int32, show, c.c_uint64, c.c_int32),
        ("dope_show_player", None, show, player),
        ("dope_show_size", None, show, c.c_uint32, c.c_int32, c.c_int32, c.c_int32),
        ("dope_show_redraw", None, show),
        ("dope_show_hdr", None, show, c.c_int32),
        ("dope_show_black", None, show, c.c_int32),
        ("dope_show_pause", c.c_int32, show, c.c_int32),
        ("dope_show_resume", None, show),
        ("dope_show_get", None, show, c.POINTER(ShowNumbers), c.c_size_t),
        ("dope_show_free", None, show),
        ("dope_show_lock", c.c_int32, c.c_int32),
        ("dope_show_unlock", None),
    ]:
        function = getattr(lib, name)
        function.restype, function.argtypes = result, arguments
    if lib.dope_api() != API:
        raise OSError(f"dopeplayer has interface {lib.dope_api()}, but {API} is needed")
    return lib


_lib = _load()


_swedish = False


def _say(english, swedish):
    """This file's own errors, in the language that "message-language" has chosen."""
    return swedish if _swedish else english


def _broken(text, reason):
    error = OSError(text)
    error.reason = reason
    return error


def outputs():
    """The audio outputs on the computer. Select with player.set("audio-output", id.decode())."""
    found = (Output * 100)()
    return found[:min(_lib.dope_outputs(found, len(found)), len(found))]


class Player:
    def __init__(self, device=None):
        self._p = _lib.dope_new(device.encode() if device else None)
        self._job = self._broken = None

    def close(self):
        """No other thread may use the player any longer. Make sure that the thread
        waiting for pictures has ended first."""
        p, self._p = self._p, None
        _lib.dope_free(p)

    def set(self, name, value):
        if _lib.dope_set(self._p, name.encode(), str(value).encode()):
            raise ValueError(name)
        if name == "message-language":
            global _swedish
            _swedish = value == "sv"

    def open(self, address, audio=None, audio_headers=None):
        """Changes channel if something is already playing. Errors that come later appear in error.

        audio is a separate address for the audio, with the same times as the video, and audio_headers
        are headers that are sent only there."""
        if audio is not None:
            self.set("audio-address", audio)
            for name, value in (audio_headers or {}).items():
                self.set("audio-header:" + name, value)
        if _lib.dope_open(self._p, address.encode()):
            raise OSError(self.error)

    def next(self, address):
        """What to play when this one ends. Music continues without a gap. None removes it."""
        if _lib.dope_next(self._p, None if address is None else address.encode()):
            raise ValueError(_say("it can't be played next", "det går inte att spela sedan"))

    @property
    def passed(self):
        """How many times it has moved on to the next one by itself since open."""
        return _lib.dope_passed(self._p)

    def stop(self):
        _lib.dope_stop(self._p)

    def pause(self, paused=True):
        _lib.dope_pause(self._p, paused)

    def seek(self, seconds):
        return _lib.dope_seek(self._p, seconds) == 0

    def step(self, forward=True):
        """Pauses and shows the next picture, or the previous one."""
        return _lib.dope_step(self._p, forward) == 0

    def repeat(self, start=None, end=None):
        """Over and over between two times. Without start it stops repeating, without end the end of the file applies."""
        return _lib.dope_repeat(self._p, -1 if start is None else start, -1 if end is None else end) == 0

    @property
    def chapters(self):
        count = _lib.dope_chapters(self._p, None, 0)
        chapters = (Chapter * count)()
        return chapters[:min(_lib.dope_chapters(self._p, chapters, count), count)]

    def still(self, text=True):
        """The picture being shown as PNG in bytes, or None."""
        size = c.c_size_t()
        png = _lib.dope_still(self._p, text, c.byref(size))
        try:
            return c.string_at(png, size.value) if png else None
        finally:
            _lib.dope_still_free(png, size)

    @property
    def window(self):
        """From and to which time a live stream can be seeked, or None."""
        start, end = c.c_double(), c.c_double()
        found = _lib.dope_get_window(self._p, c.byref(start), c.byref(end))
        return (start.value, end.value) if found else None

    @property
    def buffer(self):
        """The earliest and latest time that is already fetched, or None."""
        start, end = c.c_double(), c.c_double()
        found = _lib.dope_get_buffer(self._p, c.byref(start), c.byref(end))
        return (start.value, end.value) if found else None

    def record(self, path, address=None, start=None):
        """Records what is playing, from the same connection, or address with one of its own.

        If path ends in .mp4 or .mkv it becomes such a file, otherwise MPEG-TS. start is
        a time in window, when timeshift is on. None stops. False if it failed:
        see record_error."""
        if path is None:
            return _lib.dope_record(self._p, None) == 0
        path = os.fsencode(path)
        if address is not None:
            return _lib.dope_record_open(self._p, address.encode(), path) == 0
        if start is not None:
            return _lib.dope_record_from(self._p, path, start) == 0
        return _lib.dope_record(self._p, path) == 0

    def look(self, address):
        """What a file or address contains: (Contents, [Content, ...]). Does not disturb what is playing."""
        contents, tracks = Contents(), (Content * 200)()
        if _lib.dope_look(self._p, os.fsencode(address), c.byref(contents), c.sizeof(contents), tracks, c.sizeof(Content), len(tracks)):
            raise _broken(contents.error.decode(errors="replace"), contents.reason)
        return contents, tracks[:min(contents.count, len(tracks))]

    def picture(self, address, seconds=0, width=0):
        """A picture from a file or address as PNG in bytes, at most this wide, or None."""
        size = c.c_size_t()
        png = _lib.dope_picture(self._p, os.fsencode(address), seconds, width, c.byref(size))
        try:
            return c.string_at(png, size.value) if png else None
        finally:
            _lib.dope_still_free(png, size)

    def convert(self, source, to, start=0):
        """Like record, with more to choose from. See dope_record_job and "record-format" and others.

        source is an address, a list of addresses that become a single film, a function that
        gets a size and returns bytes (empty is the end), or None for what is playing. to is
        a file, or a function that gets (name, bytes) from a thread of its own. The name is None
        except in HLS, and there None instead of bytes means that the file should be removed. If it
        returns False it stops. An exception in either of them also stops it, and is raised by
        converted."""
        self._broken = None
        job = Job(start=start)
        if callable(source):
            def read(_, out, size):
                try:
                    data = source(size)
                    c.memmove(out, data, min(len(data), size))
                    return len(data) if len(data) <= size else -1
                except BaseException as error:
                    self._broken = error
                    return -1
            job.read = READ(read)
        elif source is not None:
            all = [source] if isinstance(source, (str, os.PathLike)) else source
            job.addresses, job.count = (c.c_char_p * len(all))(*[os.fsencode(a) for a in all]), len(all)
        if callable(to):
            def write(_, name, data, size):
                try:
                    return to(name and name.decode(), c.string_at(data, size) if data else None) is False
                except BaseException as error:
                    self._broken = error
                    return 1
            job.write = WRITE(write)
        else:
            job.path = os.fsencode(to)
        if _lib.dope_record_job(self._p, c.byref(job), c.sizeof(job)):
            return False
        self._job = job  # The functions must stay alive.
        return True

    def converted(self, wait=0.05):
        """Waits until what is in progress is finished, and returns recording. Raises if it failed, with a
        DOPE_REASON in the reason of the error."""
        while (recording := self.recording).state in (1, 2):
            time.sleep(wait)
        if self._broken:
            raise self._broken
        if recording.state != 3:
            raise _broken(self.record_error, recording.reason)
        return recording

    def stop_recording(self):
        self.record(None)

    @property
    def recorded(self):
        """How many bytes have been recorded, or None when nothing is being recorded."""
        count = _lib.dope_recorded(self._p)
        return None if count < 0 else count

    @property
    def recording(self):
        recording = Recording()
        _lib.dope_get_recording(self._p, c.byref(recording), c.sizeof(recording))
        return recording

    @property
    def record_error(self):
        text = c.create_string_buffer(500)
        _lib.dope_record_error(self._p, text, len(text))
        return text.value.decode() or None

    def equalizer(self, bands=()):
        """Ten numbers in decibels, from -12 to 12, for 31 to 16000 Hz. Without them it is off."""
        self.set("equalizer", ",".join(str(float(b)) for b in bands))

    def scope(self, bands=32, wave=512):
        """What is heard, for drawing: (decibels per band, samples with left and right alternating).
        None when nothing is heard yet. See dope_scope."""
        levels, samples = (c.c_float * bands)(), (c.c_float * (2 * wave))()
        heard = _lib.dope_scope(self._p, levels, bands, samples, wave)
        return (levels[:], samples[:]) if heard else None

    def volume(self, volume):
        """From 0 to 2, where 1 is as recorded."""
        _lib.dope_volume(self._p, volume)

    def tag(self, name):
        """The name of what is being heard: "title", "artist" and others, see dope_tag. None when not known."""
        text = c.create_string_buffer(1000)
        size = _lib.dope_tag(self._p, name.encode(), text, len(text))
        if size >= len(text):
            text = c.create_string_buffer(size + 1)
            _lib.dope_tag(self._p, name.encode(), text, len(text))
        return text.value.decode(errors="replace") or None

    @property
    def tags(self):
        """Everything that is known, by name."""
        return {name: value for name in TAGS if (value := self.tag(name))}

    @property
    def cover(self):
        """The cover in bytes, or None. The type is tag("cover")."""
        size = c.c_size_t()
        data = _lib.dope_cover(self._p, c.byref(size))
        try:
            return c.string_at(data, size.value) if data else None
        finally:
            _lib.dope_still_free(data, size)

    @property
    def tracks(self):
        """Audio tracks and subtitles that can be selected."""
        tracks = (Track * 200)()
        return tracks[:min(_lib.dope_tracks(self._p, tracks, len(tracks)), len(tracks))]

    def has_atmos(self, id):
        """True when the audio with that id from tracks has Atmos."""
        return _lib.dope_track_atmos(self._p, id) == 1

    def choose(self, kind, id):
        """kind is AUDIO, TEXT or SECOND_TEXT, and id from tracks, AUTO or OFF."""
        return _lib.dope_choose(self._p, kind, id) == 0

    def add_text(self, address, language=None, name=None):
        """A subtitle of your own from a file or address. Returns an id to select immediately."""
        id = _lib.dope_add_text(self._p, address.encode(), (language or "").encode(), (name or "").encode())
        if id < 0:
            raise OSError(_say("the subtitle can't be added", "undertexten går inte att lägga till"))
        return id

    def overlay(self, id, x=0, y=0, width=0, height=0, stride=0, bgra=None):
        """A picture of your own on top of the video, as bytes or an address. Without bgra it is removed. See dope_overlay."""
        if isinstance(bgra, (bytes, bytearray, memoryview)):
            bgra = bytes(bgra)
            if width > 0 and height > 0 and len(bgra) < (height - 1) * stride + width * 4:
                raise ValueError(_say("too few bytes in the picture", "för få bytes i bilden"))
        if _lib.dope_overlay(self._p, id, x, y, width, height, stride, bgra):
            raise ValueError(_say("the picture can't be laid on top", "bilden går inte att lägga ovanpå"))

    def wait_frame(self, timeout_ms=100):
        """True when a new picture should be shown. Other threads in Python run meanwhile."""
        return _lib.dope_wait_frame(self._p, timeout_ms) == 1

    def swapped(self):
        """The screen has just switched to what was drawn. Needed for set("display-rate", ...)."""
        _lib.dope_swapped(self._p)

    @property
    def state(self):
        state = State(position=-1, duration=-1, first_frame_ms=-1)
        _lib.dope_get_state(self._p, c.byref(state))
        return state

    @property
    def media(self):
        media = Media()
        _lib.dope_get_media(self._p, c.byref(media))
        return media

    @property
    def info(self):
        info = Info(av_sync=float("nan"))
        _lib.dope_get_info(self._p, c.byref(info), c.sizeof(info))
        return info

    @property
    def load(self):
        """How close to the limit the decoding is. May be read often."""
        load = Load()
        _lib.dope_get_load(self._p, c.byref(load), c.sizeof(load))
        return load

    def try_card(self):
        """Tests the GPU in the background on what is playing. The answer comes in card_try.
        False when there was no test. Read about dope_try_card in dopeplayer.h first."""
        return _lib.dope_try_card(self._p) == 0

    @property
    def card_try(self):
        out = Try()
        _lib.dope_get_try(self._p, c.byref(out), c.sizeof(out))
        return out

    @property
    def error(self):
        text = c.create_string_buffer(500)
        _lib.dope_error(self._p, text, len(text))
        return text.value.decode() or None

    @property
    def reason(self):
        """What the error is due to: see DOPE_REASON in dopeplayer.h. 0 is no error."""
        return _lib.dope_reason(self._p)

    @property
    def fault(self):
        """Whose fault it is that the picture stands still right now: see DOPE_FAULT in dopeplayer.h. 0 is none."""
        return _lib.dope_fault(self._p)

    @property
    def fairplay_link(self):
        """The link (skd://...) when the stream is encrypted with FairPlay, otherwise None. Can be secret."""
        text = c.create_string_buffer(2000)
        size = _lib.dope_fairplay_link(self._p, text, len(text))
        if size >= len(text):
            text = c.create_string_buffer(size + 1)
            _lib.dope_fairplay_link(self._p, text, len(text))
        return text.value.decode(errors="replace") or None

    @property
    def memory(self):
        """What the player has learned about the channel. Save it, and give it to set("memory", ...)
        before the next open of the same channel."""
        text = c.create_string_buffer(500)
        _lib.dope_get_memory(self._p, text, len(text))
        return text.value.decode() or None

    def events(self, after=0):
        """How the channel is doing: (number, text) for everything that has happened after number after."""
        text = c.create_string_buffer(500)
        while after := _lib.dope_event(self._p, after, text, len(text)):
            yield after, text.value.decode(errors="replace")


class Painter:
    """Draws with OpenGL. Everything is done in the thread where the context is current."""

    def __init__(self, get_proc):
        """get_proc takes a name in bytes and returns an address, or 0."""
        def get(_, name):
            address = get_proc(name)
            return int(address) if address else 0
        text = c.create_string_buffer(500)
        self._gl = _lib.dope_gl_new(GET_PROC(get), None, text, len(text))
        if not self._gl:
            raise OSError(text.value.decode())

    def draw(self, player, framebuffer, width, height, turned=True):
        """The size is in pixels. Without a player it is black."""
        _lib.dope_gl_draw(self._gl, player._p if player else None, framebuffer, width, height, turned)

    def hdr(self, on):
        """True when the surface accepts PQ in BT.2020 with ten bits. See dope_gl_hdr."""
        _lib.dope_gl_hdr(self._gl, on)

    def close(self):
        gl, self._gl = self._gl, None
        _lib.dope_gl_free(gl)


class Show:
    """Shows the picture on a thread of its own in the player, which never waits for Python. Meanwhile
    nobody calls wait_frame, swapped or Painter.draw for the player. See dope_show in
    dopeplayer.h for what applies to locks and windows."""

    def __init__(self, native, wayland=None, metal=False):
        """Mac: native is the address of an NSOpenGLContext, as objc.pyobjc_id(context) gives.
        Otherwise int(window.winId()), and in Wayland also the address of the display (wl_display), or
        True when the player should find it out itself (requires Wayland 1.23).
        With metal=True on a Mac, native is the address of a CAMetalLayer. It belongs to the main thread,
        and OSError says immediately if it fails. See dope_show_metal."""
        text = c.create_string_buffer(500)
        if sys.platform == "darwin":
            self._s = (_lib.dope_show_metal if metal else _lib.dope_show_mac)(native, text, len(text))
        elif sys.platform == "win32":
            self._s = _lib.dope_show_windows(native, text, len(text))
        elif wayland:
            self._s = _lib.dope_show_wayland(None if wayland is True else wayland, native, text, len(text))
        else:
            self._s = _lib.dope_show_x11(None, native, text, len(text))
        if not self._s:
            raise OSError(text.value.decode())
        self._player = None

    def player(self, player):
        """The player being shown, or None. The previous one may be closed afterwards."""
        _lib.dope_show_player(self._s, player._p if player else None)
        self._player = player

    def window(self, window, timeout_ms=1000):
        """Changes window while the film is running, or releases it with None. True when the previous one is no
        longer used and may disappear. In the window's thread. Not needed on a Mac, except for a new
        layer with metal."""
        return _lib.dope_show_window(self._s, window or 0, timeout_ms) == 1

    def size(self, width, height, framebuffer=0, turned=True):
        """The size is in the pixels of the screen. Never waits for the drawing."""
        _lib.dope_show_size(self._s, framebuffer, width, height, turned)

    def redraw(self):
        _lib.dope_show_redraw(self._s)

    def hdr(self, on):
        """True when the screen the window is on can show HDR. Applies with metal on a Mac, and in Wayland and
        Windows, where it may always be true. See dope_show_hdr."""
        _lib.dope_show_hdr(self._s, on)

    def black(self, on):
        """Black while the player goes on."""
        _lib.dope_show_black(self._s, on)

    def pause(self, timeout_ms=1000):
        """True when nothing is drawn until resume. False when there was not enough time, and then nothing is paused."""
        return _lib.dope_show_pause(self._s, timeout_ms) == 1

    def resume(self):
        _lib.dope_show_resume(self._s)

    @property
    def numbers(self):
        """How the showing is going, and the worst since the previous request."""
        numbers = ShowNumbers()
        _lib.dope_show_get(self._s, c.byref(numbers), c.sizeof(numbers))
        return numbers

    def close(self):
        """In the window's thread, before the player and the context are closed."""
        s, self._s = self._s, None
        _lib.dope_show_free(s)


def show_lock(timeout_ms=-1):
    """The lock that the showing takes when the buffers are swapped. Take it around update, setView and clearDrawable."""
    return _lib.dope_show_lock(timeout_ms) == 1


def show_unlock():
    _lib.dope_show_unlock()
