//! Slice data: the CTUs and everything below them (ITU-T H.265, 7.3.8), and what
//! the decoder remembers about the picture while it is being built.
use super::bits::{Bits, Fault, Res, unescape};
use super::cabac::{self, Cabac, Contexts};
use super::frame::{Format, FrameBuf, Pixel, PlaneMut, PlaneRef};
use super::inter::SliceRefs;
use super::mc::Scratch;
use super::picture::Picture;
use super::pps::Pps;
use super::slice::{SliceHeader, SliceType};
use super::sps::Sps;
use super::step::{self, Step};
use crate::video::lanes::Path;

/// Marks for each 4x4 square in `Info::flags`.
pub(super) const TU_LEFT: u8 = 1;
pub(super) const TU_TOP: u8 = 2;
pub(super) const PU_LEFT: u8 = 4;
pub(super) const PU_TOP: u8 = 8;
/// The luma block that covers the square has coefficients.
pub(super) const CODED: u8 = 16;
/// The square belongs to a coding block with intra prediction, like `CU_INTRA`.
pub(super) const INTRA: u8 = 32;

/// Marks for each smallest coding block in `Info::cu`.
pub(super) const CU_SKIP: u8 = 1;
pub(super) const CU_INTRA: u8 = 2;
/// The loop filters must leave the block alone (pcm or cu_transquant_bypass).
pub(super) const CU_NO_FILTER: u8 = 4;
/// CtDepth in the two top bits.
pub(super) const CU_DEPTH: u32 = 6;

pub(super) const PART_2NX2N: u8 = 0;
pub(super) const PART_2NXN: u8 = 1;
pub(super) const PART_NX2N: u8 = 2;
pub(super) const PART_NXN: u8 = 3;
pub(super) const PART_2NXNU: u8 = 4;
pub(super) const PART_2NXND: u8 = 5;
pub(super) const PART_NLX2N: u8 = 6;
pub(super) const PART_NRX2N: u8 = 7;

/// The motion in a 4x4 square.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) struct MvField {
    pub mv: [[i16; 2]; 2],
    /// The position in the list, or -1 when the list is not used.
    pub ref_idx: [i8; 2],
    /// The same picture as a position in `Picture::refs`, so that squares in different slices
    /// can be compared.
    pub pic: [u8; 2],
}

impl Default for MvField {
    fn default() -> Self {
        Self { mv: [[0; 2]; 2], ref_idx: [-1; 2], pic: [255; 2] }
    }
}

/// SAO for a CTU (7.4.9.3.2).
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub(super) struct Sao {
    /// SaoTypeIdx: 0 none, 1 band, 2 edge.
    pub kind: [u8; 3],
    pub band: [u8; 3],
    pub class: [u8; 3],
    /// SaoOffsetVal[ 1..4 ].
    pub offset: [[i16; 4]; 3],
}

/// The position in z-order for a square in a CTU: the index is y * 16 + x.
static ZSCAN: [u8; 256] = {
    let mut table = [0u8; 256];
    let mut i = 0;
    while i < 256 {
        let (x, y) = (i & 15, i >> 4);
        let mut z = 0;
        let mut bit = 0;
        while bit < 4 {
            z |= ((x >> bit) & 1) << (2 * bit) | ((y >> bit) & 1) << (2 * bit + 1);
            bit += 1;
        }
        table[i] = z as u8;
        i += 1;
    }
    table
};

/// What the decoder remembers about the picture being built. Reused from picture to picture.
#[derive(Default)]
pub(super) struct Info {
    /// Width and height in 4x4 squares, in smallest coding blocks and in CTUs.
    pub w4: usize,
    pub h4: usize,
    pub wcb: usize,
    pub hcb: usize,
    pub wctb: usize,
    pub hctb: usize,
    /// The motion of each 4x4 square. Usually only of two CTU rows, the one being decoded and the one
    /// above it, which take turns. See `motion_row`.
    pub mvf: Vec<MvField>,
    /// The number of rows in `mvf` minus one, or all ones when the whole picture has room.
    mvf_mask: usize,
    /// IntraPredModeY, and DC where there is none.
    pub intra_mode: Vec<u8>,
    pub flags: Vec<u8>,
    pub cu: Vec<u8>,
    /// QpY.
    pub qp: Vec<i8>,
    /// SliceAddrRs for the slice that the CTU belongs to. `u32::MAX` is not decoded.
    pub ctb_slice: Vec<u32>,
    /// Which slice segment in `Picture::slices`.
    pub ctb_segment: Vec<u16>,
    pub sao: Vec<Sao>,
    /// This many CTUs are decoded in each row.
    pub row_count: Vec<u32>,
    /// This many rows have gone through deblocking.
    pub rows_filtered: usize,
    /// The bottom row of the CTU row above, before the filters, for each plane.
    /// Two at a time: even and odd CTU rows.
    pub top: [[Vec<u16>; 2]; 3],
    /// Rows that SAO needs to see unfiltered, see `sao.rs`.
    pub sao_lines: [Vec<u16>; 3],
    /// bS for the vertical and horizontal edges of the row, see `deblock.rs`.
    pub bs: [Vec<u8>; 2],
    /// ScalingFactor for each size and matrix, row by row.
    pub scaling: Vec<u8>,
}

impl Info {
    /// Roughly this many bytes are used for a picture of that shape: what exists for each
    /// 4x4 square. The rest is small next to it.
    pub fn memory(format: &Format) -> usize {
        format.width.div_ceil(4) * format.height.div_ceil(4) * (size_of::<MvField>() + 3)
    }

    /// Where in `mvf` row `y` of 4x4 squares starts.
    #[inline(always)]
    pub fn motion_row(&self, y: usize) -> usize {
        (y & self.mvf_mask) * self.w4
    }

    /// Gives the whole picture room in `mvf`. It is needed when a row begins before all those above it
    /// have been filtered: with tiles side by side, and when something is missing.
    #[cold]
    pub fn widen(&mut self) {
        if self.mvf_mask == usize::MAX {
            return;
        }
        let rows = self.mvf_mask + 1;
        self.mvf_mask = usize::MAX;
        self.mvf.resize(self.mvf.len().max(self.w4 * self.h4), MvField::default());
        // Nothing below the first unfiltered CTU row has begun, and the one above it is still here.
        let row = self.rows_filtered * (rows / 2);
        for y in (row.max(rows / 2) - rows / 2..(row + rows / 2).min(self.h4)).filter(|&y| y >= rows) {
            let from = (y & (rows - 1)) * self.w4;
            self.mvf.copy_within(from..from + self.w4, y * self.w4);
        }
    }

