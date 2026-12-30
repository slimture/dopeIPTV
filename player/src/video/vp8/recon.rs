//! From macroblocks to pixels (sections 12, 14 and 18).
use super::header::Header;
use super::parse::*;
use crate::video::vp9::frame::{FrameBuf, Raw};
use crate::video::vp9::motion::{self, Fetch};
use crate::video::vp9::simd::Engine;
use std::cell::UnsafeCell;

/// The bottom line of each row of macroblocks, before it is filtered. The row
/// below predicts from it.
pub struct Lines {
    data: Box<[UnsafeCell<u8>]>,
    columns: usize,
}

// SAFETY: each line is written by one thread, and read only when that is done.
unsafe impl Sync for Lines {}

/// Per macroblock: 16 luma, 8 Cb and 8 Cr.
const PER_BLOCK: usize = 32;

impl Lines {
    pub fn new(columns: usize, rows: usize) -> Self {
        Self { data: (0..columns * rows * PER_BLOCK).map(|_| UnsafeCell::new(0)).collect(), columns }
    }

    /// One macroblock's part of the line in a plane.
    fn at(&self, row: usize, column: usize, plane: usize) -> *mut u8 {
        let start = [0, 16, 24][plane] * self.columns + column * if plane == 0 { 16 } else { 8 };
        self.data[row * self.columns * PER_BLOCK..][start..].as_ptr().cast_mut().cast()
    }
}

/// The copy of an area that reaches outside the picture.
pub struct Around(Box<[u8; AROUND * AROUND]>);

const AROUND: usize = 32;

impl Default for Around {
    fn default() -> Self {
        Self(Box::new([0; AROUND * AROUND]))
    }
}

/// Outside the picture there are always the same pixels (12.2).
const NO_ABOVE: u8 = 127;
const NO_LEFT: u8 = 129;

