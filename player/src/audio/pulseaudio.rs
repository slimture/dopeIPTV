//! Which audio outputs PulseAudio or PipeWire has, through libpulse. Ordinary audio goes through ALSA
//! when possible, but audio that is to arrive untouched must go through here. So does all audio on a
//! computer where ALSA lacks the plugin for the sound server.
use super::mp2::Format;
use super::output::Device;
use super::passthrough::{Kind, Line};
use crate::library::library;
use std::ffi::{CStr, CString, c_char, c_int, c_void};
use std::ptr::{null, null_mut};
use std::time::{Duration, Instant};

type SinkCall = unsafe extern "C" fn(*mut c_void, *const Sink, c_int, *mut c_void);
type ServerCall = unsafe extern "C" fn(*mut c_void, *const Server, *mut c_void);

library! { "libpulse" in &[c"libpulse.so.0"];
    fn pa_mainloop_new() -> *mut c_void;
    fn pa_mainloop_free(main: *mut c_void);
    fn pa_mainloop_get_api(main: *mut c_void) -> *mut c_void;
    fn pa_mainloop_prepare(main: *mut c_void, timeout_us: c_int) -> c_int;
    fn pa_mainloop_poll(main: *mut c_void) -> c_int;
    fn pa_mainloop_dispatch(main: *mut c_void) -> c_int;
    fn pa_context_new(api: *mut c_void, name: *const c_char) -> *mut c_void;
    fn pa_context_connect(context: *mut c_void, server: *const c_char, flags: c_int, spawn: *const c_void) -> c_int;
    fn pa_context_get_state(context: *mut c_void) -> c_int;
    fn pa_context_disconnect(context: *mut c_void);
    fn pa_context_unref(context: *mut c_void);
    fn pa_context_get_server_info(context: *mut c_void, call: ServerCall, user: *mut c_void) -> *mut c_void;
    fn pa_context_get_sink_info_list(context: *mut c_void, call: SinkCall, user: *mut c_void) -> *mut c_void;
    fn pa_operation_unref(operation: *mut c_void);
    fn pa_context_errno(context: *mut c_void) -> c_int;
    fn pa_strerror(error: c_int) -> *const c_char;
    fn pa_threaded_mainloop_new() -> *mut c_void;
    fn pa_threaded_mainloop_free(main: *mut c_void);
    fn pa_threaded_mainloop_start(main: *mut c_void) -> c_int;
    fn pa_threaded_mainloop_stop(main: *mut c_void);
    fn pa_threaded_mainloop_lock(main: *mut c_void);
    fn pa_threaded_mainloop_unlock(main: *mut c_void);
    fn pa_threaded_mainloop_get_api(main: *mut c_void) -> *mut c_void;
    fn pa_format_info_new() -> *mut Encoding;
    fn pa_format_info_free(format: *mut Encoding);
    fn pa_format_info_set_rate(format: *mut Encoding, rate: c_int);
    fn pa_format_info_set_channels(format: *mut Encoding, channels: c_int);
    fn pa_stream_new_extended(context: *mut c_void, name: *const c_char, formats: *const *mut Encoding, count: u32, list: *mut c_void) -> *mut c_void;
    fn pa_stream_new(context: *mut c_void, name: *const c_char, sample: *const Sample, map: *const Channels) -> *mut c_void;
    fn pa_channel_map_init_auto(map: *mut Channels, channels: u32, order: c_int) -> *mut Channels;
    fn pa_stream_connect_playback(stream: *mut c_void, sink: *const c_char, buffer: *const Buffer, flags: c_int, volume: *const c_void, with: *mut c_void) -> c_int;
    fn pa_stream_disconnect(stream: *mut c_void) -> c_int;
    fn pa_stream_unref(stream: *mut c_void);
    fn pa_stream_get_state(stream: *const c_void) -> c_int;
    fn pa_stream_writable_size(stream: *const c_void) -> usize;
    fn pa_stream_write(stream: *mut c_void, data: *const c_void, size: usize, release: *const c_void, offset: i64, seek: c_int) -> c_int;
    fn pa_stream_get_latency(stream: *mut c_void, us: *mut u64, negative: *mut c_int) -> c_int;
    fn pa_stream_get_underflow_index(stream: *const c_void) -> i64;
    fn pa_stream_cork(stream: *mut c_void, on: c_int, call: *const c_void, user: *mut c_void) -> *mut c_void;
    fn pa_stream_flush(stream: *mut c_void, call: *const c_void, user: *mut c_void) -> *mut c_void;
}

