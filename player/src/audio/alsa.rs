//! Audio output through the system's libasound.
use super::output::Device;
use super::passthrough::Line;
use super::{Sink, mp2::Format, pulseaudio};
use crate::library::library;
use std::ffi::{CStr, CString, c_char, c_int, c_long, c_uint, c_ulong, c_void};
use std::time::{Duration, Instant};

library! { "ALSA" in &[c"libasound.so.2", c"libasound.so"];
    fn snd_pcm_open(pcm: *mut *mut c_void, name: *const c_char, stream: c_int, mode: c_int) -> c_int;
    fn snd_pcm_hw_params_malloc(out: *mut *mut c_void) -> c_int;
    fn snd_pcm_hw_params_free(params: *mut c_void);
    fn snd_pcm_hw_params_any(pcm: *mut c_void, params: *mut c_void) -> c_int;
    fn snd_pcm_hw_params_set_rate_resample(pcm: *mut c_void, params: *mut c_void, on: c_uint) -> c_int;
    fn snd_pcm_hw_params_set_access(pcm: *mut c_void, params: *mut c_void, access: c_int) -> c_int;
    fn snd_pcm_hw_params_set_format(pcm: *mut c_void, params: *mut c_void, format: c_int) -> c_int;
    fn snd_pcm_hw_params_set_channels(pcm: *mut c_void, params: *mut c_void, channels: c_uint) -> c_int;
    fn snd_pcm_hw_params_set_rate(pcm: *mut c_void, params: *mut c_void, rate: c_uint, way: c_int) -> c_int;
    fn snd_pcm_hw_params_set_period_time_near(pcm: *mut c_void, params: *mut c_void, us: *mut c_uint, way: *mut c_int) -> c_int;
    fn snd_pcm_hw_params_set_buffer_time_near(pcm: *mut c_void, params: *mut c_void, us: *mut c_uint, way: *mut c_int) -> c_int;
    fn snd_pcm_hw_params(pcm: *mut c_void, params: *mut c_void) -> c_int;
    fn snd_pcm_sw_params_malloc(out: *mut *mut c_void) -> c_int;
    fn snd_pcm_sw_params_free(params: *mut c_void);
    fn snd_pcm_sw_params_current(pcm: *mut c_void, params: *mut c_void) -> c_int;
    fn snd_pcm_sw_params_set_start_threshold(pcm: *mut c_void, params: *mut c_void, frames: c_ulong) -> c_int;
    fn snd_pcm_sw_params(pcm: *mut c_void, params: *mut c_void) -> c_int;
    fn snd_pcm_writei(pcm: *mut c_void, buffer: *const c_void, frames: c_ulong) -> c_long;
    fn snd_pcm_recover(pcm: *mut c_void, error: c_int, silent: c_int) -> c_int;
    fn snd_pcm_drain(pcm: *mut c_void) -> c_int;
    fn snd_pcm_delay(pcm: *mut c_void, frames: *mut c_long) -> c_int;
    fn snd_pcm_pause(pcm: *mut c_void, enable: c_int) -> c_int;
    fn snd_pcm_drop(pcm: *mut c_void) -> c_int;
    fn snd_pcm_prepare(pcm: *mut c_void) -> c_int;
    fn snd_pcm_close(pcm: *mut c_void) -> c_int;
    fn snd_strerror(error: c_int) -> *const c_char;
    fn snd_device_name_hint(card: c_int, kind: *const c_char, hints: *mut *mut *mut c_void) -> c_int;
    fn snd_device_name_get_hint(hint: *const c_void, what: *const c_char) -> *mut c_char;
    fn snd_device_name_free_hint(hints: *mut *mut c_void) -> c_int;
}

unsafe extern "C" {
    fn free(memory: *mut c_void);
}

