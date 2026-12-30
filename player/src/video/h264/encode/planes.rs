//! The pictures the encoder works with: the source, and the picture that the decoder
//! will see. Several threads write to the same picture, one row each.
use super::lanes::{self, Look};
use std::cell::UnsafeCell;
use std::ops::Range;

/// The motion may point this far outside the picture. The edge is repeated there.
pub const MARGIN: usize = 48;
/// This close to the end of the margin there is nothing to read: the filter between the samples
/// needs three samples in each direction, and computes eight at a time.
const SPARE: usize = 8;

/// Memory shared by several threads. Who may touch what is decided by the order
/// in which the rows are encoded, see `rows.rs`.
pub struct Shared<T>(Box<[UnsafeCell<T>]>);

// SAFETY: whoever reads or writes guarantees that nobody else writes there, see
// `read` and `write`.
unsafe impl<T: Send + Sync> Sync for Shared<T> {}

impl<T: Clone> Shared<T> {
    pub fn new(value: T, len: usize) -> Self {
        Self((0..len).map(|_| UnsafeCell::new(value.clone())).collect())
    }

    /// # Safety
    /// Nobody may write in the area while the answer is in use.
    #[inline(always)]
    pub unsafe fn read(&self, range: Range<usize>) -> &[T] {
        let part = &self.0[range];
        // SAFETY: an `UnsafeCell` is laid out in memory like what it holds, and
        // the area is within the bounds.
        unsafe { std::slice::from_raw_parts(part.as_ptr().cast(), part.len()) }
    }

    /// # Safety
    /// Nobody else may read or write in the area while the answer is in use.
    #[inline(always)]
    #[allow(clippy::mut_from_ref)]
    pub unsafe fn write(&self, range: Range<usize>) -> &mut [T] {
        let part = &self.0[range];
        // SAFETY: as above, and the caller is alone in the area.
        unsafe { std::slice::from_raw_parts_mut(UnsafeCell::raw_get(part.as_ptr()), part.len()) }
    }
}

impl<T> FromIterator<T> for Shared<T> {
    fn from_iter<I: IntoIterator<Item = T>>(all: I) -> Self {
        Self(all.into_iter().map(UnsafeCell::new).collect())
    }
}

/// A plane with a margin all around.
pub struct Plane {
    pub data: Shared<u8>,
    pub stride: usize,
    pub width: usize,
    pub height: usize,
    pub margin: usize,
}

impl Plane {
    pub fn new(width: usize, height: usize, margin: usize) -> Self {
        let stride = (width + 2 * margin).next_multiple_of(16);
        Self { data: Shared::new(0, stride * (height + 2 * margin)), stride, width, height, margin }
    }

    #[inline(always)]
    pub fn at(&self, x: isize, y: isize) -> usize {
        ((y + self.margin as isize) * self.stride as isize + x + self.margin as isize) as usize
    }

    /// Repeats the edges to the sides for the rows, and up and down if they are
    /// the first or last of the picture.
    ///
    /// # Safety
    /// Nobody else may touch the rows, or the margin outside them.
    pub unsafe fn extend(&self, rows: Range<usize>) {
        let (m, whole) = (self.margin, self.width + 2 * self.margin);
        for y in rows.clone() {
            let from = self.at(-(m as isize), y as isize);
            let row = unsafe { self.data.write(from..from + whole) };
            let (first, last) = (row[m], row[m + self.width - 1]);
            row[..m].fill(first);
            row[m + self.width..].fill(last);
        }
        let copy = |from: isize, to: Range<isize>| {
            let source = self.at(-(m as isize), from);
            for y in to {
                let at = self.at(-(m as isize), y);
                unsafe { self.data.write(at..at + whole).copy_from_slice(self.data.read(source..source + whole)) };
            }
        };
        if rows.start == 0 {
            copy(0, -(m as isize)..0);
        }
        if rows.end == self.height {
            let h = self.height as isize;
            copy(h - 1, h..h + m as isize);
        }
    }

    /// The whole plane.
    ///
    /// # Safety
    /// Nobody may write in the plane while the answer is in use.
    pub unsafe fn whole(&self) -> &[u8] {
        unsafe { self.data.read(0..self.data.0.len()) }
    }
}

/// A picture that others are predicted from.
pub struct Reference {
    /// The luma, and the samples in between: horizontal, vertical and both.
    pub luma: [Plane; 4],
    pub chroma: [Plane; 2],
}

impl Reference {
    pub fn new(width: usize, height: usize) -> Self {
        Self { luma: std::array::from_fn(|_| Plane::new(width, height, MARGIN)), chroma: std::array::from_fn(|_| Plane::new(width / 2, height / 2, MARGIN / 2)) }
    }

    /// Computes the rows in between. `line` is working memory.
    ///
    /// # Safety
    /// The luma rows, and three more in each direction, must be finished,
    /// and nobody else may compute the same rows.
    pub unsafe fn between(&self, rows: Range<isize>, line: &mut Vec<i16>) {
        let [own, b, h, j] = &self.luma;
        let reach = (MARGIN - SPARE) as isize;
        let width = own.width + 2 * reach as usize;
        line.resize(width + 16, 0);
        for y in rows {
            let at = own.at(-reach, y);
            unsafe {
                let src = own.data.read(at - 2 * own.stride - 2..at + 3 * own.stride + width + 12);
                let [b, h, j] = [b, h, j].map(|p| p.data.write(at..at + width));
                lanes::between(src, 2 * own.stride + 2, own.stride, b, h, j, line);
            }
        }
    }
}