    pub fn reset(&mut self, sps: &Sps) {
        let (width, height) = (sps.width as usize, sps.height as usize);
        let cb = 1usize << sps.log2_min_cb;
        (self.w4, self.h4) = (width.div_ceil(4), height.div_ceil(4));
        (self.wcb, self.hcb) = (width.div_ceil(cb), height.div_ceil(cb));
        let (wctb, hctb) = sps.ctb_size();
        (self.wctb, self.hctb) = (wctb as usize, hctb as usize);
        let units = self.w4 * self.h4;
        let rows = 2usize << (usize::from(sps.log2_ctb) - 2);
        self.mvf_mask = if rows < self.h4 { rows - 1 } else { usize::MAX };
        let motion = rows.min(self.h4) * self.w4;
        if self.mvf.len() < motion {
            self.mvf.resize(motion, MvField::default());
        }
        self.intra_mode.resize(units, 1);
        self.flags.clear();
        self.flags.resize(units, 0);
        self.cu.clear();
        self.cu.resize(self.wcb * self.hcb, 0);
        self.qp.resize(self.wcb * self.hcb, 0);
        let ctbs = self.wctb * self.hctb;
        self.ctb_slice.clear();
        self.ctb_slice.resize(ctbs, u32::MAX);
        self.ctb_segment.clear();
        self.ctb_segment.resize(ctbs, 0);
        self.sao.clear();
        self.sao.resize(ctbs, Sao::default());
        self.row_count.clear();
        self.row_count.resize(self.hctb, 0);
        self.rows_filtered = 0;
        for plane in &mut self.top {
            for line in plane {
                line.resize(width + 64, 0);
            }
        }
        for line in &mut self.sao_lines {
            line.clear();
        }
    }
}

/// A picture to build on, with its planes.
pub(super) struct Reference<'a, P> {
    pub frame: &'a FrameBuf,
    pub planes: [PlaneRef<'a, P>; 3],
}

/// The coding unit being decoded right now.
#[derive(Clone, Copy, Default)]
pub(super) struct Cu {
    pub x: usize,
    pub y: usize,
    pub log2: usize,
    pub intra: bool,
    pub bypass: bool,
    pub part: u8,
    /// IntraPredModeY and IntraPredModeC for each part.
    pub luma_modes: [u8; 4],
    pub chroma_modes: [u8; 4],
    /// intra_chroma_pred_mode was 4: the color follows luma.
    pub chroma_derived: [bool; 4],
    pub max_trafo_depth: usize,
    pub intra_split: bool,
    /// CtDepth.
    pub depth: usize,
}

/// What is in a prediction_unit( ).
#[derive(Clone, Copy, Default)]
pub(super) struct PuSyntax {
    pub merge: bool,
    pub merge_idx: usize,
    /// Which lists are used: bit 0 and bit 1.
    pub lists: u8,
    pub ref_idx: [usize; 2],
    pub mvd: [[i32; 2]; 2],
    pub mvp: [bool; 2],
}

pub(super) struct Dec<'a, P: Pixel> {
    /// The path through the kernels.
    pub path: Path,
    pub sps: &'a Sps,
    pub pps: &'a Pps,
    pub pic: &'a Picture,
    pub frame: &'a FrameBuf,
    pub planes: [PlaneMut<'a, P>; 3],
    pub refs: Vec<Reference<'a, P>>,
    pub info: &'a mut Info,
    pub cabac: &'a mut Cabac,
    /// The picture is not filtered, see `Decoder::set_coarse`.
    pub coarse: bool,
    pub width: usize,
    pub height: usize,
    pub log2_ctb: usize,
    pub log2_min_cb: usize,
    pub log2_min_tb: usize,
    pub log2_max_tb: usize,
    /// ChromaArrayType and how much the color planes are reduced.
    pub chroma: usize,
    pub sx: usize,
    pub sy: usize,
    pub depth_luma: u32,
    pub depth_chroma: u32,
    // The slice.
    pub header: &'a SliceHeader,
    pub segment: usize,
    pub slice_addr: u32,
    pub slice_qp: i32,
    pub slice_refs: SliceRefs,
    // The CTU.
    pub ctb_x: usize,
    pub ctb_y: usize,
    pub ctb_rs: usize,
    pub ctb_ts: usize,
    pub tile: u16,
    /// The CTU to the left, above, diagonally up to the left and to the right
    /// can be built on.
    pub neighbours: [bool; 4],
    wpp: Contexts,
    dependent: Contexts,
    // The quantization.
    pub qp_y: i32,
    last_qp: i32,
    qp_pred: i32,
    delta_coded: bool,
    cu_qp_delta: i32,
    offset_coded: bool,
    pub cu_qp_offset: [i32; 2],
    pub cu: Cu,
    /// The coefficients in the block being decoded, row by row.
    pub coeffs: Box<[i16; 1024]>,
    /// The residual for the block, and the luma residual when the color is to be guessed from it.
    pub residual: Box<[i16; 1024]>,
    pub luma_residual: Box<[i16; 1024]>,
    pub scratch: Box<Scratch<P>>,
    /// The picture did not become whole: something had to be filled in.
    pub damaged: bool,
}

const LEFT: usize = 0;
const UP: usize = 1;
const UP_LEFT: usize = 2;
const UP_RIGHT: usize = 3;

impl<'a, P: Pixel> Dec<'a, P> {
    pub fn new(
        pic: &'a Picture,
        frame: &'a FrameBuf,
        refs: Vec<Reference<'a, P>>,
        info: &'a mut Info,
        cabac: &'a mut Cabac,
    ) -> Self {
        let (sps, pps) = (&*pic.sps, &*pic.pps);
        let (sx, sy) = sps.chroma_shift();
        // SAFETY: the caller is the picture's only decoder.
        let planes = [0, 1, 2].map(|i| unsafe { frame.plane_mut(i) });
        Self {
            path: Path::chosen(),
            sps,
            pps,
            pic,
            frame,
            planes,
            refs,
            info,
            cabac,
            coarse: false,
            width: sps.width as usize,
            height: sps.height as usize,
            log2_ctb: usize::from(sps.log2_ctb),
            log2_min_cb: usize::from(sps.log2_min_cb),
            log2_min_tb: usize::from(sps.log2_min_tb),
            log2_max_tb: usize::from(sps.log2_max_tb),
            chroma: usize::from(sps.chroma_array_type()),
            sx: sx as usize,
            sy: sy as usize,
            depth_luma: u32::from(sps.bit_depth_luma),
            depth_chroma: u32::from(sps.bit_depth_chroma),
            header: &pic.slices[0].header,
            segment: 0,
            slice_addr: 0,
            slice_qp: 0,
            slice_refs: SliceRefs::default(),
            ctb_x: 0,
            ctb_y: 0,
            ctb_rs: 0,
            ctb_ts: 0,
            tile: 0,
            neighbours: [false; 4],
            wpp: Contexts::new(0, 26),
            dependent: Contexts::new(0, 26),
            qp_y: 0,
            last_qp: 0,
            qp_pred: 0,
            delta_coded: false,
            cu_qp_delta: 0,
            offset_coded: false,
            cu_qp_offset: [0; 2],
            cu: Cu::default(),
            coeffs: Box::new([0; 1024]),
            residual: Box::new([0; 1024]),
            luma_residual: Box::new([0; 1024]),
            scratch: Scratch::new(),
            damaged: false,
        }
    }

