//! An encoder for the tests: arithmetic coding (9.3.4 backwards) and the whole
//! syntax below the slice header (7.3.8) with random values. It does not
//! compute any pictures: what the stream means FFmpeg and our decoder each
//! get to say. Written from the tables of the standard, not from our
//! decoder, but the probability tables are borrowed from there.
use crate::tools::Random;
use dopeplayer::video::hevc::cabac::{self, Contexts};

pub const B: u8 = 0;
pub const P: u8 = 1;
pub const I: u8 = 2;

/// 9.3.4.4 in the standard (the encoder's side, which is only informative there).
pub struct Engine {
    out: Vec<u8>,
    used: u32,
    low: u32,
    range: u32,
    outstanding: u32,
    first: bool,
}

impl Engine {
    pub fn new() -> Self {
        Self { out: Vec::new(), used: 0, low: 0, range: 510, outstanding: 0, first: true }
    }

    fn write(&mut self, bit: bool) {
        if self.used % 8 == 0 {
            self.out.push(0);
            self.used = 0;
        }
        *self.out.last_mut().unwrap() |= u8::from(bit) << (7 - self.used);
        self.used += 1;
    }

    fn put(&mut self, bit: bool) {
        if self.first {
            self.first = false;
        } else {
            self.write(bit);
        }
        while self.outstanding > 0 {
            self.write(!bit);
            self.outstanding -= 1;
        }
    }

    fn renorm(&mut self) {
        while self.range < 256 {
            if self.low < 256 {
                self.put(false);
            } else if self.low >= 512 {
                self.low -= 512;
                self.put(true);
            } else {
                self.low -= 256;
                self.outstanding += 1;
            }
            self.range <<= 1;
            self.low <<= 1;
        }
    }

    pub fn encode(&mut self, contexts: &mut Contexts, ctx: usize, bin: bool) {
        let (lps, mps) = contexts.lps(ctx, self.range);
        self.range -= lps;
        if bin != mps {
            self.low += self.range;
            self.range = lps;
        }
        contexts.update(ctx, bin);
        self.renorm();
    }

    pub fn bypass(&mut self, bin: bool) {
        self.low <<= 1;
        if bin {
            self.low += self.range;
        }
        if self.low >= 1024 {
            self.put(true);
            self.low -= 1024;
        } else if self.low < 512 {
            self.put(false);
        } else {
            self.low -= 512;
            self.outstanding += 1;
        }
    }

    /// The symbol before an end. After a one the encoder is flushed, the last
    /// one becomes the stop bit, the byte is padded with zeros and the encoder starts over.
    pub fn terminate(&mut self, bin: bool) {
        self.range -= 2;
        if !bin {
            return self.renorm();
        }
        self.low += self.range;
        self.range = 2;
        self.renorm();
        self.put(self.low >> 9 & 1 != 0);
        self.write(self.low >> 8 & 1 != 0);
        self.write(true);
        while self.used % 8 != 0 {
            self.write(false);
        }
        (self.low, self.range, self.outstanding, self.first) = (0, 510, 0, true);
    }

    /// Bits past the encoder (PCM), after an end.
    pub fn raw(&mut self, value: u32, count: u32) {
        for bit in (0..count).rev() {
            self.write(value >> bit & 1 != 0);
        }
    }

    pub fn take(&mut self) -> Vec<u8> {
        assert!(self.used % 8 == 0 && self.first);
        self.used = 0;
        std::mem::take(&mut self.out)
    }
}

#[derive(Clone, Default, Debug)]
pub struct Pcm {
    pub bits: [u32; 2],
    pub log2_min: u32,
    pub log2_max: u32,
}

/// What in the SPS controls the syntax below the slice header.
#[derive(Clone, Default, Debug)]
pub struct Seq {
    pub chroma: u32,
    pub width: u32,
    pub height: u32,
    pub depth: u32,
    pub log2_min_cb: u32,
    pub log2_ctb: u32,
    pub log2_min_tb: u32,
    pub log2_max_tb: u32,
    pub depth_inter: u32,
    pub depth_intra: u32,
    pub amp: bool,
    pub pcm: Option<Pcm>,
    pub ts_context: bool,
    pub implicit_rdpcm: bool,
    pub explicit_rdpcm: bool,
    pub rice: bool,
}

/// What in the PPS controls the syntax below the slice header.
#[derive(Clone, Default, Debug)]
pub struct Pic {
    pub sign_hiding: bool,
    pub transform_skip: bool,
    pub log2_max_ts: u32,
    pub qp_delta_depth: Option<u32>,
    pub transquant_bypass: bool,
    pub cross_component: bool,
    pub chroma_offset_depth: u32,
    /// The length of the list of chroma steps, zero without a list.
    pub chroma_offsets: u32,
    /// The widths and heights of the tiles in CTBs.
    pub columns: Vec<u32>,
    pub rows: Vec<u32>,
    pub wpp: bool,
    pub dependent: bool,
}

/// What in the slice header controls the syntax below it.
#[derive(Clone, Default, Debug)]
pub struct Slice {
    pub kind: u8,
    pub refs: [u32; 2],
    pub merge: u32,
    pub mvd_l1_zero: bool,
    pub sao: [bool; 2],
    pub chroma_offset: bool,
    pub init: usize,
    pub qp: i32,
    /// The highest QpY that units with coefficients may have.
    pub qp_most: i32,
    /// The residuals must fit in 16 bits also when chroma borrows from luma.
    pub calm: bool,
    /// SliceAddrRs.
    pub address: u32,
}

/// 6.5.1: the order of the CTBs with tiles.
pub struct Layout {
    pub w: usize,
    pub h: usize,
    pub rs_to_ts: Vec<usize>,
    pub ts_to_rs: Vec<usize>,
    /// The number of the tile for each CTB in tile order.
    pub tile: Vec<usize>,
}

