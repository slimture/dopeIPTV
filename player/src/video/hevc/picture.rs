//! What comes out of the parsing: pictures to decode and pictures to show.
use std::ops::Range;
use std::sync::Arc;
use super::super::dolby::Told;

use super::pps::Pps;
use super::sei::{ContentLight, MasteringDisplay, PicTiming, PictureHash, RecoveryPoint};
use super::slice::SliceHeader;
use super::sps::Sps;
use super::vps::Vps;
use crate::video::Raw;

/// How safe a picture is to show, worst first.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum Trust {
    /// The picture is incomplete, or builds on pictures that are missing or broken. Do not show it.
    Broken,
    /// Decoded after a loss in the stream. Nothing it builds on is missing as far as we know, but
    /// it can be wrong.
    Uncertain,
    /// After a start on a fully intra coded picture that the stream has promised nothing about.
    /// Probably right.
    Probable,
    /// Follows an IRAP picture or a recovery point, and nothing has been lost since then.
    Safe,
}

/// The type of the picture: the most demanding of its slices.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum Kind {
    I,
    P,
    B,
}

/// The colors as the stream describes them (annexes E and D). The numbers are those in ITU-T
/// H.273; 2 means that nothing is said.
#[derive(Debug, Clone, PartialEq)]
pub struct Colour {
    pub primaries: u8,
    pub transfer: u8,
    pub matrix: u8,
    pub full_range: bool,
    /// chroma_sample_loc_type for the top and bottom field.
    pub chroma_loc: Option<(u8, u8)>,
    /// The transfer the picture is really made for, for example HLG in a stream that can also be
    /// shown as an ordinary one (alternative transfer characteristics).
    pub preferred_transfer: Option<u8>,
    pub mastering_display: Option<MasteringDisplay>,
    pub content_light: Option<ContentLight>,
    pub dolby: Option<Told>,
}

impl Default for Colour {
    fn default() -> Self {
        Self {
            primaries: 2,
            transfer: 2,
            matrix: 2,
            full_range: false,
            chroma_loc: None,
            preferred_transfer: None,
            mastering_display: None,
            content_light: None,
            dolby: None,
        }
    }
}

impl Colour {
    /// The transfer to show with.
    pub fn transfer(&self) -> u8 {
        self.preferred_transfer.unwrap_or(self.transfer)
    }

    /// PQ (SMPTE ST 2084), as in HDR10.
    pub fn pq(&self) -> bool {
        self.transfer() == 16
    }

    /// Hybrid log-gamma (ARIB STD-B67).
    pub fn hlg(&self) -> bool {
        self.transfer() == 18
    }
}

/// A picture in the reference picture set (8.3.2).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct RefPic {
    /// The surface, the same number as in `Picture::id`. `None` for a picture that is missing: it
    /// has been lost or was never sent.
    pub id: Option<u32>,
    pub poc: i32,
    pub long_term: bool,
    pub trust: Trust,
    /// Which starting point the picture is counted to.
    pub(super) cover: u32,
}

impl RefPic {
    /// A whole picture, for those who only have what a GPU gets.
    #[doc(hidden)]
    pub fn whole(id: u32, poc: i32, long_term: bool) -> Self {
        Self { id: Some(id), poc, long_term, trust: Trust::Safe, cover: 0 }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Slice {
    /// The NAL unit in `Picture::data`, without start code.
    pub nal: Range<usize>,
    pub header: SliceHeader,
    /// RefPicList0 and RefPicList1 after all modifications, as long as `num_ref_idx_active` says:
    /// positions in `Picture::refs`.
    pub ref_lists: [Vec<u8>; 2],
}

/// A coded picture with everything needed to decode it.
#[derive(Debug, Clone)]
pub struct Picture {
    /// The surface the picture is decoded to.
    pub id: u32,
    pub nal_unit_type: u8,
    pub temporal_id: u8,
    pub irap: bool,
    pub idr: bool,
    /// NoRaslOutputFlag: the picture starts a new sequence (8.1.3).
    pub no_rasl_output: bool,
    pub kind: Kind,
    pub vps: Option<Arc<Vps>>,
    pub sps: Arc<Sps>,
    pub pps: Arc<Pps>,
    /// All PPSs that belong to the same SPS, as they were in the stream. For chips that want to
    /// know everything at once.
    pub known: Arc<[Raw]>,
    /// The first picture with a new SPS: size and format can have changed. All older pictures are
    /// then already shown and released.
    pub new_sequence: bool,
    /// PicOrderCntVal.
    pub poc: i32,
    /// From the packet where the picture starts, in 90 kHz.
    pub pts: Option<u64>,
    pub trust: Trust,
    /// PicOutputFlag: the picture is to be shown.
    pub output: bool,
    pub recovery_point: Option<RecoveryPoint>,
    pub pic_timing: Option<PicTiming>,
    /// The checksum that the stream says the decoded picture should have.
    pub hash: Option<PictureHash>,
    pub colour: Colour,
    /// The reference picture set: first those the picture itself may point to, then those that are
    /// only kept for later pictures.
    pub refs: Vec<RefPic>,
    /// RefPicSetStCurrBefore, RefPicSetStCurrAfter and RefPicSetLtCurr: positions in `refs`.
    pub st_curr_before: Vec<u8>,
    pub st_curr_after: Vec<u8>,
    pub lt_curr: Vec<u8>,
    pub slices: Vec<Slice>,
    /// All slice segments in sequence, each with the start code 00 00 01 before it.
    pub data: Vec<u8>,
}

impl Picture {
    /// The number of pictures that the picture itself may point to (NumPicTotalCurr).
    pub fn curr_refs(&self) -> usize {
        self.st_curr_before.len() + self.st_curr_after.len() + self.lt_curr.len()
    }

    /// No other picture may build on it: even numbers below 16 are not needed by others in the same
    /// layer (7.4.2.2), and the layer is the highest that the stream says it has.
    pub fn is_alone(&self) -> bool {
        self.nal_unit_type < 16 && self.nal_unit_type % 2 == 0 && self.temporal_id + 1 >= self.sps.max_sub_layers
    }
}

/// A picture that is ready to show.
#[derive(Debug, Clone)]
pub struct Shown {
    pub id: u32,
    /// In 90 kHz.
    pub pts: Option<u64>,
    pub poc: i32,
    pub trust: Trust,
    pub irap: bool,
    /// IRAP picture or recovery point: it is possible to start here.
    pub key: bool,
    pub kind: Kind,
    pub pic_timing: Option<PicTiming>,
    pub colour: Colour,
    pub sps: Arc<Sps>,
}

#[derive(Debug, Clone)]
pub enum Event {
    /// Decode the picture to the surface `Picture::id`.
    Decode(Box<Picture>),
    /// Show this picture next.
    Show(Shown),
    /// The surface is no longer needed, neither for display nor as a reference.
    Free(u32),
}