    /// 6.4.1: can the block at ( xn, yn ) be built on from ( xc, yc ), which
    /// lies in the CTU being decoded?
    #[inline]
    pub fn available(&self, xc: usize, yc: usize, xn: isize, yn: isize) -> bool {
        if xn < 0 || yn < 0 || xn as usize >= self.width || yn as usize >= self.height {
            return false;
        }
        let (xn, yn) = (xn as usize, yn as usize);
        let (cx, cy) = (xn >> self.log2_ctb, yn >> self.log2_ctb);
        if cy == self.ctb_y {
            if cx == self.ctb_x {
                let (mask, unit) = ((1 << self.log2_ctb) - 1, self.log2_min_tb);
                let order = |x: usize, y: usize| ZSCAN[((y & mask) >> unit) << 4 | (x & mask) >> unit];
                order(xn, yn) <= order(xc, yc)
            } else {
                cx < self.ctb_x && self.neighbours[LEFT]
            }
        } else if cy < self.ctb_y {
            self.neighbours[if cx == self.ctb_x {
                UP
            } else if cx < self.ctb_x {
                UP_LEFT
            } else {
                UP_RIGHT
            }]
        } else {
            false
        }
    }

    #[inline]
    pub fn cu_at(&self, x: usize, y: usize) -> u8 {
        self.info.cu[(y >> self.log2_min_cb) * self.info.wcb + (x >> self.log2_min_cb)]
    }

    /// Fills a field in `Info` over a block, in units of `1 << unit`.
    fn fill<T: Copy>(field: &mut [T], stride: usize, unit: usize, x: usize, y: usize, w: usize, h: usize, value: T) {
        let (x, y) = (x >> unit, y >> unit);
        let (w, h) = ((w >> unit).max(1), (h >> unit).max(1));
        for row in field[y * stride..].chunks_mut(stride).take(h) {
            row[x..x + w].fill(value);
        }
    }

    fn set_cu(&mut self, x: usize, y: usize, log2: usize, value: u8) {
        Self::fill(&mut self.info.cu, self.info.wcb, self.log2_min_cb, x, y, 1 << log2, 1 << log2, value);
    }

    /// Sets marks along the left and top edge of the block.
    pub fn mark_edges(&mut self, x: usize, y: usize, w: usize, h: usize, left: u8, top: u8) {
        let (w4, at) = (self.info.w4, (y >> 2) * self.info.w4 + (x >> 2));
        for unit in &mut self.info.flags[at..at + (w >> 2)] {
            *unit |= top;
        }
        for row in 0..h >> 2 {
            self.info.flags[at + row * w4] |= left;
        }
    }

    /// Decodes a slice segment. An error leaves the rest of the segment undecoded.
    pub fn slice_segment(&mut self, segment: usize) -> Res<()> {
        let (pic, pps) = (self.pic, self.pps);
        let slice = &pic.slices[segment];
        let header = &slice.header;
        let tiles = &pps.tiles;
        self.header = header;
        self.segment = segment;
        self.slice_qp = i32::from(header.qp);
        let address = header.slice_segment_address as usize;
        if address >= self.info.wctb * self.info.hctb {
            return Err(Fault::Invalid("slice_segment_address"));
        }
        self.ctb_ts = tiles.rs_to_ts[address] as usize;
        if header.dependent_slice_segment {
            // SliceAddrRs carries over from the segment before. If that is missing
            // this one cannot be decoded.
            let before = self.ctb_ts.checked_sub(1).ok_or(Fault::Invalid("dependent_slice_segment_flag"))?;
            self.slice_addr = self.info.ctb_slice[tiles.ts_to_rs[before] as usize];
            if self.slice_addr == u32::MAX {
                return Err(Fault::Invalid("the start of the slice is missing"));
            }
        } else {
            self.slice_addr = header.slice_segment_address;
            self.last_qp = self.slice_qp;
        }
        self.cu_qp_offset = [0; 2];
        self.prepare_slice()?;
        {
            let _step = step::enter(Step::Unescape);
            unescape(&pic.data[slice.nal.clone()], &mut self.cabac.data, None);
        }
        let start = 2 + (header.header_bits / 8) as usize;
        if start >= self.cabac.data.len() {
            return Err(Fault::End);
        }
        self.cabac.start(start);
        let kind = match (header.slice_type, header.cabac_init) {
            (SliceType::I, _) => 0,
            (SliceType::P, false) | (SliceType::B, true) => 1,
            _ => 2,
        };
        let fresh = Contexts::new(kind, self.slice_qp);
        let wctb = self.info.wctb;
        let sync = pps.entropy_coding_sync_enabled;
        let slice_addr = self.slice_addr;
        let mut first = true;
        loop {
            let rs = tiles.ts_to_rs[self.ctb_ts] as usize;
            let tile = tiles.tile_id[self.ctb_ts];
            let tile_of = |rs: usize| tiles.tile_id[tiles.rs_to_ts[rs] as usize];
            // Each CTU is decoded once: a slice that comes again must not
            // write in rows that are already handed out.
            if self.info.ctb_slice[rs] != u32::MAX {
                return Err(Fault::Invalid("the CTU has already been decoded"));
            }
            self.ctb_rs = rs;
            (self.ctb_x, self.ctb_y) = (rs % wctb, rs / wctb);
            self.tile = tile;
            if self.ctb_y > self.info.rows_filtered {
                self.info.widen();
            }
            self.info.ctb_slice[rs] = slice_addr;
            self.info.ctb_segment[rs] = segment as u16;
            let (x, y) = (self.ctb_x, self.ctb_y);
            let same = |rs: usize| self.info.ctb_slice[rs] == slice_addr && tile_of(rs) == tile;
            self.neighbours = [
                x > 0 && same(rs - 1),
                y > 0 && same(rs - wctb),
                x > 0 && y > 0 && same(rs - wctb - 1),
                y > 0 && x + 1 < wctb && same(rs - wctb + 1),
            ];
            // 9.3.1 and 9.3.2.1: where the contexts come from.
            let tile_start = self.ctb_ts == 0 || tiles.tile_id[self.ctb_ts - 1] != tile;
            let row_start = x == 0 || tile_of(rs - 1) != tile;
            if tile_start {
                self.cabac.contexts = fresh.clone();
                self.last_qp = self.slice_qp;
            } else if sync && row_start {
                self.cabac.contexts = if self.neighbours[UP_RIGHT] { self.wpp.clone() } else { fresh.clone() };
                self.last_qp = self.slice_qp;
            } else if first {
                self.cabac.contexts = if header.dependent_slice_segment { self.dependent.clone() } else { fresh.clone() };
            }
            first = false;
            let decoded = self.ctu();
            if decoded.is_err() || self.cabac.overrun() {
                // Half a CTU counts as missing.
                self.info.ctb_slice[rs] = u32::MAX;
                return Err(decoded.err().unwrap_or(Fault::End));
            }
            let end = self.cabac.terminate();
            self.ctb_done();
            // After the second CTU of the row the contexts are saved for the row below.
            if sync && (rs % wctb == 1 || (rs > 1 && tile_of(rs - 2) != tile)) {
                self.wpp = self.cabac.contexts.clone();
            }
            self.ctb_ts += 1;
            if end {
                if pps.dependent_slice_segments_enabled {
                    self.dependent = self.cabac.contexts.clone();
                }
                // The slice must end exactly here. If it does not, something has
                // gone wrong on the way, although everything could be decoded.
                if !self.cabac.clean_end() || !self.cabac.nothing_left() {
                    return Err(Fault::Invalid("end_of_slice_segment_flag"));
                }
                return Ok(());
            }
            if self.ctb_ts >= tiles.ts_to_rs.len() {
                return Err(Fault::Invalid("the slice goes outside the picture"));
            }
            let next = tiles.ts_to_rs[self.ctb_ts] as usize;
            let new_tile = tiles.tile_id[self.ctb_ts] != tile;
            if (pps.tiles_enabled && new_tile) || (sync && (next % wctb == 0 || tile_of(next - 1) != tiles.tile_id[self.ctb_ts])) {
                // end_of_subset_one_bit and byte_alignment( ).
                if !self.cabac.terminate() || !self.cabac.clean_end() {
                    return Err(Fault::Invalid("end_of_subset_one_bit"));
                }
                let at = self.cabac.aligned();
                if at >= self.cabac.data.len() {
                    return Err(Fault::End);
                }
                self.cabac.start(at);
            }
        }
    }

