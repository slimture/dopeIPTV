//! The motion, from the picture before or after straight to the picture being decoded.
use super::slice::Vector;
use crate::video::lanes::{Bytes, Lanes, Simple, Way, Wide, Work};

/// A picture to fetch from. The chroma planes have half the width and height.
#[derive(Clone, Copy)]
pub struct Source {
    pub planes: [*const u8; 3],
    /// The width of the luma plane, which is also the step between the rows, and its height.
    pub size: (usize, usize),
}

/// Where a block is. Vertically in the rows of the chosen picture.
#[derive(Clone, Copy)]
pub struct Area {
    /// None for the whole frame, otherwise the bottom field if true.
    pub field: Option<bool>,
    /// The top left corner in the luma plane.
    pub at: (usize, usize),
    /// Rows in the luma plane, 16 or 8.
    pub height: usize,
}

/// Where a block is put, in each plane, and the steps between the rows in the luma plane.
#[derive(Clone, Copy)]
pub struct Target {
    pub planes: [*mut u8; 3],
    pub step: usize,
}

/// A block to fetch. Whoever makes the work promises what is stated in `all`.
pub struct Fetch<'a> {
    pub from: &'a Source,
    pub area: &'a Area,
    pub vector: Vector,
    /// The average with what is already there.
    pub average: bool,
    pub to: &'a Target,
}

impl Work for Fetch<'_> {
    type Out = ();
    fn plain(self) {
        // SAFETY: guaranteed by whoever makes the work.
        unsafe { all::<Simple>(self) }
    }
    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        // SAFETY: as above.
        unsafe { all::<Wide<V, H>>(self) }
    }
}

/// # Safety
/// The planes in `from` must be readable and have the sizes that `size` says, and `to` must be
/// writable: 16 pixels in `height` rows, and 8 in half as many in chroma. What is written must
/// not be what is read.
#[inline(always)]
unsafe fn all<W: Way>(Fetch { from, area: b, vector: v, average, to }: Fetch) {
    let (stride, rows) = from.size;
    let (start, step, rows) = match b.field {
        None => (0, stride, rows),
        Some(bottom) => (if bottom { stride } else { 0 }, stride * 2, rows / 2),
    };
    let (left, top) = (b.at.0 as i32 + (v[0] >> 1), b.at.1 as i32 + (v[1] >> 1));
    let half = [v[0] & 1 != 0, v[1] & 1 != 0];
    // Chroma has half the resolution, and the vector is rounded towards zero.
    let slow = [v[0] / 2, v[1] / 2];
    let (left_c, top_c) = ((b.at.0 / 2) as i32 + (slow[0] >> 1), (b.at.1 / 2) as i32 + (slow[1] >> 1));
    let half_c = [slow[0] & 1 != 0, slow[1] & 1 != 0];
    let fits = |at: i32, size: usize, half: bool, most: usize| at >= 0 && at as usize + size + usize::from(half) <= most;
    // If luma fits so does chroma: it moves half as far or less, in a plane that is half as large.
    if fits(left, 16, half[0], stride) && fits(top, b.height, half[1], rows) {
        debug_assert!(fits(left_c, 8, half_c[0], stride / 2) && fits(top_c, b.height / 2, half_c[1], rows / 2));
        // SAFETY: the whole blocks are in the planes, as shown above, and the rest is guaranteed by
        // the caller.
        unsafe {
            let luma = from.planes[0].add(start + top as usize * step + left as usize);
            W::go(Luma(Block { from: luma, step, to: to.planes[0], to_step: to.step, height: b.height, half, average }));
            let at = (start + top_c as usize * step) / 2 + left_c as usize;
            W::go(Chroma {
                from: [from.planes[1].add(at), from.planes[2].add(at)],
                to: [to.planes[1], to.planes[2]],
                steps: (step / 2, to.step / 2),
                height: b.height / 2,
                half: half_c,
                average,
            });
        }
        return;
    }
    // SAFETY: guaranteed by the caller.
    unsafe {
        for plane in 0..3 {
            let small = usize::from(plane > 0);
            let (at, half) = if small == 0 { ((left, top), half) } else { ((left_c, top_c), half_c) };
            outside::<W>(
                from.planes[plane].add(start >> small), (stride >> small, rows >> small, step >> small), at,
                Block { from: std::ptr::null(), step: 17, to: to.planes[plane], to_step: to.step >> small, height: b.height >> small, half, average },
                small == 1,
            );
        }
    }
}

