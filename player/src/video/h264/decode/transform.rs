//! Scaling and inverse transform (ITU-T H.264, 8.5).
use super::pixel::{Coef, Pixel};
use super::tables::{NORM_4X4, NORM_8X8, SCAN_4X4, SCAN_8X8, norm_4x4_class, norm_8x8_class};
use crate::video::h264::sps::ScalingLists;
use crate::video::lanes::{Lanes, Work};

/// The coefficients are stored column by column: the first pass of the
/// transform, which goes along the rows, can then compute four or eight rows at
/// once. The position in a block counted row by row becomes this one.
pub const fn turn4(at: usize) -> usize {
    at % 4 * 4 + at / 4
}

pub const fn turn8(at: usize) -> usize {
    at % 8 * 8 + at / 8
}

/// The order the coefficients are read in, column by column: frame and field.
pub static SCAN4: [[u8; 16]; 2] = {
    let mut out = [[0; 16]; 2];
    let mut i = 0;
    while i < 32 {
        out[i / 16][i % 16] = turn4(SCAN_4X4[i / 16][i % 16] as usize) as u8;
        i += 1;
    }
    out
};

pub static SCAN8: [[u8; 64]; 2] = {
    let mut out = [[0; 64]; 2];
    let mut i = 0;
    while i < 128 {
        out[i / 64][i % 64] = turn8(SCAN_8X8[i / 64][i % 64] as usize) as u8;
        i += 1;
    }
    out
};

/// LevelScale4x4 and LevelScale8x8 (8.5.9) for each list and qP % 6,
/// with the positions column by column, like the coefficients.
pub struct Scales {
    /// Intra Y, Cb, Cr and inter Y, Cb, Cr.
    pub l4: [[[u16; 16]; 6]; 6],
    /// Intra Y, inter Y, and then Cb and Cr in the same way.
    pub l8: [[[u16; 64]; 6]; 6],
}

impl Scales {
    pub fn new(lists: &ScalingLists) -> Box<Self> {
        let mut scales = Box::new(Self { l4: [[[0; 16]; 6]; 6], l8: [[[0; 64]; 6]; 6] });
        for (list, out) in lists.l4x4.iter().zip(&mut scales.l4) {
            for (m, out) in out.iter_mut().enumerate() {
                // The lists are in zigzag, also for fields (8.5.6).
                for (k, &weight) in list.iter().enumerate() {
                    let at = usize::from(SCAN_4X4[0][k]);
                    out[turn4(at)] = u16::from(weight) * u16::from(NORM_4X4[m][norm_4x4_class(at / 4, at % 4)]);
                }
            }
        }
        for (list, out) in lists.l8x8.iter().zip(&mut scales.l8) {
            for (m, out) in out.iter_mut().enumerate() {
                for (k, &weight) in list.iter().enumerate() {
                    let at = usize::from(SCAN_8X8[0][k]);
                    out[turn8(at)] = u16::from(weight) * u16::from(NORM_8X8[m][norm_8x8_class(at / 8, at % 8)]);
                }
            }
        }
        scales
    }
}

/// Scales levels for a given qP: (level * scale + rounding) << up >> down.
#[derive(Clone, Copy)]
pub struct Scaler {
    up: u32,
    down: u32,
    round: i32,
}

impl Scaler {
    /// The levels are the samples themselves (TransformBypassModeFlag). The scales are then `ONES`.
    pub const PLAIN: Self = Self { up: 0, down: 0, round: 0 };

    /// `base` is 4 for 4x4 blocks (8-336 and 8-337), 6 for 8x8 blocks and
    /// for DC (8-321, 8-322, 8-328, 8-329, 8-356 and 8-357).
    pub fn new(qp: i32, base: i32) -> Self {
        let step = qp.max(0) / 6;
        if step >= base {
            Self { up: (step - base) as u32, down: 0, round: 0 }
        } else {
            Self { up: 0, down: (base - step) as u32, round: 1 << (base - step - 1) }
        }
    }

    /// Chroma DC in 4:2:0 (8-326): << (qP / 6) and then >> 5 without
    /// rounding.
    pub fn chroma_dc(qp: i32) -> Self {
        Self { up: (qp.max(0) / 6) as u32, down: 5, round: 0 }
    }

    /// A broken stream can give larger numbers than fit: they may wrap around.
    #[inline(always)]
    pub fn apply(&self, level: i32, scale: u16) -> i32 {
        level.wrapping_mul(i32::from(scale)).wrapping_add(self.round).wrapping_shl(self.up) >> self.down
    }
}

