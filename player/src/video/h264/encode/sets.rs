//! What comes before the pictures: SPS, PPS and the slice header (ITU-T H.264, 7.3).
use super::bits::Bits;
use super::mb::Slice;
use super::{Profile, Settings};
use crate::video::{Matrix, Primaries, Transfer};

pub const FRAME_NUM_BITS: u32 = 8;
pub const ORDER_BITS: u32 = 8;

/// The levels in table A-1 from 3: number, macroblocks per second, per picture and
/// in the decoded picture buffer, highest bit rate for High in 1000 bits per second, and how
/// far up and down the motion may go.
const LEVELS: [(u8, u32, u32, u32, u32, i32); 11] = [
    (30, 40_500, 1_620, 8_100, 12_500, 256),
    (31, 108_000, 3_600, 18_000, 17_500, 512),
    (32, 216_000, 5_120, 20_480, 25_000, 512),
    (40, 245_760, 8_192, 32_768, 25_000, 512),
    (41, 245_760, 8_192, 32_768, 62_500, 512),
    (42, 522_240, 8_704, 34_816, 62_500, 512),
    (50, 589_824, 22_080, 110_400, 168_750, 512),
    (51, 983_040, 36_864, 184_320, 300_000, 512),
    (52, 2_073_600, 36_864, 184_320, 300_000, 512),
    (60, 4_177_920, 139_264, 696_320, 300_000, 8192),
    (62, 16_711_680, 139_264, 696_320, 1_000_000, 8192),
];

/// The lowest level that is enough, and how far the motion may go in pixels.
pub fn level(s: &Settings) -> (u8, i32) {
    let size = (s.width.div_ceil(16) * s.height.div_ceil(16)) as u32;
    let speed = (u64::from(size) * u64::from(s.rate.0)).div_ceil(u64::from(s.rate.1.max(1)));
    let most = s.peak() / 1000;
    let fits = |l: &&(u8, u32, u32, u32, u32, i32)| speed <= l.1.into() && size <= l.2 && size * s.references() <= l.3 && most <= l.4;
    let (level, .., reach) = LEVELS.iter().find(fits).unwrap_or(&LEVELS[10]);
    (*level, *reach)
}

pub fn head(kind: u8, reference: bool) -> u8 {
    u8::from(reference) << 5 | u8::from(kind == 5 || kind == 7 || kind == 8) << 6 | kind
}

/// SPS without NAL header.
pub fn sps(s: &Settings) -> Vec<u8> {
    let mut b = Bits::default();
    let high = s.profile == Profile::High;
    b.put(if high { 100 } else { 77 }, 8);
    // constraint_set1_flag: the stream conforms to Main.
    b.put(if high { 0 } else { 0x40 }, 8);
    b.put(level(s).0.into(), 8);
    b.ue(0);
    if high {
        b.ue(1); // 4:2:0
        b.ue(0);
        b.ue(0);
        b.flag(false);
        b.flag(false); // Flat scaling lists.
    }
    b.ue(FRAME_NUM_BITS - 4);
    if s.b_pictures > 0 {
        b.ue(0);
        b.ue(ORDER_BITS - 4);
    } else {
        // The pictures are shown in the order they come: no waiting in the decoder.
        b.ue(2);
    }
    b.ue(s.references());
    b.flag(false);
    let (w, h) = (s.width.div_ceil(16), s.height.div_ceil(16));
    b.ue(w as u32 - 1);
    b.ue(h as u32 - 1);
    b.flag(true); // Frames only.
    b.flag(true); // direct_8x8_inference_flag
    let (right, bottom) = ((16 * w - s.width) / 2, (16 * h - s.height) / 2);
    b.flag(right + bottom > 0);
    if right + bottom > 0 {
        [0, right as u32, 0, bottom as u32].into_iter().for_each(|v| b.ue(v));
    }
    b.flag(true);
    vui(&mut b, s);
    b.finish()
}

/// The shape of the pixel, reduced so that it fits.
fn sample_shape(s: &Settings) -> (u32, u32) {
    if s.aspect.0 == 0 || s.aspect.1 == 0 {
        return (1, 1);
    }
    let (mut a, mut b) = (u64::from(s.aspect.0) * s.height as u64, u64::from(s.aspect.1) * s.width as u64);
    let (mut x, mut y) = (a, b);
    while y != 0 {
        (x, y) = (y, x % y);
    }
    (a, b) = (a / x, b / x);
    while a.max(b) > 0xffff {
        (a, b) = ((a / 2).max(1), (b / 2).max(1));
    }
    (a as u32, b as u32)
}