impl Layout {
    pub fn new(seq: &Seq, pic: &Pic) -> Self {
        let w = seq.width.div_ceil(1 << seq.log2_ctb) as usize;
        let h = seq.height.div_ceil(1 << seq.log2_ctb) as usize;
        assert_eq!(pic.columns.iter().sum::<u32>() as usize, w);
        assert_eq!(pic.rows.iter().sum::<u32>() as usize, h);
        let bounds = |sizes: &[u32]| -> Vec<usize> {
            let mut at = vec![0];
            for size in sizes {
                at.push(at.last().unwrap() + *size as usize);
            }
            at
        };
        let (col, row) = (bounds(&pic.columns), bounds(&pic.rows));
        let mut rs_to_ts = vec![0; w * h];
        let mut ts_to_rs = vec![0; w * h];
        let mut tile = vec![0; w * h];
        for rs in 0..w * h {
            let (x, y) = (rs % w, rs / w);
            let tx = (0..pic.columns.len()).find(|&i| x < col[i + 1]).unwrap();
            let ty = (0..pic.rows.len()).find(|&j| y < row[j + 1]).unwrap();
            let mut ts = 0;
            for i in 0..tx {
                ts += pic.rows[ty] as usize * pic.columns[i] as usize;
            }
            for j in 0..ty {
                ts += w * pic.rows[j] as usize;
            }
            ts += (y - row[ty]) * pic.columns[tx] as usize + x - col[tx];
            rs_to_ts[rs] = ts;
            ts_to_rs[ts] = rs;
            tile[ts] = ty * pic.columns.len() + tx;
        }
        Self { w, h, rs_to_ts, ts_to_rs, tile }
    }
}

/// 6.5.3–6.5.5: the three scan orders for a square with side `size`.
fn scans(size: usize) -> [Vec<(usize, usize)>; 3] {
    let mut diagonal = Vec::new();
    let (mut x, mut y) = (0i32, 0i32);
    while diagonal.len() < size * size {
        while y >= 0 {
            if (x as usize) < size && (y as usize) < size {
                diagonal.push((x as usize, y as usize));
            }
            y -= 1;
            x += 1;
        }
        y = x;
        x = 0;
    }
    let horizontal = (0..size * size).map(|i| (i % size, i / size)).collect();
    let vertical = (0..size * size).map(|i| (i / size, i % size)).collect();
    [diagonal, horizontal, vertical]
}

/// Table 9-50, with one more place that is never coded.
const CTX_IDX_MAP: [usize; 16] = [0, 1, 4, 5, 2, 3, 4, 5, 6, 6, 8, 8, 7, 7, 8, 8];

/// Table 8-3: the direction of chroma in 4:2:2.
const MODE_422: [u8; 35] =
    [0, 1, 2, 2, 2, 2, 3, 5, 7, 8, 10, 11, 13, 15, 16, 18, 19, 20, 21, 22, 23, 23, 24, 24, 25, 25, 26, 27, 27, 28, 28, 29, 29, 30, 31];

const NOT_INTRA: u8 = 255;
const NXN: u8 = 3;
/// The highest level in blocks without transform.
const PLAIN: u32 = 1000;

/// How much of each kind is generated at random, in percent.
#[derive(Clone, Debug)]
pub struct Taste {
    pub split: u32,
    pub skip: u32,
    pub intra: u32,
    pub pcm: u32,
    pub bypass: u32,
    pub cbf: u32,
    pub sub_block: u32,
    pub sig: u32,
    pub big: u32,
    pub long_mv: u32,
}

impl Taste {
    pub fn random(r: &mut Random) -> Self {
        let mut pick = |choices: &[u32]| choices[r.below(choices.len())];
        Self {
            split: pick(&[20, 50, 80]),
            skip: pick(&[10, 30, 60]),
            intra: pick(&[10, 35, 70]),
            pcm: pick(&[5, 15, 40]),
            bypass: pick(&[10, 30]),
            cbf: pick(&[30, 60, 90]),
            sub_block: pick(&[30, 60, 90]),
            sig: pick(&[10, 30, 60, 90]),
            big: pick(&[0, 1, 5]),
            long_mv: pick(&[0, 2, 10]),
        }
    }
}

pub struct Coder {
    pub seq: Seq,
    pub pic: Pic,
    pub layout: Layout,
    pub taste: Taste,
    pub r: Random,
    e: Engine,
    ctx: Contexts,
    saved_wpp: Option<Contexts>,
    saved_end: Option<Contexts>,
    scan: [[Vec<(usize, usize)>; 3]; 4],
    // Per picture.
    depth8: Vec<u8>,
    skip8: Vec<bool>,
    mode4: Vec<u8>,
    slice_of: Vec<u32>,
    qp8: Vec<i8>,
    // Per slice and tile.
    slice: Slice,
    tile: usize,
    // Per quantization group: the latest unit's QpY, the expected one and the step.
    qp_last: i32,
    qp_expected: i32,
    qp_step: i32,
    // Per coding unit.
    qp_coded: bool,
    offset_coded: bool,
    lossless: bool,
    intra: bool,
    part: u8,
    cu: (i32, i32, u32),
    max_depth: u32,
    luma_modes: [u8; 4],
    chroma_modes: [u8; 4],
    chroma_coded: [u8; 4],
}

impl Coder {
    pub fn new(seq: &Seq, seed: u64) -> Self {
        let pic = Pic { columns: vec![seq.width.div_ceil(1 << seq.log2_ctb)], rows: vec![seq.height.div_ceil(1 << seq.log2_ctb)], ..Pic::default() };
        let mut r = Random::round(seed, 77);
        Self {
            layout: Layout::new(seq, &pic),
            seq: seq.clone(),
            pic,
            taste: Taste::random(&mut r),
            r,
            e: Engine::new(),
            ctx: Contexts::new(0, 26),
            saved_wpp: None,
            saved_end: None,
            scan: [scans(1), scans(2), scans(4), scans(8)],
            depth8: Vec::new(),
            skip8: Vec::new(),
            mode4: Vec::new(),
            slice_of: Vec::new(),
            qp8: Vec::new(),
            qp_last: 0,
            qp_expected: 0,
            qp_step: 0,
            slice: Slice::default(),
            tile: 0,
            qp_coded: false,
            offset_coded: false,
            lossless: false,
            intra: false,
            part: 0,
            cu: (0, 0, 0),
            max_depth: 0,
            luma_modes: [0; 4],
            chroma_modes: [0; 4],
            chroma_coded: [0; 4],
        }
    }