    /// 7.3.8.2
    fn ctu(&mut self) -> Res<()> {
        if self.header.sao_luma || self.header.sao_chroma {
            self.sao_syntax();
        }
        if !self.pps.cu_qp_delta_enabled {
            self.qp_y = self.slice_qp;
        }
        self.quadtree(self.ctb_x << self.log2_ctb, self.ctb_y << self.log2_ctb, self.log2_ctb, 0)
    }

    /// 7.3.8.3
    fn sao_syntax(&mut self) {
        let (rs, wctb) = (self.ctb_rs, self.info.wctb);
        let tiles = &self.pps.tiles;
        let in_tile = |other: usize| tiles.tile_id[tiles.rs_to_ts[other] as usize] == self.tile;
        if self.ctb_x > 0 && rs as u32 > self.slice_addr && in_tile(rs - 1) && self.cabac.flag(cabac::SAO_MERGE) {
            self.info.sao[rs] = self.info.sao[rs - 1];
            return;
        }
        if self.ctb_y > 0
            && rs - wctb >= self.slice_addr as usize
            && in_tile(rs - wctb)
            && self.cabac.flag(cabac::SAO_MERGE)
        {
            self.info.sao[rs] = self.info.sao[rs - wctb];
            return;
        }
        let mut sao = Sao::default();
        for c in 0..if self.chroma != 0 { 3 } else { 1 } {
            if !(if c == 0 { self.header.sao_luma } else { self.header.sao_chroma }) {
                continue;
            }
            if c == 2 {
                (sao.kind[2], sao.class[2]) = (sao.kind[1], sao.class[1]);
            } else if self.cabac.flag(cabac::SAO_TYPE) {
                sao.kind[c] = 1 + self.cabac.bypass() as u8;
            }
            if sao.kind[c] == 0 {
                continue;
            }
            let depth = if c == 0 { self.depth_luma } else { self.depth_chroma };
            let most = (1u32 << (depth.min(10) - 5)) - 1;
            let mut offsets = [0i32; 4];
            for offset in &mut offsets {
                while (*offset as u32) < most && self.cabac.bypass() == 1 {
                    *offset += 1;
                }
            }
            if sao.kind[c] == 1 {
                for offset in offsets.iter_mut().filter(|offset| **offset != 0) {
                    if self.cabac.bypass() == 1 {
                        *offset = -*offset;
                    }
                }
                sao.band[c] = self.cabac.bypass_bits(5) as u8;
            } else {
                // Edges: the first two raise and the last two lower.
                (offsets[2], offsets[3]) = (-offsets[2], -offsets[3]);
                if c == 0 {
                    sao.class[0] = self.cabac.bypass_bits(2) as u8;
                } else if c == 1 {
                    sao.class[1] = self.cabac.bypass_bits(2) as u8;
                    sao.class[2] = sao.class[1];
                }
            }
            let range = &self.pps.range;
            let scale = if c == 0 { range.log2_sao_offset_scale_luma } else { range.log2_sao_offset_scale_chroma };
            sao.offset[c] = offsets.map(|offset| (offset << scale) as i16);
        }
        self.info.sao[rs] = sao;
    }