/// For each fraction, `fy * 4 + fx`: the planes that are nearest, and whether the sample
/// lies one step to the right or down in them (table 8-12).
const NEAREST: [[(u8, u8, u8); 2]; 16] = {
    const G: (u8, u8, u8) = (0, 0, 0);
    const B: (u8, u8, u8) = (1, 0, 0);
    const S: (u8, u8, u8) = (1, 0, 1);
    const H: (u8, u8, u8) = (2, 0, 0);
    const M: (u8, u8, u8) = (2, 1, 0);
    const J: (u8, u8, u8) = (3, 0, 0);
    [
        [G, G], [G, B], [B, B], [(0, 1, 0), B],
        [G, H], [B, H], [B, J], [B, M],
        [H, H], [H, J], [J, J], [J, M],
        [(0, 0, 1), H], [H, S], [J, S], [S, M],
    ]
};

/// The planes of a finished reference.
#[derive(Clone, Copy)]
pub struct Source<'a> {
    pub luma: [&'a [u8]; 4],
    pub chroma: [&'a [u8]; 2],
    pub reference: &'a Reference,
}

impl<'a> Source<'a> {
    /// # Safety
    /// Nobody may write in the picture while the answer is in use.
    pub unsafe fn new(reference: &'a Reference) -> Self {
        let whole = |p: &'a Plane| unsafe { p.whole() };
        Self { luma: [0, 1, 2, 3].map(|i| whole(&reference.luma[i])), chroma: [0, 1].map(|i| whole(&reference.chroma[i])), reference }
    }

    /// The luma block at `at` moved by `mv`, in quarter pixels.
    #[inline(always)]
    pub fn luma(&self, (x, y): (usize, usize), mv: [i16; 2]) -> Look<'a> {
        let plane = &self.reference.luma[0];
        let at = plane.at(x as isize + isize::from(mv[0] >> 2), y as isize + isize::from(mv[1] >> 2));
        let [a, b] = NEAREST[usize::from(mv[1] as u16 & 3) * 4 + usize::from(mv[0] as u16 & 3)];
        let part = |(plane, right, below): (u8, u8, u8)| &self.luma[usize::from(plane)][at + usize::from(right) + usize::from(below) * self.reference.luma[0].stride..];
        Look { a: part(a), b: (a != b).then(|| part(b)), stride: plane.stride }
    }

    /// A block of `size` samples may be moved this far from `at`, in whole
    /// pixels: least and most, for one direction.
    pub fn reach(at: usize, size: usize, length: usize) -> (i32, i32) {
        let far = (MARGIN - SPARE - 2) as i32;
        (-(at as i32) - far, (length - at) as i32 + far - size as i32)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::video::h264::decode::inter;

    #[test]
    fn alla_brakdelar_som_avkodaren_ocksa_utanfor_bilden() {
        let (w, h) = (64, 48);
        let mut reference = Reference::new(w, h);
        let mut seed = 4u32;
        let plane = &mut reference.luma[0];
        let (at, stride) = (plane.at(0, 0), plane.stride);
        for y in 0..h {
            for x in 0..w {
                seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
                *plane.data.0[at + y * stride + x].get_mut() = (seed >> 24) as u8;
            }
        }
        // SAFETY: there are no other threads.
        let source = unsafe {
            reference.luma[0].extend(0..h);
            reference.between(-40..h as isize + 40, &mut Vec::new());
            Source::new(&reference)
        };
        let clean: Vec<u8> = (0..h).flat_map(|y| source.luma[0][at + y * stride..][..w].to_vec()).collect();
        let own = inter::Source { plane: &clean, base: 0, stride: w, width: w, height: h };
        for (x, y) in [(0, 0), (16, 16), (w - 16, h - 16)] {
            let (left, right) = Source::reach(x, 16, w);
            let (up, down) = Source::reach(y, 16, h);
            for whole in [(0, 0), (left, up), (right, down), (right, up), (3, -5)] {
                for frac in 0..16 {
                    let mv = [(whole.0 * 4 + frac % 4) as i16, (whole.1 * 4 + frac / 4) as i16];
                    let mut ours = [0; 256];
                    lanes::blend(&mut ours, 16, (16, 16), source.luma((x, y), mv));
                    let mut patch = [0; inter::PATCH];
                    let (src, _, step) = own.area(x as i32 + whole.0 - 2, y as i32 + whole.1 - 2, 21, 21, &mut patch);
                    let base = if step == w { ((y as i32 + whole.1) * w as i32 + x as i32 + whole.0) as usize } else { 2 * 21 + 2 };
                    let mut right = [0; 256];
                    inter::luma_plain(&mut right, 16, src, base, step, (16, 16), ((frac % 4) as usize, (frac / 4) as usize), 255);
                    assert_eq!(ours, right, "{mv:?} vid ({x}, {y})");
                }
            }
        }
    }
}
