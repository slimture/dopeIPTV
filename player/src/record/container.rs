//! Which kind of file it becomes, and what all kinds have in common.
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
    /// MP4 in fragments that are never rewritten, for whoever receives them continuously.
    Pieces,
    Mkv,
    /// Several files: playlists, and segments in fMP4 and WebVTT.
    Hls,
    /// One sound in 16 kHz mono.
    Wav,
    /// One track of text.
    Vtt,
}

impl Format {
    /// The name decides. Everything unknown becomes TS.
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

    /// The way it has to be when nobody can go back and change the beginning.
    pub fn flowing(self) -> Self {
        if self == Self::Mp4 { Self::Pieces } else { self }
    }

    /// What the sound is to be converted to, when it cannot be stored as it is.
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
            // Whoever handles E-AC-3 also handles AC-3.
            Sound::Eac3 => !matches!(track.codec, Codec::Ac3 | Codec::Eac3) || !self.takes(track),
        };
        again.then_some(match sound {
            Sound::Ac3 | Sound::Eac3 => Target::Dolby { enhanced: sound == Sound::Eac3, bitrate: options.bitrate },
            _ => Target::Aac(options.bitrate.unwrap_or(192_000).min(512_000)),
        })
    }

    /// Can such a track be stored in the file?
    pub fn takes(self, track: &Track) -> bool {
        use Codec::*;
        match self {
            Self::Ts => {
                matches!(track.codec, Mpeg2Video | Mpeg4 | H264 | Hevc | MpegAudio | Aac | AacLatm | Ac3 | Eac3 | Dts | Opus | Teletext | DvbSubtitle)
            }
            Self::Mp4 | Self::Pieces => matches!(track.codec, Mpeg2Video | H264 | Hevc | MpegAudio | Aac | Ac3 | Eac3),
            // The pictures are needed to know when the text starts counting.
            Self::Vtt => track.codec.is_video() || is_text(track),
            Self::Hls => matches!(track.codec, H264 | Hevc | Aac | Ac3 | Eac3) || is_text(track),
            Self::Wav => false,
            Self::Mkv => match track.codec {
                // The description must exist, and it is not made here.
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

    /// Every whole piece in the file is this long. Zero when what is written at once belongs together.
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

/// Text that can be written as WebVTT. Pictures of text cannot.
fn is_text(track: &Track) -> bool {
    text::can_decode(track.codec) && !matches!(track.codec, Codec::DvbSubtitle | Codec::Pgs | Codec::VobSub)
}

/// One of several files that belong together, with all its content. Nothing when it is to be removed.
pub type Leaf = (String, Option<Vec<u8>>);

/// Writes the units in the order they are to be decoded. The times are counted from the first
/// picture. What is put in `out` always ends at a whole piece of the file.
#[allow(private_interfaces)] // Only for the surrounding module.
pub trait Container: Send {
    /// One more track. Returns its number in the file.
    fn add(&mut self, track: &Track) -> usize;
    /// The decoder needs to know something new from now on.
    fn describe(&mut self, _stream: usize, _track: &Track) {}
    /// Nothing more comes in the track.
    fn remove(&mut self, _stream: usize) {}
    fn write(&mut self, stream: usize, unit: Unit, out: &mut Vec<u8>);
    /// The file becomes roughly this long, in seconds. Said before anything is written.
    fn expect(&mut self, _seconds: f64) {}
    /// Tracks that did not work after all, and why.
    fn omitted(&self) -> Vec<String> {
        Vec::new()
    }
    /// The files that are finished, when there are several.
    fn leaves(&mut self) -> Vec<Leaf> {
        Vec::new()
    }
    /// Nothing more comes at all. The corrections are made one after another afterwards.
    fn finish(&mut self, _out: &mut Vec<u8>) -> Vec<Patch> {
        Vec::new()
    }
}
