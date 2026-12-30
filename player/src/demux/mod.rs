//! Splits a stream into picture, audio and text.
pub mod annexb;
pub mod asf;
pub mod auto;
pub mod avi;
pub mod bare;
pub mod captions;
pub mod chapters;
mod colour;
pub mod flv;
pub mod inflate;
pub mod keys;
mod leaps;
pub mod mkv;
pub mod mp4;
pub mod music;
mod order;
pub mod ps;
mod sample_aes;
pub mod scrambled;
pub mod ts;
pub mod ts_file;
pub mod ts_write;
pub mod ttml;
mod vtt;
pub(crate) mod windows;

use crate::protect::widevine::Seal;
use keys::{Keys, Secret};
use std::sync::Arc;

pub use chapters::Chapter;
pub use music::tags::Tags;

pub use colour::{ColourInfo, Mastering};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Codec {
    Mpeg2Video,
    H264,
    Hevc,
    Mpeg4,
    /// Each picture is a JPEG.
    Mjpeg,
    /// Microsoft's own variants of MPEG-4, version 1 to 3. The third is DivX 3.
    MsMpeg4(u8),
    /// Windows Media Video 7 and 8, as version 1 and 2.
    Wmv(u8),
    /// Windows Media Video 9: VC-1 Simple and Main, without start codes.
    Wmv3,
    /// VC-1 Advanced.
    Vc1,
    Vp8,
    Vp9,
    Av1,
    /// MPEG audio, layer 1 to 3.
    MpegAudio,
    /// AAC in ADTS.
    Aac,
    /// AAC in LATM.
    AacLatm,
    Ac3,
    Eac3,
    Dts,
    TrueHd,
    Opus,
    Vorbis,
    Flac,
    Alac,
    /// Windows Media Audio, version 1 and 2, and three for Professional, four for Lossless and five for
    /// Voice.
    Wma(u8),
    Pcm { big_endian: bool, float: bool },
    /// Plain text, as in SRT files. The times are in the packets.
    Text,
    Ass,
    WebVtt,
    /// Subtitles in MP4: text with the style in numbers after it.
    Tx3g,
    /// Subtitles as XML.
    Ttml,
    /// Picture subtitles from Blu-ray.
    Pgs,
    /// Picture subtitles from DVD.
    VobSub,
    /// Picture subtitles in DivX files.
    Xsub,
    DvbSubtitle,
    /// Teletext. The pages with subtitles are in `Track::pages`.
    Teletext,
    /// Closed captions in the picture, in American and Canadian TV: the old ones on line 21 and the
    /// digital ones. `Track::pages` says which.
    Cea608,
    Cea708,
    /// A type we do not recognize, with the stream's own number.
    Unknown(u8),
}

