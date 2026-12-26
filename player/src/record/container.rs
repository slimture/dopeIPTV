//! Vilken sorts fil det blir, och det som alla sorter har gemensamt.
use super::Unit;
use super::disk::Patch;
use super::options::{Options, Sound};
use super::recode::Target;
use crate::audio::decoder::can_play;
use crate::text;
use crate::demux::{Codec, Track};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Format {
    Ts,
    Mp4,
    /// MP4 i bitar som aldrig skrivs om, för den som tar emot dem löpande.
    Pieces,
    Mkv,
    /// Flera filer: listor, och bitar i fMP4 och WebVTT.
    Hls,
    /// Ett ljud i 16 kHz mono.
    Wav,
    /// Ett spår med text.
    Vtt,
}

impl Format {
    /// Namnet avgör. Allt okänt blir TS.
    pub fn of(path: &str) -> Self {
        let end = std::path::Path::new(path).extension().and_then(|e| e.to_str()).unwrap_or_default().to_ascii_lowercase();
        match &end[..] {
            "mp4" | "m4v" | "m4a" | "mov" => Self::Mp4,
            "mkv" | "mka" | "webm" => Self::Mkv,
            "m3u8" => Self::Hls,
            "wav" => Self::Wav,
            "vtt" => Self::Vtt,
            _ => Self::Ts,
        }
    }

    pub fn named(name: &str) -> Option<Self> {
        [Self::Ts, Self::Mp4, Self::Mkv, Self::Hls, Self::Wav, Self::Vtt].into_iter().find(|f| name.eq_ignore_ascii_case(f.name()))
    }

    /// Så som den ska vara när ingen kan gå tillbaka och ändra i början.
    pub fn flowing(self) -> Self {
        if self == Self::Mp4 { Self::Pieces } else { self }
    }

    /// Vad ljudet ska göras om till, när det inte kan ligga som det är.
    pub fn target(self, track: &Track, options: &Options) -> Option<Target> {
        if !can_play(track.codec) || self == Self::Vtt {
            return None;
        }
        if self == Self::Wav {
            return Some(Target::Speech);
        }
        let plain = track.codec == Codec::Aac && track.audio.is_none_or(|a| a.channels <= 2);
        let sound = options.sound.unwrap_or(if self == Self::Hls { Sound::Fit } else { Sound::Same });
        let again = match sound {
            Sound::Same => false,
            Sound::Fit => !self.takes(track),
            Sound::Aac => !plain || !self.takes(track),
            Sound::Ac3 => track.codec != Codec::Ac3 || !self.takes(track),
            // Den som kan E-AC-3 kan också AC-3.
            Sound::Eac3 => !matches!(track.codec, Codec::Ac3 | Codec::Eac3) || !self.takes(track),
        };
        again.then_some(match sound {
            Sound::Ac3 | Sound::Eac3 => Target::Dolby { enhanced: sound == Sound::Eac3, bitrate: options.bitrate },
            _ => Target::Aac(options.bitrate.unwrap_or(192_000).min(512_000)),
        })
    }

    /// Kan ett sådant spår ligga i filen?
    pub fn takes(self, track: &Track) -> bool {
        use Codec::*;
        match self {
            Self::Ts => {
                matches!(track.codec, Mpeg2Video | Mpeg4 | H264 | Hevc | MpegAudio | Aac | AacLatm | Ac3 | Eac3 | Dts | Opus | Teletext | DvbSubtitle)
            }
            Self::Mp4 | Self::Pieces => matches!(track.codec, Mpeg2Video | H264 | Hevc | MpegAudio | Aac | Ac3 | Eac3),
            // Bilderna behövs för att veta när texten börjar räknas.
            Self::Vtt => track.codec.is_video() || is_text(track),
            Self::Hls => matches!(track.codec, H264 | Hevc | Aac | Ac3 | Eac3) || is_text(track),
            Self::Wav => false,
            Self::Mkv => match track.codec {
                // Beskrivningen måste finnas, och den görs inte här.
                Av1 | Vorbis | Flac | Alac => !track.private.is_empty(),
                Vp8 | Vp9 | Mpeg4 => track.video.is_some(),
                DvbSubtitle => !track.pages.is_empty() || !track.private.is_empty(),
                Pcm { big_endian, float } => track.audio.is_some_and(|a| a.bits > 8) && !(big_endian && float),
                Mpeg2Video | H264 | Hevc | MpegAudio | Aac | Ac3 | Eac3 | Dts | TrueHd | Opus | Text | Ass | WebVtt | Tx3g | Pgs | VobSub => true,
                _ => false,
            },
        }
    }

    pub fn name(self) -> &'static str {
        match self {
            Self::Ts => "TS",
            Self::Mp4 | Self::Pieces => "MP4",
            Self::Mkv => "MKV",
            Self::Hls => "HLS",
            Self::Wav => "WAV",
            Self::Vtt => "VTT",
        }
    }

    /// Så lång är varje hel bit i filen. Noll när det som skrivs på en gång hör ihop.
    pub fn grain(self) -> u64 {
        match self {
            Self::Ts => 188,
            _ => 0,
        }
    }

    pub fn container(self, options: &Options, name: &str) -> Box<dyn Container> {
        match self {
            Self::Ts => Box::new(super::ts::TsFile::default()),
            Self::Mp4 | Self::Pieces => Box::new(super::mp4::Mp4File::new(self == Self::Pieces)),
            Self::Hls => Box::new(super::mp4::hls::Hls::new(options, name)),
            Self::Wav => Box::new(super::wav::WavFile::default()),
            Self::Vtt => Box::new(super::vtt::VttFile::new(options.text)),
            Self::Mkv => Box::new(super::mkv::MkvFile::default()),
        }
    }
}

/// Text som går att skriva som WebVTT. Bilder av text går inte.
fn is_text(track: &Track) -> bool {
    text::can_decode(track.codec) && !matches!(track.codec, Codec::DvbSubtitle | Codec::Pgs | Codec::VobSub)
}

/// En av flera filer som hör ihop, med hela sitt innehåll. Inget när den ska bort.
pub type Leaf = (String, Option<Vec<u8>>);

/// Skriver enheterna i den ordning de ska avkodas. Tiderna räknas från den första
/// bilden. Det som läggs i `out` slutar alltid på en hel bit av filen.
#[allow(private_interfaces)] // Bara till för modulen runt omkring.
pub trait Container: Send {
    /// Ett spår till. Svarar med dess nummer i filen.
    fn add(&mut self, track: &Track) -> usize;
    /// Avkodaren behöver veta något nytt från och med nu.
    fn describe(&mut self, _stream: usize, _track: &Track) {}
    /// Det kommer inget mer i spåret.
    fn remove(&mut self, _stream: usize) {}
    fn write(&mut self, stream: usize, unit: Unit, out: &mut Vec<u8>);
    /// Så lång blir filen ungefär, i sekunder. Sägs innan något skrivs.
    fn expect(&mut self, _seconds: f64) {}
    /// Spår som ändå inte gick, och varför.
    fn omitted(&self) -> Vec<String> {
        Vec::new()
    }
    /// Filerna som är klara, när det blir flera.
    fn leaves(&mut self) -> Vec<Leaf> {
        Vec::new()
    }
    /// Det kommer inget mer alls. Rättelserna görs i tur och ordning efteråt.
    fn finish(&mut self, _out: &mut Vec<u8>) -> Vec<Patch> {
        Vec::new()
    }
}