#[repr(C)]
struct Sample {
    format: c_int,
    rate: u32,
    channels: u8,
}

/// pa_format_info.
#[repr(C)]
struct Encoding {
    kind: c_int,
    list: *mut c_void,
}

/// pa_buffer_attr.
#[repr(C)]
struct Buffer {
    most: u32,
    length: u32,
    before: u32,
    least: u32,
    fragment: u32,
}

/// pa_channel_map and pa_cvolume have the same size.
type Channels = [u32; 33];

/// pa_sink_info.
#[repr(C)]
struct Sink {
    name: *const c_char,
    index: u32,
    description: *const c_char,
    sample: Sample,
    map: Channels,
    owner: u32,
    volume: Channels,
    mute: c_int,
    monitor: u32,
    monitor_name: *const c_char,
    latency: u64,
    driver: *const c_char,
    flags: c_int,
    list: *mut c_void,
    wanted_latency: u64,
    base_volume: u32,
    state: c_int,
    steps: u32,
    card: u32,
    ports: u32,
    all_ports: *const *const c_void,
    port: *const c_void,
    formats: u8,
    all_formats: *const *const Encoding,
}

/// The beginning of pa_server_info.
#[repr(C)]
struct Server {
    user: *const c_char,
    host: *const c_char,
    version: *const c_char,
    name: *const c_char,
    sample: Sample,
    default_sink: *const c_char,
}

#[cfg(target_pointer_width = "64")]
const _: () = assert!(std::mem::offset_of!(Sink, volume) == 172 && std::mem::offset_of!(Sink, all_formats) == 408);

const NO_AUTOSPAWN: c_int = 1;
const READY: c_int = 4;
/// The answer may not take longer than this.
const PATIENCE: Duration = Duration::from_millis(700);

#[derive(Default)]
struct Answer {
    sinks: Vec<Device>,
    /// What each of them says it accepts, as numbers.
    takes: Vec<Vec<c_int>>,
    default: Option<String>,
    pipewire: bool,
    done: [bool; 2],
}

/// # Safety
/// `text` is null or ends with a zero.
unsafe fn read(text: *const c_char) -> Option<String> {
    // SAFETY: as stated above.
    (!text.is_null()).then(|| unsafe { CStr::from_ptr(text) }.to_string_lossy().into_owned())
}

unsafe extern "C" fn sink(_: *mut c_void, info: *const Sink, end: c_int, answer: *mut c_void) {
    // SAFETY: `answer` is our own, and `info` is valid during the call.
    unsafe {
        let answer = &mut *answer.cast::<Answer>();
        if end != 0 {
            answer.done[0] = true;
        } else if let Some(info) = info.as_ref()
            && let Some(name) = read(info.name)
        {
            answer.sinks.push(Device {
                name: read(info.description).filter(|d| !d.is_empty()).unwrap_or_else(|| name.clone()),
                id: name,
                channels: info.sample.channels.into(),
                default: false,
            });
            let formats = (0..usize::from(info.formats)).map(|n| (**info.all_formats.add(n)).kind);
            answer.takes.push(if info.all_formats.is_null() { Vec::new() } else { formats.collect() });
        }
    }
}

unsafe extern "C" fn server(_: *mut c_void, info: *const Server, answer: *mut c_void) {
    // SAFETY: as above.
    unsafe {
        let answer = &mut *answer.cast::<Answer>();
        answer.default = info.as_ref().and_then(|i| read(i.default_sink));
        answer.pipewire = info.as_ref().and_then(|i| read(i.name)).is_some_and(|name| name.contains("PipeWire"));
        answer.done[1] = true;
    }
}