    /// 7.3.8.4
    fn quadtree(&mut self, x0: usize, y0: usize, log2: usize, depth: usize) -> Res<()> {
        let size = 1usize << log2;
        let split = if x0 + size <= self.width && y0 + size <= self.height && log2 > self.log2_min_cb {
            let deeper = |dec: &Self, x: isize, y: isize| {
                dec.available(x0, y0, x, y) && usize::from(dec.cu_at(x as usize, y as usize) >> CU_DEPTH) > depth
            };
            let ctx = usize::from(deeper(self, x0 as isize - 1, y0 as isize)) + usize::from(deeper(self, x0 as isize, y0 as isize - 1));
            self.cabac.flag(cabac::SPLIT_CU + ctx)
        } else {
            log2 > self.log2_min_cb
        };
        if self.pps.cu_qp_delta_enabled && log2 >= usize::from(self.pps.log2_min_cu_qp_delta_size(self.sps)) {
            self.start_quantization_group(x0, y0);
        }
        if self.header.cu_chroma_qp_offset_enabled && log2 >= usize::from(self.pps.log2_min_cu_chroma_qp_offset_size(self.sps)) {
            self.offset_coded = false;
        }
        if !split {
            return self.coding_unit(x0, y0, log2, depth);
        }
        let (x1, y1) = (x0 + size / 2, y0 + size / 2);
        self.quadtree(x0, y0, log2 - 1, depth + 1)?;
        if x1 < self.width {
            self.quadtree(x1, y0, log2 - 1, depth + 1)?;
        }
        if y1 < self.height {
            self.quadtree(x0, y1, log2 - 1, depth + 1)?;
        }
        if x1 < self.width && y1 < self.height {
            self.quadtree(x1, y1, log2 - 1, depth + 1)?;
        }
        Ok(())
    }

    /// 8.6.1: qPY_PRED for the group that begins here.
    fn start_quantization_group(&mut self, x: usize, y: usize) {
        self.delta_coded = false;
        self.cu_qp_delta = 0;
        let mask = (1usize << self.log2_ctb) - 1;
        let stored = |dec: &Self, x: usize, y: usize| {
            i32::from(dec.info.qp[(y >> dec.log2_min_cb) * dec.info.wcb + (x >> dec.log2_min_cb)])
        };
        // Neighbors count only within the same CTU; otherwise the latest unit applies.
        let a = if x & mask != 0 { stored(self, x - 1, y) } else { self.last_qp };
        let b = if y & mask != 0 { stored(self, x, y - 1) } else { self.last_qp };
        self.qp_pred = (a + b + 1) >> 1;
    }

    /// (8-283)
    fn derive_qp(&mut self) {
        let offset = 6 * (self.depth_luma as i32 - 8);
        self.qp_y = (self.qp_pred + self.cu_qp_delta + 52 + 2 * offset).rem_euclid(52 + offset) - offset;
    }

    /// 7.3.8.5
    fn coding_unit(&mut self, x0: usize, y0: usize, log2: usize, depth: usize) -> Res<()> {
        let size = 1usize << log2;
        let bypass = self.pps.transquant_bypass_enabled && self.cabac.flag(cabac::CU_TRANSQUANT_BYPASS);
        let mut skip = false;
        if self.header.slice_type != SliceType::I {
            let skipped =
                |dec: &Self, x: isize, y: isize| dec.available(x0, y0, x, y) && dec.cu_at(x as usize, y as usize) & CU_SKIP != 0;
            let ctx =
                usize::from(skipped(self, x0 as isize - 1, y0 as isize)) + usize::from(skipped(self, x0 as isize, y0 as isize - 1));
            skip = self.cabac.flag(cabac::CU_SKIP + ctx);
        }
        self.cu = Cu { x: x0, y: y0, log2, bypass, depth, ..Cu::default() };
        if self.pps.cu_qp_delta_enabled {
            self.derive_qp();
        }
        let mut flags = (depth as u8) << CU_DEPTH | if bypass { CU_NO_FILTER } else { 0 };
        // A CTU that went wrong can come once more, and then the old content is still there.
        if self.damaged {
            let w4 = self.info.w4;
            for row in self.info.flags[(y0 >> 2) * w4..].chunks_mut(w4).take(size >> 2) {
                row[x0 >> 2..(x0 + size) >> 2].iter_mut().for_each(|unit| *unit &= !INTRA);
            }
        }
        // The edge of the coding block is both a transform edge and a prediction edge.
        self.mark_edges(x0, y0, size, size, TU_LEFT | PU_LEFT, TU_TOP | PU_TOP);
        let mut pcm = false;
        let mut root_cbf = true;
        if skip {
            flags |= CU_SKIP;
            self.set_cu(x0, y0, log2, flags);
            self.set_intra_modes(x0, y0, size, size, 1);
            let pu = self.prediction_unit(size, size, true)?;
            self.inter_pu(x0, y0, size, size, 0, &pu)?;
            root_cbf = false;
        } else {
            let intra = self.header.slice_type == SliceType::I || self.cabac.flag(cabac::PRED_MODE);
            self.cu.intra = intra;
            if intra {
                flags |= CU_INTRA;
            }
            if !intra || log2 == self.log2_min_cb {
                self.cu.part = self.part_mode(log2, intra);
            }
            self.set_cu(x0, y0, log2, flags);
            if intra {
                let w4 = self.info.w4;
                for row in self.info.flags[(y0 >> 2) * w4..].chunks_mut(w4).take(size >> 2) {
                    row[x0 >> 2..(x0 + size) >> 2].iter_mut().for_each(|unit| *unit |= INTRA);
                }
                let pcm_sizes = self.sps.pcm.as_ref().filter(|_| self.cu.part == PART_2NX2N);
                if pcm_sizes.is_some_and(|pcm| (usize::from(pcm.log2_min_cb)..=usize::from(pcm.log2_max_cb)).contains(&log2)) {
                    pcm = self.cabac.terminate();
                }
                if pcm {
                    if self.sps.pcm.is_some_and(|pcm| pcm.loop_filter_disabled) {
                        self.set_cu(x0, y0, log2, flags | CU_NO_FILTER);
                    }
                    self.set_intra_modes(x0, y0, size, size, 1);
                    self.pcm_sample(x0, y0, log2)?;
                } else {
                    self.intra_modes(x0, y0, log2);
                }
            } else {
                self.set_intra_modes(x0, y0, size, size, 1);
                let (half, quarter) = (size / 2, size / 4);
                // The position and size of the parts for each PartMode.
                let parts: &[(usize, usize, usize, usize)] = match self.cu.part {
                    PART_2NX2N => &[(0, 0, size, size)],
                    PART_2NXN => &[(0, 0, size, half), (0, half, size, half)],
                    PART_NX2N => &[(0, 0, half, size), (half, 0, half, size)],
                    PART_2NXNU => &[(0, 0, size, quarter), (0, quarter, size, size - quarter)],
                    PART_2NXND => &[(0, 0, size, size - quarter), (0, size - quarter, size, quarter)],
                    PART_NLX2N => &[(0, 0, quarter, size), (quarter, 0, size - quarter, size)],
                    PART_NRX2N => &[(0, 0, size - quarter, size), (size - quarter, 0, quarter, size)],
                    _ => &[(0, 0, half, half), (half, 0, half, half), (0, half, half, half), (half, half, half, half)],
                };
                let mut merged = false;
                for (index, &(x, y, w, h)) in parts.iter().enumerate() {
                    let pu = self.prediction_unit(w, h, false)?;
                    merged = pu.merge;
                    if index > 0 {
                        self.mark_edges(x0 + x, y0 + y, w, h, if x > 0 { PU_LEFT } else { 0 }, if y > 0 { PU_TOP } else { 0 });
                    }
                    self.inter_pu(x0 + x, y0 + y, w, h, index, &pu)?;
                }
                if !(self.cu.part == PART_2NX2N && merged) {
                    root_cbf = self.cabac.flag(cabac::RQT_ROOT_CBF);
                }
            }
        }
        if root_cbf && !pcm {
            self.cu.intra_split = self.cu.intra && self.cu.part == PART_NXN;
            self.cu.max_trafo_depth = if self.cu.intra {
                usize::from(self.sps.max_transform_hierarchy_depth_intra) + usize::from(self.cu.intra_split)
            } else {
                usize::from(self.sps.max_transform_hierarchy_depth_inter)
            };
            self.transform_tree(x0, y0, x0, y0, log2, 0, 0, [[false; 2]; 2])?;
        }
        let qp = self.qp_y as i8;
        Self::fill(&mut self.info.qp, self.info.wcb, self.log2_min_cb, x0, y0, size, size, qp);
        self.last_qp = self.qp_y;
        Ok(())
    }