pub struct Recon<'a> {
    pub header: &'a Header,
    pub planes: [Raw<u8>; 3],
    /// The previous picture, golden and altref, with the planes in whole macroblocks.
    pub refs: [Option<(&'a FrameBuf, [Raw<u8>; 3])>; 3],
    pub lines: &'a Lines,
}

impl Recon<'_> {
    /// A macroblock. `coefs` gives the coefficients for each block that has
    /// any. Tells whether it could be done.
    ///
    /// # Safety
    /// The row above is done up to and including the next block, and only one thread
    /// writes to this one.
    #[inline(always)]
    pub unsafe fn macroblock<'c, E: Engine<u8>>(
        &self,
        row: usize,
        column: usize,
        mb: &Macroblock,
        coefs: &mut impl Iterator<Item = &'c [i16; 16]>,
        around: &mut Around,
    ) -> bool {
        let mut whole = true;
        // SAFETY: promised by the caller. The macroblock is within the planes.
        unsafe {
            let at = |plane: usize| {
                let (raw, size) = (&self.planes[plane], if plane == 0 { 16 } else { 8 });
                (raw.data.add(row * size * raw.stride + column * size), raw.stride)
            };
            let (luma, stride) = at(0);
            let place = |i: usize| luma.add(i / 4 * 4 * stride + i % 4 * 4);
            if mb.reference > 0 {
                whole = self.inter::<E>(row, column, mb, around);
            } else {
                for plane in 1..3 {
                    let (to, stride) = at(plane);
                    square::<8>(mb.chroma, &self.edges::<8>(row, column, plane, to, stride), (column > 0, row > 0), to, stride);
                }
                let edges = self.edges::<16>(row, column, 0, luma, stride);
                if mb.luma != BLOCKS {
                    square::<16>(mb.luma, &edges, (column > 0, row > 0), luma, stride);
                } else {
                    // The pixels above to the right, the same for all four rows.
                    let mut beyond = [NO_ABOVE; 4];
                    if row > 0 {
                        let (columns, _) = self.header.blocks();
                        // At the far right the last pixel is repeated.
                        beyond = if column + 1 < columns { self.lines.at(row - 1, column + 1, 0).cast::<[u8; 4]>().read() } else { [edges.above[15]; 4] };
                    }
                    for i in 0..16 {
                        let to = place(i);
                        let (x, y) = (i % 4, i / 4);
                        // Left from the bottom up, the corner, and eight above.
                        let mut e = [0u8; 13];
                        for (j, left) in e[..4].iter_mut().enumerate() {
                            *left = if x == 0 { edges.left[4 * y + 3 - j] } else { *to.add((3 - j) * stride).sub(1) };
                        }
                        if y == 0 {
                            e[4] = if x == 0 { edges.corner } else { edges.above[4 * x - 1] };
                            e[5..9].copy_from_slice(&edges.above[4 * x..4 * x + 4]);
                        } else {
                            e[4] = if x == 0 { edges.left[4 * y - 1] } else { *to.sub(stride + 1) };
                            e[5..9].copy_from_slice(&to.sub(stride).cast::<[u8; 4]>().read());
                        }
                        let right = if x == 3 {
                            beyond
                        } else if y == 0 {
                            edges.above[4 * x + 4..4 * x + 8].try_into().unwrap()
                        } else {
                            to.sub(stride).add(4).cast::<[u8; 4]>().read()
                        };
                        e[9..].copy_from_slice(&right);
                        small(mb.modes[i], &e, to, stride);
                        if mb.coded >> i & 1 != 0
                            && let Some(coefs) = coefs.next()
                        {
                            add(coefs, mb.flat >> i & 1 != 0, to, stride);
                        }
                    }
                }
            }
            let start = if mb.reference == 0 && mb.luma == BLOCKS { 16 } else { 0 };
            if mb.coded >> start != 0 {
                for i in (start..24).filter(|i| mb.coded >> i & 1 != 0) {
                    let Some(coefs) = coefs.next() else { break };
                    let (to, stride) = if i < 16 {
                        (place(i), stride)
                    } else {
                        let (to, stride) = at(1 + (i - 16) / 4);
                        (to.add(i % 4 / 2 * 4 * stride + i % 2 * 4), stride)
                    };
                    add(coefs, mb.flat >> i & 1 != 0, to, stride);
                }
            }
            for plane in 0..3 {
                let (to, stride) = at(plane);
                let size = if plane == 0 { 16 } else { 8 };
                std::ptr::copy_nonoverlapping(to.add((size - 1) * stride), self.lines.at(row, column, plane), size);
            }
        }
        whole
    }

    /// The pixels around a macroblock.
    ///
    /// # Safety
    /// As `macroblock`.
    #[inline(always)]
    unsafe fn edges<const N: usize>(&self, row: usize, column: usize, plane: usize, to: *const u8, stride: usize) -> Edges<N> {
        let mut edges = Edges { corner: NO_ABOVE, above: [NO_ABOVE; N], left: [NO_LEFT; N] };
        // SAFETY: promised by the caller.
        unsafe {
            if row > 0 {
                let above = self.lines.at(row - 1, column, plane);
                edges.above = above.cast::<[u8; N]>().read();
                edges.corner = if column > 0 { above.sub(1).read() } else { NO_LEFT };
            }
            if column > 0 {
                edges.left = std::array::from_fn(|y| to.add(y * stride).sub(1).read());
            }
        }
        edges
    }

    /// Section 18.
    #[inline(always)]
    unsafe fn inter<E: Engine<u8>>(&self, row: usize, column: usize, mb: &Macroblock, around: &mut Around) -> bool {
        let reference = self.refs[usize::from(mb.reference - 1) % 3].as_ref();
        let Some((buf, from)) = reference else {
            for (plane, raw) in self.planes.iter().enumerate() {
                let size = if plane == 0 { 16 } else { 8 };
                for y in 0..size {
                    // SAFETY: promised by the caller.
                    unsafe { raw.data.add((row * size + y) * raw.stride + column * size).write_bytes(128, size) };
                }
            }
            return false;
        };
        // SAFETY: promised by the caller.
        let mut fetch = |plane: usize, x: usize, y: usize, size: usize, mv: Mv| unsafe {
            self.fetch::<E>(buf, &from[plane], plane, (x, y, size), mv, around)
        };
        // From version 3 on, the chroma has only whole pixels.
        let mask = if self.header.version >= 3 { !7 } else { !0 };
        let (x, y) = (column * 16, row * 16);
        if mb.split == Split::Whole {
            let mv = mb.mvs[0];
            fetch(0, x, y, 16, mv);
            let chroma = mv.map(|v| (((i32::from(v) + if v < 0 { -1 } else { 1 }) / 2) & mask) as i16);
            fetch(1, x / 2, y / 2, 8, chroma);
            fetch(2, x / 2, y / 2, 8, chroma);
            return true;
        }
        if mb.split == Split::Large {
            for i in [0, 2, 8, 10] {
                fetch(0, x + i % 4 * 4, y + i / 4 * 4, 8, mb.mvs[i]);
            }
        } else {
            for i in 0..16 {
                fetch(0, x + i % 4 * 4, y + i / 4 * 4, 4, mb.mvs[i]);
            }
        }
        for i in 0..4 {
            let first = i / 2 * 8 + i % 2 * 2;
            let chroma: Mv = std::array::from_fn(|c| {
                let sum: i32 = [0, 1, 4, 5].iter().map(|&j| i32::from(mb.mvs[first + j][c])).sum();
                (((sum + if sum < 0 { -4 } else { 4 }) / 8) & mask) as i16
            });
            for plane in 1..3 {
                fetch(plane, x / 2 + i % 2 * 4, y / 2 + i / 2 * 4, 4, chroma);
            }
        }
        true
    }

    #[inline(always)]
    unsafe fn fetch<E: Engine<u8>>(
        &self,
        buf: &FrameBuf,
        from: &Raw<u8>,
        plane: usize,
        (x, y, size): (usize, usize, usize),
        mv: Mv,
        around: &mut Around,
    ) {
        let to = &self.planes[plane];
        // Version 0 has six taps, the others two.
        let filter = if self.header.version == 0 { motion::SIX_TAPS } else { motion::TWO_TAPS };
        let f = Fetch {
            wide: size,
            high: size,
            filter,
            fx: 2 * (mv[1] & 7) as usize,
            fy: 2 * (mv[0] & 7) as usize,
            average: false,
            max: 255,
        };
        let (px, py) = (x as i32 + i32::from(mv[1] >> 3), y as i32 + i32::from(mv[0] >> 3));
        let size = size as i32;
        let around_it = |fraction: usize| if fraction != 0 { (3, 4) } else { (0, 0) };
        let ((left, right), (above, below)) = (around_it(f.fx), around_it(f.fy));
        let last = (py + size + below).clamp(1, from.height as i32) as usize;
        buf.wait(if plane == 0 { last } else { 2 * last });
        let inside = px >= left && py >= above && px + size + right <= from.width as i32 && py + size + below <= from.height as i32;
        // SAFETY: the area is within the picture, or in the copy.
        unsafe {
            let out = to.data.add(y * to.stride + x);
            if inside {
                E::fetch(f, from.data.add(py as usize * from.stride + px as usize), from.stride, out, to.stride);
            } else {
                let count = size as usize + 7;
                motion::surround(from, px as isize - 3, py as isize - 3, count, count, &mut around.0[..], AROUND);
                E::fetch(f, around.0.as_ptr().add(3 * AROUND + 3), AROUND, out, to.stride);
            }
        }
    }
}