struct Connection {
    main: *mut c_void,
    context: *mut c_void,
    end: Instant,
}

impl Connection {
    /// Keeps going until it is done, or None if there is no answer in time.
    fn until(&self, mut done: impl FnMut(&Self) -> bool) -> Option<()> {
        while !done(self) {
            let left = self.end.saturating_duration_since(Instant::now());
            // SAFETY: the loop is open.
            let fine = unsafe {
                // 5 and 6: it failed, or has ended.
                !left.is_zero()
                    && pa_context_get_state(self.context) <= READY
                    && pa_mainloop_prepare(self.main, left.as_micros() as c_int) >= 0
                    && pa_mainloop_poll(self.main) >= 0
                    && pa_mainloop_dispatch(self.main) >= 0
            };
            if !fine {
                return None;
            }
        }
        Some(())
    }
}

impl Drop for Connection {
    fn drop(&mut self) {
        // SAFETY: released once. No more answers come afterwards.
        unsafe {
            if !self.context.is_null() {
                pa_context_disconnect(self.context);
                pa_context_unref(self.context);
            }
            pa_mainloop_free(self.main);
        }
    }
}

/// All outputs with the server's name as id, or None if there is no server.
pub fn sinks() -> Option<Vec<Device>> {
    ask().map(|a| a.sinks)
}

fn ask() -> Option<Answer> {
    load().ok()?;
    let mut answer = Answer::default();
    let to = (&raw mut answer).cast::<c_void>();
    // SAFETY: everything opened is released by `Connection`, before `answer`.
    unsafe {
        let main = pa_mainloop_new();
        if main.is_null() {
            return None;
        }
        let context = pa_context_new(pa_mainloop_get_api(main), c"dopeplayer".as_ptr());
        let connection = Connection { main, context, end: Instant::now() + PATIENCE };
        if context.is_null() || pa_context_connect(context, null(), NO_AUTOSPAWN, null()) < 0 {
            return None;
        }
        connection.until(|c| pa_context_get_state(c.context) == READY)?;
        for operation in [pa_context_get_sink_info_list(context, sink, to), pa_context_get_server_info(context, server, to)] {
            if operation == null_mut() {
                return None;
            }
            pa_operation_unref(operation);
        }
        connection.until(|_| (*to.cast::<Answer>()).done == [true; 2])?;
    }
    for device in &mut answer.sinks {
        device.default = Some(&device.id) == answer.default.as_ref();
    }
    Some(answer)
}

const EVERYTHING: u32 = u32::MAX;
/// Interpolated time between the server's reports, and do not move to another device.
const FLAGS: c_int = 2 | 8 | 0x200;
/// This much fits in the server, and this much must be there before sound starts, in fractions of a
/// second.
const HOLDS: u32 = 2;
const START: u32 = 20;
/// If the server accepts nothing for this long, it is over.
const STUCK: Duration = Duration::from_secs(2);
const NAP: Duration = Duration::from_millis(4);

/// PA_SAMPLE_FLOAT32LE and PA_CHANNEL_MAP_ALSA.
const FLOAT: c_int = 5;
const ALSA: c_int = 1;

/// Audio to the server.
pub struct Stream {
    main: *mut c_void,
    context: *mut c_void,
    stream: *mut c_void,
    /// This many bytes is one sample in all channels.
    frame: usize,
    paused: bool,
    /// Where the latest interruption was, and how many there are.
    gap: i64,
    gaps: u64,
}