    /// part_mode (table 9-45).
    fn part_mode(&mut self, log2: usize, intra: bool) -> u8 {
        if self.cabac.flag(cabac::PART_MODE) {
            return PART_2NX2N;
        }
        if intra {
            return PART_NXN;
        }
        let smallest = log2 == self.log2_min_cb;
        if smallest {
            if self.cabac.flag(cabac::PART_MODE + 1) {
                return PART_2NXN;
            }
            if log2 == 3 || self.cabac.flag(cabac::PART_MODE + 2) {
                return PART_NX2N;
            }
            return PART_NXN;
        }
        let horizontal = self.cabac.flag(cabac::PART_MODE + 1);
        if !self.sps.amp_enabled {
            return if horizontal { PART_2NXN } else { PART_NX2N };
        }
        if self.cabac.flag(cabac::PART_MODE + 3) {
            return if horizontal { PART_2NXN } else { PART_NX2N };
        }
        match (horizontal, self.cabac.bypass()) {
            (true, 0) => PART_2NXNU,
            (true, _) => PART_2NXND,
            (false, 0) => PART_NLX2N,
            (false, _) => PART_NRX2N,
        }
    }

    pub fn set_intra_modes(&mut self, x: usize, y: usize, w: usize, h: usize, mode: u8) {
        Self::fill(&mut self.info.intra_mode, self.info.w4, 2, x, y, w, h, mode);
    }

    /// The intra modes for a coding unit (7.3.8.5, 8.4.2 and 8.4.3).
    fn intra_modes(&mut self, x0: usize, y0: usize, log2: usize) {
        let size = 1usize << log2;
        let (parts, step) = if self.cu.part == PART_NXN { (4, size / 2) } else { (1, size) };
        let mut previous = [false; 4];
        for flag in &mut previous[..parts] {
            *flag = self.cabac.flag(cabac::PREV_INTRA_LUMA_PRED);
        }
        for part in 0..parts {
            let (x, y) = (x0 + (part & 1) * step, y0 + (part >> 1) * step);
            // mpm_idx or rem_intra_luma_pred_mode.
            let coded = if previous[part] {
                if self.cabac.bypass() == 0 { 0 } else { 1 + self.cabac.bypass() }
            } else {
                self.cabac.bypass_bits(5)
            };
            let neighbour = |dec: &Self, xn: isize, yn: isize| {
                if dec.available(x, y, xn, yn) { dec.info.intra_mode[(yn as usize >> 2) * dec.info.w4 + (xn as usize >> 2)] } else { 1 }
            };
            let a = neighbour(self, x as isize - 1, y as isize);
            // Above counts only within the CTU.
            let b = if y & ((1 << self.log2_ctb) - 1) == 0 { 1 } else { neighbour(self, x as isize, y as isize - 1) };
            let mut candidates = if a == b {
                if a < 2 { [0, 1, 26] } else { [a, 2 + (a + 29) % 32, 2 + (a - 2 + 1) % 32] }
            } else {
                [a, b, if a != 0 && b != 0 { 0 } else if a != 1 && b != 1 { 1 } else { 26 }]
            };
            let mode = if previous[part] {
                candidates[coded as usize]
            } else {
                candidates.sort_unstable();
                candidates.iter().fold(coded as u8, |mode, &candidate| mode + u8::from(mode >= candidate))
            };
            self.cu.luma_modes[part] = mode;
            self.set_intra_modes(x, y, step, step, mode);
        }
        // intra_chroma_pred_mode: one for the whole unit, except in 4:4:4.
        let chroma_parts = if self.chroma == 3 { parts } else { usize::from(self.chroma != 0) };
        for part in 0..chroma_parts {
            let coded = if self.cabac.flag(cabac::INTRA_CHROMA_PRED_MODE) { self.cabac.bypass_bits(2) as usize } else { 4 };
            let luma = self.cu.luma_modes[part];
            // Table 8-2.
            let mode = match coded {
                4 => luma,
                _ if [0, 26, 10, 1][coded] == luma => 34,
                _ => [0, 26, 10, 1][coded],
            };
            self.cu.chroma_derived[part] = coded == 4;
            self.cu.chroma_modes[part] = if self.chroma == 2 { CHROMA_422_MODE[usize::from(mode)] } else { mode };
        }
    }

    /// 7.3.8.7 and (8-12), (8-15), (8-16).
    fn pcm_sample(&mut self, x0: usize, y0: usize, log2: usize) -> Res<()> {
        let pcm = self.sps.pcm.ok_or(Fault::Invalid("pcm_flag"))?;
        if !self.cabac.clean_end() {
            return Err(Fault::Invalid("pcm_alignment_zero_bit"));
        }
        let start = self.cabac.aligned();
        let data = self.cabac.data.get(start..).ok_or(Fault::End)?;
        let mut bits = Bits::plain(data);
        let size = 1usize << log2;
        for c in 0..if self.chroma != 0 { 3 } else { 1 } {
            let (x, y, w, h) =
                if c == 0 { (x0, y0, size, size) } else { (x0 >> self.sx, y0 >> self.sy, size >> self.sx, size >> self.sy) };
            let (depth, coded) =
                if c == 0 { (self.depth_luma, pcm.bit_depth_luma) } else { (self.depth_chroma, pcm.bit_depth_chroma) };
            let shift = depth.saturating_sub(u32::from(coded));
            let stride = self.planes[c].stride;
            let rows = self.planes[c].rows_mut(y, h);
            for row in rows.chunks_mut(stride) {
                for sample in &mut row[x..x + w] {
                    *sample = P::from_i32((bits.bits(u32::from(coded))? << shift) as i32);
                }
            }
        }
        let end = start + bits.position().div_ceil(8);
        if end >= self.cabac.data.len() {
            return Err(Fault::End);
        }
        self.cabac.start(end);
        Ok(())
    }