/// Where the levels in a 4x4 block end up, and how they are scaled.
#[derive(Clone, Copy)]
pub struct Spread<'a> {
    pub scan: &'a [u8; 16],
    pub scaler: Scaler,
    pub scales: &'a [u16; 16],
    /// Positions in `scan` that the block does not have: one when DC is coded separately.
    pub skip: usize,
}

impl Spread<'_> {
    #[inline(always)]
    pub fn put<C: Coef>(&self, out: &mut [C; 16], k: usize, level: i32) {
        let at = usize::from(self.scan[(k + self.skip) % 16]) % 16;
        out[at] = C::put(self.scaler.apply(level, self.scales[at]));
    }
}

pub static ONES: [u16; 64] = [1; 64];

/// In which direction the differences in a block without transform are to be summed (8.5.15).
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Run {
    None,
    Down,
    Right,
}

/// Adds a block without transform to the picture: `rest` is `w` samples per row.
pub fn add_plain<P: Pixel>(dst: &mut [P], stride: usize, rest: &mut [i32], w: usize, run: Run, max: i32) {
    for at in 0..rest.len() {
        rest[at] = match run {
            Run::Down if at >= w => rest[at].wrapping_add(rest[at - w]),
            Run::Right if at % w != 0 => rest[at].wrapping_add(rest[at - 1]),
            _ => rest[at],
        };
        let sample = &mut dst[at / w * stride + at % w];
        *sample = P::clip(sample.get().wrapping_add(rest[at]), max);
    }
}

/// The same for a block of `w` by `w` that is stored column by column, and
/// that is zeroed.
pub fn add_turned<P: Pixel>(dst: &mut [P], stride: usize, coef: &mut [P::Coef], w: usize, run: Run, max: i32) {
    let mut rest = [0; 64];
    for (at, value) in coef[..w * w].iter_mut().enumerate() {
        rest[at % w * w + at / w] = std::mem::take(value).get();
    }
    add_plain(dst, stride, &mut rest[..w * w], w, run, max);
}

/// A row or column in the 4x4 transform (8-338 to 8-345).
#[inline(always)]
fn line4<P: Pixel>(d: [i32; 4]) -> [i32; 4] {
    let e0 = P::wrap(d[0].wrapping_add(d[2]));
    let e1 = P::wrap(d[0].wrapping_sub(d[2]));
    let e2 = P::wrap((d[1] >> 1).wrapping_sub(d[3]));
    let e3 = P::wrap(d[1].wrapping_add(d[3] >> 1));
    [
        P::wrap(e0.wrapping_add(e3)),
        P::wrap(e1.wrapping_add(e2)),
        P::wrap(e1.wrapping_sub(e2)),
        P::wrap(e0.wrapping_sub(e3)),
    ]
}

/// Adds a 4x4 block of scaled coefficients to the picture and
/// zeroes the block.
fn add4_plain<P: Pixel>(dst: &mut [P], stride: usize, coef: &mut [P::Coef], max: i32) {
    let mut f = [[0i32; 4]; 4];
    for (row, out) in f.iter_mut().enumerate() {
        *out = line4::<P>([0, 1, 2, 3].map(|col| coef[col * 4 + row].get()));
    }
    coef[..16].fill(P::Coef::default());
    for col in 0..4 {
        let h = line4::<P>([0, 1, 2, 3].map(|row| f[row][col]));
        for (row, &value) in h.iter().enumerate() {
            let at = row * stride + col;
            let residual = P::wrap(value.wrapping_add(32)) >> 6;
            dst[at] = P::clip(dst[at].get() + residual, max);
        }
    }
}

/// The same for a block where only the first coefficient is set.
fn add_dc<P: Pixel>(dst: &mut [P], stride: usize, coef: &mut [P::Coef], size: usize, max: i32) {
    let residual = P::wrap(coef[0].get().wrapping_add(32)) >> 6;
    coef[0] = P::Coef::default();
    for row in dst.chunks_mut(stride).take(size) {
        for sample in &mut row[..size] {
            *sample = P::clip(sample.get() + residual, max);
        }
    }
}

