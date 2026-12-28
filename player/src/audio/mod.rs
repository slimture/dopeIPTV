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

/// Systemets eget sätt att nå ljudkorten.
#[cfg(target_os = "android")]
use aaudio as system;
#[cfg(target_os = "linux")]
use alsa as system;
#[cfg(target_vendor = "apple")]
use coreaudio as system;
#[cfg(windows)]
use wasapi as system;

/// Datorns ljudkort. Tar 1, 2, 6 eller 8 kanaler i WAV-ordning.
pub use system::Card;
use mix::Settings;
use mp2::Format;
use passthrough::Line;

/// Något som spelar ljud i sin egen takt.
pub trait Sink {
    fn configure(&mut self, format: Format) -> Result<(), String>;
    /// Väntar tills allt är mottaget, men inte tills det har hörts.
    fn write(&mut self, samples: &[f32]) -> Result<(), String>;
    /// Öppnar för ljud som ska fram orört, i stället för `configure`. Felet säger varför
    /// det inte går, och då är inget öppet.
    fn pass(&mut self, _: Line) -> Result<(), String> {
        Err("utgången tar bara vanligt ljud".into())
    }
    /// Som `write`, efter `pass`. Vid ett fel tar utgången bara vanligt ljud igen.
    fn write_raw(&mut self, _: &[u8]) -> Result<(), String> {
        Err("utgången tar bara vanligt ljud".into())
    }
    /// Sekunder av ljud som är mottaget men inte har hörts än.
    fn delay(&mut self) -> f64;
    fn pause(&mut self, paused: bool);
    /// Kastar det som är mottaget men inte har hörts.
    fn flush(&mut self);
    /// Hur många gånger kortet självt har märkt att det blev utan ljud.
    fn underruns(&mut self) -> u64 {
        0
    }
    /// Så många kanaler som går att höra var för sig.
    fn channels(&mut self) -> usize {
        2
    }
    /// Hur ljudet ska vara när det kommer hit. Kan ändras när som helst.
    fn settings(&mut self) -> Settings {
        Settings::default()
    }
}

/// Tiologaritmen, räknad i f64: `log10f`, `asinf` och `sinh` kräver annars en Linux från 2026.
pub(crate) fn decimal(x: f32) -> f32 {
    f64::from(x).log10() as f32
}
