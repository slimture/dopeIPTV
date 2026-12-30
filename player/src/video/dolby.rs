//! Dolby Vision. The metadata (RPU) comes with every picture, and the curves in it are
//! from ETSI GS CCM 001, section 5.4.2. The rest of the path is in the metadata, except
//! the path of the light from the three colors of the eye to BT.2020.
//!
//! Profile 5 is a single layer in a color space of its own (IPT with PQ), which becomes purple and
//! green without the conversion. Profiles 7 and 8 are an ordinary HDR picture with extra metadata:
//! the curves are then Dolby's own color grading, and the picture is right without them too.
//!
//! What comes out is like an ordinary HDR10 picture: red, green and blue in PQ
//! and BT.2020. The tone curve for the screen comes afterwards, in `light`.
use super::hevc::bits::{Bits, Fault, Res, unescape};
use super::light::{Grid, from_pq, inverse, times, to_pq, to_rgb, to_xyz};
use super::{Colour, Matrix, Picture, Pixels, Plane, Primaries, Sampling, Samples, Transfer, Vision};
use crate::demux::{Mastering, ts::crc32};
use std::sync::Arc;

/// From XYZ to the eye's three kinds of cones (Hunt, Pointer and Estevez, for D65).
const EYE: Grid = [[0.400_24, 0.707_60, -0.080_81], [-0.226_30, 1.165_32, 0.045_70], [0.0, 0.0, 0.918_22]];
/// How many pieces a curve has at most.
const PIECES: usize = 16;
/// The table for the GPU: how many pairs per row, and how many rows.
pub const TABLE: (usize, usize) = (1024, 4);

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Piece {
    /// The numbers in front of 1, x and x².
    Curve([f64; 3]),
    /// All three colors together: a constant, and seven numbers for every power.
    Mixed(f64, [[f64; 7]; 3]),
}

/// The path of one color to HDR, in pieces that each apply from their own limit.
#[derive(Debug, Clone, PartialEq)]
pub struct Curve {
    pub from: Vec<f64>,
    pub last: f64,
    pub pieces: Vec<Piece>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Dolby {
    pub curves: [Curve; 3],
    /// Subtracted from what the curves give, before `matrix`.
    pub offset: [f64; 3],
    pub matrix: Grid,
    /// From the three colors of the eye to BT.2020, on light.
    pub linear: Grid,
    /// The brightest point on the screen it was made for, in cd/m².
    pub brightest: Option<f64>,
    /// The picture is an ordinary HDR picture without this too (profiles 7 and 8).
    pub over: bool,
}

/// What the picture carries for Dolby Vision, according to the RPU. The compatibility in
/// profile 8 (HDR10 or HLG) is not stated there, but in the picture's own color information.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Profile {
    /// One layer in colors of its own.
    Five,
    /// HDR10 and one more layer, which only holds what the RPU already says (MEL).
    Minimal,
    /// HDR10 and one more layer with a real picture (FEL).
    Full,
    /// An ordinary HDR picture, with extra metadata.
    Eight,
}

impl Profile {
    pub fn number(self) -> u8 {
        match self {
            Self::Five => 5,
            Self::Minimal | Self::Full => 7,
            Self::Eight => 8,
        }
    }
}

/// The curves and the number that later pictures refer to them by.
#[derive(Debug, Clone, PartialEq)]
pub struct Bend {
    id: u32,
    curves: [Curve; 3],
}

/// The metadata for a picture.
#[derive(Debug, Clone, PartialEq)]
pub struct Rpu {
    pub profile: Profile,
    pub bend: Bend,
    /// The path to HDR. Missing when the metadata has none.
    pub dolby: Option<Dolby>,
    /// The brightest point in the scene, in PQ (0 to 1), when it has been measured.
    pub brightest: Option<f64>,
}