    /// 7.3.8.6 and 7.3.8.9
    fn prediction_unit(&mut self, w: usize, h: usize, skip: bool) -> Res<PuSyntax> {
        let mut pu = PuSyntax::default();
        let merge_cands = usize::from(self.header.max_num_merge_cand);
        if skip || self.cabac.flag(cabac::MERGE_FLAG) {
            pu.merge = true;
            if merge_cands > 1 && self.cabac.flag(cabac::MERGE_IDX) {
                pu.merge_idx = 1;
                while pu.merge_idx < merge_cands - 1 && self.cabac.bypass() == 1 {
                    pu.merge_idx += 1;
                }
            }
            return Ok(pu);
        }
        pu.lists = 1;
        if self.header.slice_type == SliceType::B {
            // inter_pred_idc (table 9-47): small blocks may not have two lists.
            pu.lists = if w + h != 12 && self.cabac.flag(cabac::INTER_PRED_IDC + self.cu.depth) {
                3
            } else {
                1 << self.cabac.bin(cabac::INTER_PRED_IDC + 4)
            };
        }
        for list in 0..2 {
            if pu.lists & 1 << list == 0 {
                continue;
            }
            let most = usize::from(self.header.num_ref_idx_active[list]).saturating_sub(1);
            while pu.ref_idx[list] < most {
                let more = match pu.ref_idx[list] {
                    index @ (0 | 1) => self.cabac.bin(cabac::REF_IDX + index),
                    _ => self.cabac.bypass(),
                };
                if more == 0 {
                    break;
                }
                pu.ref_idx[list] += 1;
            }
            if !(list == 1 && self.header.mvd_l1_zero && pu.lists == 3) {
                pu.mvd[list] = self.mvd_coding()?;
            }
            pu.mvp[list] = self.cabac.flag(cabac::MVP_FLAG);
        }
        Ok(pu)
    }

    fn mvd_coding(&mut self) -> Res<[i32; 2]> {
        let greater0 = [self.cabac.flag(cabac::ABS_MVD_GREATER0), self.cabac.flag(cabac::ABS_MVD_GREATER0)];
        let mut greater1 = [false; 2];
        for (greater1, &greater0) in greater1.iter_mut().zip(&greater0) {
            *greater1 = greater0 && self.cabac.flag(cabac::ABS_MVD_GREATER1);
        }
        let mut mvd = [0i32; 2];
        for i in 0..2 {
            if greater0[i] {
                let size = if greater1[i] { 2 + self.exp_golomb(1)? as i32 } else { 1 };
                mvd[i] = if self.cabac.bypass() == 1 { -size } else { size };
            }
        }
        Ok(mvd)
    }

    /// 9.3.3.5: EGk without contexts.
    pub fn exp_golomb(&mut self, mut k: u32) -> Res<u32> {
        let mut value = 0u32;
        while self.cabac.bypass() == 1 {
            value += 1 << k;
            k += 1;
            if k > 24 {
                return Err(Fault::Invalid("too long a value"));
            }
        }
        Ok(value + self.cabac.bypass_bits(k))
    }

    /// 7.3.8.8: `parent` is cbf_cb and cbf_cr one step up, upper and lower half.
    #[allow(clippy::too_many_arguments)]
    fn transform_tree(
        &mut self,
        x0: usize,
        y0: usize,
        x_base: usize,
        y_base: usize,
        log2: usize,
        depth: usize,
        block: usize,
        parent: [[bool; 2]; 2],
    ) -> Res<()> {
        let cu = self.cu;
        let inter_split = usize::from(self.sps.max_transform_hierarchy_depth_inter) == 0 && !cu.intra && cu.part != PART_2NX2N && depth == 0;
        let split = if log2 <= self.log2_max_tb && log2 > self.log2_min_tb && depth < cu.max_trafo_depth && !(cu.intra_split && depth == 0) {
            self.cabac.flag(cabac::SPLIT_TRANSFORM + 5 - log2)
        } else {
            log2 > self.log2_max_tb || (cu.intra_split && depth == 0) || inter_split
        };
        let mut cbf = [[false; 2]; 2];
        if (log2 > 2 && self.chroma != 0) || self.chroma == 3 {
            for c in 0..2 {
                if depth == 0 || parent[c][0] {
                    cbf[c][0] = self.cabac.flag(cabac::CBF_CHROMA + depth);
                    if self.chroma == 2 && (!split || log2 == 3) {
                        cbf[c][1] = self.cabac.flag(cabac::CBF_CHROMA + depth);
                    }
                }
            }
        } else if log2 == 2 {
            cbf = parent;
        }
        if split {
            let half = 1usize << (log2 - 1);
            for block in 0..4 {
                self.transform_tree(x0 + (block & 1) * half, y0 + (block >> 1) * half, x0, y0, log2 - 1, depth + 1, block, cbf)?;
            }
            return Ok(());
        }
        let chroma_coded = cbf != [[false; 2]; 2];
        let cbf_luma = if cu.intra || depth != 0 || chroma_coded { self.cabac.flag(cabac::CBF_LUMA + usize::from(depth == 0)) } else { true };
        self.transform_unit(x0, y0, x_base, y_base, log2, block, cbf_luma, cbf)
    }