struct Edges<const N: usize> {
    corner: u8,
    above: [u8; N],
    left: [u8; N],
}

/// 12.2: whole macroblocks.
///
/// # Safety
/// `to` must hold N times N pixels.
#[inline(always)]
unsafe fn square<const N: usize>(mode: u8, e: &Edges<N>, near: (bool, bool), to: *mut u8, stride: usize) {
    let mut dc = 128;
    if mode == DC && near != (false, false) {
        let sum = |on: bool, line: &[u8; N]| if on { line.iter().map(|&v| u32::from(v)).sum() } else { 0 };
        let count = N as u32 * (u32::from(near.0) + u32::from(near.1));
        dc = ((sum(near.0, &e.left) + sum(near.1, &e.above) + count / 2) / count) as u8;
    }
    for (y, &left) in e.left.iter().enumerate() {
        let line: [u8; N] = match mode {
            DC => [dc; N],
            VERTICAL => e.above,
            HORIZONTAL => [left; N],
            _ => {
                let add = i16::from(left) - i16::from(e.corner);
                e.above.map(|v| (i16::from(v) + add).clamp(0, 255) as u8)
            }
        };
        // SAFETY: promised by the caller.
        unsafe { to.add(y * stride).cast::<[u8; N]>().write(line) };
    }
}