impl Codec {
    pub fn is_video(self) -> bool {
        matches!(self, Self::Mpeg2Video | Self::H264 | Self::Hevc | Self::Mpeg4 | Self::Mjpeg | Self::MsMpeg4(_) | Self::Wmv(_) | Self::Wmv3 | Self::Vc1 | Self::Vp8 | Self::Vp9 | Self::Av1)
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Track {
    pub id: u32,
    pub codec: Codec,
    /// The name of the format in the file, for the formats we do not recognize. In TS the stream type and
    /// the registration, for example "0x06 HEVC".
    pub codec_id: String,
    /// What the decoder needs to know before the first packet, the way it was stored in the file.
    pub private: Vec<u8>,
    /// For example "swe" or "sv-SE". Missing when the language is unknown.
    pub language: Option<String>,
    pub name: Option<String>,
    pub default: bool,
    pub forced: bool,
    /// Audio with a voice describing what is seen.
    pub described: bool,
    /// Audio with objects (Atmos), when the file or the playlist says so. The audio itself can also say
    /// it.
    pub atmos: bool,
    pub video: Option<VideoInfo>,
    /// Colors and HDR, when the file tells about them.
    pub colour: Option<ColourInfo>,
    pub audio: Option<AudioInfo>,
    /// How long a frame is, in nanoseconds.
    pub frame_duration: Option<u64>,
    /// This much audio must be decoded before the place being seeked to, in nanoseconds.
    pub seek_pre_roll: u64,
    /// The subtitles in a track from TS: the same track can carry several. For a picture it is the closed
    /// captions in it.
    pub pages: Vec<TextPage>,
    /// The picture is to be rotated this many quarter turns clockwise when it is shown.
    pub turn: u8,
}

/// A subtitle or teletext page that the broadcast tells about.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TextPage {
    pub language: Option<String>,
    /// Made for the hearing impaired.
    pub hearing_impaired: bool,
    pub kind: PageKind,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PageKind {
    /// Magazine 1 to 8 and page 0x00 to 0xff: page 199 is 1 and 0x99. `subtitle` is false for the start
    /// page, the TV guide and the like.
    Teletext { magazine: u8, page: u8, subtitle: bool },
    Dvb { composition: u16, ancillary: u16 },
    /// Closed captions in the picture: CC1 to CC4 on line 21, or a digital service from 1 to 63.
    Caption { digital: bool, number: u8 },
}

/// The name of a track with the sound AC-4, which is recognized but not played.
pub const AC4: &str = "AC-4";

/// The name of a track that is only the layer on top of the picture in Dolby Vision profile 7.
pub const ENHANCEMENT: &str = "Dolby Vision, extra layer";

/// Is the track only a layer on top of a picture stored separately? `config` is the description
/// (DOVIDecoderConfigurationRecord), which looks the same in MP4, Matroska and TS.
pub fn only_enhances(config: &[u8]) -> bool {
    // After the version: profile (7 bits), level (6), RPU, layer on top and base.
    matches!(config, [_, _, _, flags, ..] if flags & 3 == 2)
}

impl Track {
    /// Nobody should select it as a picture.
    pub fn enhance(&mut self) {
        (self.codec, self.codec_id, self.video) = (Codec::Unknown(0), ENHANCEMENT.into(), None);
    }

    pub fn new(id: u32, codec: Codec) -> Self {
        Self {
            id,
            codec,
            codec_id: String::new(),
            private: Vec::new(),
            language: None,
            name: None,
            default: false,
            forced: false,
            described: false,
            atmos: false,
            video: None,
            colour: None,
            audio: None,
            frame_duration: None,
            seek_pre_roll: 0,
            pages: Vec::new(),
            turn: 0,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct VideoInfo {
    pub width: u32,
    pub height: u32,
    /// The shape the picture is to be shown in, as width and height.
    pub display: (u32, u32),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct AudioInfo {
    pub rate: u32,
    pub channels: u32,
    /// Bits per sample, zero when the file does not say.
    pub bits: u32,
}

/// For uncompressed audio this is all the decoder needs to know, and it is then put in
/// `Track::private` when the file has nothing there.
impl AudioInfo {
    pub fn to_bytes(self) -> Vec<u8> {
        [self.rate, self.channels, self.bits].into_iter().flat_map(u32::to_be_bytes).collect()
    }

    pub fn from_bytes(data: &[u8]) -> Option<Self> {
        let data: &[u8; 12] = data.try_into().ok()?;
        let number = |at: usize| u32::from_be_bytes([data[at], data[at + 1], data[at + 2], data[at + 3]]);
        Some(Self { rate: number(0), channels: number(4), bits: number(8) })
    }
}

/// Which key applies, when the file is encrypted.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Lock {
    /// The same as before, or none.
    #[default]
    Same,
    /// Another than for the piece before.
    New,
    /// One that we do not have. Then `data` is empty, but the time is there.
    Shut,
}

/// A piece of a track, the way it was stored in the stream.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Packet {
    pub track: u32,
    /// When it is to be shown, in 90 kHz. The counter in TS wraps around after 26.5 hours.
    pub pts: Option<u64>,
    /// It is to be decoded this long before `pts`, in 90 kHz. Only TS says this.
    pub ahead: Option<u64>,
    /// `pts` is the time in the film, whatever clock the other tracks have.
    pub placed: bool,
    /// How long, in 90 kHz, when the stream says so.
    pub duration: Option<u64>,
    /// The file says that decoding can start here. TS only says it for AV1.
    pub keyframe: bool,
    /// This much at the start is to be decoded but not played, in nanoseconds. `pts` is for the first
    /// that is played. If it is longer than the packet, the rest is taken from the following ones.
    pub trim_start: u64,
    /// The same thing at the end.
    pub trim_end: u64,
    /// Something was lost before this piece.
    pub discontinuity: bool,
    /// Something inside this piece was lost. What is left is cut so that each unit is whole, or ends
    /// where the gap started.
    pub torn: bool,
    pub lock: Lock,
    pub data: Vec<u8>,
    /// The positioning of a text in WebVTT. Empty for everything else.
    pub settings: Vec<u8>,
    /// The content is still encrypted, and only the system can open it.
    pub seal: Option<Arc<Seal>>,
}

/// What all readers have in common. Data is fed in as it comes, so that network and file work the
/// same way.
pub trait Demuxer {
    fn push(&mut self, data: &[u8]);
    /// The stream has ended: hand out what is left.
    fn finish(&mut self);
    fn next_packet(&mut self) -> Option<Packet>;
    fn tracks(&self) -> &[Track];

    /// What comes now is not continuous with the previous data: discard what is half finished.
    fn discontinuity(&mut self) {}
    /// Two files that belong together are spliced here, as in HLS.
    fn boundary(&mut self) {}

    /// Keys to what is encrypted: those that are given, and the one the playlist has for the segment
    /// coming now.
    fn keys(&mut self, _given: &Keys, _listed: Option<Secret>) {}

    /// The full length in 90 kHz, if it is known.
    fn duration(&self) -> Option<u64> {
        None
    }
    /// Everything that came has been read, and `last` is the last time in it. If the file itself says
    /// that it contains more, this gives the time where something started to be missing, and the full
    /// length if it is known, in 90 kHz.
    fn breaks_off(&self, _last: u64) -> Option<(u64, Option<u64>)> {
        None
    }
    /// The chapters, as far as they have been read.
    fn chapters(&self) -> &[Chapter] {
        &[]
    }
    /// What the song is called, when the file says so. A new `Arc` when something has changed.
    fn tags(&self) -> Option<&Arc<Tags>> {
        None
    }
    /// Why the file, or a part of it, cannot be played.
    fn error(&self) -> Option<&str> {
        None
    }
    /// The file has changed to a key that is missing. It passes if the file changes back.
    fn shut_out(&self) -> Option<&str> {
        None
    }
    /// Is `error` or `shut_out` due to a missing key?
    fn lacks_key(&self) -> bool {
        false
    }
    /// Has all picture and all audio so far been locked for those without a card in the receiver? It can
    /// pass.
    fn is_scrambled(&self) -> bool {
        false
    }
    /// Which key the picture, or otherwise the audio, is decrypted with: the name, or the key itself when
    /// it has none. Only for comparing.
    fn key(&self, _video: bool) -> Option<[u8; 16]> {
        None
    }
    fn can_seek(&self) -> bool {
        false
    }
    /// Continues from the last key frame before `time`, in 90 kHz. `length` is the length of the file in
    /// bytes.
    fn seek(&mut self, _time: u64, _length: Option<u64>) {}
    /// Like `seek`, for those who want to save everything from the key frame: the audio starts where the
    /// picture starts, and not only at `time`.
    fn seek_whole(&mut self, time: u64, length: Option<u64>) {
        self.seek(time, length);
    }
    /// Is it a format where the file can be played while it is being written, and can it become longer
    /// than now?
    fn may_grow(&self) -> bool {
        false
    }
    /// There is nothing more to read right now. True when it is possible to continue here if the file
    /// grows, and false when the end is needed for something else.
    fn rests(&mut self) -> bool {
        false
    }
    /// Nobody is waiting for data right now. True while something needs to be read at another position
    /// for the length to be right.
    fn look_around(&mut self) -> bool {
        false
    }
    /// The file is larger now, and ends like this. True when that was enough to know how long it is.
    fn grown(&mut self, _length: u64, _tail: &[u8]) -> bool {
        false
    }
    /// Where the next `push` must start, if that is not where the previous one ended.
    fn jump(&mut self) -> Option<u64> {
        None
    }
}