/// A row or column in the 8x8 transform (8-358 to 8-381).
#[inline(always)]
fn line8<P: Pixel>(d: [i32; 8]) -> [i32; 8] {
    let w = P::wrap;
    let e0 = w(d[0].wrapping_add(d[4]));
    let e1 = w(d[5].wrapping_sub(d[3]).wrapping_sub(d[7]).wrapping_sub(d[7] >> 1));
    let e2 = w(d[0].wrapping_sub(d[4]));
    let e3 = w(d[1].wrapping_add(d[7]).wrapping_sub(d[3]).wrapping_sub(d[3] >> 1));
    let e4 = w((d[2] >> 1).wrapping_sub(d[6]));
    let e5 = w(d[7].wrapping_sub(d[1]).wrapping_add(d[5]).wrapping_add(d[5] >> 1));
    let e6 = w(d[2].wrapping_add(d[6] >> 1));
    let e7 = w(d[3].wrapping_add(d[5]).wrapping_add(d[1]).wrapping_add(d[1] >> 1));
    let f0 = w(e0.wrapping_add(e6));
    let f1 = w(e1.wrapping_add(e7 >> 2));
    let f2 = w(e2.wrapping_add(e4));
    let f3 = w(e3.wrapping_add(e5 >> 2));
    let f4 = w(e2.wrapping_sub(e4));
    let f5 = w((e3 >> 2).wrapping_sub(e5));
    let f6 = w(e0.wrapping_sub(e6));
    let f7 = w(e7.wrapping_sub(e1 >> 2));
    [
        w(f0.wrapping_add(f7)),
        w(f2.wrapping_add(f5)),
        w(f4.wrapping_add(f3)),
        w(f6.wrapping_add(f1)),
        w(f6.wrapping_sub(f1)),
        w(f4.wrapping_sub(f3)),
        w(f2.wrapping_sub(f5)),
        w(f0.wrapping_sub(f7)),
    ]
}

/// Adds an 8x8 block of scaled coefficients to the picture and
/// zeroes the block.
fn add8_plain<P: Pixel>(dst: &mut [P], stride: usize, coef: &mut [P::Coef], max: i32) {
    let mut g = [[0i32; 8]; 8];
    for (row, out) in g.iter_mut().enumerate() {
        *out = line8::<P>(std::array::from_fn(|col| coef[col * 8 + row].get()));
    }
    coef[..64].fill(P::Coef::default());
    for col in 0..8 {
        let m = line8::<P>(std::array::from_fn(|row| g[row][col]));
        for (row, &value) in m.iter().enumerate() {
            let at = row * stride + col;
            let residual = P::wrap(value.wrapping_add(32)) >> 6;
            dst[at] = P::clip(dst[at].get() + residual, max);
        }
    }
}

/// The residual in one plane of a macroblock: blocks of scaled coefficients to
/// be transformed and added to the picture. The blocks are zeroed.
pub struct Rest<'a, P: Pixel> {
    /// From the macroblock's first sample.
    pub dst: &'a mut [P],
    pub stride: usize,
    /// Sixteen for each block, or 64 when they are large.
    pub coef: &'a mut [P::Coef],
    /// One bit for each block where something is set.
    pub coded: u32,
    /// And for those where more than the first coefficient is.
    pub full: u32,
    pub kind: Kind,
    pub max: i32,
}

/// How the blocks are laid out.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Kind {
    /// Sixteen of 4x4 in the order they are coded: four at a time.
    Small,
    /// Four of 8x8, with one bit each.
    Large,
    /// The four or eight 4x4 blocks of chroma, two across.
    Colour,
}

impl Kind {
    /// Where block `i` lies, counted in samples.
    #[inline(always)]
    fn place(self, i: usize) -> (usize, usize) {
        match self {
            Kind::Small => (4 * (i & 1 | i >> 1 & 2), 4 * (i >> 1 & 1 | i >> 2 & 2)),
            Kind::Large => (8 * (i & 1), 8 * (i >> 1)),
            Kind::Colour => (4 * (i & 1), 4 * (i >> 1)),
        }
    }
}

/// The absolute values of the coefficients may together be this large for everything on
/// the way to fit in sixteen bits. No coefficient is counted more than once
/// in 4x4, and at most one and a half times in each direction in 8x8.
const ROOM_4: u32 = 30_000;
const ROOM_8: u32 = 13_000;

/// More than eight bits gives coefficients of 32 bits. Almost all blocks still
/// fit in sixteen: they are then placed in `out`.
#[inline(always)]
fn narrow<P: Pixel, const N: usize>(coef: &[P::Coef; N], out: &mut [i16; N], room: u32) -> bool {
    let mut sum = 0;
    for i in 0..N {
        sum += coef[i].get().unsigned_abs().min(1 << 20);
        out[i] = coef[i].get() as i16;
    }
    sum <= room
}

