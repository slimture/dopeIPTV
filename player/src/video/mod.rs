//! Decoding of pictures, and the picture that all decoders deliver.
pub mod av1;
pub mod budget;
pub mod card;
#[cfg(not(target_vendor = "apple"))]
#[doc(hidden)]
pub mod d3d11;
pub mod deinterlace;
pub mod dolby;
pub mod effort;
pub mod gpu;
pub mod h264;
pub mod hevc;
mod hold;
#[doc(hidden)]
pub mod lanes;
pub mod light;
#[cfg(not(target_vendor = "apple"))]
#[doc(hidden)]
pub mod mediacodec;
pub mod mjpeg;
pub mod tone;
pub mod mpeg2;
pub mod mpeg4;
pub mod msmpeg4;
mod picture;
pub mod prepare;
mod raw;
pub mod refusal;
pub mod spare;
mod stock;
#[cfg(any(target_vendor = "apple", test))]
pub mod toolbox;
pub mod vc1;
pub mod vp8;
#[cfg(all(not(target_vendor = "apple"), target_pointer_width = "64"))]
#[doc(hidden)]
pub mod vaapi;
pub mod vp9;
mod vpx;

use crate::demux::annexb::AnnexB;
use crate::demux::{Codec, ColourInfo, Packet};
use hold::{Hold, Holding};
use std::sync::Arc;

pub use picture::{Card, Colour, Kind, Matrix, Memory, Picture, Pixels, Plane, Primaries, Sampling, Samples, Transfer, VideoFormat, View, Vision};
pub use raw::Raw;

/// A decoder for the picture format the track has: packets in, pictures out in display order.
///
/// Which pictures are shown, for H.264: the stream parsing puts a confidence on every picture
/// and the decoder lowers it to `Broken` when the picture itself or something it builds on
/// lacks parts. These rules apply:
///
/// - `Safe` and `Probable` are shown.
/// - `Uncertain` is shown too. It is a start in the middle of the stream on an I picture
///   without a promise that everything after it can be decoded; usually the picture is whole,
///   and otherwise the viewer has to wait for the next IDR picture without seeing anything at
///   all.
/// - `Broken` is shown, marked as damaged, when the channel is already running: what is missing
///   is mended from another picture, and the picture should not stop. At the start and after a
///   gap there is nothing to mend from. Then we wait for a whole one, which comes at the next
///   IDR picture or recovery point, but at most two seconds. See `hold`.
///
/// HEVC follows the same rules, see `hevc::Playback`.
pub enum Decoder {
    Mpeg2(Box<mpeg2::Decoder>),
    Mpeg4(Box<mpeg4::Decoder>),
    H264(Box<H264>),
    Hevc(Box<hevc::Playback>),
    Vpx(Box<vpx::Playback>),
    Av1(Box<av1::Playback>),
    /// The older formats, which are decoded directly on the thread that feeds them.
    Plain(Box<dyn Plain>),
}

/// What a decoder without threads of its own needs to be able to do.
pub trait Plain: Send {
    /// What the file says about the colors.
    fn describe(&mut self, _colour: Option<ColourInfo>) {}
    fn push(&mut self, packet: &Packet);
    fn finish(&mut self);
    fn next_picture(&mut self) -> Option<Arc<Picture>>;
}

pub struct H264 {
    decoder: card::Hybrid<card::H264>,
    /// Matroska stores the NAL units with a length instead of a start code.
    lengths: Option<AnnexB>,
    /// Every packet so far has started at a new access unit, so that the picture is whole when the
    /// packet ends.
    aligned: bool,
    holding: Holding,
    /// The time of the next picture when the stream does not say it.
    next: Option<u64>,
}

impl Decoder {
    /// `private` is the track's description, for Matroska. None for formats that have no decoder.
    pub fn new(codec: Codec, private: &[u8]) -> Option<Self> {
        Self::with_threads(codec, private, usize::MAX)
    }

