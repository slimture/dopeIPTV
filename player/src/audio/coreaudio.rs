//! Audio output on macOS, iOS and tvOS with Audio Queue. On iOS and tvOS the host app must
//! set up and start its AVAudioSession itself.
use super::{Sink, mp2::Format};
use std::collections::VecDeque;
use std::ffi::c_void;
use std::ptr::{null, null_mut};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::time::{Duration, Instant};

/// AudioStreamBasicDescription.
#[repr(C)]
struct Description {
    rate: f64,
    kind: u32,
    flags: u32,
    bytes_per_packet: u32,
    frames_per_packet: u32,
    bytes_per_frame: u32,
    channels: u32,
    bits: u32,
    reserved: u32,
}

/// AudioQueueBuffer.
#[repr(C)]
struct Buffer {
    capacity: u32,
    data: *mut c_void,
    size: u32,
    user: *mut c_void,
    packet_capacity: u32,
    packets: *mut c_void,
    packet_count: u32,
}

/// AudioTimeStamp.
#[repr(C)]
struct Stamp {
    sample: f64,
    host: u64,
    scale: f64,
    word: u64,
    smpte: [u32; 6],
    valid: u32,
    reserved: u32,
}

type Done = unsafe extern "C" fn(*mut c_void, *mut c_void, *mut Buffer);

#[link(name = "AudioToolbox", kind = "framework")]
unsafe extern "C" {
    fn AudioQueueNewOutput(
        format: *const Description, done: Done, user: *const c_void, run_loop: *const c_void, mode: *const c_void, flags: u32,
        queue: *mut *mut c_void,
    ) -> i32;
    fn AudioQueueAllocateBuffer(queue: *mut c_void, size: u32, out: *mut *mut Buffer) -> i32;
    fn AudioQueueEnqueueBuffer(queue: *mut c_void, buffer: *mut Buffer, count: u32, packets: *const c_void) -> i32;
    fn AudioQueueStart(queue: *mut c_void, at: *const c_void) -> i32;
    fn AudioQueuePause(queue: *mut c_void) -> i32;
    fn AudioQueueStop(queue: *mut c_void, now: u8) -> i32;
    fn AudioQueueDispose(queue: *mut c_void, now: u8) -> i32;
    fn AudioQueueGetCurrentTime(queue: *mut c_void, line: *const c_void, out: *mut Stamp, broken: *mut u8) -> i32;
    fn AudioQueueSetProperty(queue: *mut c_void, what: u32, data: *const c_void, size: u32) -> i32;
}

/// AudioChannelLayout without descriptions of its own.
#[repr(C)]
struct Layout {
    tag: u32,
    map: u32,
    count: u32,
    /// Room for the first description, which is not used.
    unused: [u32; 5],
}

const PCM: u32 = u32::from_be_bytes(*b"lpcm");
/// Floats, tightly packed.
const FLOAT: u32 = 1 | 8;
/// Half a second fits. Whoever feeds the device chooses how much is used.
const BUFFERS: usize = 24;
const FRAMES: usize = 1024;
/// If the device accepts nothing for this long it is broken.
const STUCK: Duration = Duration::from_secs(2);

fn check(status: i32) -> Result<(), String> {
    if status == 0 { Ok(()) } else { Err(format!("Core Audio, error {status}")) }
}

/// The buffers that the system is done with.
struct Shared {
    free: Mutex<VecDeque<usize>>,
    changed: Condvar,
}

impl Shared {
    fn free(&self) -> MutexGuard<'_, VecDeque<usize>> {
        self.free.lock().unwrap_or_else(|e| e.into_inner())
    }
}

/// Called from the system's own thread.
unsafe extern "C" fn done(shared: *mut c_void, _: *mut c_void, buffer: *mut Buffer) {
    // SAFETY: `Output` keeps it alive until the queue is closed.
    let shared = unsafe { &*shared.cast::<Shared>() };
    shared.free().push_back(buffer.expose_provenance());
    shared.changed.notify_all();
}