/// A pass of the 4x4 transform (8-338 to 8-345).
#[inline(always)]
fn turn_lanes4<L: Lanes>(d: [L; 4]) -> [L; 4] {
    let (e0, e1) = (d[0].plus(d[2]), d[0].minus(d[2]));
    let (e2, e3) = (d[1].down::<1>().minus(d[3]), d[1].plus(d[3].down::<1>()));
    [e0.plus(e3), e1.plus(e2), e1.minus(e2), e0.minus(e3)]
}

/// A pass of the 8x8 transform (8-358 to 8-381).
#[inline(always)]
fn turn_lanes8<L: Lanes>(d: [L; 8]) -> [L; 8] {
    let (e0, e2) = (d[0].plus(d[4]), d[0].minus(d[4]));
    let (e4, e6) = (d[2].down::<1>().minus(d[6]), d[2].plus(d[6].down::<1>()));
    let e1 = d[5].minus(d[3]).minus(d[7]).minus(d[7].down::<1>());
    let e3 = d[1].plus(d[7]).minus(d[3]).minus(d[3].down::<1>());
    let e5 = d[7].minus(d[1]).plus(d[5]).plus(d[5].down::<1>());
    let e7 = d[3].plus(d[5]).plus(d[1]).plus(d[1].down::<1>());
    let (f0, f6, f2, f4) = (e0.plus(e6), e0.minus(e6), e2.plus(e4), e2.minus(e4));
    let (f1, f3) = (e1.plus(e7.down::<2>()), e3.plus(e5.down::<2>()));
    let (f5, f7) = (e3.down::<2>().minus(e5), e7.minus(e1.down::<2>()));
    [f0.plus(f7), f2.plus(f5), f4.plus(f3), f6.plus(f1), f6.minus(f1), f4.minus(f3), f2.minus(f5), f0.minus(f7)]
}

/// A sample and the difference, clipped.
#[inline(always)]
fn add_lanes<P: Pixel, L: Lanes>(dots: L, rest: L, max: i32) -> L {
    let v = dots.plus(rest);
    if P::NARROW { v } else { v.within(L::all(0), L::all(max as i16)) }
}

/// Two 4x4 blocks next to each other, and two more from the second position in
/// registers with sixteen numbers. With `DC` only the first coefficient is set
/// and with `FOUR` only the first block is written.
///
/// # Safety
/// The processor must support `L`. 32 coefficients must be readable and eight samples
/// in four rows readable and writable, or four with `FOUR`.
#[inline(always)]
unsafe fn add4_lanes<P: Pixel, L: Lanes, const DC: bool, const FOUR: bool>(dst: [*mut P; 2], stride: usize, coef: [*const i16; 2], max: i32) {
    // SAFETY: guaranteed by the caller.
    unsafe {
        let at = |k: usize| L::read_two([coef[0].add(k), coef[1].add(k)]);
        let first = L::firsts(at(0), at(16));
        let rows = if DC {
            [first.first4().plus(L::all(32)).down::<6>(); 4]
        } else {
            let columns = [first, L::seconds(at(0), at(16)), L::firsts(at(8), at(24)), L::seconds(at(8), at(24))];
            let [a, b, c, d] = turn_lanes4(L::turn4(turn_lanes4(columns)));
            let round = L::all(32);
            [a.plus(round).down::<6>(), b.plus(round).down::<6>(), c.plus(round).down::<6>(), d.plus(round).down::<6>()]
        };
        let mut y = 0;
        while y < 4 {
            let to = [dst[0].add(y * stride), dst[1].wrapping_add(y * stride)];
            if FOUR {
                add_lanes::<P, L>(L::read_four(to[0]), rows[y], max).write_four(to[0]);
            } else {
                add_lanes::<P, L>(L::read_two([to[0].cast_const(), to[1].cast_const()]), rows[y], max).write_two(to);
            }
            y += 1;
        }
    }
}

/// An 8x8 block, or two in registers with sixteen numbers.
///
/// # Safety
/// Like `add4_lanes`, with 64 coefficients and eight rows.
#[inline(always)]
unsafe fn add8_lanes<P: Pixel, L: Lanes>(dst: [*mut P; 2], stride: usize, coef: [*const i16; 2], max: i32) {
    // SAFETY: guaranteed by the caller.
    unsafe {
        let mut rows = [L::all(0); 8];
        for (k, row) in rows.iter_mut().enumerate() {
            *row = L::read_two([coef[0].add(8 * k), coef[1].add(8 * k)]);
        }
        let rows = turn_lanes8(L::turn8(turn_lanes8(rows)));
        for (y, &row) in rows.iter().enumerate() {
            let to = [dst[0].add(y * stride), dst[1].wrapping_add(y * stride)];
            let dots = L::read_two([to[0].cast_const(), to[1].cast_const()]);
            add_lanes::<P, L>(dots, row.plus(L::all(32)).down::<6>(), max).write_two(to);
        }
    }
}