const PLAYBACK: c_int = 0;
const INTERLEAVED: c_int = 3;
const FLOAT_LE: c_int = 14;
const S16_LE: c_int = 2;
/// The start of the id for what `pulseaudio` finds.
const SERVER: &str = "pulse:";
/// ALSA wants the back ones before the center and the bass: where they are in WAV.
const ORDER: [usize; 8] = [0, 1, 4, 5, 2, 3, 6, 7];
/// This much fits in the device. Whoever feeds it chooses how much is used.
const BUFFER_US: c_uint = 500_000;
/// PipeWire wakes the device's thread this often. With 20 ms there was up to 70 ms of silence in
/// ten seconds when all cores were busy, with 60 none.
const PERIOD_US: c_uint = 60_000;
/// This much must be there before it starts to sound, a fraction of a second.
const START: c_uint = 20;
/// The device got nothing in time.
const EPIPE: c_long = -32;
/// If the queue does not move for this long it is finished.
const STILL: Duration = Duration::from_millis(200);

pub struct Output {
    pcm: *mut c_void,
    channels: usize,
    underruns: u64,
}

fn check(code: c_int) -> Result<(), String> {
    if code >= 0 {
        return Ok(());
    }
    // SAFETY: always gives a static, terminated text.
    Err(unsafe { CStr::from_ptr(snd_strerror(code)) }.to_string_lossy().into_owned())
}

/// The bytes the way ALSA and the sound server want them, with the channels in ALSA's order.
fn as_bytes<T>(samples: &[f32], channels: usize, take: impl FnOnce(&[u8]) -> T) -> T {
    let sorted: Vec<f32>;
    let samples = match channels {
        6 | 8 => {
            sorted = samples.chunks_exact(channels).flat_map(|f| ORDER[..channels].iter().map(|&n| f[n])).collect();
            &sorted[..]
        }
        _ => samples,
    };
    // SAFETY: numbers without gaps, and all bits are valid bytes.
    take(unsafe { std::slice::from_raw_parts(samples.as_ptr().cast(), size_of_val(samples)) })
}

impl Output {
    /// Outputs from PulseAudio and PipeWire reach ALSA through a plugin, which can
    /// be one or the other.
    pub fn open(device: &str, rate: u32, channels: usize) -> Result<Self, String> {
        let Some(name) = device.strip_prefix(SERVER) else { return Self::open_name(device, rate, channels, FLOAT_LE) };
        Self::open_name(&format!("pulse:DEVICE='{name}'"), rate, channels, FLOAT_LE)
            .or_else(|e| Self::open_name(&format!("pipewire:NODE='{name}'"), rate, channels, FLOAT_LE).map_err(|_| e))
    }

    fn open_name(device: &str, rate: u32, channels: usize, format: c_int) -> Result<Self, String> {
        load()?;
        let name = CString::new(device).map_err(|e| e.to_string())?;
        let mut pcm = std::ptr::null_mut();
        // SAFETY: both pointers are valid during the call.
        check(unsafe { snd_pcm_open(&mut pcm, name.as_ptr(), PLAYBACK, 0) })?;
        let output = Self { pcm, channels, underruns: 0 };
        output.prepare(rate, format)?;
        Ok(output)
    }

    /// For audio that is to arrive untouched. Only these names let us tell the receiver
    /// that it is not ordinary audio (IEC 60958-3), and they never convert it.
    fn open_raw(device: &str, line: Line) -> Result<Self, String> {
        let digital = |name: &str| matches!(name.split(':').next(), Some("hdmi" | "iec958" | "spdif"));
        let Format { rate, channels } = line.format;
        let names: &[&str] = match device {
            // Four pairs of channels only exist in HDMI.
            "" | "default" if channels == 2 => &["iec958", "hdmi"],
            "" | "default" => &["hdmi"],
            name if digital(name) => &[name],
            _ => return Err("the audio output is neither HDMI nor S/PDIF".into()),
        };
        let code = match rate {
            32_000 => 0x03,
            44_100 => 0x00,
            48_000 => 0x02,
            176_400 => 0x0c,
            192_000 => 0x0e,
            _ => 0x01, // Not specified.
        };
        let mut result = Err(String::new());
        for name in names {
            let mark = if name.contains(':') { ',' } else { ':' };
            // Not ordinary audio, and may be copied. Then what the source is, and the rate.
            result = Self::open_name(&format!("{name}{mark}AES0=0x06,AES1=0x82,AES2=0x00,AES3={code:#04x}"), rate, channels, S16_LE);
            if result.is_ok() {
                break;
            }
        }
        result
    }