/// A NAL unit of type 62, with the header. `before` is the curves from an earlier picture in the
/// same sequence.
pub fn parse(nal: &[u8], before: Option<&Bend>) -> Res<Rpu> {
    let mut data = Vec::new();
    unescape(nal.get(2..).unwrap_or(&[]), &mut data, None);
    while data.pop_if(|b| *b == 0).is_some() {}
    // First 0x19, last a checksum and 0x80.
    let [0x19, inside @ .., _, _, _, _, 0x80] = &data[..] else { return Err(Fault::Invalid("RPU")) };
    if crc32(&data[1..data.len() - 1]) != 0 {
        return Err(Fault::Invalid("the checksum in the RPU"));
    }
    read(inside, before)
}

fn read(data: &[u8], before: Option<&Bend>) -> Res<Rpu> {
    let mut b = Bits::plain(data);
    if b.bits(6)? != 2 {
        return Err(Fault::Unsupported("rpu_type"));
    }
    let format = b.bits(11)?;
    let profile = b.bits(4)?;
    b.skip(4)?;
    if !b.flag()? || format & 0x700 != 0 {
        return Err(Fault::Unsupported("RPU without a sequence"));
    }
    b.skip(1)?;
    let floats = match b.bits(2)? {
        0 => None,
        1 => Some(()),
        _ => return Err(Fault::Invalid("coefficient_data_type")),
    };
    let denominator = if floats.is_none() { b.ue_max(32, "coefficient_log2_denom")? } else { 0 };
    b.skip(2)?;
    let full = b.flag()?;
    // Only profile 5 uses both the first kind of metadata and the full range.
    let five = match (profile, full) {
        (0, true) => true,
        (1, false) => false,
        _ => return Err(Fault::Unsupported("vdr_rpu_profile")),
    };
    let depth = b.ue_max(4, "BL_bit_depth_minus8")? + 8;
    // The upper eight bits are something else (ext_mapping_idc).
    let second = b.ue_max(0xffff, "EL_bit_depth_minus8")? & 0xff;
    if second > 8 {
        return Err(Fault::Invalid("EL_bit_depth_minus8"));
    }
    b.ue_max(8, "vdr_bit_depth_minus8")?;
    b.skip(5)?;
    let alone = b.flag()?;
    let (told, reused) = (b.flag()?, b.flag()?);
    if five && !alone {
        return Err(Fault::Unsupported("profile 5 with two layers"));
    }
    let mut profile = if five { Profile::Five } else if alone { Profile::Eight } else { Profile::Full };
    let bend = if reused {
        let id = b.ue()?;
        // Which layer it was is only stated where the curves are.
        let same = before.filter(|bend| bend.id == id && alone);
        same.cloned().ok_or(Fault::Unsupported("RPU that builds on something missing"))?
    } else {
        let (bend, minimal) = bend(&mut b, floats.is_some(), denominator, depth, (!alone).then_some(second + 8))?;
        if minimal {
            profile = Profile::Minimal;
        }
        bend
    };
    if !told {
        return Ok(Rpu { profile, bend, dolby: None, brightest: None });
    }
    for _ in 0..3 {
        b.ue()?; // The numbers of the metadata, and whether the scene is new.
    }
    let mut grid = |unit: f64| -> Res<Grid> {
        let mut out = [[0.0; 3]; 3];
        for v in out.iter_mut().flatten() {
            *v = f64::from(b.bits(16)? as u16 as i16) / unit;
        }
        Ok(out)
    };
    let matrix = grid(8192.0)?;
    let mut offset = [0.0; 3];
    for v in &mut offset {
        *v = f64::from(b.bits(32)?) / 2f64.powi(28);
    }
    let mut eye = [[0.0; 3]; 3];
    for v in eye.iter_mut().flatten() {
        *v = f64::from(b.bits(16)? as u16 as i16) / 16384.0;
    }
    b.skip(16 * 3 + 32 + 5 + 2 + 2 + 2 + 12)?;
    let screen = from_pq(f64::from(b.bits(12)?) / 4095.0);
    b.skip(10)?;
    let dolby = Dolby {
        curves: bend.curves.clone(), offset, matrix, linear: times(from_eye(), eye), brightest: (screen >= 100.0).then_some(screen), over: !five,
    };
    // What follows is there to make the light better. If it cannot be read we manage without.
    Ok(Rpu { profile, bend, dolby: Some(dolby), brightest: brightest(&mut b).ok().flatten() })
}