    /// A new picture, with its PPS.
    pub fn picture(&mut self, pic: &Pic) {
        self.pic = pic.clone();
        self.layout = Layout::new(&self.seq, pic);
        let (w, h) = (self.seq.width as usize, self.seq.height as usize);
        self.depth8 = vec![0; w.div_ceil(8) * h.div_ceil(8)];
        self.skip8 = vec![false; w.div_ceil(8) * h.div_ceil(8)];
        self.mode4 = vec![NOT_INTRA; w.div_ceil(4) * h.div_ceil(4)];
        self.slice_of = vec![u32::MAX; self.layout.w * self.layout.h];
        self.qp8 = vec![0; w.div_ceil(8) * h.div_ceil(8)];
        self.saved_wpp = None;
        self.saved_end = None;
    }

    fn chance(&mut self, percent: u32) -> bool {
        self.r.below(100) < percent as usize
    }

    fn bin(&mut self, ctx: usize, value: bool) {
        self.e.encode(&mut self.ctx, ctx, value);
    }

    fn bypass(&mut self, value: bool) {
        self.e.bypass(value);
    }

    /// 9.3.3.5 without context: the top bits first.
    fn bits(&mut self, value: u32, count: u32) {
        for bit in (0..count).rev() {
            self.e.bypass(value >> bit & 1 != 0);
        }
    }

    /// 9.3.3.2 with cRiceParam zero. `ctx` gives the context for each symbol,
    /// or none.
    fn unary(&mut self, value: u32, max: u32, ctx: impl Fn(u32) -> Option<usize>) {
        for i in 0..value.min(max) + u32::from(value < max) {
            match ctx(i) {
                Some(ctx) => self.bin(ctx, i < value),
                None => self.bypass(i < value),
            }
        }
    }

    /// 9.3.3.3.
    fn exp_golomb(&mut self, value: u32, mut k: u32) {
        let mut rest = value;
        loop {
            if rest >= 1 << k {
                self.bypass(true);
                rest -= 1 << k;
                k += 1;
            } else {
                self.bypass(false);
                self.bits(rest, k);
                return;
            }
        }
    }

    /// 6.4.1, for neighbors to the left and above.
    fn available(&self, x: i32, y: i32) -> bool {
        if x < 0 || y < 0 || x >= self.seq.width as i32 || y >= self.seq.height as i32 {
            return false;
        }
        let rs = (y >> self.seq.log2_ctb) as usize * self.layout.w + (x >> self.seq.log2_ctb) as usize;
        self.slice_of[rs] == self.slice.address && self.layout.tile[self.layout.rs_to_ts[rs]] == self.tile
    }

    fn at8(&self, x: i32, y: i32) -> usize {
        (y >> 3) as usize * (self.seq.width as usize).div_ceil(8) + (x >> 3) as usize
    }

    fn at4(&self, x: i32, y: i32) -> usize {
        (y >> 2) as usize * (self.seq.width as usize).div_ceil(4) + (x >> 2) as usize
    }

    /// A slice segment with CTBs `first..last` in tile order. Returns
    /// the substreams, one for each entry point.
    pub fn segment(&mut self, slice: &Slice, first: usize, last: usize, dependent: bool) -> Vec<Vec<u8>> {
        self.slice = slice.clone();
        let w = self.layout.w;
        let mut parts = Vec::new();
        let fresh = Contexts::new(slice.init, slice.qp);
        for ts in first..last {
            let rs = self.layout.ts_to_rs[ts];
            let (cx, cy) = (rs % w, rs / w);
            let tile = self.layout.tile[ts];
            let row_start = |rs: usize, tile: usize, layout: &Layout| rs % w == 0 || tile != layout.tile[layout.rs_to_ts[rs - 1]];
            self.slice_of[rs] = slice.address;
            self.tile = tile;
            // 8.6.1: here the count starts over from the QP of the slice.
            let new_tile = ts == 0 || tile != self.layout.tile[ts - 1];
            if new_tile || (ts == first && !dependent) || (self.pic.wpp && row_start(rs, tile, &self.layout)) {
                self.qp_last = slice.qp;
            }
            // 9.3.1 and 9.3.2.1.
            if ts == 0 || tile != self.layout.tile[ts - 1] {
                self.ctx = fresh.clone();
            } else if self.pic.wpp && row_start(rs, tile, &self.layout) {
                let size = 1 << self.seq.log2_ctb;
                self.ctx = match self.available((cx as i32 + 1) * size, (cy as i32 - 1) * size) {
                    true => self.saved_wpp.clone().expect("sparade kontexter"),
                    false => fresh.clone(),
                };
            } else if ts == first {
                self.ctx = if dependent { self.saved_end.clone().expect("förra segmentets kontexter") } else { fresh.clone() };
            }
            if slice.sao[0] || slice.sao[1] {
                self.sao(cx, cy, rs);
            }
            self.quadtree((cx as i32) << self.seq.log2_ctb, (cy as i32) << self.seq.log2_ctb, self.seq.log2_ctb, 0);
            if self.pic.wpp && (rs % w == 1 || (rs > 1 && tile != self.layout.tile[self.layout.rs_to_ts[rs - 2]])) {
                self.saved_wpp = Some(self.ctx.clone());
            }
            let end = ts + 1 == last;
            self.e.terminate(end);
            if end {
                parts.push(self.e.take());
            } else {
                let next = self.layout.ts_to_rs[ts + 1];
                let next_tile = self.layout.tile[ts + 1];
                if next_tile != tile || (self.pic.wpp && row_start(next, next_tile, &self.layout)) {
                    self.e.terminate(true);
                    parts.push(self.e.take());
                }
            }
        }
        if self.pic.dependent {
            self.saved_end = Some(self.ctx.clone());
        }
        parts
    }

