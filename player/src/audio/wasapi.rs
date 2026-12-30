//! Audio out in Windows through WASAPI, shared with other programs. Windows converts to the device's
//! own rate. Audio that is to arrive untouched gets the device to itself; that path is written from
//! Microsoft's description but not tested on a real device.
use super::output::Device;
use super::passthrough::{Kind, Line};
use super::{Sink, mp2::Format};
use std::ffi::{c_int, c_void};
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
use std::ptr::{NonNull, null, null_mut};
use std::time::{Duration, Instant};

#[repr(C)]
struct Guid(u32, u16, u16, [u8; 8]);

const ENUMERATOR_CLASS: Guid = Guid(0xbcde_0395, 0xe52f, 0x467c, [0x8e, 0x3d, 0xc4, 0x57, 0x92, 0x91, 0x69, 0x2e]);
const ENUMERATOR: Guid = Guid(0xa956_64d2, 0x9614, 0x4f35, [0xa7, 0x46, 0xde, 0x8d, 0xb6, 0x36, 0x17, 0xe6]);
const CLIENT: Guid = Guid(0x1cb9_ad4c, 0xdbfa, 0x4c32, [0xb1, 0x78, 0xc2, 0xf5, 0x68, 0xa7, 0x03, 0xb2]);
const RENDER: Guid = Guid(0xf294_acfc, 0x3146, 0x4483, [0xa7, 0xbf, 0xad, 0xdc, 0xa7, 0xc2, 0x60, 0xe2]);
const CLOCK: Guid = Guid(0xcd63_314f, 0x3fba, 0x4a1b, [0x81, 0x2c, 0xef, 0x96, 0x35, 0x87, 0x28, 0xe7]);
const FLOAT: Guid = Guid(3, 0, 0x10, [0x80, 0, 0, 0xaa, 0, 0x38, 0x9b, 0x71]);

#[link(name = "ole32", kind = "raw-dylib")]
unsafe extern "system" {
    fn CoInitializeEx(reserved: *const c_void, kind: u32) -> i32;
    fn CoUninitialize();
    fn CoTaskMemFree(memory: *mut c_void);
    fn PropVariantClear(value: *mut Variant) -> i32;
    fn CoCreateInstance(class: *const Guid, outer: *const c_void, context: u32, id: *const Guid, out: *mut *mut c_void) -> i32;
}

#[link(name = "kernel32", kind = "raw-dylib")]
unsafe extern "system" {
    fn CreateEventW(security: *const c_void, manual: c_int, set: c_int, name: *const u16) -> *mut c_void;
    fn WaitForSingleObject(handle: *mut c_void, ms: u32) -> u32;
    fn QueryPerformanceCounter(out: *mut i64) -> c_int;
    fn QueryPerformanceFrequency(out: *mut i64) -> c_int;
}

/// PROPVARIANT, which here may only be a text.
#[repr(C)]
struct Variant {
    kind: u16,
    reserved: [u16; 3],
    text: *mut u16,
    more: usize,
}

/// PKEY_Device_FriendlyName.
#[repr(C)]
struct Key(Guid, u32);
const NAME: Key = Key(Guid(0xa45c_254e, 0xdf1c, 0x4efd, [0x80, 0x20, 0x67, 0xd1, 0x46, 0xa8, 0x50, 0xe0]), 14);
const WIDE_TEXT: u16 = 31;

/// KSDATAFORMAT_SUBTYPE_IEC61937 for each format.
fn packed_kind(kind: Kind) -> Guid {
    let (number, group) = match kind {
        Kind::Ac3 => (0x92, 0),
        Kind::Dts => (0x08, 0),
        Kind::Eac3 => (0x0a, 0x0cea),
        Kind::DtsHd => (0x0b, 0x0cea),
        Kind::TrueHd => (0x0c, 0x0cea),
    };
    Guid(number, group, 0x10, FLOAT.3)
}

/// WAVEFORMATEXTENSIBLE, and last what WAVEFORMATEXTENSIBLE_IEC61937 has in addition.
#[repr(C, packed)]
struct Wave {
    tag: u16,
    channels: u16,
    rate: u32,
    bytes_per_second: u32,
    align: u16,
    bits: u16,
    extra: u16,
    valid_bits: u16,
    speakers: u32,
    kind: Guid,
    inner_rate: u32,
    inner_channels: u32,
    inner_bytes_per_second: u32,
}