    fn prepare(&self, rate: u32, format: c_int) -> Result<(), String> {
        let (pcm, mut hard, mut soft) = (self.pcm, std::ptr::null_mut(), std::ptr::null_mut());
        let (mut buffer, mut period, null) = (BUFFER_US, PERIOD_US, std::ptr::null_mut());
        // SAFETY: `pcm` is open, and what is created here is released once.
        unsafe {
            check(snd_pcm_hw_params_malloc(&mut hard))?;
            let result = check(snd_pcm_hw_params_any(pcm, hard))
                .and_then(|()| check(snd_pcm_hw_params_set_rate_resample(pcm, hard, (format == FLOAT_LE).into())))
                .and_then(|()| check(snd_pcm_hw_params_set_access(pcm, hard, INTERLEAVED)))
                .and_then(|()| check(snd_pcm_hw_params_set_format(pcm, hard, format)))
                .and_then(|()| check(snd_pcm_hw_params_set_channels(pcm, hard, self.channels as c_uint)))
                .and_then(|()| check(snd_pcm_hw_params_set_rate(pcm, hard, rate, 0)))
                .and_then(|()| check(snd_pcm_hw_params_set_buffer_time_near(pcm, hard, &mut buffer, null)))
                .and_then(|()| check(snd_pcm_hw_params_set_period_time_near(pcm, hard, &mut period, null)))
                .and_then(|()| check(snd_pcm_hw_params(pcm, hard)));
            snd_pcm_hw_params_free(hard);
            result?;
            check(snd_pcm_sw_params_malloc(&mut soft))?;
            let result = check(snd_pcm_sw_params_current(pcm, soft))
                .and_then(|()| check(snd_pcm_sw_params_set_start_threshold(pcm, soft, (rate / START).into())))
                .and_then(|()| check(snd_pcm_sw_params(pcm, soft)));
            snd_pcm_sw_params_free(soft);
            result
        }
    }

    /// Waits until the audio device has accepted everything.
    pub fn write(&mut self, samples: &[f32]) -> Result<(), String> {
        let channels = self.channels;
        as_bytes(samples, channels, |bytes| self.write_bytes(bytes, 4 * channels))
    }

    /// With `size` bytes for one sample in all channels.
    fn write_bytes(&mut self, mut data: &[u8], size: usize) -> Result<(), String> {
        while data.len() >= size {
            // SAFETY: the buffer holds this many samples in all channels.
            let written = unsafe { snd_pcm_writei(self.pcm, data.as_ptr().cast(), (data.len() / size) as c_ulong) };
            if written < 0 {
                self.underruns += u64::from(written == EPIPE);
                // SAFETY: `pcm` is open.
                check(unsafe { snd_pcm_recover(self.pcm, written as c_int, 1) })?;
            } else {
                data = &data[written as usize * size..];
            }
        }
        Ok(())
    }

    /// Finishes playing what is in the queue.
    pub fn drain(&mut self) {
        // SAFETY: `pcm` is open.
        unsafe { snd_pcm_drain(self.pcm) };
    }
}

impl Drop for Output {
    fn drop(&mut self) {
        // SAFETY: closed once, here.
        unsafe { snd_pcm_close(self.pcm) };
    }
}