struct Output {
    queue: *mut c_void,
    shared: Arc<Shared>,
    rate: f64,
    channels: usize,
    started: bool,
    /// Everything that is written, in samples, and where on the queue's clock it started.
    written: f64,
    offset: f64,
}

impl Output {
    fn open(device: &str, format: Format) -> Result<Self, String> {
        let bytes = 4 * format.channels as u32;
        let description = Description {
            rate: f64::from(format.rate), kind: PCM, flags: FLOAT, bytes_per_packet: bytes, frames_per_packet: 1, bytes_per_frame: bytes,
            channels: format.channels as u32, bits: 32, reserved: 0,
        };
        let shared = Arc::new(Shared { free: Mutex::default(), changed: Condvar::new() });
        let mut queue = null_mut();
        // SAFETY: the pointers are valid during the call, and `shared` until the queue is closed.
        check(unsafe { AudioQueueNewOutput(&description, done, Arc::as_ptr(&shared).cast(), null(), null(), 0, &mut queue) })?;
        let output = Self { queue, shared, rate: description.rate, channels: format.channels, started: false, written: 0.0, offset: 0.0 };
        output.choose(device)?;
        let tag = match format.channels {
            6 => 121 << 16 | 6, // MPEG 5.1 A: as in WAV.
            8 => 128 << 16 | 8, // MPEG 7.1 C: the sides before the back ones, see `write`.
            _ => 0,
        };
        if tag != 0 {
            const LAYOUT: u32 = u32::from_be_bytes(*b"aqcl");
            let layout = Layout { tag, map: 0, count: 0, unused: [0; 5] };
            // SAFETY: the property is such a structure, and it is valid during the call.
            check(unsafe { AudioQueueSetProperty(queue, LAYOUT, (&raw const layout).cast(), size_of::<Layout>() as u32) })?;
        }
        for _ in 0..BUFFERS {
            let mut buffer = null_mut();
            // SAFETY: the queue is open and owns the buffer.
            check(unsafe { AudioQueueAllocateBuffer(queue, FRAMES as u32 * bytes, &mut buffer) })?;
            output.shared.free().push_back(buffer.expose_provenance());
        }
        Ok(output)
    }

    /// `device` is the UID of the device.
    #[cfg(target_os = "macos")]
    fn choose(&self, device: &str) -> Result<(), String> {
        if matches!(device, "" | "default") {
            return Ok(());
        }
        const DEVICE: u32 = u32::from_be_bytes(*b"aqcd");
        let name = crate::apple::text(device).ok_or("wrong name")?;
        // The queue accepts any name and then plays on another device.
        if !devices().iter().any(|d| d.id == device) {
            return Err(format!("the audio device {device} does not exist"));
        }
        // SAFETY: the property is a pointer to a text.
        check(unsafe { AudioQueueSetProperty(self.queue, DEVICE, (&raw const name.0).cast(), size_of::<usize>() as u32) })
    }

    /// Here the system and the user choose.
    #[cfg(not(target_os = "macos"))]
    fn choose(&self, _: &str) -> Result<(), String> {
        Ok(())
    }

    fn waiting(&self) -> usize {
        BUFFERS - self.shared.free().len().min(BUFFERS)
    }

    /// The queue's clock, in samples. Zero before it has started.
    fn now(&self) -> f64 {
        let mut stamp = Stamp { sample: 0.0, host: 0, scale: 0.0, word: 0, smpte: [0; 6], valid: 0, reserved: 0 };
        // SAFETY: the pointers are valid during the call.
        let status = unsafe { AudioQueueGetCurrentTime(self.queue, null(), &mut stamp, null_mut()) };
        if status == 0 && stamp.valid & 1 != 0 { stamp.sample.max(0.0) } else { 0.0 }
    }

    fn start(&mut self) -> Result<(), String> {
        if !self.started {
            // SAFETY: the queue is open.
            check(unsafe { AudioQueueStart(self.queue, null()) })?;
            self.started = true;
        }
        Ok(())
    }