impl<P: Pixel> Rest<'_, P> {
    /// The blocks in `which`, one at a time.
    fn slow(&mut self, which: u32) {
        let size = if self.kind == Kind::Large { 64 } else { 16 };
        for (i, coef) in self.coef.chunks_exact_mut(size).enumerate() {
            if (self.coded & which) >> i & 1 == 0 {
                continue;
            }
            let (x, y) = self.kind.place(i);
            let dst = &mut self.dst[y * self.stride + x..];
            match (self.full >> i & 1 != 0, self.kind) {
                (true, Kind::Large) => add8_plain(dst, self.stride, coef, self.max),
                (true, _) => add4_plain(dst, self.stride, coef, self.max),
                (false, Kind::Large) => add_dc(dst, self.stride, coef, 8, self.max),
                (false, _) => add_dc(dst, self.stride, coef, 4, self.max),
            }
        }
    }
}

impl<P: Pixel> Work for Rest<'_, P> {
    type Out = ();

    fn plain(mut self) {
        self.slow(u32::MAX);
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(mut self) {
        let (size, count) = if self.kind == Kind::Large { (64, 4) } else { (16, if self.kind == Kind::Small { 16 } else { 8 }) };
        let (stride, max, kind) = (self.stride, self.max, self.kind);
        if self.coded == 0 {
            return;
        }
        // The last blocks to be written.
        assert!(self.coded >> count == 0 && self.coef.len() >= count * size);
        let (width, tall) = if kind == Kind::Colour { (8, 4 * ((31 - self.coded.leading_zeros()) as usize / 2 + 1)) } else { (16, 16) };
        assert!((tall - 1) * stride + width <= self.dst.len());
        let dst = self.dst.as_mut_ptr();
        // SAFETY: the processor is guaranteed by the caller, and the bounds are
        // checked above: each block lies within `width` by `tall` samples.
        unsafe {
            if kind == Kind::Large {
                let mut wide = [0i16; 64];
                for i in 0..4 {
                    if self.coded >> i & 1 == 0 {
                        continue;
                    }
                    let (x, y) = kind.place(i);
                    let dst = dst.add(y * stride + x);
                    let coef: &mut [P::Coef; 64] = self.coef[64 * i..].first_chunk_mut().unwrap();
                    if self.full >> i & 1 == 0 {
                        let rest = H::all(P::wrap(coef[0].get().wrapping_add(32)) as i16).down::<6>();
                        if !P::NARROW && coef[0].get().unsigned_abs() > ROOM_8 {
                            self.slow(1 << i);
                            continue;
                        }
                        coef[0] = P::Coef::default();
                        for y in 0..8 {
                            let to = dst.add(y * stride);
                            add_lanes::<P, H>(H::read_dots(to), rest, max).write_dots(to);
                        }
                        continue;
                    }
                    let mut from = coef.as_ptr().cast::<i16>();
                    if !P::NARROW {
                        if !narrow::<P, 64>(coef, &mut wide, ROOM_8) {
                            self.slow(1 << i);
                            continue;
                        }
                        from = wide.as_ptr();
                    }
                    add8_lanes::<P, H>([dst; 2], stride, [from; 2], max);
                    *coef = [P::Coef::default(); 64];
                }
                return;
            }
            let mut wide = [0i16; 32];
            for i in (0..count).step_by(2) {
                if self.coded >> i & 3 == 0 {
                    continue;
                }
                let (x, y) = kind.place(i);
                let dst = dst.add(y * stride + x);
                let coef: &mut [P::Coef; 32] = self.coef[16 * i..].first_chunk_mut().unwrap();
                let mut from = coef.as_ptr().cast::<i16>();
                if !P::NARROW {
                    if !narrow::<P, 32>(coef, &mut wide, ROOM_4) {
                        self.slow(3 << i);
                        continue;
                    }
                    from = wide.as_ptr();
                }
                if self.full >> i & 3 == 0 {
                    add4_lanes::<P, H, true, false>([dst; 2], stride, [from; 2], max);
                    (coef[0], coef[16]) = (P::Coef::default(), P::Coef::default());
                } else {
                    add4_lanes::<P, H, false, false>([dst; 2], stride, [from; 2], max);
                    *coef = [P::Coef::default(); 32];
                }
            }
        }
    }
}