impl Stream {
    /// To the output with that name, otherwise the default one.
    pub fn open(name: Option<&str>, line: Line) -> Result<Self, String> {
        let kind = match line.kind {
            Kind::Ac3 => 2,
            Kind::Eac3 => 3,
            Kind::Dts => 5,
            Kind::TrueHd => 7,
            Kind::DtsHd => 8,
        };
        let known = ask().ok_or("the sound server does not answer")?;
        let found = known.sinks.iter().position(|s| name.map_or(s.default, |name| s.id == name)).ok_or("the audio output does not exist")?;
        if !known.takes[found].contains(&kind) {
            return Err(format!("the audio output is not set up to receive {}", line.kind));
        }
        // SAFETY: the connection is open when the stream is made, and the format is released once.
        Self::connect(Some(&known.sinks[found].id), line.format.rate, line.frame(), |context| unsafe {
            let format = pa_format_info_new();
            (*format).kind = kind;
            // For Dolby Digital Plus, PulseAudio wants the audio's own rate and works out that of the wire
            // itself. PipeWire takes that of the wire, otherwise the queue is computed wrong.
            let rate = if line.kind == Kind::Eac3 && !known.pipewire { line.format.rate / 4 } else { line.format.rate };
            pa_format_info_set_rate(format, rate as c_int);
            pa_format_info_set_channels(format, line.format.channels as c_int);
            let stream = pa_stream_new_extended(context, c"dopeplayer".as_ptr(), &format, 1, null_mut());
            pa_format_info_free(format);
            stream
        })
    }

    /// Ordinary audio: floats, with the channels in the order ALSA has. Without a name the server
    /// chooses.
    pub fn plain(name: Option<&str>, format: Format) -> Result<Self, String> {
        load()?;
        let channels = u8::try_from(format.channels).map_err(|e| e.to_string())?;
        let sample = Sample { format: FLOAT, rate: format.rate, channels };
        let mut map: Channels = [0; 33];
        // SAFETY: as above, and the server copies what is pointed to.
        Self::connect(name, format.rate, 4 * format.channels, |context| unsafe {
            pa_channel_map_init_auto(&mut map, channels.into(), ALSA);
            pa_stream_new(context, c"dopeplayer".as_ptr(), &sample, &map)
        })
    }

    fn connect(name: Option<&str>, rate: u32, frame: usize, make: impl FnOnce(*mut c_void) -> *mut c_void) -> Result<Self, String> {
        let name = name.map(CString::new).transpose().map_err(|e| e.to_string())?;
        // SAFETY: everything opened is released once, by `Drop` when it has come that far.
        unsafe {
            let main = pa_threaded_mainloop_new();
            if main.is_null() {
                return Err("libpulse can't be started".into());
            }
            let context = pa_context_new(pa_threaded_mainloop_get_api(main), c"dopeplayer".as_ptr());
            let mut this = Self { main, context, stream: null_mut(), frame, paused: false, gap: -1, gaps: 0 };
            if context.is_null() || pa_context_connect(context, null(), NO_AUTOSPAWN, null()) < 0 || pa_threaded_mainloop_start(main) < 0 {
                return Err("the sound server does not answer".into());
            }
            this.until(|s| pa_context_get_state(s.context))?;
            let lock = Lock::new(main);
            this.stream = make(context);
            let second = rate * frame as u32;
            let whole = |bytes: u32| bytes.next_multiple_of(frame as u32);
            let buffer = Buffer { most: EVERYTHING, length: whole(second / HOLDS), before: whole(second / START), least: EVERYTHING, fragment: EVERYTHING };
            if this.stream.is_null() || pa_stream_connect_playback(this.stream, name.as_ref().map_or(null(), |n| n.as_ptr()), &buffer, FLAGS, null(), null_mut()) < 0 {
                return Err(this.error());
            }
            drop(lock);
            this.until(|s| match pa_stream_get_state(s.stream) {
                2 => READY,
                1 => 0,
                _ => READY + 1,
            })?;
            Ok(this)
        }
    }

    /// Why it failed.
    fn error(&self) -> String {
        // SAFETY: the connection is open, and the text is static.
        unsafe { read(pa_strerror(pa_context_errno(self.context))) }.unwrap_or_default()
    }