/// The curves, and whether the layer on top is empty (MEL). `second` is the bits of that layer.
fn bend(b: &mut Bits, floats: bool, denominator: u32, depth: u32, second: Option<u32>) -> Res<(Bend, bool)> {
    let id = b.ue_max(15, "vdr_rpu_id")?;
    b.ue()?;
    b.ue()?;
    // One is a step above the highest, also in the standard's own calculation.
    let most = f64::from(1u32 << depth);
    let mut curves = [(); 3].map(|()| Curve { from: Vec::new(), last: 0.0, pieces: Vec::new() });
    for curve in &mut curves {
        let mut at = 0;
        for _ in 0..b.ue_max(PIECES as u32 - 1, "num_pivots_minus2")? + 2 {
            at += b.bits(depth)?;
            curve.from.push(f64::from(at) / most);
        }
        curve.last = curve.from.pop().unwrap();
    }
    if second.is_some() {
        if b.bits(3)? != 0 {
            return Err(Fault::Unsupported("NLQ_method_idc"));
        }
        b.skip(2 * depth)?;
    }
    if b.ue()? != 0 || b.ue()? != 0 {
        return Err(Fault::Unsupported("RPU in several tiles"));
    }
    // The integer and the part after the decimal point separately, or a floating-point number.
    let single = |b: &mut Bits| b.bits(32).map(|v| f64::from(f32::from_bits(v))).and_then(|v| if v.is_finite() { Ok(v) } else { Err(Fault::Invalid("a number in the RPU")) });
    let part = |b: &mut Bits| Ok(f64::from(b.bits(denominator)?) / 2f64.powi(denominator as i32));
    let number = |b: &mut Bits| if floats { single(b) } else { Ok(f64::from(b.se()?) + part(b)?) };
    for (n, curve) in curves.iter_mut().enumerate() {
        for _ in 0..curve.from.len() {
            curve.pieces.push(match b.ue_max(1, "mapping_idc")? {
                0 => {
                    let order = b.ue_max(1, "poly_order_minus1")? + 1;
                    if order == 1 && b.flag()? {
                        return Err(Fault::Unsupported("linear_interp_flag"));
                    }
                    let mut parts = [0.0; 3];
                    for part in &mut parts[..=order as usize] {
                        *part = number(b)?;
                    }
                    Piece::Curve(parts)
                }
                _ if n == 0 => return Err(Fault::Invalid("mapping_idc")),
                _ => {
                    let order = b.bits(2)? as usize + 1;
                    let constant = number(b)?;
                    let mut parts = [[0.0; 7]; 3];
                    for part in parts.get_mut(..order).ok_or(Fault::Invalid("mmr_order_minus1"))?.iter_mut().flatten() {
                        *part = number(b)?;
                    }
                    Piece::Mixed(constant, parts)
                }
            });
        }
    }
    let mut minimal = second.is_some();
    if let Some(bits) = second {
        for _ in 0..3 {
            let middle = b.bits(bits)?;
            let mut all = [0.0; 3]; // The largest value, the slope and the threshold.
            for v in &mut all {
                *v = if floats { single(b)? } else { f64::from(b.ue()?) + part(b)? };
            }
            minimal &= middle == 0 && all == [1.0, 0.0, 0.0];
        }
    }
    Ok((Bend { id, curves }, minimal))
}

/// The brightest point of the scene from level 1 (max_pq). The other levels are for screens with
/// Dolby's own conversion.
fn brightest(b: &mut Bits) -> Res<Option<f64>> {
    let count = b.ue_max(255, "num_ext_blocks")?;
    if count == 0 {
        return Ok(None);
    }
    while !b.aligned() {
        b.skip(1)?;
    }
    for _ in 0..count {
        let bits = b.ue_max(1024, "ext_block_length")? * 8;
        if b.bits(8)? == 1 && bits >= 36 {
            let [least, most, mean] = [b.bits(12)?, b.bits(12)?, b.bits(12)?];
            // Zero is not measured, and other orders are nonsense.
            return Ok((most > 0 && least <= mean && mean <= most).then(|| f64::from(most) / 4095.0));
        }
        b.skip(bits)?;
    }
    Ok(None)
}