    /// 7.3.8.3.
    fn sao(&mut self, rx: usize, ry: usize, rs: usize) {
        let layout = &self.layout;
        let same_tile = |other: usize| layout.tile[layout.rs_to_ts[rs]] == layout.tile[layout.rs_to_ts[other]];
        let left = rx > 0 && rs as u32 > self.slice.address && same_tile(rs - 1);
        let up = ry > 0 && rs as i64 - layout.w as i64 >= i64::from(self.slice.address) && same_tile(rs - layout.w);
        let mut merge = false;
        if left {
            merge = self.chance(25);
            self.bin(cabac::SAO_MERGE, merge);
        }
        if up && !merge {
            merge = self.chance(25);
            self.bin(cabac::SAO_MERGE, merge);
        }
        if merge {
            return;
        }
        let mut kind = 0;
        for c in 0..if self.seq.chroma != 0 { 3 } else { 1 } {
            if !self.slice.sao[usize::from(c > 0)] {
                continue;
            }
            if c < 2 {
                kind = self.r.below(3);
                self.bin(cabac::SAO_TYPE, kind != 0);
                if kind != 0 {
                    self.bypass(kind == 2);
                }
            }
            if kind == 0 {
                continue;
            }
            let max = (1 << (self.seq.depth.min(10) - 5)) - 1;
            let offsets: Vec<u32> = (0..4).map(|_| if self.chance(30) { 0 } else { self.r.below(max as usize + 1) as u32 }).collect();
            for &offset in &offsets {
                self.unary(offset, max, |_| None);
            }
            if kind == 1 {
                for &offset in &offsets {
                    if offset != 0 {
                        let sign = self.r.flag();
                        self.bypass(sign);
                    }
                }
                let band = self.r.below(32) as u32;
                self.bits(band, 5);
            } else if c < 2 {
                let class = self.r.below(4) as u32;
                self.bits(class, 2);
            }
        }
    }

    /// 7.3.8.4.
    fn quadtree(&mut self, x0: i32, y0: i32, log2: u32, depth: u32) {
        let (size, seq) = (1i32 << log2, &self.seq);
        let (width, height) = (seq.width as i32, seq.height as i32);
        let mut split = log2 > seq.log2_min_cb;
        if x0 + size <= width && y0 + size <= height && log2 > seq.log2_min_cb {
            split = self.chance(self.taste.split);
            let left = self.available(x0 - 1, y0) && u32::from(self.depth8[self.at8(x0 - 1, y0)]) > depth;
            let above = self.available(x0, y0 - 1) && u32::from(self.depth8[self.at8(x0, y0 - 1)]) > depth;
            self.bin(cabac::SPLIT_CU + usize::from(left) + usize::from(above), split);
        }
        if self.pic.qp_delta_depth.is_some_and(|diff| log2 >= self.seq.log2_ctb - diff) {
            self.qp_coded = false;
            self.qp_step = 0;
            // 8.6.1: the neighbors count only in the same CTB.
            let inside = (1 << self.seq.log2_ctb) - 1;
            let left = if x0 & inside != 0 { i32::from(self.qp8[self.at8(x0 - 1, y0)]) } else { self.qp_last };
            let above = if y0 & inside != 0 { i32::from(self.qp8[self.at8(x0, y0 - 1)]) } else { self.qp_last };
            self.qp_expected = (left + above + 1) >> 1;
        }
        if self.slice.chroma_offset && log2 >= self.seq.log2_ctb - self.pic.chroma_offset_depth {
            self.offset_coded = false;
        }
        if !split {
            self.coding_unit(x0, y0, log2, depth);
            self.qp_last = self.qp();
            for y in (y0..y0 + size).step_by(8) {
                for x in (x0..x0 + size).step_by(8) {
                    let at = self.at8(x, y);
                    self.qp8[at] = self.qp_last as i8;
                }
            }
            return;
        }
        let (x1, y1) = (x0 + size / 2, y0 + size / 2);
        self.quadtree(x0, y0, log2 - 1, depth + 1);
        if x1 < width {
            self.quadtree(x1, y0, log2 - 1, depth + 1);
        }
        if y1 < height {
            self.quadtree(x0, y1, log2 - 1, depth + 1);
        }
        if x1 < width && y1 < height {
            self.quadtree(x1, y1, log2 - 1, depth + 1);
        }
    }

    /// 7.3.8.5.
    fn coding_unit(&mut self, x0: i32, y0: i32, log2: u32, depth: u32) {
        let size = 1i32 << log2;
        self.lossless = false;
        if self.pic.transquant_bypass {
            self.lossless = self.chance(self.taste.bypass);
            self.bin(cabac::CU_TRANSQUANT_BYPASS, self.lossless);
        }
        let mut skip = false;
        if self.slice.kind != I {
            skip = self.chance(self.taste.skip);
            let left = self.available(x0 - 1, y0) && self.skip8[self.at8(x0 - 1, y0)];
            let above = self.available(x0, y0 - 1) && self.skip8[self.at8(x0, y0 - 1)];
            self.bin(cabac::CU_SKIP + usize::from(left) + usize::from(above), skip);
        }
        for y in (y0..y0 + size).step_by(4) {
            for x in (x0..x0 + size).step_by(4) {
                let (at8, at4) = (self.at8(x, y), self.at4(x, y));
                self.depth8[at8] = depth as u8;
                self.skip8[at8] = skip;
                self.mode4[at4] = NOT_INTRA;
            }
        }
        self.cu = (x0, y0, log2);
        self.intra = false;
        self.part = 0;
        if skip {
            self.prediction_unit(size, size, true, depth);
            return;
        }
        self.intra = self.slice.kind == I;
        if self.slice.kind != I {
            self.intra = self.chance(self.taste.intra);
            self.bin(cabac::PRED_MODE, self.intra);
        }
        let smallest = log2 == self.seq.log2_min_cb;
        if !self.intra || smallest {
            let choices: &[u8] = match (self.intra, smallest, self.seq.amp, log2) {
                (true, ..) => &[0, NXN],
                (false, true, _, 3) => &[0, 1, 2],
                (false, true, ..) => &[0, 1, 2, NXN],
                (false, false, true, _) => &[0, 1, 2, 4, 5, 6, 7],
                (false, false, false, _) => &[0, 1, 2],
            };
            self.part = choices[self.r.below(choices.len())];
            self.part_mode(log2);
        }
        let mut merged = false;
        if self.intra {
            let pcm = self.seq.pcm.clone().filter(|pcm| self.part == 0 && log2 >= pcm.log2_min && log2 <= pcm.log2_max);
            if let Some(pcm) = pcm {
                let chosen = self.chance(self.taste.pcm);
                self.e.terminate(chosen);
                if chosen {
                    return self.pcm_samples(&pcm, log2);
                }
            }
            self.intra_modes(x0, y0, size);
        } else {
            let (half, quarter) = (size / 2, size / 4);
            let blocks: &[(i32, i32)] = match self.part {
                0 => &[(size, size)],
                1 => &[(size, half), (size, half)],
                2 => &[(half, size), (half, size)],
                4 => &[(size, quarter), (size, size - quarter)],
                5 => &[(size, size - quarter), (size, quarter)],
                6 => &[(quarter, size), (size - quarter, size)],
                7 => &[(size - quarter, size), (quarter, size)],
                _ => &[(half, half); 4],
            };
            for &(w, h) in blocks {
                merged = self.prediction_unit(w, h, false, depth);
            }
        }
        let mut root = true;
        if !self.intra && !(self.part == 0 && merged) {
            root = self.chance(75);
            self.bin(cabac::RQT_ROOT_CBF, root);
        }
        if root {
            self.max_depth = if self.intra { self.seq.depth_intra + u32::from(self.part == NXN) } else { self.seq.depth_inter };
            self.transform_tree(x0, y0, x0, y0, log2, 0, 0, [[false; 2]; 2]);
        }
    }