/// Annex E.
fn vui(b: &mut Bits, s: &Settings) {
    b.flag(true);
    match sample_shape(s) {
        (1, 1) => b.put(1, 8),
        (w, h) => {
            b.put(255, 8);
            b.put(w, 16);
            b.put(h, 16);
        }
    }
    b.flag(false);
    b.flag(true);
    b.put(5, 3); // Unknown video system.
    b.flag(s.colour.full_range);
    b.flag(true);
    // Older resolutions have two variants, by the number of rows.
    let old = if s.height > 480 && s.height <= 576 { 5 } else { 6 };
    let colour = s.colour.resolved(s.height);
    let matrix = match colour.matrix {
        Matrix::Bt601 => old,
        Matrix::Bt2020 => 9,
        _ => 1,
    };
    b.put(
        match colour.primaries {
            Primaries::Bt2020 => 9,
            Primaries::P3 => 12,
            _ if matrix == old => old,
            _ => 1,
        },
        8,
    );
    b.put(
        match colour.transfer {
            Transfer::Pq => 16,
            Transfer::Hlg => 18,
            Transfer::Sdr if matrix == old => 6,
            Transfer::Sdr => 1,
        },
        8,
    );
    b.put(matrix, 8);
    b.flag(s.colour.place != 0);
    if s.colour.place != 0 {
        b.ue(s.colour.place.into());
        b.ue(s.colour.place.into());
    }
    b.flag(true);
    b.put(s.rate.1.max(1), 32);
    b.put(s.rate.0.saturating_mul(2).max(1), 32);
    b.flag(true);
    b.flag(false);
    b.flag(false);
    b.flag(false);
    // How many pictures the decoder needs to wait for and remember.
    b.flag(true);
    b.flag(true);
    [0, 0, 11, 11, u32::from(s.b_pictures > 0), s.references()].into_iter().for_each(|v| b.ue(v));
}

pub fn pps(s: &Settings) -> Vec<u8> {
    let mut b = Bits::default();
    b.ue(0);
    b.ue(0);
    b.flag(true); // CABAC
    b.flag(false);
    b.ue(0);
    b.ue(0);
    b.ue(0);
    b.flag(false);
    b.put(0, 2);
    (0..3).for_each(|_| b.se(0));
    b.flag(true);
    b.flag(false);
    b.flag(false);
    if s.profile == Profile::High {
        b.flag(true); // The transform may be 8x8.
        b.flag(false);
        b.se(0);
    }
    b.finish()
}

/// A picture as it stands in the stream.
#[derive(Debug, Clone, Copy)]
pub struct Header {
    pub slice: Slice,
    pub idr: Option<u32>,
    pub reference: bool,
    pub frame_num: u32,
    /// The order it is shown in, since the IDR picture.
    pub order: u32,
    pub qp: u8,
}

pub fn slice(h: &Header, s: &Settings) -> Vec<u8> {
    let mut b = Bits::default();
    b.ue(0);
    b.ue(match h.slice {
        Slice::P => 5,
        Slice::B => 6,
        Slice::I => 7,
    });
    b.ue(0);
    b.put(h.frame_num % (1 << FRAME_NUM_BITS), FRAME_NUM_BITS);
    if let Some(id) = h.idr {
        b.ue(id);
    }
    if s.b_pictures > 0 {
        b.put(2 * h.order % (1 << ORDER_BITS), ORDER_BITS);
    }
    if h.slice == Slice::B {
        b.flag(true); // The motion in direct blocks comes from the neighbors.
    }
    if h.slice != Slice::I {
        b.flag(false);
        b.flag(false);
        if h.slice == Slice::B {
            b.flag(false);
        }
    }
    if h.idr.is_some() {
        b.put(0, 2);
    } else if h.reference {
        b.flag(false);
    }
    if h.slice != Slice::I {
        b.ue(0); // cabac_init_idc
    }
    b.se(i32::from(h.qp) - 26);
    b.ue(0); // The deblocking filter is on, with the usual thresholds.
    b.se(0);
    b.se(0);
    b.align(true);
    b.bytes
}