    /// Like `new`, but with at most this many threads.
    pub fn with_threads(codec: Codec, private: &[u8], most: usize) -> Option<Self> {
        let threads = Self::threads(codec).min(most).max(1);
        match codec {
            Codec::Mpeg2Video => Some(Self::Mpeg2(Box::new(mpeg2::Decoder::with_threads(threads)))),
            Codec::Mpeg4 => Some(Self::Mpeg4(Box::new(mpeg4::Decoder::new(private)))),
            Codec::H264 => {
                let lengths = if private.is_empty() { None } else { AnnexB::new(codec, private) };
                Some(Self::H264(Box::new(H264 { decoder: card::Hybrid::new(h264::Decoder::with_threads(threads)), lengths, aligned: true, holding: Holding::default(), next: None })))
            }
            Codec::Hevc => Some(Self::Hevc(Box::new(hevc::Playback::new(private, threads)))),
            Codec::Mjpeg => Some(Self::Plain(Box::new(mjpeg::Decoder::new()))),
            Codec::MsMpeg4(1..=3) | Codec::Wmv(1 | 2) => Some(Self::Plain(Box::new(msmpeg4::Decoder::new(codec, private)?))),
            Codec::Wmv3 | Codec::Vc1 => Some(Self::Plain(Box::new(vc1::Decoder::new(private)))),
            Codec::Vp8 => Some(Self::Vpx(Box::new(vpx::Playback::vp8(threads)))),
            Codec::Vp9 => Some(Self::Vpx(Box::new(vpx::Playback::vp9(threads)))),
            Codec::Av1 => Some(Self::Av1(Box::new(av1::Playback::new(private, threads)))),
            _ => None,
        }
    }

    /// This many threads decode the format on this computer. One when it runs on the one that feeds
    /// it.
    pub fn threads(codec: Codec) -> usize {
        let most = match codec {
            Codec::Mpeg2Video => 8,
            Codec::Hevc => hevc::Playback::THREADS,
            Codec::H264 | Codec::Vp8 | Codec::Vp9 | Codec::Av1 => 16,
            _ => 1,
        };
        std::thread::available_parallelism().map_or(1, |n| n.get()).min(most)
    }

    pub fn can_play(codec: Codec) -> bool {
        matches!(codec, Codec::Mpeg2Video | Codec::Mpeg4 | Codec::Mjpeg | Codec::MsMpeg4(1..=3) | Codec::Wmv(1 | 2) | Codec::Wmv3 | Codec::Vc1 | Codec::H264 | Codec::Hevc | Codec::Vp8 | Codec::Vp9 | Codec::Av1)
    }

    /// What the software may take in memory. None for the older formats, which only have a limit on
    /// the picture size: they never keep more than three pictures themselves.
    fn budget(&mut self) -> Option<&mut budget::Budget> {
        match self {
            Self::Mpeg2(_) | Self::Mpeg4(_) | Self::Plain(_) => None,
            Self::H264(h) => Some(&mut h.decoder.soft.budget),
            Self::Hevc(h) => Some(&mut h.decoder().budget),
            Self::Vpx(v) => Some(v.budget()),
            Self::Av1(a) => Some(a.budget()),
        }
    }

    /// The pictures may take this many bytes of the computer's memory. Otherwise `budget::USUAL`
    /// applies.
    pub fn set_memory(&mut self, most: usize) {
        if let Some(budget) = self.budget() {
            budget.most = most;
        }
    }

    /// The computer can barely keep up: pictures that no others build on may become coarser, so
    /// that they go faster. Applies only to the software, in H.264 and HEVC.
    pub fn set_coarse(&mut self, coarse: bool) {
        match self {
            Self::H264(h) => h.decoder.soft.set_coarse(coarse),
            Self::Hevc(h) => h.decoder().set_coarse(coarse),
            _ => {}
        }
    }