const ALL_CONTEXTS: u32 = 23;
/// Windows converts, with good quality, and tells us when there is room.
const FLAGS: u32 = 0x8000_0000 | 0x0800_0000 | 0x0004_0000;
/// AUDCLNT_E_BUFFER_SIZE_NOT_ALIGNED: the device wants another length, and says which.
const UNEVEN: i32 = 0x8889_0019_u32 as i32;
/// AUDCLNT_E_UNSUPPORTED_FORMAT.
const UNKNOWN: i32 = 0x8889_0008_u32 as i32;
/// This much fits in the device. Whoever feeds it chooses how much is used.
const LATENCY: Duration = Duration::from_millis(500);
/// If the device accepts nothing for this long it is broken.
const STUCK: Duration = Duration::from_secs(2);
/// The last part can be heard for this long after the queue is empty.
const TAIL: Duration = Duration::from_millis(200);
const LOOK: Duration = Duration::from_secs(1);

type Result<T> = std::result::Result<T, String>;

fn check(code: i32) -> Result<()> {
    if code >= 0 { Ok(()) } else { Err(std::io::Error::from_raw_os_error(code).to_string()) }
}

/// Keeps COM running in the thread.
struct Com(bool);

impl Com {
    fn new() -> Self {
        // SAFETY: may be done several times. If it is already running in another way that is fine too.
        Self(unsafe { CoInitializeEx(null(), 0) } >= 0)
    }
}

impl Drop for Com {
    fn drop(&mut self) {
        if self.0 {
            // SAFETY: belongs with the successful call in `new`.
            unsafe { CoUninitialize() };
        }
    }
}

/// An object in COM.
struct Object(NonNull<c_void>);

impl Object {
    fn new(make: impl FnOnce(*mut *mut c_void) -> i32) -> Result<Self> {
        let mut out = null_mut();
        check(make(&mut out))?;
        NonNull::new(out).map(Self).ok_or_else(|| "empty answer".into())
    }

    fn raw(&self) -> *mut c_void {
        self.0.as_ptr()
    }

    /// Function number `index` in the object's table.
    ///
    /// # Safety
    /// `F` must be the function's correct type.
    unsafe fn method<F: Copy>(&self, index: usize) -> F {
        // SAFETY: an object starts with a pointer to its table.
        unsafe {
            let table = *self.raw().cast::<*const *const c_void>();
            std::mem::transmute_copy(&*table.add(index))
        }
    }
}

impl Drop for Object {
    fn drop(&mut self) {
        // SAFETY: number 2 is Release in all objects. Done once.
        unsafe { self.method::<unsafe extern "system" fn(*mut c_void) -> u32>(2)(self.raw()) };
    }
}

/// Calls a function in an object and gives its code.
macro_rules! call {
    ($object:expr, $index:literal $(, $arg:expr => $kind:ty)*) => {{
        let object = &$object;
        // SAFETY: numbers and types are from the Windows headers, and the pointers are valid during the
        // call.
        unsafe { object.method::<unsafe extern "system" fn(*mut c_void $(, $kind)*) -> i32>($index)(object.raw() $(, $arg)*) }
    }};
}

/// # Safety
/// `text` ends with a zero.
unsafe fn read(text: *const u16) -> String {
    // SAFETY: as stated above.
    unsafe {
        let length = (0..).take_while(|&n| *text.add(n) != 0).count();
        String::from_utf16_lossy(std::slice::from_raw_parts(text, length))
    }
}

/// All outputs in Windows, `None` without an audio service.
fn enumerator() -> Result<Object> {
    // SAFETY: the pointers are valid during the call.
    Object::new(|out| unsafe { CoCreateInstance(&ENUMERATOR_CLASS, null(), ALL_CONTEXTS, &ENUMERATOR, out) })
}

fn find(list: &Object, device: &str) -> Result<Object> {
    Object::new(|out| match device {
        "" | "default" => call!(list, 4, 0 => c_int, 1 => c_int, out => *mut *mut c_void),
        name => {
            let name: Vec<u16> = name.encode_utf16().chain([0]).collect();
            call!(list, 5, name.as_ptr() => *const u16, out => *mut *mut c_void)
        }
    })
}