/// Outside the picture the edge is repeated. `size` is the width, the rows and the step.
///
/// # Safety
/// As in `all`, for one of the planes.
#[cold]
#[inline(never)]
unsafe fn outside<W: Way>(plane: *const u8, size: (usize, usize, usize), at: (i32, i32), block: Block, narrow: bool) {
    let mut area = [0u8; 17 * 17];
    for (y, line) in area.chunks_exact_mut(17).enumerate().take(block.height + 1) {
        let row = (at.1 + y as i32).clamp(0, size.1 as i32 - 1) as usize * size.2;
        for (x, dot) in line.iter_mut().enumerate() {
            // SAFETY: the row and the pixel are clipped to the plane.
            *dot = unsafe { *plane.add(row + (at.0 + x as i32).clamp(0, size.0 as i32 - 1) as usize) };
        }
    }
    let block = Block { from: area.as_ptr(), ..block };
    // SAFETY: 17 pixels exist in 17 rows, and the rest is guaranteed.
    unsafe { if narrow { W::call(Narrow(block)) } else { W::call(Luma(block)) } }
}

/// Pixels halfway between others, sideways and downwards separately. One extra row and one
/// extra column are read where `half` says so.
#[derive(Clone, Copy)]
struct Block {
    from: *const u8,
    step: usize,
    to: *mut u8,
    to_step: usize,
    height: usize,
    half: [bool; 2],
    /// The average with what is already there.
    average: bool,
}

/// Sixteen pixels.
struct Luma(Block);
/// Eight pixels.
struct Narrow(Block);

/// Eight pixels from both chroma planes.
struct Chroma {
    from: [*const u8; 2],
    to: [*mut u8; 2],
    steps: (usize, usize),
    height: usize,
    half: [bool; 2],
    average: bool,
}

impl Block {
    /// # Safety
    /// All rows must be readable and writable, `width` pixels.
    unsafe fn plain(self, width: usize) {
        let (right, down) = (usize::from(self.half[0]), if self.half[1] { self.step } else { 0 });
        for y in 0..self.height {
            for x in 0..width {
                // SAFETY: guaranteed by the caller.
                unsafe {
                    let from = self.from.add(y * self.step + x);
                    let [a, b, c, d] = [0, right, down, right + down].map(|at| u16::from(*from.add(at)));
                    // With only one half step each pixel is there twice.
                    let new = (a + b + c + d + 2) >> 2;
                    let to = self.to.add(y * self.to_step + x);
                    *to = if self.average { (u16::from(*to) + new + 1) >> 1 } else { new } as u8;
                }
            }
        }
    }

    /// # Safety
    /// All rows must be readable and writable: 8 pixels if `HALF`, otherwise 16.
    #[inline(always)]
    unsafe fn wide<B: Bytes, const HALF: bool>(self) {
        // SAFETY: guaranteed by the caller.
        unsafe {
            match (self.half, self.average) {
                ([false, false], false) => self.lines::<B, HALF, false, false, false>(),
                ([true, false], false) => self.lines::<B, HALF, true, false, false>(),
                ([false, true], false) => self.lines::<B, HALF, false, true, false>(),
                ([true, true], false) => self.lines::<B, HALF, true, true, false>(),
                ([false, false], true) => self.lines::<B, HALF, false, false, true>(),
                ([true, false], true) => self.lines::<B, HALF, true, false, true>(),
                ([false, true], true) => self.lines::<B, HALF, false, true, true>(),
                ([true, true], true) => self.lines::<B, HALF, true, true, true>(),
            }
        }
    }

    /// # Safety
    /// As `wide`.
    #[inline(always)]
    unsafe fn lines<B: Bytes, const HALF: bool, const RIGHT: bool, const DOWN: bool, const AVERAGE: bool>(self) {
        // SAFETY in the whole method: guaranteed by the caller.
        let read = |at: *const u8| unsafe { B::read::<HALF>(at) };
        // The average sideways, and where it was rounded up.
        let across = |at: *const u8| {
            let (a, b) = (read(at), read(at.wrapping_add(1)));
            (a.mean(b), a.differ(b))
        };
        let (mut from, mut to) = (self.from, self.to);
        let mut above = match (DOWN, RIGHT) {
            (false, _) => (B::all(0), B::all(0)),
            (true, false) => (read(from), B::all(0)),
            (true, true) => across(from),
        };
        let one = B::all(1);
        let mut line = || {
            let below = from.wrapping_add(self.step);
            let new = match (RIGHT, DOWN) {
                (false, false) => read(from),
                (true, false) => read(from).mean(read(from.wrapping_add(1))),
                (false, true) => {
                    let next = read(below);
                    let new = above.0.mean(next);
                    above.0 = next;
                    new
                }
                (true, true) => {
                    // Averages of two round up, and give one too much when the first step rounded and the second
                    // did too.
                    let next = across(below);
                    let new = above.0.mean(next.0).minus(above.1.or(next.1).and(above.0.differ(next.0)).and(one));
                    above = next;
                    new
                }
            };
            // SAFETY: as above.
            unsafe { (if AVERAGE { B::read::<HALF>(to).mean(new) } else { new }).write::<HALF>(to) };
            from = below;
            to = to.wrapping_add(self.to_step);
        };
        // Four rows at a time: the end of a short loop is hard to predict.
        for _ in 0..self.height / 4 {
            line();
            line();
            line();
            line();
        }
    }
}