    /// This many pictures, or fields, have become coarser.
    pub fn coarsened(&mut self) -> u64 {
        match self {
            Self::H264(h) => h.decoder.soft.coarsened,
            Self::Hevc(h) => h.decoder().coarsened,
            _ => 0,
        }
    }

    /// This many pictures have not been decoded because they did not fit.
    pub fn refused(&mut self) -> u64 {
        self.budget().map_or(0, |b| b.refused)
    }

    /// Lets the GPU decode, if possible. Must come before the first packet. Gives the route when it
    /// is already clear that it will be the software.
    pub fn use_card(&mut self, choice: &card::Choice) -> Option<card::Route> {
        let software = |why: &str| Some(card::Route { card: None, why: why.into() });
        match self {
            _ if matches!(choice, card::Choice::No) => return software("the GPU is not chosen"),
            Self::H264(h) => h.decoder.use_card(choice),
            Self::Hevc(h) => h.use_card(choice),
            Self::Vpx(v) => {
                if !v.use_card(choice) {
                    return software("the format is never decoded on the GPU");
                }
            }
            Self::Mpeg2(_) | Self::Mpeg4(_) | Self::Plain(_) => return software("the format is never decoded on the GPU"),
            Self::Av1(a) => a.use_card(choice),
        }
        None
    }

    /// Who decodes, one change at a time since last.
    pub fn news(&mut self) -> Option<card::Route> {
        match self {
            Self::H264(h) => h.decoder.news(),
            Self::Hevc(h) => h.news(),
            Self::Vpx(v) => v.news(),
            Self::Av1(a) => a.news(),
            Self::Mpeg2(_) | Self::Mpeg4(_) | Self::Plain(_) => None,
        }
    }

    /// Why the GPU stopped, with `Choice::Only`. Then no more pictures come.
    pub(crate) fn lost(&self) -> Option<card::Fault> {
        match self {
            Self::H264(h) => h.decoder.lost.clone(),
            Self::Hevc(h) => h.lost(),
            Self::Vpx(v) => v.lost(),
            Self::Av1(a) => a.lost(),
            Self::Mpeg2(_) | Self::Mpeg4(_) | Self::Plain(_) => None,
        }
    }

    /// What the file says about the colors. What the stream itself says takes precedence.
    pub fn describe(&mut self, colour: Option<ColourInfo>) {
        match self {
            Self::Mpeg2(_) => {}
            Self::Mpeg4(decoder) => decoder.described = colour,
            Self::H264(h) => h.decoder.described = colour,
            Self::Hevc(h) => h.describe(colour),
            Self::Vpx(v) => v.describe(colour),
            Self::Av1(a) => a.describe(colour),
            Self::Plain(p) => p.describe(colour),
        }
    }

    /// Called from another thread when a picture is finished.
    pub fn set_waker(&mut self, waker: Arc<dyn Fn() + Send + Sync>) {
        match self {
            Self::Mpeg2(_) | Self::Mpeg4(_) | Self::Plain(_) => {}
            Self::H264(h) => h.decoder.set_waker(waker),
            Self::Hevc(h) => h.set_waker(waker),
            Self::Vpx(v) => v.set_waker(waker),
            Self::Av1(a) => a.set_waker(waker),
        }
    }

    pub fn push(&mut self, packet: &Packet) {
        match self {
            Self::Mpeg2(decoder) => {
                if packet.discontinuity {
                    decoder.discontinuity();
                }
                if packet.torn {
                    decoder.push_torn(&packet.data, packet.pts);
                } else {
                    decoder.push(&packet.data, packet.pts);
                }
            }
            Self::Mpeg4(decoder) => {
                if packet.discontinuity {
                    decoder.discontinuity();
                }
                decoder.push(&packet.data, packet.pts);
            }
            Self::H264(h) => h.push(packet),
            Self::Hevc(h) => h.push(packet),
            Self::Vpx(v) => v.push(packet),
            Self::Av1(a) => a.push(packet),
            Self::Plain(p) => p.push(packet),
        }
    }