/// How much of a PQ scale there is in one step when the light of the scene is rounded up, so that the
/// tone curve is not recomputed for every picture that differs insignificantly.
const LIGHT_STEP: f64 = 1.0 / 256.0;

/// What applies to a picture.
#[derive(Debug, Clone, PartialEq)]
pub struct Told {
    pub vision: Vision,
    pub dolby: Option<Arc<Dolby>>,
}

/// Follows the metadata from picture to picture in a stream.
#[derive(Debug, Default)]
pub struct Follower {
    bend: Option<Bend>,
    /// The latest path to HDR, and whether it can be used.
    last: Option<(Arc<Dolby>, bool)>,
    vision: Option<Vision>,
}

impl Follower {
    /// What applies to a picture that has not said anything yet. Profile 5 cannot be shown without the curves,
    /// so there the previous ones apply. Otherwise the base picture is right as it is, and only the light remains.
    pub fn before(&self) -> Option<Told> {
        let dolby = self.last.as_ref().filter(|(dolby, used)| *used && !dolby.over).map(|l| l.0.clone());
        self.vision.map(|vision| Told { vision, dolby })
    }

    /// `ten` is that the picture is HDR10 (PQ and BT.2020) with ten bits, which the curves in profiles 7 and 8
    /// here assume. If the metadata cannot be trusted the result is as in `before`.
    pub fn next(&mut self, nal: &[u8], ten: bool) -> Option<Told> {
        let Ok(rpu) = parse(nal, self.bend.as_ref()) else { return self.before() };
        // A picture in profile 5 without color metadata gets the previous one.
        if rpu.profile == Profile::Five && rpu.dolby.is_none() {
            return self.before();
        }
        let light = rpu.brightest.map_or(0.0, |b| from_pq((b / LIGHT_STEP).ceil() * LIGHT_STEP).ceil());
        let vision = Vision { profile: rpu.profile.number(), brightest: light as u16 };
        self.bend = Some(rpu.bend);
        self.vision = Some(vision);
        // In FEL the curves assume that the layer on top is added afterwards. Without it the base picture is better.
        let mut dolby = None;
        if let Some(new) = rpu.dolby.filter(|_| rpu.profile != Profile::Full) {
            // Usually it is the same as last time, and then the GPU does not need a new table.
            if self.last.as_ref().is_none_or(|(old, _)| **old != new) {
                let used = !new.over || new.suits();
                self.last = Some((Arc::new(new), used));
            }
            dolby = self.last.as_ref().filter(|(d, used)| *used && (ten || !d.over)).map(|l| l.0.clone());
        }
        Some(Told { vision, dolby })
    }
}

fn from_eye() -> Grid {
    inverse(times(EYE, to_xyz(Primaries::Bt2020)))
}

fn apply(grid: &Grid, v: [f64; 3]) -> [f64; 3] {
    grid.map(|row| row[0] * v[0] + row[1] * v[1] + row[2] * v[2])
}

impl Curve {
    fn piece(&self, value: f64) -> usize {
        self.from.iter().rposition(|&from| value >= from).unwrap_or(0)
    }

    fn within(&self, value: f64) -> f64 {
        value.min(self.last).max(self.from[0])
    }
}

/// How far from the base picture the curves may end up, in PQ, when they are applied to an ordinary HDR10
/// picture. Dolby's own color grading may be different, but the hue must be recognizable.
const FURTHEST: f64 = 0.2;
/// How far from gray the gray may become.
const MOST_TINT: f64 = 0.05;
/// Differences below half a step in ten bits are not visible.
const NOTHING: f64 = 0.5 / 1023.0;

