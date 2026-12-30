//! What comes out: pictures to decode and pictures to show.
use std::ops::Range;
use std::sync::Arc;

use super::pps::Pps;
use super::sei::{PicTiming, RecoveryPoint};
use super::slice::SliceHeader;
use super::sps::Sps;
use crate::video::Raw;

/// A frame or one of its two fields.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Structure {
    Frame,
    Top,
    Bottom,
}

/// How a field in the decoded picture buffer is marked (8.2.5).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Mark {
    #[default]
    Unused,
    /// "used for short-term reference"
    Short,
    /// "used for long-term reference"
    Long,
}

/// How safe a picture is to show, worst first.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum Trust {
    /// The picture is incomplete, or builds on pictures that are missing or
    /// broken. Do not show it.
    Broken,
    /// Decoded after a loss in the stream. Nothing it builds on
    /// is missing as far as we know, but it may be wrong.
    Uncertain,
    /// After a start on a fully intra-coded picture that the stream has not
    /// promised anything about. Probably right.
    Probable,
    /// Follows an IDR picture or a recovery point, and nothing has
    /// been lost since then.
    Safe,
}

/// The type of the picture: the most demanding of its slices.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum Kind {
    I,
    P,
    B,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct RefField {
    /// False for a field that never came, for example in a lone field.
    pub decoded: bool,
    /// TopFieldOrderCnt or BottomFieldOrderCnt.
    pub poc: i32,
    pub mark: Mark,
    pub trust: Trust,
    /// Which starting point the field is counted to.
    pub(super) cover: u32,
}

impl RefField {
    /// A whole field, for one who only has what a GPU gets.
    #[doc(hidden)]
    pub fn whole(poc: i32, mark: Mark) -> Self {
        Self { decoded: true, poc, mark, trust: Trust::Safe, cover: 0 }
    }
}

/// A picture in the decoded picture buffer that some field can fetch from.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RefFrame {
    /// The surface, the same number as in `Picture::id`.
    pub id: u32,
    pub frame_num: u32,
    /// LongTermFrameIdx, when some field is marked `Long`.
    pub long_term_frame_idx: u32,
    /// The top and bottom field.
    pub fields: [RefField; 2],
    /// The picture has never existed: it fills a gap in frame_num
    /// (8.2.5.2) and has no surface.
    pub non_existing: bool,
}

/// A position in a reference list.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct RefPic {
    /// Position in `Picture::refs`.
    pub index: u8,
    /// The whole picture, or one field when a field is being decoded.
    pub part: Structure,
    pub long_term: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Slice {
    /// The NAL unit in `Picture::data`, without start code.
    pub nal: Range<usize>,
    pub header: SliceHeader,
    /// RefPicList0 and RefPicList1 after all modifications, as long as
    /// `num_ref_idx_active` says. `None` is "no reference picture".
    pub ref_lists: [Vec<Option<RefPic>>; 2],
}

/// A coded picture, a frame or a field, with everything needed to
/// decode it.
#[derive(Debug, Clone)]
pub struct Picture {
    /// The surface the picture is to be decoded to. Both fields of a picture have the same one.
    pub id: u32,
    pub structure: Structure,
    /// The second field of a picture whose first field is already decoded.
    pub second_field: bool,
    pub idr: bool,
    pub nal_ref_idc: u8,
    pub kind: Kind,
    pub sps: Arc<Sps>,
    pub pps: Arc<Pps>,
    /// All PPSs that belong to the same SPS, as they were in the stream. For hardware
    /// that wants to know everything at once.
    pub known: Arc<[Raw]>,
    /// The first picture in a new sequence: size and format may have changed.
    /// All older pictures are then already shown and released.
    pub new_sequence: bool,
    pub frame_num: u32,
    /// TopFieldOrderCnt and BottomFieldOrderCnt. For a field only
    /// its own applies; the other is the first field's, or 0.
    pub poc: [i32; 2],
    /// From the packet where the picture begins, in 90 kHz.
    pub pts: Option<u64>,
    pub trust: Trust,
    /// Pictures that were missing before this one (gap in frame_num).
    pub gap: u32,
    pub recovery_point: Option<RecoveryPoint>,
    pub pic_timing: Option<PicTiming>,
    /// The references in the decoded picture buffer before the picture is decoded.
    pub refs: Vec<RefFrame>,
    pub slices: Vec<Slice>,
    /// All slices in sequence, each one preceded by the start code 00 00 01.
    pub data: Vec<u8>,
}

/// A picture that is ready to be shown.
#[derive(Debug, Clone)]
pub struct Shown {
    pub id: u32,
    /// The time of the first field, in 90 kHz.
    pub pts: Option<u64>,
    /// Picture order count for the top and bottom field. `None` for a field that
    /// never came.
    pub poc: [Option<i32>; 2],
    /// The worst of the fields'.
    pub trust: Trust,
    pub idr: bool,
    /// IDR picture or recovery point: it is possible to start here.
    pub key: bool,
    /// The type of the first field.
    pub kind: Kind,
    /// Coded as two fields (or one), not as a frame.
    pub field_coded: bool,
    /// pic_struct from the first field's pic_timing.
    pub pic_struct: Option<u8>,
    pub sps: Arc<Sps>,
}

impl Shown {
    /// Whether the bottom field is to be shown before the top. The picture order count decides;
    /// if the fields are equal there, pic_struct applies (table D-1).
    pub fn bottom_field_first(&self) -> bool {
        match self.poc {
            [Some(top), Some(bottom)] if top != bottom => bottom < top,
            [None, Some(_)] => true,
            _ => matches!(self.pic_struct, Some(2 | 4 | 6)),
        }
    }
}

#[derive(Debug, Clone)]
pub enum Event {
    /// Decode the picture to surface `Picture::id`.
    Decode(Box<Picture>),
    /// Show this picture next.
    Show(Shown),
    /// The surface is no longer needed, neither for display nor as a reference.
    Free(u32),
}

impl Picture {
    /// Can decoding start here, so that everything shown from this
    /// picture on is whole? A second field is counted to its first.
    pub fn is_start(&self) -> bool {
        let promised = self.recovery_point.is_some_and(|point| point.recovery_frame_cnt == 0 && !point.broken_link);
        !self.second_field && (self.idr || promised && self.kind == Kind::I)
    }

    /// No other picture builds on it (7.4.1).
    pub fn is_alone(&self) -> bool {
        self.nal_ref_idc == 0
    }

    /// The picture order count starts over after this picture (MMCO 5).
    pub fn resets(&self) -> bool {
        self.slices.first().is_some_and(|slice| matches!(&slice.header.marking, super::slice::Marking::Adaptive(ops) if ops.contains(&super::slice::Mmco::Reset)))
    }

    /// The pictures that the slices fetch from, each one separately.
    pub fn used_refs(&self) -> Vec<u32> {
        let mut used: Vec<u32> = self.slices.iter().flat_map(|slice| slice.ref_lists.iter().flatten().flatten()).map(|r| self.refs[usize::from(r.index)].id).collect();
        used.sort_unstable();
        used.dedup();
        used
    }
}