fn id(device: &Object) -> Result<String> {
    let mut text: *mut u16 = null_mut();
    check(call!(device, 5, &mut text => *mut *mut u16))?;
    // SAFETY: the text is ours, ends with a zero and is released once.
    unsafe {
        let id = read(text);
        CoTaskMemFree(text.cast());
        Ok(id)
    }
}

fn client(device: &Object) -> Result<Object> {
    Object::new(|out| {
        call!(device, 3, &CLIENT => *const Guid, ALL_CONTEXTS => u32, null() => *const c_void, out => *mut *mut c_void)
    })
}

/// As many channels as Windows mixes to, that is, what the user has configured.
fn channels(device: &Object) -> Result<usize> {
    let mut wave: *mut Wave = null_mut();
    check(call!(client(device)?, 8, &mut wave => *mut *mut Wave))?;
    // SAFETY: the description is ours and is released once.
    unsafe {
        let channels = (*wave).channels;
        CoTaskMemFree(wave.cast());
        Ok(channels.into())
    }
}

fn name(device: &Object) -> Result<String> {
    let store = Object::new(|out| call!(device, 4, 0 => u32, out => *mut *mut c_void))?;
    let mut value = Variant { kind: 0, reserved: [0; 3], text: null_mut(), more: 0 };
    check(call!(store, 5, &NAME => *const Key, &mut value => *mut Variant))?;
    // SAFETY: if it is a text it ends with a zero. Released once.
    unsafe {
        let name = (value.kind == WIDE_TEXT && !value.text.is_null()).then(|| read(value.text));
        PropVariantClear(&mut value);
        name.ok_or_else(|| "a name is missing".into())
    }
}

pub fn devices() -> Vec<Device> {
    let _com = Com::new();
    let all = || -> Result<Vec<Device>> {
        let list = enumerator()?;
        let usual = find(&list, "default").and_then(|d| id(&d)).ok();
        // Only outputs that are plugged in.
        let found = Object::new(|out| call!(list, 3, 0 => c_int, 1 => u32, out => *mut *mut c_void))?;
        let mut count = 0;
        check(call!(found, 3, &mut count => *mut u32))?;
        let mut all = Vec::new();
        for n in 0..count {
            let Ok(device) = Object::new(|out| call!(found, 4, n => u32, out => *mut *mut c_void)) else { continue };
            let Ok(id) = id(&device) else { continue };
            all.push(Device {
                name: name(&device).unwrap_or_else(|_| id.clone()),
                channels: channels(&device).unwrap_or(0),
                default: Some(&id) == usual.as_ref(),
                id,
            });
        }
        Ok(all)
    };
    all().unwrap_or_default()
}

struct Output {
    /// The id of the device, to notice when the Windows default device is another one.
    id: String,
    // Released in this order, and COM last.
    clock: Object,
    render: Object,
    client: Object,
    room: OwnedHandle,
    _com: Com,
    rate: f64,
    /// Bytes for one sample in all channels.
    align: usize,
    /// This much fits in the queue.
    size: u32,
    started: bool,
    /// Everything written, in audio samples.
    written: u64,
    ticks: f64,
    /// Seconds that the clock has run without anything playing.
    ahead: f64,
    empty_since: Option<Instant>,
}