impl Dolby {
    /// How far from the base picture (HDR10 with ten bits) the colors end up at most, and how far from gray
    /// the gray does, in PQ. Tested on gray and on six colors in four strengths.
    pub fn distance(&self) -> (f64, f64) {
        let grid = to_rgb(Matrix::Bt2020);
        let back = inverse(grid);
        let (mut far, mut tinted) = (0f64, 0f64);
        for n in 0..17 + 24 {
            let wanted: [f64; 3] = if n < 17 {
                [0.05 * n as f64; 3]
            } else {
                let (mix, level) = ((n - 17) % 6 + 1, 0.2 + 0.15 * ((n - 17) / 6) as f64);
                std::array::from_fn(|i| if mix >> i & 1 == 1 { level } else { 0.6 * level })
            };
            let [y, b, r] = apply(&back, wanted);
            let signal = [64.0 + 876.0 * y, 512.0 + 896.0 * b, 512.0 + 896.0 * r].map(|v| v.round() / 1024.0);
            let plain = apply(&grid, [(signal[0] * 1024.0 - 64.0) / 876.0, (signal[1] * 1024.0 - 512.0) / 896.0, (signal[2] * 1024.0 - 512.0) / 896.0]);
            let shown = self.show(signal);
            far = (0..3).map(|i| (shown[i] - plain[i].clamp(0.0, 1.0)).abs()).fold(far, f64::max);
            if n < 17 {
                tinted = tinted.max(shown.into_iter().fold(0.0, f64::max) - shown.into_iter().fold(1.0, f64::min));
            }
        }
        (far, tinted)
    }

    /// Are the curves to be applied to an HDR10 picture? Not when they do not change anything, and not when
    /// they end up so far away that they belong to something else.
    fn suits(&self) -> bool {
        let (far, tinted) = self.distance();
        (NOTHING..FURTHEST).contains(&far) && tinted < MOST_TINT
    }

    /// The whole path from the three values of the picture, in fractions of 2 to the power of the number of
    /// bits, to red, green and blue in PQ. This is how the GPU is to compute, but with `table`.
    pub fn show(&self, signal: [f64; 3]) -> [f64; 3] {
        let s: [f64; 3] = std::array::from_fn(|n| self.curves[n].within(signal[n]));
        let bent: [f64; 3] = std::array::from_fn(|n| {
            let curve = &self.curves[n];
            let value = match &curve.pieces[curve.piece(signal[n])] {
                Piece::Curve([a, b, c]) => a + s[n] * (b + s[n] * c),
                Piece::Mixed(constant, parts) => {
                    let each = [s[0], s[1], s[2], s[0] * s[1], s[0] * s[2], s[1] * s[2], s[0] * s[1] * s[2]];
                    let power = |v: f64, n: usize| v.powi(n as i32 + 1);
                    constant + parts.iter().enumerate().map(|(n, p)| p.iter().zip(each).map(|(p, v)| p * power(v, n)).sum::<f64>()).sum::<f64>()
                }
            };
            value.clamp(0.0, 1.0) - self.offset[n]
        });
        let light = apply(&self.matrix, bent).map(from_pq);
        apply(&self.linear, light).map(to_pq)
    }

    /// The table for the GPU, `TABLE` pairs. The first three rows are one color
    /// each: what an ordinary curve gives, and where in the last row the numbers for a mixed
    /// piece start, plus one. Zero is an ordinary curve. There the constant comes first and
    /// then 21 numbers, and at the very end of the row the limits of the three colors.
    pub fn table(&self) -> Vec<[f32; 2]> {
        let mut out = vec![[0.0; 2]; TABLE.0 * TABLE.1];
        let (rows, parts) = out.split_at_mut(TABLE.0 * 3);
        let mut free = 0;
        for (row, curve) in rows.chunks_exact_mut(TABLE.0).zip(&self.curves) {
            let mut places = Vec::new();
            for piece in &curve.pieces {
                places.push(match piece {
                    Piece::Curve(_) => 0,
                    Piece::Mixed(constant, all) => {
                        let mut all = std::iter::once(constant).chain(all.iter().flatten()).map(|&v| v as f32);
                        for pair in &mut parts[free..free + 11] {
                            *pair = [all.next().unwrap(), all.next().unwrap()];
                        }
                        free += 11;
                        free - 10
                    }
                });
            }
            for (n, pair) in row.iter_mut().enumerate() {
                let value = n as f64 / TABLE.0 as f64;
                let s = curve.within(value);
                let at = curve.piece(value);
                let bent = match curve.pieces[at] {
                    Piece::Curve([a, b, c]) => (a + s * (b + s * c)).clamp(0.0, 1.0),
                    Piece::Mixed(..) => s,
                };
                *pair = [bent as f32, places[at] as f32];
            }
        }
        for (pair, curve) in parts[TABLE.0 - 3..].iter_mut().zip(&self.curves) {
            *pair = [curve.from[0] as f32, curve.last as f32];
        }
        out
    }

