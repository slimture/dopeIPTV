//! Ljud ut på Android med AAudio, från Android 8. Bara kompilerat, inte provat.
use super::output::Device;
use super::{Sink, mp2::Format};
use crate::library::library;
use std::ffi::{CStr, c_char, c_int, c_long, c_void};
use std::ptr::null_mut;
use std::time::{Duration, Instant};

library! { "AAudio" in &[c"libaaudio.so"];
    fn AAudio_createStreamBuilder(builder: *mut *mut c_void) -> i32;
    fn AAudio_convertResultToText(code: i32) -> *const c_char;
    fn AAudioStreamBuilder_setDeviceId(builder: *mut c_void, device: i32);
    fn AAudioStreamBuilder_setFormat(builder: *mut c_void, format: i32);
    fn AAudioStreamBuilder_setSampleRate(builder: *mut c_void, rate: i32);
    fn AAudioStreamBuilder_setChannelCount(builder: *mut c_void, channels: i32);
    fn AAudioStreamBuilder_setBufferCapacityInFrames(builder: *mut c_void, frames: i32);
    fn AAudioStreamBuilder_openStream(builder: *mut c_void, stream: *mut *mut c_void) -> i32;
    fn AAudioStreamBuilder_delete(builder: *mut c_void) -> i32;
    fn AAudioStream_close(stream: *mut c_void) -> i32;
    fn AAudioStream_requestStart(stream: *mut c_void) -> i32;
    fn AAudioStream_requestPause(stream: *mut c_void) -> i32;
    fn AAudioStream_setBufferSizeInFrames(stream: *mut c_void, frames: i32) -> i32;
    fn AAudioStream_write(stream: *mut c_void, data: *const c_void, frames: i32, timeout: i64) -> i32;
    fn AAudioStream_getFramesWritten(stream: *mut c_void) -> i64;
    fn AAudioStream_getXRunCount(stream: *mut c_void) -> i32;
    fn AAudioStream_getFramesRead(stream: *mut c_void) -> i64;
    fn AAudioStream_getTimestamp(stream: *mut c_void, clock: c_int, frame: *mut i64, at: *mut i64) -> i32;
}

unsafe extern "C" {
    fn clock_gettime(clock: c_int, out: *mut [c_long; 2]) -> c_int;
}

const FLOAT: i32 = 2;
const MONOTONIC: c_int = 1;
/// Tar kortet inte emot något på så länge är det trasigt.
const STUCK: i64 = 2_000_000_000;
/// Så länge kan det sista höras efter att kön är tom.
const TAIL: Duration = Duration::from_millis(200);

fn check(code: i32) -> Result<i32, String> {
    if code >= 0 {
        return Ok(code);
    }
    // SAFETY: ger alltid en fast, avslutad text.
    Err(unsafe { CStr::from_ptr(AAudio_convertResultToText(code)) }.to_string_lossy().into_owned())
}

struct Output {
    stream: *mut c_void,
    rate: f64,
    channels: usize,
    started: bool,
    empty_since: Option<Instant>,
}

impl Output {
    fn open(device: &str, format: Format) -> Result<Self, String> {
        load()?;
        let (mut builder, mut stream) = (null_mut(), null_mut());
        // SAFETY: byggaren släpps en gång, och strömmen av `Drop`.
        unsafe {
            check(AAudio_createStreamBuilder(&mut builder))?;
            // Ett nummer från AudioDeviceInfo, annars väljer systemet.
            if let Ok(id) = device.parse() {
                AAudioStreamBuilder_setDeviceId(builder, id);
            }
            AAudioStreamBuilder_setFormat(builder, FLOAT);
            AAudioStreamBuilder_setSampleRate(builder, format.rate as i32);
            AAudioStreamBuilder_setChannelCount(builder, format.channels as i32);
            // Plats för en halv sekund, om telefonen går med på det. Den som matar
            // kortet väljer hur mycket som används.
            AAudioStreamBuilder_setBufferCapacityInFrames(builder, format.rate as i32 / 2);
            let opened = check(AAudioStreamBuilder_openStream(builder, &mut stream));
            AAudioStreamBuilder_delete(builder);
            opened?;
            AAudioStream_setBufferSizeInFrames(stream, format.rate as i32 / 2);
        }
        Ok(Self { stream, rate: f64::from(format.rate), channels: format.channels, started: false, empty_since: None })
    }