impl Output {
    /// With `packed` the device gets it untouched, and nobody else may use the device meanwhile.
    fn open(device: &str, format: Format, packed: Option<Kind>) -> Result<Self> {
        let com = Com::new();
        let device = find(&enumerator()?, device)?;
        let id = id(&device)?;
        let mut client = client(&device)?;
        let bits = if packed.is_some() { 16 } else { 32 };
        let align = bits / 8 * format.channels as u16;
        let wave = Wave {
            tag: 0xfffe, channels: format.channels as u16, rate: format.rate, bytes_per_second: format.rate * u32::from(align),
            align, bits, extra: if packed.is_some() { 34 } else { 22 }, valid_bits: bits, kind: packed.map_or(FLOAT, packed_kind),
            inner_rate: if packed == Some(Kind::Eac3) { format.rate / 4 } else { format.rate }, inner_channels: 6, inner_bytes_per_second: 0,
            speakers: match format.channels {
                1 => 0x4,
                2 => 0x3,
                6 => 0x3f,
                8 => 0x63f,
                _ => 0,
            },
        };
        let mut length = LATENCY.as_nanos() as i64 / 100;
        let (alone, flags) = if packed.is_some() { (1, 0) } else { (0, FLAGS) };
        let begin = |client: &Object, length: i64| {
            call!(client, 3, alone => c_int, flags => u32, length => i64, 0 => i64, &wave => *const Wave, null() => *const Guid)
        };
        let mut size = 0;
        let mut code = begin(&client, length);
        if code == UNEVEN {
            check(call!(client, 4, &mut size => *mut u32))?;
            length = (1e7 * f64::from(size) / f64::from(format.rate)).round() as i64;
            client = self::client(&device)?;
            code = begin(&client, length);
        }
        if code == UNKNOWN && packed.is_some() {
            return Err("the audio output does not take that format".into());
        }
        check(code)?;
        // SAFETY: a new event, owned from here on.
        let room = unsafe {
            let handle = CreateEventW(null(), 0, 0, null());
            if handle.is_null() {
                return Err(std::io::Error::last_os_error().to_string());
            }
            OwnedHandle::from_raw_handle(handle)
        };
        if packed.is_none() {
            check(call!(client, 13, room.as_raw_handle() => *mut c_void))?;
        }
        let mut ticks = 0;
        check(call!(client, 4, &mut size => *mut u32))?;
        let render = Object::new(|out| call!(client, 14, &RENDER => *const Guid, out => *mut *mut c_void))?;
        let clock = Object::new(|out| call!(client, 14, &CLOCK => *const Guid, out => *mut *mut c_void))?;
        check(call!(clock, 3, &mut ticks => *mut u64))?;
        Ok(Self {
            id, clock, render, client, room, _com: com, rate: f64::from(format.rate), align: align.into(), size,
            started: false, written: 0, ticks: ticks.max(1) as f64, ahead: 0.0, empty_since: None,
        })
    }

    fn padding(&self) -> Result<u32> {
        let mut padding = 0;
        check(call!(self.client, 6, &mut padding => *mut u32))?;
        Ok(padding.min(self.size))
    }

    /// Accepts as much as there is room for, at least something. Returns how much in audio samples.
    fn write(&mut self, data: &[u8]) -> Result<usize> {
        let since = Instant::now();
        let room = loop {
            let room = self.size - self.padding()?;
            if room > 0 {
                break room;
            }
            self.start()?;
            // SAFETY: the event is open. It only comes when the device is shared with others.
            unsafe { WaitForSingleObject(self.room.as_raw_handle(), 50) };
            if since.elapsed() > STUCK {
                return Err("the audio device is not moving".into());
            }
        };
        let frames = (room as usize).min(data.len() / self.align);
        let mut to: *mut u8 = null_mut();
        check(call!(self.render, 3, frames as u32 => u32, &mut to => *mut *mut u8))?;
        // SAFETY: Windows promises room for `frames` samples in all channels.
        unsafe { to.copy_from_nonoverlapping(data.as_ptr(), frames * self.align) };
        check(call!(self.render, 4, frames as u32 => u32, 0 => u32))?;
        self.written += frames as u64;
        self.empty_since = None;
        Ok(frames)
    }

    fn start(&mut self) -> Result<()> {
        if !std::mem::replace(&mut self.started, true) {
            check(call!(self.client, 10))?;
        }
        Ok(())
    }

    /// Seconds in the queue and on the way to the speakers.
    fn delay(&mut self) -> f64 {
        let (mut position, mut at) = (0u64, 0u64);
        let Ok(padding) = self.padding() else { return 0.0 };
        if call!(self.clock, 4, &mut position => *mut u64, &mut at => *mut u64) < 0 {
            return 0.0;
        }
        let queued = f64::from(padding) / self.rate;
        let mut left = self.written as f64 / self.rate - position as f64 / self.ticks + self.ahead;
        if left < queued {
            // The clock went on while the queue was empty.
            self.ahead += queued - left;
            left = queued;
        }
        if padding == 0 {
            // The clock does not always reach all the way to the end.
            if self.empty_since.get_or_insert_with(Instant::now).elapsed() > TAIL {
                return 0.0;
            }
        }
        if self.started {
            left -= since(at);
        }
        left.max(0.0)
    }
}

