#[cfg(target_os = "android")]
mod aaudio;
pub mod aac;
pub mod ac3;
pub mod alac;
pub mod atmos;
#[cfg(target_os = "linux")]
mod alsa;
pub(crate) mod bits;
#[cfg(target_vendor = "apple")]
mod coreaudio;
mod dct;
pub mod decoder;
pub mod dts;
pub mod effects;
pub mod flac;
pub mod layout;
pub(crate) mod md5;
pub mod mix;
pub mod mlp;
pub mod mp2;
pub mod mp3;
pub mod opus;
pub mod output;
pub mod passthrough;
pub mod pcm;
#[cfg(target_os = "linux")]
mod pulseaudio;
pub(crate) mod resample;
pub mod scope;
pub mod silent;
pub mod stretch;
pub(crate) mod urgent;
pub mod vorbis;
#[cfg(windows)]
mod wasapi;
pub mod wma;
pub mod wmalossless;
pub mod wmapro;

/// The system's own way to reach the audio devices.
#[cfg(target_os = "android")]
use aaudio as system;
#[cfg(target_os = "linux")]
use alsa as system;
#[cfg(target_vendor = "apple")]
use coreaudio as system;
#[cfg(windows)]
use wasapi as system;

/// The computer's audio device. Takes 1, 2, 6 or 8 channels in WAV order.
pub use system::Card;
use mix::Settings;
use mp2::Format;
use passthrough::Line;

/// Something that plays audio at its own pace.
pub trait Sink {
    fn configure(&mut self, format: Format) -> Result<(), String>;
    /// Waits until everything is accepted, but not until it has been heard.
    fn write(&mut self, samples: &[f32]) -> Result<(), String>;
    /// Opens for audio that is to arrive untouched, instead of `configure`. The error says why
    /// it is not possible, and then nothing is open.
    fn pass(&mut self, _: Line) -> Result<(), String> {
        Err("the output only takes ordinary sound".into())
    }
    /// Like `write`, after `pass`. On an error the output only takes ordinary audio again.
    fn write_raw(&mut self, _: &[u8]) -> Result<(), String> {
        Err("the output only takes ordinary sound".into())
    }
    /// Seconds of audio that are accepted but have not been heard yet.
    fn delay(&mut self) -> f64;
    fn pause(&mut self, paused: bool);
    /// Throws away what is accepted but has not been heard.
    fn flush(&mut self);
    /// How many times the device itself has noticed that it ran out of audio.
    fn underruns(&mut self) -> u64 {
        0
    }
    /// This many channels can be heard separately.
    fn channels(&mut self) -> usize {
        2
    }
    /// How the audio is to be when it gets here. Can change at any time.
    fn settings(&mut self) -> Settings {
        Settings::default()
    }
}

/// The base-ten logarithm, computed in f64: otherwise `log10f`, `asinf` and `sinh` require a Linux
/// from 2026.
pub(crate) fn decimal(x: f32) -> f32 {
    f64::from(x).log10() as f32
}