// SAFETY for all: whoever makes a work promises that the rows exist, see `all`.
impl Work for Luma {
    type Out = ();
    fn plain(self) {
        unsafe { self.0.plain(16) }
    }
    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        unsafe { self.0.wide::<V::Bytes, false>() }
    }
}

impl Work for Narrow {
    type Out = ();
    fn plain(self) {
        unsafe { self.0.plain(8) }
    }
    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        unsafe { self.0.wide::<V::Bytes, true>() }
    }
}

impl Chroma {
    #[inline(always)]
    fn block(&self, i: usize) -> Block {
        let (&Self { height, half, average, .. }, (step, to_step)) = (self, self.steps);
        Block { from: self.from[i], step, to: self.to[i], to_step, height, half, average }
    }
}

impl Work for Chroma {
    type Out = ();
    fn plain(self) {
        unsafe { (0..2).for_each(|i| self.block(i).plain(8)) }
    }
    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        unsafe {
            self.block(0).wide::<V::Bytes, true>();
            self.block(1).wide::<V::Bytes, true>();
        }
    }
}

#[cfg(test)]
mod prov {
    use super::*;
    use crate::video::lanes::Path;

    /// All vectors in a small picture, also far outside, against the formula.
    #[test]
    fn alla_vektorer_ger_formelns_punkter() {
        let mut state = 0x1234_5678_9abc_def1u64;
        let mut dot = || {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            // Mostly low values and extremes, where the rounding shows.
            [state as u8, state as u8 & 3, 255 - (state as u8 & 3), 0][state as usize >> 20 & 3]
        };
        let (width, rows) = (48, 32);
        // Exactly as much memory as is needed.
        let planes: [Box<[u8]>; 3] = [width * rows, width * rows / 4, width * rows / 4].map(|n| (0..n).map(|_| dot()).collect());
        let source = Source { planes: [0, 1, 2].map(|i| planes[i].as_ptr()), size: (width, rows) };
        let before: Vec<Vec<u8>> = [16 * 16, 64, 64].map(|n| (0..n).map(|_| dot()).collect()).into();
        for v in (-80..80).flat_map(|x| (-90..90).map(move |y| [x, y])) {
            let average = (v[0] ^ v[1]) & 4 != 0;
            for (field, at, height) in [(None, (16, 16), 16), (Some(false), (0, 0), 8), (Some(true), (32, 8), 8)] {
                let area = Area { field, at, height };
                for path in Path::all() {
                    let mut out = before.clone();
                    let to = [0, 1, 2].map(|i| out[i].as_mut_ptr());
                    path.run(Fetch { from: &source, area: &area, vector: v, average, to: &Target { planes: to, step: 16 } });
                    for (i, (out, before)) in out.iter().zip(&before).enumerate() {
                        let (size, v) = if i == 0 { (16, v) } else { (8, [v[0] / 2, v[1] / 2]) };
                        let (scale, height) = (16 / size, height * size / 16);
                        let (width, rows) = (width / scale, rows / scale);
                        let from = |x: i32, y: i32| {
                            let x = x.clamp(0, width as i32 - 1) as usize;
                            let y = match field {
                                None => y.clamp(0, rows as i32 - 1) as usize,
                                Some(bottom) => y.clamp(0, rows as i32 / 2 - 1) as usize * 2 + usize::from(bottom),
                            };
                            u32::from(planes[i][y * width + x])
                        };
                        for (n, (&got, &old)) in out.iter().zip(before).enumerate() {
                            let (x, y) = ((n % size) as i32, (n / size) as i32);
                            let (sx, sy) = ((at.0 / scale) as i32 * 2 + 2 * x + v[0], (at.1 / scale) as i32 * 2 + 2 * y + v[1]);
                            let sum: u32 = [(0, 0), (1, 0), (0, 1), (1, 1)].map(|(a, b)| from((sx + a) >> 1, (sy + b) >> 1)).iter().sum();
                            let new = (sum + 2) >> 2;
                            let new = if average { (u32::from(old) + new + 1) >> 1 } else { new };
                            let wanted = if y < height as i32 { new } else { old.into() };
                            assert_eq!(u32::from(got), wanted, "{path:?} {v:?} {field:?} plan {i} {x},{y}");
                        }
                    }
                }
            }
        }
    }
}