/// The audio device the way the player uses it: opened when the format is known.
pub struct Card {
    device: String,
    output: Option<(Output, Format)>,
    /// The sound server itself takes what is to arrive untouched, and other audio when ALSA cannot reach it.
    server: Option<pulseaudio::Stream>,
    /// Ordinary audio goes to the server with this many channels.
    plain: Option<usize>,
    /// The device cannot pause, so the queue was thrown away.
    dropped: bool,
    paused: bool,
    /// How long the queue was when it last changed, and when.
    seen: Option<(c_long, Instant)>,
}

impl Card {
    pub fn new(device: &str) -> Self {
        Self { device: device.into(), output: None, server: None, plain: None, dropped: false, paused: false, seen: None }
    }
}

impl Card {
    /// PipeWire does not always count down to zero when nothing more is coming. If the queue stands still
    /// it is finished.
    fn moving(&mut self, queued: c_long, left: f64) -> f64 {
        match self.seen {
            _ if self.paused => self.seen = None,
            Some((last, since)) if last == queued => {
                if since.elapsed() > STILL {
                    return 0.0;
                }
            }
            _ => self.seen = Some((queued, Instant::now())),
        }
        left
    }
}

/// The outputs in PulseAudio or PipeWire, otherwise ALSA's own.
pub fn devices() -> Vec<Device> {
    match pulseaudio::sinks() {
        Some(mut sinks) => {
            sinks.iter_mut().for_each(|s| s.id.insert_str(0, SERVER));
            sinks
        }
        None => hints(),
    }
}

/// The number of channels that the name promises. Otherwise we do not know: most devices say
/// that they take eight, even when only two are heard.
fn promised(device: &str) -> usize {
    match device.split(':').next() {
        Some("surround51") => 6,
        Some("surround71") => 8,
        _ => 0,
    }
}

fn hints() -> Vec<Device> {
    let mut found = Vec::new();
    let mut hints: *mut *mut c_void = std::ptr::null_mut();
    // SAFETY: the list ends with null and is released once, as is every text.
    unsafe {
        if load().is_err() || snd_device_name_hint(-1, c"pcm".as_ptr(), &mut hints) < 0 {
            return found;
        }
        let read = |hint: *mut c_void, what: &CStr| {
            let text = snd_device_name_get_hint(hint, what.as_ptr());
            (!text.is_null()).then(|| {
                let read = CStr::from_ptr(text).to_string_lossy().into_owned();
                free(text.cast());
                read
            })
        };
        let mut next = hints;
        while !(*next).is_null() {
            let hint = *next;
            next = next.add(1);
            // Without a direction it works both ways.
            let Some(id) = read(hint, c"NAME").filter(|_| read(hint, c"IOID").is_none_or(|way| way == "Output")) else { continue };
            // The rest are other ways to the same device.
            let kind = id.split(':').next().unwrap_or_default();
            if id != "default" && !matches!(kind, "sysdefault" | "front" | "surround51" | "surround71" | "hdmi" | "iec958") {
                continue;
            }
            let name = read(hint, c"DESC").map_or_else(|| id.clone(), |d| d.replace('\n', ", "));
            found.push(Device { channels: promised(&id), default: id == "default", id, name });
        }
        snd_device_name_free_hint(hints);
    }
    found
}

impl Sink for Card {
    fn channels(&mut self) -> usize {
        let known = match (self.device.strip_prefix(SERVER), &*self.device) {
            (Some(name), _) => pulseaudio::sinks().and_then(|s| s.into_iter().find(|s| s.id == name)),
            (None, "default" | "pulse" | "pipewire") => pulseaudio::sinks().and_then(|s| s.into_iter().find(|s| s.default)),
            _ => None,
        };
        known.map_or(promised(&self.device), |s| s.channels).max(2)
    }