    /// Accepts what fits in a buffer, and gives how much in samples.
    fn write(&mut self, samples: &[f32]) -> Result<usize, String> {
        let since = Instant::now();
        let mut free = self.shared.free();
        let buffer = loop {
            if let Some(buffer) = free.pop_front() {
                break std::ptr::with_exposed_provenance_mut::<Buffer>(buffer);
            }
            if since.elapsed() > STUCK {
                return Err("the audio device is not moving".into());
            }
            free = self.shared.changed.wait_timeout(free, Duration::from_millis(50)).unwrap_or_else(|e| e.into_inner()).0;
        };
        let empty = free.len() + 1 == BUFFERS;
        drop(free);
        if empty {
            // The clock went on while the queue was empty.
            self.offset = self.now() - self.written;
        }
        let frames = FRAMES.min(samples.len() / self.channels);
        // SAFETY: the buffer is ours until it is put in the queue, and holds `FRAMES`.
        unsafe {
            let to = (*buffer).data.cast::<f32>();
            to.copy_from_nonoverlapping(samples.as_ptr(), frames * self.channels);
            if self.channels == 8 {
                let to = std::slice::from_raw_parts_mut(to, frames * 8);
                to.chunks_exact_mut(8).for_each(|f| f[4..].rotate_left(2));
            }
            (*buffer).size = (frames * self.channels * 4) as u32;
            check(AudioQueueEnqueueBuffer(self.queue, buffer, 0, null()))?;
        }
        self.written += frames as f64;
        Ok(frames)
    }

    fn delay(&self) -> f64 {
        if self.waiting() == 0 { 0.0 } else { ((self.written + self.offset - self.now()) / self.rate).clamp(0.0, 1.0) }
    }
}

impl Drop for Output {
    fn drop(&mut self) {
        // SAFETY: closed once. After that `done` is no longer called.
        unsafe { AudioQueueDispose(self.queue, 1) };
    }
}

/// The audio device the way the player uses it: opened when the format is known.
pub struct Card {
    device: String,
    output: Option<Output>,
    format: Option<Format>,
    /// What was left when it was paused. The clock cannot be read then.
    paused: Option<f64>,
}

impl Card {
    /// `device` is a UID on macOS, or `default`.
    pub fn new(device: &str) -> Self {
        Self { device: device.into(), output: None, format: None, paused: None }
    }

    fn try_write(&mut self, samples: &mut &[f32]) -> Result<(), String> {
        let Some(output) = &mut self.output else { return Ok(()) };
        while samples.len() >= output.channels {
            let frames = output.write(samples)?;
            *samples = &samples[frames * output.channels..];
            if self.paused.is_none() {
                output.start()?;
            }
        }
        Ok(())
    }
}

/// The number of channels the audio is output in. On iOS and tvOS only the host app's
/// AVAudioSession knows it, so there the app has to ask for surround.
#[cfg(not(target_os = "macos"))]
fn channels(_: &str) -> usize {
    2
}

#[cfg(target_os = "macos")]
fn channels(device: &str) -> usize {
    let usual = matches!(device, "" | "default");
    devices().iter().find(|d| if usual { d.default } else { d.id == device }).map_or(2, |d| d.channels)
}

#[cfg(not(target_os = "macos"))]
/// Here the system and the user choose.
pub fn devices() -> Vec<super::output::Device> {
    vec![super::output::Device { id: "default".into(), name: "The system's choice".into(), channels: 0, default: true }]
}

#[cfg(target_os = "macos")]
pub use list::devices;

#[cfg(target_os = "macos")]
mod list {
    use super::super::output::Device;
    use crate::apple::{Object, read};
    use std::ffi::c_void;
    use std::ptr::null;

    /// AudioObjectPropertyAddress.
    #[repr(C)]
    struct Address {
        what: u32,
        scope: u32,
        element: u32,
    }

    #[link(name = "CoreAudio", kind = "framework")]
    unsafe extern "C" {
        fn AudioObjectGetPropertyDataSize(object: u32, address: *const Address, size: u32, with: *const c_void, out: *mut u32) -> i32;
        fn AudioObjectGetPropertyData(
            object: u32, address: *const Address, size: u32, with: *const c_void, room: *mut u32, out: *mut c_void,
        ) -> i32;
    }