    /// Waits until the state is ready.
    fn until(&self, state: impl Fn(&Self) -> c_int) -> Result<(), String> {
        let since = Instant::now();
        loop {
            let lock = Lock::new(self.main);
            match state(self) {
                READY => return Ok(()),
                now if now > READY => return Err(self.error()),
                _ if since.elapsed() > PATIENCE => return Err("the sound server does not answer".into()),
                _ => {}
            }
            drop(lock);
            std::thread::sleep(NAP);
        }
    }

    pub fn write(&mut self, mut data: &[u8]) -> Result<(), String> {
        let mut since = Instant::now();
        while !data.is_empty() {
            let lock = Lock::new(self.main);
            // SAFETY: the stream is open, and the server copies what is written.
            unsafe {
                let room = pa_stream_writable_size(self.stream);
                if pa_stream_get_state(self.stream) != 2 || room == usize::MAX {
                    return Err("the audio output disappeared".into());
                }
                let size = room.min(data.len()) / self.frame * self.frame;
                if size > 0 {
                    if pa_stream_write(self.stream, data.as_ptr().cast(), size, null(), 0, 0) < 0 {
                        return Err(self.error());
                    }
                    (data, since) = (&data[size..], Instant::now());
                    continue;
                }
            }
            drop(lock);
            if since.elapsed() > STUCK && !self.paused {
                return Err("the audio output is not moving".into());
            }
            std::thread::sleep(NAP);
        }
        Ok(())
    }

    pub fn delay(&mut self) -> f64 {
        let _lock = Lock::new(self.main);
        let (mut us, mut negative) = (0, 0);
        // SAFETY: the stream is open and the pointers are valid during the call.
        unsafe {
            let gap = pa_stream_get_underflow_index(self.stream);
            self.gaps += u64::from(gap != std::mem::replace(&mut self.gap, gap));
            if pa_stream_get_latency(self.stream, &mut us, &mut negative) < 0 || negative != 0 { 0.0 } else { us as f64 / 1e6 }
        }
    }

    /// Waits until what is queued has been heard, but not forever.
    pub fn drain(&mut self) {
        let since = Instant::now();
        while !self.paused && since.elapsed() < STUCK && self.delay() > 0.005 {
            std::thread::sleep(NAP);
        }
    }

    pub fn underruns(&self) -> u64 {
        self.gaps
    }

    pub fn pause(&mut self, paused: bool) {
        self.paused = paused;
        // SAFETY: the stream is open.
        self.order(|s| unsafe { pa_stream_cork(s, paused.into(), null(), null_mut()) });
    }

    pub fn flush(&mut self) {
        // SAFETY: the stream is open.
        self.order(|s| unsafe { pa_stream_flush(s, null(), null_mut()) });
    }

    fn order(&self, call: impl FnOnce(*mut c_void) -> *mut c_void) {
        let _lock = Lock::new(self.main);
        let operation = call(self.stream);
        if !operation.is_null() {
            // SAFETY: ours, and released once.
            unsafe { pa_operation_unref(operation) };
        }
    }
}

impl Drop for Stream {
    fn drop(&mut self) {
        // SAFETY: released once. When the thread has stopped we are alone.
        unsafe {
            pa_threaded_mainloop_stop(self.main);
            if !self.stream.is_null() {
                pa_stream_disconnect(self.stream);
                pa_stream_unref(self.stream);
            }
            if !self.context.is_null() {
                pa_context_disconnect(self.context);
                pa_context_unref(self.context);
            }
            pa_threaded_mainloop_free(self.main);
        }
    }
}

/// Holds the thread in libpulse still.
struct Lock(*mut c_void);

impl Lock {
    fn new(main: *mut c_void) -> Self {
        // SAFETY: the loop outlives the lock.
        unsafe { pa_threaded_mainloop_lock(main) };
        Self(main)
    }
}

impl Drop for Lock {
    fn drop(&mut self) {
        // SAFETY: locked by `new`.
        unsafe { pa_threaded_mainloop_unlock(self.0) };
    }
}