    fn pass(&mut self, line: Line) -> Result<(), String> {
        (self.output, self.server, self.plain, self.dropped) = (None, None, None, false);
        let server = self.device.strip_prefix(SERVER);
        let usual = matches!(&*self.device, "" | "default" | "pulse" | "pipewire");
        // If there is a sound server it has the device.
        if server.is_some() || usual && pulseaudio::sinks().is_some() {
            self.server = Some(pulseaudio::Stream::open(server, line)?);
        } else {
            self.output = Some((Output::open_raw(&self.device, line)?, line.format));
        }
        Ok(())
    }

    fn write_raw(&mut self, data: &[u8]) -> Result<(), String> {
        self.seen = None;
        if let Some(server) = &mut self.server {
            return server.write(data);
        }
        self.output.as_mut().map_or(Ok(()), |(output, format)| output.write_bytes(data, 2 * format.channels))
    }

    fn configure(&mut self, format: Format) -> Result<(), String> {
        self.dropped = false;
        let plain = self.plain.take().is_some();
        if let Some(mut old) = self.server.take().filter(|_| plain) {
            old.drain();
        }
        if let Some((mut old, _)) = self.output.take() {
            old.drain();
        }
        let error = match Output::open(&self.device, format.rate, format.channels) {
            Ok(output) => {
                self.output = Some((output, format));
                return Ok(());
            }
            Err(error) => error,
        };
        // The plugin that lets ALSA reach the sound server is a package of its own, and can be missing.
        let name = self.device.strip_prefix(SERVER);
        if name.is_none() && !matches!(&*self.device, "" | "default" | "pulse" | "pipewire") {
            return Err(error);
        }
        self.server = Some(pulseaudio::Stream::plain(name, format).map_err(|_| error)?);
        self.plain = Some(format.channels);
        Ok(())
    }

    fn write(&mut self, samples: &[f32]) -> Result<(), String> {
        self.seen = None;
        if let (Some(server), Some(channels)) = (&mut self.server, self.plain) {
            return as_bytes(samples, channels, |bytes| server.write(bytes));
        }
        self.output.as_mut().map_or(Ok(()), |(output, _)| output.write(samples))
    }

    fn underruns(&mut self) -> u64 {
        if let Some(server) = &self.server {
            return server.underruns();
        }
        self.output.as_ref().map_or(0, |(output, _)| output.underruns)
    }

    fn delay(&mut self) -> f64 {
        if let Some(server) = &mut self.server {
            let left = server.delay();
            return if left > 0.0 { self.moving((left * 1e6) as c_long, left) } else { 0.0 };
        }
        let Some((output, format)) = &self.output else { return 0.0 };
        if self.dropped {
            return 0.0; // Not all devices say so themselves.
        }
        let mut frames = 0;
        // SAFETY: `pcm` is open and `frames` is valid during the call.
        let code = unsafe { snd_pcm_delay(output.pcm, &mut frames) };
        if code < 0 || frames <= 0 {
            return 0.0;
        }
        let left = frames as f64 / f64::from(format.rate);
        self.moving(frames, left)
    }

    fn flush(&mut self) {
        if let Some(server) = &mut self.server {
            server.flush();
        }
        let Some((output, _)) = &self.output else { return };
        // SAFETY: `pcm` is open.
        unsafe {
            snd_pcm_drop(output.pcm);
            // During a pause the device has to wait until it is over.
            if !self.paused {
                snd_pcm_prepare(output.pcm);
            }
        }
        self.dropped = self.paused;
    }

    fn pause(&mut self, paused: bool) {
        self.paused = paused;
        if let Some(server) = &mut self.server {
            server.pause(paused);
        }
        let Some((output, _)) = &self.output else { return };
        // SAFETY: `pcm` is open.
        unsafe {
            if paused {
                if snd_pcm_pause(output.pcm, 1) < 0 {
                    snd_pcm_drop(output.pcm);
                    self.dropped = true;
                }
            } else if std::mem::take(&mut self.dropped) {
                snd_pcm_prepare(output.pcm);
            } else {
                snd_pcm_pause(output.pcm, 0);
            }
        }
    }
}