    /// What the picture is when it is converted.
    pub fn colour(&self, told: Colour) -> Colour {
        if self.over {
            return told;
        }
        let mastering = self.brightest.map(|b| Mastering { primaries: [(0, 0); 3], white: (0, 0), brightest: (b * 10_000.0) as u32, darkest: 0 });
        Colour {
            matrix: Matrix::Ipt, full_range: true, primaries: Primaries::Bt2020, transfer: Transfer::Pq,
            mastering: told.mastering.or(mastering), ..told
        }
    }

    /// The picture as ordinary HDR10 with eight bits in 4:2:0, for those that do not convert
    /// it themselves. `picture` already has eight bits.
    pub(super) fn plain(&self, picture: &Picture) -> (Colour, Pixels) {
        const SIDE: usize = 33;
        let part = |n: usize| n as f64 / (SIDE - 1) as f64;
        let table: Vec<[f32; 3]> = (0..SIDE * SIDE * SIDE)
            .map(|n| {
                let [r, g, b] = self.show([n / (SIDE * SIDE), n / SIDE % SIDE, n % SIDE].map(part));
                let y = 0.2627 * r + 0.6780 * g + 0.0593 * b;
                [16.0 + 219.0 * y, 128.0 + 224.0 * (b - y) / 1.8814, 128.0 + 224.0 * (r - y) / 1.4746].map(|v| v as f32)
            })
            .collect();
        let place = |v: u8| {
            let place = f32::from(v) / 256.0 * (SIDE - 1) as f32;
            let low = (place as usize).min(SIDE - 2);
            (low, place - low as f32)
        };
        let look = |s: [u8; 3]| {
            let place = s.map(place);
            let mut out = [0.0f32; 3];
            for corner in 0..8 {
                let (mut at, mut share) = (0, 1.0);
                for (n, (low, part)) in place.into_iter().enumerate() {
                    let up = corner >> n & 1;
                    at = at * SIDE + low + up;
                    share *= if up == 1 { part } else { 1.0 - part };
                }
                out.iter_mut().zip(table[at]).for_each(|(o, v)| *o += share * v);
            }
            out
        };
        let format = &picture.format;
        let (wide, high) = format.plane(1);
        let sources = [0, 1, 2].map(|n| {
            let view = picture.plane(n);
            let Samples::U8(samples) = view.samples else { unreachable!("eight bits") };
            (samples, view.stride)
        });
        let mut planes = [format.plane(0), (wide, high), (wide, high)].map(|(w, h)| Plane { data: vec![0u8; w * h], stride: w.max(1) });
        let size = format.plane(0);
        for y in 0..high {
            for x in 0..wide {
                let tints = [1, 2].map(|n| sources[n].0[y * sources[n].1 + x]);
                let (mut sum, mut count) = ([0.0; 2], 0.0);
                for (px, py) in [(0, 0), (1, 0), (0, 1), (1, 1)].map(|(i, j)| (2 * x + i, 2 * y + j)) {
                    if px < size.0 && py < size.1 {
                        let [light, a, b] = look([sources[0].0[py * sources[0].1 + px], tints[0], tints[1]]);
                        planes[0].data[py * size.0 + px] = (light + 0.5) as u8;
                        (sum, count) = ([sum[0] + a, sum[1] + b], count + 1.0);
                    }
                }
                for n in 0..2 {
                    planes[n + 1].data[y * wide + x] = (sum[n] / count + 0.5) as u8;
                }
            }
        }
        debug_assert!(format.sampling == Sampling::C420);
        (Colour { matrix: Matrix::Bt2020, full_range: false, ..format.colour }, planes.into())
    }
}