    /// Table 9-45.
    fn part_mode(&mut self, log2: u32) {
        let part = self.part;
        if self.intra || part == 0 {
            return self.bin(cabac::PART_MODE, part == 0);
        }
        self.bin(cabac::PART_MODE, false);
        if log2 == self.seq.log2_min_cb {
            self.bin(cabac::PART_MODE + 1, part == 1);
            if log2 > 3 && part != 1 {
                self.bin(cabac::PART_MODE + 2, part == 2);
            }
        } else if !self.seq.amp {
            self.bin(cabac::PART_MODE + 1, part == 1);
        } else {
            self.bin(cabac::PART_MODE + 1, matches!(part, 1 | 4 | 5));
            self.bin(cabac::PART_MODE + 3, part < 3);
            if part > 3 {
                self.bypass(part == 5 || part == 7);
            }
        }
    }

    /// 7.3.8.7, after pcm_flag.
    fn pcm_samples(&mut self, pcm: &Pcm, log2: u32) {
        let luma = 1u32 << (log2 << 1);
        let chroma = match self.seq.chroma {
            0 => 0,
            1 => luma / 2,
            2 => luma,
            _ => luma * 2,
        };
        for (count, bits) in [(luma, pcm.bits[0]), (chroma, pcm.bits[1])] {
            // Mostly in the middle, so that the neighbors have something to predict from.
            let (middle, spread) = (1u32 << (bits - 1), 1usize << bits.saturating_sub(self.r.below(3) as u32));
            for _ in 0..count {
                let value = (middle + self.r.below(spread) as u32).wrapping_sub(spread as u32 / 2) & ((1 << bits) - 1);
                self.e.raw(value, bits);
            }
        }
    }

    /// 8.4.2: the direction of a neighbor as a candidate.
    fn candidate(&self, x: i32, y: i32, above_of: Option<i32>) -> u8 {
        if !self.available(x, y) {
            return 1;
        }
        let mode = self.mode4[self.at4(x, y)];
        let ctb = self.seq.log2_ctb;
        if mode == NOT_INTRA || above_of.is_some_and(|own| y < (own >> ctb) << ctb) {
            return 1;
        }
        mode
    }

    /// The directions in a coding unit without PCM: the syntax in 7.3.8.5 and what
    /// it means according to 8.4.2 and 8.4.3.
    fn intra_modes(&mut self, x0: i32, y0: i32, size: i32) {
        let count = if self.part == NXN { 4 } else { 1 };
        let pb = if self.part == NXN { size / 2 } else { size };
        let coded: Vec<(bool, u32)> = (0..count)
            .map(|_| if self.r.flag() { (true, self.r.below(3) as u32) } else { (false, self.r.below(32) as u32) })
            .collect();
        for &(most_probable, _) in &coded {
            self.bin(cabac::PREV_INTRA_LUMA_PRED, most_probable);
        }
        for &(most_probable, value) in &coded {
            match most_probable {
                true => self.unary(value, 2, |_| None),
                false => self.bits(value, 5),
            }
        }
        for (i, &(most_probable, value)) in coded.iter().enumerate() {
            let (x, y) = (x0 + (i as i32 % 2) * pb, y0 + (i as i32 / 2) * pb);
            let a = self.candidate(x - 1, y, None);
            let b = self.candidate(x, y - 1, Some(y));
            let mut list = if a == b {
                if a < 2 { [0, 1, 26] } else { [a, 2 + (a + 29) % 32, 2 + (a - 2 + 1) % 32] }
            } else {
                let third = if a != 0 && b != 0 {
                    0
                } else if a != 1 && b != 1 {
                    1
                } else {
                    26
                };
                [a, b, third]
            };
            let mode = if most_probable {
                list[value as usize]
            } else {
                list.sort_unstable();
                list.iter().fold(value as u8, |mode, &candidate| mode + u8::from(mode >= candidate))
            };
            self.luma_modes[i] = mode;
            for dy in (0..pb).step_by(4) {
                for dx in (0..pb).step_by(4) {
                    let at = self.at4(x + dx, y + dy);
                    self.mode4[at] = mode;
                }
            }
        }
        if self.seq.chroma == 0 {
            return;
        }
        for i in 0..if self.seq.chroma == 3 { count } else { 1 } {
            let coded = if self.chance(40) { 4 } else { self.r.below(4) as u8 };
            self.bin(cabac::INTRA_CHROMA_PRED_MODE, coded != 4);
            if coded != 4 {
                self.bits(u32::from(coded), 2);
            }
            let luma = self.luma_modes[i];
            let mode = match coded {
                0 => 0,
                1 => 26,
                2 => 10,
                3 => 1,
                _ => luma,
            };
            let mode = if coded < 4 && mode == luma { 34 } else { mode };
            self.chroma_coded[i] = coded;
            self.chroma_modes[i] = if self.seq.chroma == 2 { MODE_422[usize::from(mode)] } else { mode };
        }
    }