/// A single 4x4 block, for Intra_4x4 where the neighbor must not be touched.
pub struct One<'a, P: Pixel> {
    pub dst: &'a mut [P],
    pub stride: usize,
    pub coef: &'a mut [P::Coef],
    pub full: bool,
    pub max: i32,
}

impl<P: Pixel> Work for One<'_, P> {
    type Out = ();

    fn plain(self) {
        if self.full {
            add4_plain(self.dst, self.stride, self.coef, self.max);
        } else {
            add_dc(self.dst, self.stride, self.coef, 4, self.max);
        }
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        assert!(3 * self.stride + 4 <= self.dst.len());
        let coef: &mut [P::Coef; 16] = self.coef.first_chunk_mut().unwrap();
        let mut pair = [0i16; 32];
        if P::NARROW {
            for i in 0..16 {
                pair[i] = coef[i].get() as i16;
            }
        } else if !narrow::<P, 16>(coef, pair.first_chunk_mut().unwrap(), ROOM_4) {
            return self.plain();
        }
        *coef = [P::Coef::default(); 16];
        // SAFETY: the processor is guaranteed by the caller, and the bounds are
        // checked above.
        unsafe {
            let (dst, from) = ([self.dst.as_mut_ptr(); 2], [pair.as_ptr(); 2]);
            if self.full {
                add4_lanes::<P, H, false, true>(dst, self.stride, from, self.max);
            } else {
                add4_lanes::<P, H, true, true>(dst, self.stride, from, self.max);
            }
        }
    }
}

/// DC for Intra_16x16 (8-320): c is row by row, and so is the answer.
pub fn luma_dc(c: &[i32; 16]) -> [i32; 16] {
    let pass = |v: [i32; 4]| {
        let (a, b, c, d) = (v[0].wrapping_add(v[1]), v[0].wrapping_sub(v[1]), v[2].wrapping_add(v[3]), v[2].wrapping_sub(v[3]));
        // The rows of the matrix: 1 1 1 1, 1 1 -1 -1, 1 -1 -1 1 and 1 -1 1 -1.
        [a.wrapping_add(c), a.wrapping_sub(c), b.wrapping_sub(d), b.wrapping_add(d)]
    };
    let mut rows = [[0; 4]; 4];
    for (row, out) in rows.iter_mut().enumerate() {
        *out = pass([c[row * 4], c[row * 4 + 1], c[row * 4 + 2], c[row * 4 + 3]]);
    }
    let mut f = [0; 16];
    for col in 0..4 {
        let column = pass([rows[0][col], rows[1][col], rows[2][col], rows[3][col]]);
        for row in 0..4 {
            f[row * 4 + col] = column[row];
        }
    }
    f
}

/// Chroma DC in 4:2:0 (8-324): c00, c01, c10, c11.
pub fn chroma_dc_420(c: [i32; 4]) -> [i32; 4] {
    let (a, b, d, e) = (c[0].wrapping_add(c[1]), c[0].wrapping_sub(c[1]), c[2].wrapping_add(c[3]), c[2].wrapping_sub(c[3]));
    [a.wrapping_add(d), b.wrapping_add(e), a.wrapping_sub(d), b.wrapping_sub(e)]
}