    /// 7.3.8.10, and the order in 8.4.4.1: each block is predicted, and then
    /// gets its residual.
    #[allow(clippy::too_many_arguments)]
    fn transform_unit(
        &mut self,
        x0: usize,
        y0: usize,
        x_base: usize,
        y_base: usize,
        log2: usize,
        block: usize,
        cbf_luma: bool,
        cbf: [[bool; 2]; 2],
    ) -> Res<()> {
        let cu = self.cu;
        let size = 1usize << log2;
        self.mark_edges(x0, y0, size, size, TU_LEFT, TU_TOP);
        let chroma_coded = cbf != [[false; 2]; 2];
        if cbf_luma || chroma_coded {
            if self.pps.cu_qp_delta_enabled && !self.delta_coded {
                self.delta_qp()?;
            }
            if self.header.cu_chroma_qp_offset_enabled && chroma_coded && !cu.bypass && !self.offset_coded {
                self.chroma_qp_offset();
            }
        }
        // Which part of a split intra unit the block lies in.
        let part = if cu.intra_split { usize::from(x0 >= cu.x + (1 << (cu.log2 - 1))) + 2 * usize::from(y0 >= cu.y + (1 << (cu.log2 - 1))) } else { 0 };
        let luma_mode = usize::from(cu.luma_modes[part]);
        if cu.intra {
            self.intra_predict(0, x0, y0, log2, luma_mode);
        }
        if cbf_luma {
            let w4 = self.info.w4;
            for row in self.info.flags[(y0 >> 2) * w4..].chunks_mut(w4).take(size >> 2) {
                for unit in &mut row[x0 >> 2..(x0 + size) >> 2] {
                    *unit |= CODED;
                }
            }
            let block = self.residual_coding(log2, 0, luma_mode)?;
            self.reconstruct(0, x0, y0, log2, &block, None);
        }
        if self.chroma == 0 {
            return Ok(());
        }
        let cross = self.pps.range.cross_component_prediction_enabled && cbf_luma;
        if log2 > 2 || self.chroma == 3 {
            let log2c = if self.chroma == 3 { log2 } else { log2 - 1 };
            let chroma_part = if self.chroma == 3 { part } else { 0 };
            let mode = usize::from(cu.chroma_modes[chroma_part]);
            if cross && cbf_luma {
                self.luma_residual[..size * size].copy_from_slice(&self.residual[..size * size]);
            }
            for c in 1..3 {
                let mut scale = 0;
                if cross && (!cu.intra || cu.chroma_derived[chroma_part]) {
                    scale = self.cross_comp_pred(c - 1);
                }
                for t in 0..if self.chroma == 2 { 2 } else { 1 } {
                    let (x, y) = (x0 >> self.sx, (y0 >> self.sy) + (t << log2c));
                    if cu.intra {
                        self.intra_predict(c, x, y, log2c, mode);
                    }
                    if cbf[c - 1][t] {
                        let block = self.residual_coding(log2c, c, mode)?;
                        self.reconstruct(c, x, y, log2c, &block, (scale != 0).then_some(scale));
                    } else if scale != 0 {
                        self.cross_only(c, x, y, log2c, scale);
                    }
                }
            }
        } else if block == 3 {
            let mode = usize::from(cu.chroma_modes[0]);
            for c in 1..3 {
                for t in 0..if self.chroma == 2 { 2 } else { 1 } {
                    let (x, y) = (x_base >> self.sx, (y_base >> self.sy) + (t << 2));
                    if cu.intra {
                        self.intra_predict(c, x, y, 2, mode);
                    }
                    if cbf[c - 1][t] {
                        let block = self.residual_coding(2, c, mode)?;
                        self.reconstruct(c, x, y, 2, &block, None);
                    }
                }
            }
        }
        Ok(())
    }

    /// delta_qp( )
    fn delta_qp(&mut self) -> Res<()> {
        self.delta_coded = true;
        let mut size = 0i32;
        while size < 5 && self.cabac.flag(cabac::CU_QP_DELTA_ABS + usize::from(size > 0)) {
            size += 1;
        }
        if size == 5 {
            size += self.exp_golomb(0)? as i32;
        }
        if size != 0 && self.cabac.bypass() == 1 {
            size = -size;
        }
        let offset = 6 * (self.depth_luma as i32 - 8);
        if size < -(26 + offset / 2) || size > 25 + offset / 2 {
            return Err(Fault::Invalid("cu_qp_delta_abs"));
        }
        self.cu_qp_delta = size;
        self.derive_qp();
        Ok(())
    }

    /// chroma_qp_offset( )
    fn chroma_qp_offset(&mut self) {
        self.offset_coded = true;
        self.cu_qp_offset = [0; 2];
        if self.cabac.flag(cabac::CU_CHROMA_QP_OFFSET_FLAG) {
            let list = &self.pps.range.chroma_qp_offset_list;
            let mut index = 0;
            while index + 1 < list.len() && self.cabac.flag(cabac::CU_CHROMA_QP_OFFSET_IDX) {
                index += 1;
            }
            if let Some(&(cb, cr)) = list.get(index) {
                self.cu_qp_offset = [i32::from(cb), i32::from(cr)];
            }
        }
    }

    /// 7.3.8.12: gives ResScaleVal.
    fn cross_comp_pred(&mut self, c: usize) -> i32 {
        let mut log2 = 0;
        while log2 < 4 && self.cabac.flag(cabac::LOG2_RES_SCALE_ABS + 4 * c + log2) {
            log2 += 1;
        }
        if log2 == 0 {
            return 0;
        }
        let sign = self.cabac.flag(cabac::RES_SCALE_SIGN + c);
        (1 << (log2 - 1)) * if sign { -1 } else { 1 }
    }
}

/// Table 8-3: the mode for the color in 4:2:2.
pub(super) static CHROMA_422_MODE: [u8; 35] = [
    0, 1, 2, 2, 2, 2, 3, 5, 7, 8, 10, 12, 13, 15, 17, 18, 19, 20, 21, 22, 23, 23, 24, 24, 25, 25, 26, 27, 27, 28, 28, 29, 29, 30,
    31,
];

#[cfg(test)]
mod tests {
    use super::*;

    /// Two CTU rows of motion take turns, and when more room is needed those that are still to be read
    /// come along.
    #[test]
    fn rorelsen_foljer_med_nar_hela_bilden_far_plats() {
        let (w4, h4, ctb) = (5usize, 75usize, 16usize);
        let value = |y: usize, x: usize| MvField { mv: [[y as i16, x as i16]; 2], ..MvField::default() };
        for begun in 0..h4.div_ceil(ctb) {
            let mut info = Info { w4, h4, mvf: vec![MvField::default(); 2 * ctb * w4], mvf_mask: 2 * ctb - 1, rows_filtered: begun, ..Info::default() };
            for y in 0..((begun + 1) * ctb).min(h4) {
                let at = info.motion_row(y);
                (0..w4).for_each(|x| info.mvf[at + x] = value(y, x));
            }
            info.widen();
            info.widen();
            assert_eq!(info.mvf.len(), w4 * h4);
            for y in begun.saturating_sub(1) * ctb..((begun + 1) * ctb).min(h4) {
                assert_eq!(info.motion_row(y), y * w4);
                assert!((0..w4).all(|x| info.mvf[y * w4 + x] == value(y, x)), "rad {y} när {begun} är filtrerade");
            }
        }
    }
}