    /// Which of the coding unit's parts the point is in.
    fn part_at(&self, x: i32, y: i32) -> usize {
        let (x0, y0, log2) = self.cu;
        let half = 1 << (log2 - 1);
        if self.part == NXN { usize::from(y - y0 >= half) * 2 + usize::from(x - x0 >= half) } else { 0 }
    }

    /// 7.3.8.6 and 7.3.8.9. Returns whether the part was merged with a neighbor.
    fn prediction_unit(&mut self, w: i32, h: i32, skip: bool, depth: u32) -> bool {
        let slice = self.slice.clone();
        let merge = skip || self.r.flag();
        if !skip {
            self.bin(cabac::MERGE_FLAG, merge);
        }
        if merge {
            if slice.merge > 1 {
                let index = self.r.below(slice.merge as usize) as u32;
                self.unary(index, slice.merge - 1, |i| (i == 0).then_some(cabac::MERGE_IDX));
            }
            return true;
        }
        let mut direction = 0;
        if slice.kind == B {
            direction = self.r.below(if w + h == 12 { 2 } else { 3 });
            if w + h != 12 {
                self.bin(cabac::INTER_PRED_IDC + depth as usize, direction == 2);
            }
            if direction != 2 {
                self.bin(cabac::INTER_PRED_IDC + 4, direction == 1);
            }
        }
        for list in 0..2 {
            if direction == 1 - list {
                continue;
            }
            if slice.refs[list] > 1 {
                let index = self.r.below(slice.refs[list] as usize) as u32;
                self.unary(index, slice.refs[list] - 1, |i| (i < 2).then_some(cabac::REF_IDX + i as usize));
            }
            if !(list == 1 && slice.mvd_l1_zero && direction == 2) {
                self.mvd();
            }
            let predictor = self.r.flag();
            self.bin(cabac::MVP_FLAG, predictor);
        }
        false
    }

    fn mvd(&mut self) {
        let one = |coder: &mut Self| -> i32 {
            let reach: i64 = if coder.chance(coder.taste.long_mv) { 1 << (3 + coder.r.below(12)) } else { [1, 3, 9, 40][coder.r.below(4)] };
            if coder.chance(30) { 0 } else { coder.r.range(-reach, reach) as i32 }
        };
        let values = [one(self), one(self)];
        for value in values {
            self.bin(cabac::ABS_MVD_GREATER0, value != 0);
        }
        for value in values {
            if value != 0 {
                self.bin(cabac::ABS_MVD_GREATER1, value.abs() > 1);
            }
        }
        for value in values {
            if value != 0 {
                if value.abs() > 1 {
                    self.exp_golomb(value.unsigned_abs() - 2, 1);
                }
                self.bypass(value < 0);
            }
        }
    }

    /// 7.3.8.8. `parent` is the parent's cbf_cb and cbf_cr, two of each in 4:2:2.
    #[allow(clippy::too_many_arguments)]
    fn transform_tree(&mut self, x0: i32, y0: i32, xb: i32, yb: i32, log2: u32, depth: u32, block: u32, parent: [[bool; 2]; 2]) {
        let seq = &self.seq;
        let forced = self.part == NXN && self.intra && depth == 0;
        let inter_split = seq.depth_inter == 0 && !self.intra && self.part != 0 && depth == 0;
        let mut split = log2 > seq.log2_max_tb || forced || inter_split;
        if log2 <= seq.log2_max_tb && log2 > seq.log2_min_tb && depth < self.max_depth && !forced {
            split = self.chance(35);
            self.bin(cabac::SPLIT_TRANSFORM + (5 - log2) as usize, split);
        }
        let chroma = self.seq.chroma;
        let mut cbf = parent;
        if (log2 > 2 && chroma != 0) || chroma == 3 {
            cbf = [[false; 2]; 2];
            for c in 0..2 {
                if depth == 0 || parent[c][0] {
                    for half in 0..if chroma == 2 && (!split || log2 == 3) { 2 } else { 1 } {
                        cbf[c][half] = self.chance(self.taste.cbf);
                        self.bin(cabac::CBF_CHROMA + depth as usize, cbf[c][half]);
                    }
                }
            }
        }
        if split {
            let half = 1 << (log2 - 1);
            for (block, (x, y)) in [(x0, y0), (x0 + half, y0), (x0, y0 + half), (x0 + half, y0 + half)].into_iter().enumerate() {
                self.transform_tree(x, y, x0, y0, log2 - 1, depth + 1, block as u32, cbf);
            }
            return;
        }
        let mut luma = true;
        if self.intra || depth != 0 || cbf != [[false; 2]; 2] {
            luma = self.chance(self.taste.cbf);
            self.bin(cabac::CBF_LUMA + usize::from(depth == 0), luma);
        }
        // 7.3.8.10.
        let log2_c = (log2 - u32::from(chroma != 3)).max(2);
        let any_chroma = cbf != [[false; 2]; 2];
        if !luma && !any_chroma {
            return;
        }
        self.delta_qp();
        if any_chroma && !self.lossless {
            self.chroma_qp_offset();
        }
        let skipped = luma && self.residual(x0, y0, log2, 0);
        let halves = if chroma == 2 { 2 } else { 1 };
        if log2 > 2 || chroma == 3 {
            let cross = self.pic.cross_component && luma && (!self.intra || self.chroma_coded[self.part_at(x0, y0)] == 4);
            for c in 0..2 {
                if cross {
                    let mut scale = if self.chance(30) { 0 } else { 1 + self.r.below(4) as u32 };
                    if self.slice.calm {
                        // FFmpeg computes the sum in 16 bits, and the residual of luma
                        // is clipped to that: then neither of them may reach the limit.
                        let own = if cbf[c][0] { self.most(log2, None) } else { 0 };
                        let lent = self.most(log2, Some(skipped));
                        while scale != 0 && (lent > 32767 || own + ((lent << (scale - 1)) >> 3) >= 32767) {
                            scale -= 1;
                        }
                    }
                    self.unary(scale, 4, |i| Some(cabac::LOG2_RES_SCALE_ABS + 4 * c + i as usize));
                    if scale != 0 {
                        let sign = self.r.flag();
                        self.bin(cabac::RES_SCALE_SIGN + c, sign);
                    }
                }
                for half in 0..halves {
                    if cbf[c][half] {
                        self.residual(x0, y0 + ((half as i32) << log2_c), log2_c, c + 1);
                    }
                }
            }
        } else if block == 3 {
            for c in 0..2 {
                for half in 0..halves {
                    if cbf[c][half] {
                        self.residual(xb, yb + ((half as i32) << log2_c), log2, c + 1);
                    }
                }
            }
        }
    }