    const SYSTEM: u32 = 1;

    /// A property as words of 32 bits. Empty if it is missing.
    fn property(object: u32, what: &[u8; 4], scope: &[u8; 4]) -> Vec<u32> {
        let address = Address { what: u32::from_be_bytes(*what), scope: u32::from_be_bytes(*scope), element: 0 };
        let mut size = 0;
        // SAFETY: the pointers are valid during the calls, and the buffer is at least as large as stated.
        unsafe {
            if AudioObjectGetPropertyDataSize(object, &address, 0, null(), &mut size) != 0 {
                return Vec::new();
            }
            // Aligned to eight bytes, since there can be pointers in the answer.
            let mut data = vec![0u64; (size as usize).div_ceil(8)];
            if AudioObjectGetPropertyData(object, &address, 0, null(), &mut size, data.as_mut_ptr().cast()) != 0 {
                return Vec::new();
            }
            data.iter().flat_map(|v| [*v as u32, (*v >> 32) as u32]).take(size as usize / 4).collect()
        }
    }

    fn text(object: u32, what: &[u8; 4]) -> Option<String> {
        let words = property(object, what, b"glob");
        let raw = u64::from(*words.first()?) | u64::from(*words.get(1)?) << 32;
        // A CFString that we are to release.
        read(&Object::new(std::ptr::with_exposed_provenance(raw as usize))?)
    }

    pub fn devices() -> Vec<Device> {
        let default = property(SYSTEM, b"dOut", b"glob").first().copied();
        let all = property(SYSTEM, b"dev#", b"glob").into_iter();
        all.filter_map(|object| {
            // AudioBufferList: count, padding, and for each one channels, size and pointer.
            let buffers = property(object, b"slay", b"outp");
            let count = *buffers.first()? as usize;
            let channels: usize = buffers.get(2..)?.chunks(4).take(count).map(|b| b[0] as usize).sum();
            let id = text(object, b"uid ").filter(|_| channels > 0)?;
            Some(Device { name: text(object, b"lnam").unwrap_or_else(|| id.clone()), id, channels, default: Some(object) == default })
        })
        .collect()
    }
}

impl Sink for Card {
    fn channels(&mut self) -> usize {
        channels(&self.device)
    }

    fn configure(&mut self, format: Format) -> Result<(), String> {
        if let Some(old) = self.output.take() {
            let since = Instant::now();
            while self.paused.is_none() && old.waiting() > 0 && since.elapsed() < Duration::from_millis(700) {
                std::thread::sleep(Duration::from_millis(5));
            }
        }
        self.format = Some(format);
        self.output = Some(Output::open(&self.device, format)?);
        Ok(())
    }

    fn write(&mut self, mut samples: &[f32]) -> Result<(), String> {
        if self.try_write(&mut samples).is_ok() {
            return Ok(());
        }
        // For example a call that interrupted, or a device that disappeared.
        self.output = None;
        if let Some(format) = self.format {
            self.output = Some(Output::open(&self.device, format)?);
        }
        self.try_write(&mut samples)
    }

    fn delay(&mut self) -> f64 {
        self.paused.or_else(|| Some(self.output.as_ref()?.delay())).unwrap_or(0.0)
    }

    fn flush(&mut self) {
        if let Some(output) = &mut self.output {
            // SAFETY: the queue is open. All buffers come back and the clock starts over.
            unsafe { AudioQueueStop(output.queue, 1) };
            (output.started, output.written, output.offset) = (false, 0.0, 0.0);
        }
        self.paused = self.paused.map(|_| 0.0);
    }

    fn pause(&mut self, paused: bool) {
        self.paused = paused.then(|| self.delay());
        let Some(output) = &mut self.output else { return };
        if paused {
            // SAFETY: the queue is open.
            unsafe { AudioQueuePause(output.queue) };
            output.started = false;
        } else if output.waiting() > 0 {
            let _ = output.start(); // If it fails that shows at the next piece.
        }
    }
}