    pub fn finish(&mut self) {
        match self {
            Self::Mpeg2(decoder) => decoder.finish(),
            Self::Mpeg4(decoder) => decoder.finish(),
            Self::H264(h) => h.decoder.finish(|front| front.finish()),
            Self::Hevc(h) => h.finish(),
            Self::Vpx(v) => v.finish(),
            Self::Av1(a) => a.finish(),
            Self::Plain(p) => p.finish(),
        }
    }

    /// Is most of what comes broken? That applies also when the picture is moving.
    pub fn useless(&self) -> bool {
        match self {
            Self::H264(h) => h.holding.useless(),
            Self::Hevc(h) => h.useless(),
            _ => false,
        }
    }

    /// Is there a picture to fetch without waiting?
    pub fn ready(&self) -> bool {
        match self {
            Self::Mpeg2(_) | Self::Mpeg4(_) | Self::Plain(_) => false,
            Self::H264(h) => h.decoder.ready(),
            Self::Hevc(h) => h.ready(),
            Self::Vpx(v) => v.ready(),
            Self::Av1(a) => a.ready(),
        }
    }

    /// The next picture in display order. With `wait` it waits for pictures that are on the way,
    /// otherwise it only gives those that are finished.
    pub fn next_picture(&mut self, wait: bool) -> Option<Arc<Picture>> {
        match self {
            Self::Mpeg2(decoder) => decoder.next_picture(),
            Self::Mpeg4(decoder) => decoder.next_picture(),
            Self::H264(h) => h.next_picture(wait),
            Self::Hevc(h) => h.next_picture(wait),
            Self::Vpx(v) => v.next_picture(wait),
            Self::Av1(a) => a.next_picture(wait),
            Self::Plain(p) => p.next_picture(),
        }
    }
}

impl H264 {
    fn push(&mut self, packet: &Packet) {
        if let Some(lengths) = &mut self.lengths {
            // A packet in Matroska is a whole access unit.
            let data = lengths.convert(&packet.data, packet.keyframe);
            let whole = Packet { data, pts: packet.pts, discontinuity: packet.discontinuity, keyframe: packet.keyframe, ..Packet::default() };
            self.decoder.feed(|front| {
                front.push(&whole);
                front.end_of_access_unit();
            });
            return;
        }
        // In a transport stream each PES packet usually holds a whole access unit and starts with its
        // delimiter. As long as that holds, the picture is whole when the packet ends, and does not
        // have to wait for the next packet to be decoded. The first time it does not hold, we stop
        // trusting it.
        let zeros = packet.data.iter().take_while(|&&b| b == 0).count();
        let delimiter = zeros >= 2 && packet.data.get(zeros) == Some(&1) && packet.data.get(zeros + 1).is_some_and(|b| b & 31 == 9);
        self.aligned &= delimiter;
        let aligned = self.aligned;
        self.decoder.feed(|front| {
            front.push(packet);
            if aligned {
                front.end_of_access_unit();
            }
        });
    }

    fn next_picture(&mut self, wait: bool) -> Option<Arc<Picture>> {
        loop {
            let output = self.decoder.next(wait)?;
            // The time is counted on over pictures that are not shown too.
            let (count, per) = output.rate;
            let length = 90_000 * u64::from(per) / u64::from(count.max(1));
            let time = output.time.or(self.next);
            self.next = time.map(|t| t.saturating_add(length));
            if self.decoder.moved() {
                self.holding.cut();
            }
            match self.holding.next(time, output.broken, output.torn) {
                Hold::Show => {}
                Hold::Wait => continue,
                Hold::Late if self.decoder.give_up() => continue,
                Hold::Late => {}
            }
            if let Some(picture) = output.picture {
                return Some(Arc::new(picture));
            }
        }
    }
}