    /// 8.6.1: QpY for the unit being coded now.
    fn qp(&self) -> i32 {
        if self.pic.qp_delta_depth.is_none() {
            return self.slice.qp;
        }
        let offset = 6 * (self.seq.depth as i32 - 8);
        (self.qp_expected + self.qp_step + 52 + 2 * offset) % (52 + offset) - offset
    }

    /// 7.3.8.14.
    fn delta_qp(&mut self) {
        if self.pic.qp_delta_depth.is_none() || self.qp_coded {
            return;
        }
        self.qp_coded = true;
        let offset = (6 * (self.seq.depth as i32 - 8)) / 2;
        let low = -(26 + offset);
        self.qp_step = match self.r.below(10) {
            0..5 => 0,
            5..9 => self.r.range(-6, 6) as i32,
            _ => self.r.range(i64::from(low), 25 + i64::from(offset)) as i32,
        };
        if self.qp() > self.slice.qp_most {
            // The only step that gives exactly the highest allowed.
            self.qp_step = (self.slice.qp_most - self.qp_expected - low).rem_euclid(52 + 2 * offset) + low;
        }
        let value = self.qp_step;
        let size = value.unsigned_abs();
        self.unary(size.min(5), 5, |i| Some(cabac::CU_QP_DELTA_ABS + usize::from(i > 0)));
        if size >= 5 {
            self.exp_golomb(size - 5, 0);
        }
        if size > 0 {
            self.bypass(value < 0);
        }
    }

    /// 7.3.8.15.
    fn chroma_qp_offset(&mut self) {
        if !self.slice.chroma_offset || self.offset_coded {
            return;
        }
        self.offset_coded = true;
        let used = self.r.flag();
        self.bin(cabac::CU_CHROMA_QP_OFFSET_FLAG, used);
        if used && self.pic.chroma_offsets > 1 {
            let index = self.r.below(self.pic.chroma_offsets as usize) as u32;
            self.unary(index, self.pic.chroma_offsets - 1, |_| Some(cabac::CU_CHROMA_QP_OFFSET_IDX));
        }
    }

    /// How large a level may be: random, mostly small.
    fn level(&mut self, limit: u32) -> u32 {
        let top = match self.r.below(100) as u32 {
            n if n < self.taste.big => limit,
            n if n < 70 => 1,
            n if n < 90 => 4,
            _ => 60.min(limit),
        };
        1 + self.r.below(top as usize) as u32
    }

    /// The largest a residual can be in a block, 8.6.2–8.6.6: without
    /// transform, with transform skip or with transform, where the first
    /// stage is clipped to 16 bits and the columns in (8-319) sum to
    /// the numbers here. `skipped` is unknown before the block is coded.
    fn most(&self, log2: u32, skipped: Option<bool>) -> i64 {
        let run = if self.seq.implicit_rdpcm || self.seq.explicit_rdpcm { log2 } else { 0 };
        if self.lossless {
            return i64::from(PLAIN) << run;
        }
        let transformed = ((32768 * [247, 479, 940, 1862][log2 as usize - 2]) >> (20 - self.seq.depth)) + 1;
        let plain = ((1i64 << (log2 + self.seq.depth)) + 1) << run;
        match skipped {
            Some(true) => plain,
            Some(false) => transformed,
            None if self.pic.transform_skip && log2 <= self.pic.log2_max_ts => plain.max(transformed),
            None => transformed,
        }
    }