/// Chroma DC in 4:2:2 (8-325). In come the levels in the order they were
/// read (8-305 puts them in place), out come four rows of two.
pub fn chroma_dc_422(level: [i32; 8]) -> [i32; 8] {
    let c = [[level[0], level[2]], [level[1], level[5]], [level[3], level[6]], [level[4], level[7]]];
    let mut f = [0; 8];
    for col in 0..2 {
        let (a, b) = (c[0][col].wrapping_add(c[1][col]), c[0][col].wrapping_sub(c[1][col]));
        let (d, e) = (c[2][col].wrapping_add(c[3][col]), c[2][col].wrapping_sub(c[3][col]));
        let column = [a.wrapping_add(d), a.wrapping_sub(d), b.wrapping_sub(e), b.wrapping_add(e)];
        for row in 0..4 {
            f[row * 2 + col] = column[row];
        }
    }
    for row in 0..4 {
        let (left, right) = (f[row * 2], f[row * 2 + 1]);
        (f[row * 2], f[row * 2 + 1]) = (left.wrapping_add(right), left.wrapping_sub(right));
    }
    f
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::video::lanes::Path;

    /// The transform as matrices, straight from 8-338 to 8-354 but with
    /// decimal numbers instead of shifts: another way to the same answer when
    /// everything divides evenly.
    fn exact4(d: &[i32; 16]) -> [i32; 16] {
        let basis = [[1.0, 1.0, 1.0, 0.5], [1.0, 0.5, -1.0, -1.0], [1.0, -0.5, -1.0, 1.0], [1.0, -1.0, 1.0, -0.5]];
        let mut out = [0; 16];
        for y in 0..4 {
            for x in 0..4 {
                let mut sum = 0.0;
                for i in 0..4 {
                    for j in 0..4 {
                        sum += f64::from(d[i * 4 + j]) * basis[y][i] * basis[x][j];
                    }
                }
                out[y * 4 + x] = ((sum + 32.0) / 64.0).floor() as i32;
            }
        }
        out
    }

    #[test]
    fn fyra_ganger_fyra_mot_matriserna() {
        let mut seed = 1u32;
        for _ in 0..200 {
            let mut d = [0i32; 16];
            for value in &mut d {
                seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
                // Even numbers, so that the halvings come out evenly.
                *value = ((seed >> 16) as i32 % 512 - 256) * 4;
            }
            let want = exact4(&d);
            let mut wide = [512u16; 16];
            add4_plain(&mut wide, 4, &mut std::array::from_fn::<i32, 16, _>(|i| d[turn4(i)]), 1023);
            assert_eq!(wide.map(|v| i32::from(v) - 512), want.map(|v| v.clamp(-512, 511)));
            let mut narrow = [128u8; 16];
            let mut coef: [i16; 16] = std::array::from_fn(|i| d[turn4(i)] as i16);
            add4_plain(&mut narrow, 4, &mut coef, 255);
            assert_eq!(narrow.map(|v| i32::from(v) - 128), want.map(|v| v.clamp(-128, 127)));
            assert_eq!(coef, [0; 16]);
        }
    }

    #[test]
    fn bara_dc_ar_samma_som_hela_transformen() {
        for dc in [-4000, -65, -33, -32, -1, 0, 1, 31, 32, 95, 4000] {
            let mut coef = [0i16; 64];
            coef[0] = dc;
            let (mut full, mut short) = ([100u8; 64], [100u8; 64]);
            add8_plain(&mut full, 8, &mut coef.clone(), 255);
            add_dc(&mut short, 8, &mut coef.clone(), 8, 255);
            assert_eq!(full, short, "{dc}");
            let (mut full, mut short) = ([100u8; 16], [100u8; 16]);
            add4_plain(&mut full, 4, &mut coef.clone(), 255);
            add_dc(&mut short, 4, &mut coef, 4, 255);
            assert_eq!(full, short, "{dc}");
        }
    }

    #[test]
    fn atta_ganger_atta_ar_delbar() {
        // A single coefficient gives a pattern that is the basis function: with
        // coefficient (i, j) the block must be the outer product of two
        // rows. Tested against a straight computation of one row at a time.
        for at in [0usize, 1, 8, 9, 27, 36, 63] {
            let mut coef = [0i32; 64];
            coef[turn8(at)] = 64 * 8;
            let mut out = [512u16; 64];
            add8_plain(&mut out, 8, &mut coef, 1023);
            let mut row = [0i32; 8];
            row[at % 8] = 64 * 8;
            let across = line8::<u16>(row);
            let mut column = [0i32; 8];
            column[at / 8] = 1;
            let down = line8::<u16>(column);
            for y in 0..8 {
                for x in 0..8 {
                    // The column's weights are integers or halves and quarters
                    // that are shifted away in `line8`; compare where they are whole.
                    if [0, 2, 4, 6].contains(&(at / 8)) {
                        let scale = match at / 8 {
                            0 | 4 => down[y],
                            _ => continue,
                        };
                        assert_eq!(i32::from(out[y * 8 + x]) - 512, (across[x] * scale + 32) >> 6, "{at} {x} {y}");
                    }
                }
            }
        }
    }

    #[test]
    fn dc_transformerna() {
        // A single level is spread equally over all blocks.
        let mut c = [0; 16];
        c[0] = 3;
        assert_eq!(luma_dc(&c), [3; 16]);
        assert_eq!(chroma_dc_420([5, 0, 0, 0]), [5; 4]);
        assert_eq!(chroma_dc_422([7, 0, 0, 0, 0, 0, 0, 0]), [7; 8]);
        // c01 alternates sign between the columns, c10 between the rows.
        assert_eq!(chroma_dc_420([0, 1, 0, 0]), [1, -1, 1, -1]);
        assert_eq!(chroma_dc_420([0, 0, 1, 0]), [1, 1, -1, -1]);
        // In 4:2:2 level 2 is position c01 and level 1 position c10.
        assert_eq!(chroma_dc_422([0, 0, 1, 0, 0, 0, 0, 0]), [1, -1, 1, -1, 1, -1, 1, -1]);
        assert_eq!(chroma_dc_422([0, 1, 0, 0, 0, 0, 0, 0]), [1, 1, 1, 1, -1, -1, -1, -1]);
        let mut c = [0; 16];
        c[1] = 1;
        assert_eq!(luma_dc(&c), [1, 1, -1, -1, 1, 1, -1, -1, 1, 1, -1, -1, 1, 1, -1, -1]);
        c = [0; 16];
        c[4] = 1;
        assert_eq!(luma_dc(&c), [1, 1, 1, 1, 1, 1, 1, 1, -1, -1, -1, -1, -1, -1, -1, -1]);
    }

    #[test]
    fn skalning_efter_formlerna() {
        // qP 28, position (0,0) with a flat list: 16 * 16 = 256, << (4 - 4).
        assert_eq!(Scaler::new(28, 4).apply(3, 256), 768);
        // qP 5: (3 * 16 * 18 + 8) >> 4 = 54.
        assert_eq!(Scaler::new(5, 4).apply(3, 16 * 18), 54);
        // qP 40 for 8x8: << (6 - 6).
        assert_eq!(Scaler::new(40, 6).apply(-2, 16 * 32), -1024);
        assert_eq!(Scaler::new(11, 6).apply(-2, 16 * 19), (-2 * 16 * 19 + 16) >> 5);
        assert_eq!(Scaler::chroma_dc(13).apply(7, 16 * 11), ((7 * 16 * 11) << 2) >> 5);
        // Numbers that do not fit may wrap around without stopping.
        Scaler::new(51, 4).apply(i32::MAX, 255 * 29);
        let scales = Scales::new(&ScalingLists::FLAT);
        assert_eq!(scales.l4[0][0], [160, 208, 160, 208, 208, 256, 208, 256, 160, 208, 160, 208, 208, 256, 208, 256]);
        assert_eq!(scales.l8[1][5][..4], [16 * 36, 16 * 34, 16 * 46, 16 * 34]);
    }

    /// Random blocks through all paths, with small numbers, large numbers and numbers that
    /// do not fit: the same samples out, nothing touched outside and the coefficients zero.
    fn all_paths_agree<P: Pixel>(depth: u32) {
        let mut state = 0x9e37_79b9_7f4a_7c15u64 ^ u64::from(depth);
        let mut next = move || {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            state
        };
        let max = (1 << depth) - 1;
        for round in 0..3000u32 {
            let kind = [Kind::Small, Kind::Large, Kind::Colour][round as usize % 3];
            let (size, count) = [(16, 16), (64, 4), (16, 8)][round as usize % 3];
            let reach = [40, 600, 5000, 40_000, 1 << 30][(next() % 5) as usize];
            let (coded, full) = (next() as u32 & ((1 << count) - 1), next() as u32);
            let mut coef = vec![P::Coef::default(); 256];
            for i in 0..count {
                if coded >> i & 1 != 0 {
                    for k in 0..if full >> i & 1 != 0 { size } else { 1 } {
                        if k == 0 || next() % 3 == 0 {
                            coef[i * size + k] = P::Coef::put((next() % (2 * reach)) as i32 - reach as i32);
                        }
                    }
                }
            }
            let stride = 16 + (next() % 9) as usize;
            let dots: Vec<P> = (0..stride * 16).map(|_| P::put((next() % (max as u64 + 1)) as i32)).collect();
            let mut want = None;
            for path in Path::all() {
                let (mut dst, mut left) = (dots.clone(), coef.clone());
                if coded != 0 {
                    path.run(Rest { dst: &mut dst, stride, coef: &mut left, coded, full, kind, max });
                }
                assert!(left.iter().all(|&c| c == P::Coef::default()));
                let want = want.get_or_insert_with(|| dst.clone());
                assert!(*want == dst, "{path:?} {kind:?} omgång {round}");
            }
            let mut want = None;
            for path in Path::all() {
                let (mut dst, mut left) = (dots.clone(), coef[..16].to_vec());
                let short = 3 * stride + 4;
                path.run(One { dst: &mut dst[..short], stride, coef: &mut left, full: kind == Kind::Large || full & 1 != 0, max });
                let want = want.get_or_insert_with(|| dst.clone());
                assert!(*want == dst, "{path:?} ensam omgång {round}");
            }
        }
    }

    #[test]
    fn alla_vägar_transformerar_lika() {
        all_paths_agree::<u8>(8);
        all_paths_agree::<u16>(10);
        all_paths_agree::<u16>(14);
    }
}