    fn start(&mut self) -> Result<(), String> {
        if !self.started {
            // SAFETY: strömmen är öppen.
            check(unsafe { AAudioStream_requestStart(self.stream) })?;
            self.started = true;
        }
        Ok(())
    }

    fn delay(&mut self) -> f64 {
        let (mut frame, mut at, mut now) = (0, 0, [0; 2]);
        // SAFETY: strömmen är öppen och pekarna gäller under anropen.
        let (written, read, known) = unsafe {
            clock_gettime(MONOTONIC, &mut now);
            let (written, read) = (AAudioStream_getFramesWritten(self.stream), AAudioStream_getFramesRead(self.stream));
            (written, read, AAudioStream_getTimestamp(self.stream, MONOTONIC, &mut frame, &mut at) == 0)
        };
        if written <= read && self.empty_since.get_or_insert_with(Instant::now).elapsed() > TAIL {
            return 0.0;
        }
        let queued = (written - read).max(0) as f64 / self.rate;
        if !known {
            return queued;
        }
        // Tidsstämpeln är en bit bakåt i tiden.
        let since = (now[0] as f64 - at as f64 / 1e9) + now[1] as f64 / 1e9;
        ((written - frame) as f64 / self.rate - since.clamp(0.0, 1.0)).clamp(0.0, 2.0)
    }
}

impl Drop for Output {
    fn drop(&mut self) {
        // SAFETY: stängs en gång.
        unsafe { AAudioStream_close(self.stream) };
    }
}

/// Listan finns bara i Java, i AudioManager. Kanalerna ligger som i WAV.
pub fn devices() -> Vec<Device> {
    vec![Device { id: "default".into(), name: "Systemets val".into(), channels: 0, default: true }]
}

/// Ljudkortet som spelaren använder det: öppnas när formatet är känt.
pub struct Card {
    device: String,
    output: Option<Output>,
    format: Option<Format>,
    /// Vad som var kvar när det blev paus. Klockan står inte still då.
    paused: Option<f64>,
}

impl Card {
    /// `device` är numret på ett ljudkort i Android, eller `default`.
    pub fn new(device: &str) -> Self {
        Self { device: device.into(), output: None, format: None, paused: None }
    }

    fn try_write(&mut self, samples: &mut &[f32]) -> Result<(), String> {
        let Some(format) = self.format else { return Ok(()) };
        if self.output.is_none() {
            self.output = Some(Output::open(&self.device, format)?);
        }
        let Some(output) = &mut self.output else { return Ok(()) };
        while samples.len() >= output.channels {
            if self.paused.is_none() {
                output.start()?;
            }
            // I små bitar, så att en del kan tas emot innan den spelas.
            let frames = (samples.len() / output.channels).min(output.rate as usize / 50);
            // SAFETY: `samples` rymmer `frames` gånger antalet kanaler.
            let count = check(unsafe { AAudioStream_write(output.stream, samples.as_ptr().cast(), frames as i32, STUCK) })?;
            if count == 0 {
                return Err("ljudkortet står still".into());
            }
            output.empty_since = None;
            *samples = &samples[count as usize * output.channels..];
        }
        Ok(())
    }
}

impl Sink for Card {
    fn underruns(&mut self) -> u64 {
        // SAFETY: strömmen är öppen.
        self.output.as_ref().map_or(0, |output| unsafe { AAudioStream_getXRunCount(output.stream) }.max(0) as u64)
    }

    fn configure(&mut self, format: Format) -> Result<(), String> {
        if let Some(mut old) = self.output.take() {
            let since = Instant::now();
            while self.paused.is_none() && old.delay() > 0.0 && since.elapsed() < 4 * TAIL {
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
        // Till exempel hörlurar som drogs ur. Då finns det ett annat kort.
        self.output = None;
        self.try_write(&mut samples)
    }

    fn delay(&mut self) -> f64 {
        self.paused.or_else(|| Some(self.output.as_mut()?.delay())).unwrap_or(0.0)
    }

    /// Kortet öppnas på nytt vid nästa bit, för att tömma det går olika bra i
    /// olika telefoner.
    fn flush(&mut self) {
        self.output = None;
        self.paused = self.paused.map(|_| 0.0);
    }

    fn pause(&mut self, paused: bool) {
        self.paused = paused.then(|| self.delay());
        let Some(output) = &mut self.output else { return };
        if paused {
            // SAFETY: strömmen är öppen.
            unsafe { AAudioStream_requestPause(output.stream) };
            output.started = false;
        } else {
            let _ = output.start(); // Går det inte märks det vid nästa bit.
        }
    }
}