/// Seconds since `at`, which is in 100 ns.
fn since(at: u64) -> f64 {
    let (mut now, mut per_second) = (0, 0);
    // SAFETY: writes to valid pointers and cannot fail.
    unsafe {
        QueryPerformanceCounter(&mut now);
        QueryPerformanceFrequency(&mut per_second);
    }
    (now as f64 / per_second.max(1) as f64 - at as f64 / 1e7).clamp(0.0, 0.05)
}

/// The audio device as the player uses it: opened when the format is known. Only used in one thread.
pub struct Card {
    device: String,
    output: Option<Output>,
    format: Option<Format>,
    paused: bool,
    /// When we last checked whether the default device is another one.
    looked: Instant,
}

impl Card {
    /// `device` is an id from Windows, or `default`.
    pub fn new(device: &str) -> Self {
        Self { device: device.into(), output: None, format: None, paused: false, looked: Instant::now() }
    }

    /// Has the user changed the Windows default device?
    fn moved(&mut self) -> bool {
        if !matches!(&*self.device, "" | "default") || self.looked.elapsed() < LOOK {
            return false;
        }
        self.looked = Instant::now();
        let usual = enumerator().and_then(|list| id(&find(&list, "default")?));
        self.output.as_ref().is_some_and(|o| usual.is_ok_and(|id| id != o.id))
    }

    fn try_write(&mut self, data: &mut &[u8]) -> Result<()> {
        let Some(output) = &mut self.output else { return Ok(()) };
        while data.len() >= output.align {
            let frames = output.write(data)?;
            *data = &data[frames * output.align..];
            if !self.paused {
                output.start()?;
            }
        }
        Ok(())
    }
}

impl Sink for Card {
    fn channels(&mut self) -> usize {
        let _com = Com::new();
        enumerator().and_then(|list| channels(&find(&list, &self.device)?)).unwrap_or(2)
    }

    fn pass(&mut self, line: Line) -> Result<()> {
        self.output = None;
        self.output = Some(Output::open(&self.device, line.format, Some(line.kind))?);
        Ok(())
    }

    fn write_raw(&mut self, mut data: &[u8]) -> Result<()> {
        if self.moved() {
            return Err("Windows has switched audio device".into());
        }
        self.try_write(&mut data)
    }

    fn configure(&mut self, format: Format) -> Result<()> {
        if let Some(mut old) = self.output.take() {
            let start = Instant::now();
            while old.started && !self.paused && old.delay() > 0.0 && start.elapsed() < 2 * LATENCY + TAIL {
                std::thread::sleep(Duration::from_millis(5));
            }
        }
        self.output = Some(Output::open(&self.device, format, None)?);
        self.format = Some(format);
        Ok(())
    }

    fn write(&mut self, samples: &[f32]) -> Result<()> {
        // SAFETY: numbers without padding, and all bits are valid bytes.
        let mut data = unsafe { std::slice::from_raw_parts(samples.as_ptr().cast::<u8>(), size_of_val(samples)) };
        if let Some(format) = self.format
            && self.moved()
        {
            self.configure(format)?;
        }
        if self.try_write(&mut data).is_ok() {
            return Ok(());
        }
        // For example headphones that were unplugged. Windows then has another device.
        self.output = None;
        if let Some(format) = self.format {
            self.output = Some(Output::open(&self.device, format, None)?);
        }
        self.try_write(&mut data)
    }

    fn delay(&mut self) -> f64 {
        self.output.as_mut().map_or(0.0, Output::delay)
    }

    fn flush(&mut self) {
        let Some(output) = &mut self.output else { return };
        call!(output.client, 11);
        call!(output.client, 12);
        // The clock also starts over, and the device starts at the next piece.
        (output.started, output.written, output.ahead) = (false, 0, 0.0);
    }

    fn pause(&mut self, paused: bool) {
        self.paused = paused;
        let Some(output) = &mut self.output else { return };
        if paused {
            call!(output.client, 11);
            output.started = false;
        } else if output.written > 0 {
            let _ = output.start();
        }
    }
}
