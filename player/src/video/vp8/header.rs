//! The picture's header (sections 9 and 19.2).
use std::ops::Range;
use std::sync::Arc;

use super::tables::{COEF_DEFAULTS, COEF_UPDATES};
use crate::video::budget::MAX_AREA;
use crate::video::vp9::bits::{BoolDecoder, Parked};

pub enum Fault {
    Broken,
    Unsupported(&'static str),
}

/// The probabilities that carry over between pictures.
#[derive(Clone)]
pub struct Probs {
    pub coefs: [[[[u8; 11]; 3]; 8]; 4],
    /// Row and column.
    pub motion: [[u8; 19]; 2],
    pub luma: [u8; 4],
    pub chroma: [u8; 3],
}

impl Default for Probs {
    fn default() -> Self {
        Self {
            coefs: COEF_DEFAULTS,
            // 17.2
            motion: [
                [162, 128, 225, 146, 172, 147, 214, 39, 156, 128, 129, 132, 75, 145, 178, 206, 239, 254, 254],
                [164, 128, 204, 170, 119, 235, 140, 230, 228, 128, 130, 130, 74, 148, 180, 203, 236, 254, 254],
            ],
            // 16.1
            luma: [112, 86, 140, 37],
            chroma: [162, 101, 204],
        }
    }
}

/// 17.2
const MOTION_UPDATES: [[u8; 19]; 2] = [
    [237, 246, 253, 253, 254, 254, 254, 254, 254, 254, 254, 254, 254, 254, 250, 250, 252, 254, 254],
    [231, 243, 245, 253, 254, 254, 254, 254, 254, 254, 254, 254, 254, 254, 251, 251, 254, 254, 254],
];

/// 9.3
#[derive(Clone, Copy, Default)]
pub struct Segmentation {
    pub enabled: bool,
    pub update_map: bool,
    /// The values replace the picture's own instead of being added.
    pub absolute: bool,
    pub quant: [i32; 4],
    pub level: [i32; 4],
    pub probs: [u8; 3],
}

/// Adjustment of the deblocking filter (9.4).
#[derive(Clone, Copy, Default)]
pub struct Deltas {
    pub enabled: bool,
    pub refs: [i32; 4],
    pub modes: [i32; 4],
}

/// Where a picture is to be copied when this one is done (9.7).
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Copy2 {
    None,
    Last,
    /// The one of golden and altref that is not the target.
    Other,
}

pub struct Header {
    pub key: bool,
    /// The pixels between the pixels are computed more simply from 1 and up.
    pub version: u8,
    pub show: bool,
    pub width: usize,
    pub height: usize,
    pub segmentation: Segmentation,
    pub simple_filter: bool,
    pub level: i32,
    pub sharpness: i32,
    pub deltas: Deltas,
    /// The base, and the additions for y dc, y2 dc, y2 ac, uv dc and uv ac.
    pub quant: i32,
    pub quant_deltas: [i32; 5],
    pub refresh_last: bool,
    pub refresh_golden: bool,
    pub refresh_alt: bool,
    pub to_golden: Copy2,
    pub to_alt: Copy2,
    /// By reference, 0 is none.
    pub sign_bias: [bool; 4],
    pub probs: Arc<Probs>,
    pub skip: Option<u8>,
    pub intra: u8,
    pub last: u8,
    pub golden: u8,
    /// The first part of the data, and where the reading of it is.
    pub first: Range<usize>,
    pub parked: Parked,
    /// The parts with coefficients.
    pub parts: Vec<Range<usize>>,
    /// The data ends too early.
    pub short: bool,
}

/// What applies from picture to picture.
#[derive(Clone, Default)]
pub struct State {
    size: (usize, usize),
    segmentation: Segmentation,
    deltas: Deltas,
    probs: Arc<Probs>,
}

fn signed(r: &mut BoolDecoder, bits: u32) -> i32 {
    let value = r.literal(bits) as i32;
    if r.bit() { -value } else { value }
}

fn maybe(r: &mut BoolDecoder, bits: u32) -> i32 {
    if r.bit() { signed(r, bits) } else { 0 }
}

impl State {
    pub fn parse(&mut self, data: &[u8]) -> Result<Header, Fault> {
        let tag = data.first_chunk::<3>().ok_or(Fault::Broken)?;
        let tag = u32::from_le_bytes([tag[0], tag[1], tag[2], 0]);
        let key = tag & 1 == 0;
        let mut at = 3;
        let mut next = self.clone();
        if key {
            let Some(&[0x9d, 0x01, 0x2a, w0, w1, h0, h1]) = data[3..].first_chunk::<7>() else { return Err(Fault::Broken) };
            // The top two bits are a desired upscaling, which no one follows.
            let size = |a, b| usize::from(u16::from_le_bytes([a, b]) & 0x3fff);
            next = Self { size: (size(w0, w1), size(h0, h1)), ..Self::default() };
            at = 10;
        }
        let (width, height) = next.size;
        if width == 0 || height == 0 {
            return Err(Fault::Broken);
        }
        if width * height > MAX_AREA {
            return Err(Fault::Unsupported("too large a picture"));
        }
        let end = at + (tag >> 5) as usize;
        let first = at..end;
        let mut decoder = BoolDecoder::plain(data.get(first.clone()).ok_or(Fault::Broken)?).ok_or(Fault::Broken)?;
        let r = &mut decoder;
        if key {
            // The color space is always the same, and we always clamp.
            r.literal(2);
        }
        next.segmentation(r);
        let simple_filter = r.bit();
        let level = r.literal(6) as i32;
        let sharpness = r.literal(3) as i32;
        next.deltas.enabled = r.bit();
        if next.deltas.enabled && r.bit() {
            for delta in next.deltas.refs.iter_mut().chain(&mut next.deltas.modes) {
                if r.bit() {
                    *delta = signed(r, 6);
                }
            }
        }
        let count = 1usize << r.literal(2);
        let quant = r.literal(7) as i32;
        let quant_deltas = std::array::from_fn(|_| maybe(r, 4));
        let (mut refresh_golden, mut refresh_alt) = (true, true);
        let (mut to_golden, mut to_alt) = (Copy2::None, Copy2::None);
        let mut sign_bias = [false; 4];
        let mut refresh_last = true;
        let keep;
        if key {
            keep = r.bit();
        } else {
            refresh_golden = r.bit();
            refresh_alt = r.bit();
            let mut copy = |refresh: bool| match if refresh { 0 } else { r.literal(2) } {
                1 => Copy2::Last,
                2 => Copy2::Other,
                _ => Copy2::None,
            };
            to_golden = copy(refresh_golden);
            to_alt = copy(refresh_alt);
            sign_bias[2] = r.bit();
            sign_bias[3] = r.bit();
            keep = r.bit();
            refresh_last = r.bit();
        }
        let mut probs = (*next.probs).clone();
        for (group, updates) in probs.coefs.iter_mut().zip(&COEF_UPDATES) {
            for (prob, &update) in group.as_flattened_mut().as_flattened_mut().iter_mut().zip(updates.as_flattened().as_flattened()) {
                if r.read(update) {
                    *prob = r.literal(8) as u8;
                }
            }
        }
        let skip = r.bit().then(|| r.literal(8) as u8);
        let [mut intra, mut last, mut golden] = [0; 3];
        if !key {
            [intra, last, golden] = std::array::from_fn(|_| r.literal(8) as u8);
            if r.bit() {
                probs.luma = std::array::from_fn(|_| r.literal(8) as u8);
            }
            if r.bit() {
                probs.chroma = std::array::from_fn(|_| r.literal(8) as u8);
            }
            for (prob, &update) in probs.motion.as_flattened_mut().iter_mut().zip(MOTION_UPDATES.as_flattened()) {
                if r.read(update) {
                    *prob = (r.literal(7) as u8 * 2).max(1);
                }
            }
        }
        if r.overrun() {
            return Err(Fault::Broken);
        }
        let probs = Arc::new(probs);
        if keep {
            next.probs = probs.clone();
        }
        // 9.5: the sizes of all parts except the last come first.
        let sizes = data.get(end..end + 3 * (count - 1)).unwrap_or(&[]);
        let mut at = (end + 3 * (count - 1)).min(data.len());
        let mut short = sizes.is_empty() && count > 1;
        let mut parts = Vec::with_capacity(count);
        for i in 0..count {
            let mut size = data.len() - at;
            if let Some(&[a, b, c]) = sizes.get(3 * i..3 * i + 3) {
                let asked = u32::from_le_bytes([a, b, c, 0]) as usize;
                short |= asked > size;
                size = size.min(asked);
            }
            parts.push(at..at + size);
            at += size;
        }
        *self = next;
        Ok(Header {
            key,
            version: (tag >> 1 & 7) as u8,
            show: tag >> 4 & 1 != 0,
            width,
            height,
            segmentation: self.segmentation,
            simple_filter,
            level,
            sharpness,
            deltas: self.deltas,
            quant,
            quant_deltas,
            refresh_last,
            refresh_golden,
            refresh_alt,
            to_golden,
            to_alt,
            sign_bias,
            probs,
            skip,
            intra,
            last,
            golden,
            first,
            parked: decoder.park(),
            parts,
            short,
        })
    }

    fn segmentation(&mut self, r: &mut BoolDecoder) {
        let s = &mut self.segmentation;
        s.enabled = r.bit();
        s.update_map = false;
        if !s.enabled {
            return;
        }
        s.update_map = r.bit();
        if r.bit() {
            s.absolute = r.bit();
            s.quant = std::array::from_fn(|_| maybe(r, 7));
            s.level = std::array::from_fn(|_| maybe(r, 6));
        }
        if s.update_map {
            s.probs = std::array::from_fn(|_| if r.bit() { r.literal(8) as u8 } else { 255 });
        }
    }
}

impl Header {
    /// The picture's size in macroblocks.
    pub fn blocks(&self) -> (usize, usize) {
        (self.width.div_ceil(16), self.height.div_ceil(16))
    }
}