/// 12.3: a 4x4 block. `e` is the edge from the lower left, over the corner
/// at place 4 and eight pixels to the right.
///
/// # Safety
/// `to` must hold the block.
#[inline(always)]
unsafe fn small(mode: u8, e: &[u8; 13], to: *mut u8, stride: usize) {
    let v = |i: usize| u16::from(e[i]);
    let two = |i: usize| ((v(i) + v(i + 1) + 1) >> 1) as u8;
    // Around pixel i, and a separate one for the end of the edge.
    let mix = |a: u16, b: u16, c: u16| ((a + 2 * b + c + 2) >> 2) as u8;
    let three = |i: usize| mix(v(i - 1), v(i), v(i + 1));
    let fill = |f: &dyn Fn(usize, usize) -> u8| -> [[u8; 4]; 4] { std::array::from_fn(|y| std::array::from_fn(|x| f(x, y))) };
    let block = match mode {
        B_DC => {
            let sum: u16 = (0..4).map(|i| v(i) + v(i + 5)).sum();
            [[((sum + 4) >> 3) as u8; 4]; 4]
        }
        B_TM => fill(&|x, y| (v(5 + x) as i16 + v(3 - y) as i16 - v(4) as i16).clamp(0, 255) as u8),
        B_VE => [std::array::from_fn(|x| three(5 + x)); 4],
        B_HE => [[three(3); 4], [three(2); 4], [three(1); 4], [mix(v(1), v(0), v(0)); 4]],
        B_LD => {
            let line: [u8; 7] = std::array::from_fn(|i| if i < 6 { three(6 + i) } else { mix(v(11), v(12), v(12)) });
            fill(&|x, y| line[x + y])
        }
        B_RD => fill(&|x, y| three(4 + x - y)),
        B_VR => {
            let (a, b): ([u8; 4], [u8; 4]) = (std::array::from_fn(|i| two(4 + i)), std::array::from_fn(|i| three(4 + i)));
            [a, b, [three(3), a[0], a[1], a[2]], [three(2), b[0], b[1], b[2]]]
        }
        B_VL => {
            let (a, b): ([u8; 4], [u8; 4]) = (std::array::from_fn(|i| two(5 + i)), std::array::from_fn(|i| three(6 + i)));
            [a, b, [a[1], a[2], a[3], three(10)], [b[1], b[2], b[3], three(11)]]
        }
        B_HD => {
            let line = [two(0), three(1), two(1), three(2), two(2), three(3), two(3), three(4), three(5), three(6)];
            fill(&|x, y| line[6 - 2 * y + x])
        }
        _ => {
            let last = e[0];
            let line = [two(2), three(2), two(1), three(1), two(0), mix(v(1), v(0), v(0)), last, last, last, last];
            fill(&|x, y| line[2 * y + x])
        }
    };
    for (y, line) in block.into_iter().enumerate() {
        // SAFETY: promised by the caller.
        unsafe { to.add(y * stride).cast::<[u8; 4]>().write(line) };
    }
}

/// Adds the residual to the prediction (14.4 and 14.5).
///
/// # Safety
/// `to` must hold 4 times 4 pixels.
#[inline(always)]
unsafe fn add(coefs: &[i16; 16], flat: bool, to: *mut u8, stride: usize) {
    let mut out = [[0i32; 4]; 4];
    if flat {
        out = [[(i32::from(coefs[0]) + 4) >> 3; 4]; 4];
    } else {
        // Four numbers at a time, so that the compiler can use registers.
        let each = |f: &dyn Fn(usize) -> i32| -> [i32; 4] { std::array::from_fn(f) };
        let one = |i: [[i32; 4]; 4]| -> [[i32; 4]; 4] {
            let sine = |v: i32| (v * 35_468) >> 16;
            let cosine = |v: i32| v + ((v * 20_091) >> 16);
            let (a, b) = (each(&|x| i[0][x] + i[2][x]), each(&|x| i[0][x] - i[2][x]));
            let (c, d) = (each(&|x| sine(i[1][x]) - cosine(i[3][x])), each(&|x| cosine(i[1][x]) + sine(i[3][x])));
            [each(&|x| a[x] + d[x]), each(&|x| b[x] + c[x]), each(&|x| b[x] - c[x]), each(&|x| a[x] - d[x])]
        };
        let turn = |i: [[i32; 4]; 4]| -> [[i32; 4]; 4] { std::array::from_fn(|y| std::array::from_fn(|x| i[x][y])) };
        let input = std::array::from_fn(|y| std::array::from_fn(|x| i32::from(coefs[4 * y + x])));
        // The intermediate values have sixteen bits.
        let middle = one(input).map(|line| line.map(|v| i32::from(v as i16)));
        for (out, line) in out.iter_mut().zip(turn(one(turn(middle)))) {
            *out = line.map(|v| (v + 4) >> 3);
        }
    }
    for (y, line) in out.into_iter().enumerate() {
        // SAFETY: promised by the caller.
        unsafe {
            let to = to.add(y * stride).cast::<[u8; 4]>();
            let old = to.read();
            to.write(std::array::from_fn(|x| (i32::from(old[x]) + line[x]).clamp(0, 255) as u8));
        }
    }
}