    /// 7.3.8.11, with the contexts in 9.3.4.2.3–9.3.4.2.7 and
    /// the binarization in 9.3.3.11. Returns whether the block skips
    /// the transform.
    fn residual(&mut self, x0: i32, y0: i32, log2: u32, c: usize) -> bool {
        let (seq, coloured) = (self.seq.clone(), usize::from(c > 0));
        let mut skipped = false;
        if self.pic.transform_skip && !self.lossless && log2 <= self.pic.log2_max_ts {
            skipped = self.chance(40);
            self.bin(cabac::TRANSFORM_SKIP + coloured, skipped);
        }
        let mut explicit = false;
        if !self.intra && seq.explicit_rdpcm && (skipped || self.lossless) {
            explicit = self.r.flag();
            self.bin(cabac::EXPLICIT_RDPCM + coloured, explicit);
            if explicit {
                let direction = self.r.flag();
                self.bin(cabac::EXPLICIT_RDPCM_DIR + coloured, direction);
            }
        }
        // 7.4.9.11.
        let part = self.part_at(x0, y0);
        let mode = if c == 0 { self.luma_modes[part] } else { self.chroma_modes[if seq.chroma == 3 { part } else { 0 }] };
        let scan = match mode {
            _ if !self.intra || !(log2 == 2 || (log2 == 3 && (c == 0 || seq.chroma == 3))) => 0,
            6..=14 => 2,
            22..=30 => 1,
            _ => 0,
        };
        let plain = skipped || self.lossless;
        let limit = if plain { PLAIN } else { 32767 };
        let blocks = self.scan[log2 as usize - 2][scan].clone();
        let places = self.scan[2][scan].clone();
        // The last coefficient, mostly near the start.
        let last_block = match self.r.below(4) {
            0 => self.r.below(blocks.len()),
            1 => self.r.below(blocks.len().min(4)),
            _ => 0,
        };
        let last_place = self.r.below(16);
        let mut last = ((blocks[last_block].0 << 2) + places[last_place].0, (blocks[last_block].1 << 2) + places[last_place].1);
        if scan == 2 {
            last = (last.1, last.0);
        }
        let split = |value: usize| -> (u32, u32, u32) {
            if value < 4 {
                return (value as u32, 0, 0);
            }
            let prefix = (4usize..).find(|&prefix| value < (1 << ((prefix >> 1) - 1)) * (2 + (prefix & 1)) + (1 << ((prefix >> 1) - 1))).unwrap();
            let length = (prefix >> 1) - 1;
            (prefix as u32, length as u32, (value - (1 << length) * (2 + (prefix & 1))) as u32)
        };
        let (offset, shift) = if c == 0 { (3 * (log2 - 2) + ((log2 - 1) >> 2), (log2 + 1) >> 2) } else { (15, log2 - 2) };
        let (x, y) = (split(last.0), split(last.1));
        self.unary(x.0, (log2 << 1) - 1, |i| Some(cabac::LAST_X_PREFIX + ((i >> shift) + offset) as usize));
        self.unary(y.0, (log2 << 1) - 1, |i| Some(cabac::LAST_Y_PREFIX + ((i >> shift) + offset) as usize));
        self.bits(x.2, x.1);
        self.bits(y.2, y.1);

        let side = 1usize << (log2 - 2);
        let mut coded_blocks = vec![false; side * side];
        let mut previous_greater1: Option<u32> = None;
        for i in (0..=last_block).rev() {
            let (xs, ys) = blocks[i];
            let right = xs + 1 < side && coded_blocks[ys * side + xs + 1];
            let below = ys + 1 < side && coded_blocks[(ys + 1) * side + xs];
            let mut coded = true;
            let mut infer_dc = false;
            if i < last_block && i > 0 {
                coded = self.chance(self.taste.sub_block);
                self.bin(cabac::CODED_SUB_BLOCK + usize::from(right || below) + 2 * coloured, coded);
                infer_dc = true;
            }
            coded_blocks[ys * side + xs] = coded;
            let mut significant = [false; 16];
            let start = if i == last_block {
                significant[last_place] = true;
                last_place
            } else {
                16
            };
            for n in (0..start).rev() {
                if !coded {
                    continue;
                }
                if n == 0 && infer_dc {
                    significant[0] = true;
                    continue;
                }
                let (xc, yc) = ((xs << 2) + places[n].0, (ys << 2) + places[n].1);
                // 9.3.4.2.5.
                let sig = if seq.ts_context && plain {
                    if c == 0 { 42 } else { 16 }
                } else if log2 == 2 {
                    CTX_IDX_MAP[(yc << 2) + xc]
                } else if xc + yc == 0 {
                    0
                } else {
                    let (xp, yp) = (xc & 3, yc & 3);
                    let sig = match (right, below) {
                        (false, false) => [2, 1, 1, 0, 0, 0, 0][xp + yp],
                        (true, false) => [2, 1, 0, 0][yp],
                        (false, true) => [2, 1, 0, 0][xp],
                        (true, true) => 2,
                    };
                    match c {
                        0 => sig + if xs + ys > 0 { 3 } else { 0 } + if log2 == 3 { if scan == 0 { 9 } else { 15 } } else { 21 },
                        _ => sig + if log2 == 3 { 9 } else { 12 },
                    }
                };
                significant[n] = self.chance(self.taste.sig);
                self.bin(cabac::SIG_COEFF + sig + 27 * coloured, significant[n]);
                if significant[n] {
                    infer_dc = false;
                }
            }
            let found: Vec<usize> = (0..16).rev().filter(|&n| significant[n]).collect();
            if found.is_empty() {
                continue;
            }
            let levels: Vec<u32> = found.iter().map(|_| self.level(limit)).collect();
            // 9.3.4.2.6.
            let mut set = if i == 0 || c > 0 { 0 } else { 2 };
            if previous_greater1 == Some(0) {
                set += 1;
            }
            let mut greater1 = 1;
            let mut first_greater = None;
            for (k, &level) in levels.iter().enumerate().take(8) {
                self.bin(cabac::GREATER1 + set * 4 + greater1.min(3) as usize + 16 * coloured, level > 1);
                if level > 1 {
                    greater1 = 0;
                    first_greater = first_greater.or(Some(k));
                } else if greater1 > 0 {
                    greater1 += 1;
                }
            }
            previous_greater1 = Some(greater1);
            if let Some(k) = first_greater {
                self.bin(cabac::GREATER2 + set + 4 * coloured, levels[k] > 2);
            }
            let directional = self.intra && seq.implicit_rdpcm && skipped && (mode == 10 || mode == 26);
            let hidden = self.pic.sign_hiding && !(self.lossless || directional || explicit) && found[0] - found[found.len() - 1] > 3;
            for k in 0..found.len() {
                if !(hidden && k + 1 == found.len()) {
                    let negative = self.r.flag();
                    self.bypass(negative);
                }
            }
            let mut rice: Option<(u32, u32)> = None;
            for (k, &level) in levels.iter().enumerate() {
                let base = 1 + u32::from(k < 8 && level > 1) + u32::from(first_greater == Some(k) && level > 2);
                let needed = if k < 8 { if first_greater == Some(k) { 3 } else { 2 } } else { 1 };
                if base != needed {
                    assert_eq!(level, base);
                    continue;
                }
                let remaining = level - base;
                // 9.3.3.11.
                let (last_level, last_rice) = rice.unwrap_or_else(|| {
                    if !seq.rice {
                        return (0, 0);
                    }
                    let stat = &mut self.ctx.stat_coeff[2 * usize::from(c == 0) + usize::from(plain)];
                    let start = u32::from(*stat) / 4;
                    if remaining >= 3 << start {
                        *stat += 1;
                    } else if 2 * remaining < 1 << start && *stat > 0 {
                        *stat -= 1;
                    }
                    (0, start)
                });
                let mut parameter = last_rice + u32::from(last_level > 3 * (1 << last_rice));
                if !seq.rice {
                    parameter = parameter.min(4);
                }
                rice = Some((level, parameter));
                let most = 4 << parameter;
                let prefix = remaining.min(most);
                self.unary(prefix >> parameter, 4, |_| None);
                if prefix < most {
                    self.bits(prefix & ((1 << parameter) - 1), parameter);
                } else {
                    self.exp_golomb(remaining - most, parameter + 1);
                }
            }
        }
        skipped
    }
}
