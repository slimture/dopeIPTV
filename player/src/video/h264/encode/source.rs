//! The picture to be encoded: a copy of our own in whole macroblocks, and what a quick
//! look at it at half size says about how difficult it is.
use super::lanes::{self, Look};
use super::mb::Mv;
use super::planes::{Plane, Shared};
use crate::video::{Picture, Samples};

/// A macroblock at a first look.
#[derive(Clone, Copy, Default)]
pub struct Glance {
    /// The motion from the previous picture, at half size.
    pub mv: Mv,
    /// This much remains when it is predicted from the previous picture and from the picture
    /// itself.
    pub inter: u32,
    pub intra: u32,
    /// How much the pixels differ from each other, squared.
    pub energy: u32,
}

pub struct Input {
    /// In macroblocks.
    pub width: usize,
    pub height: usize,
    pub planes: [Plane; 3],
    low: Plane,
    glances: Shared<Glance>,
}

/// The margin around the small picture, and how far outside the search may go.
const LOW_MARGIN: usize = 24;
const LOW_REACH: i32 = 12;

impl Input {
    pub fn new(width: usize, height: usize) -> Self {
        Self {
            width,
            height,
            planes: [16, 8, 8].map(|size| Plane::new(size * width, size * height, 0)),
            low: Plane::new(8 * width, 8 * height, LOW_MARGIN),
            glances: Shared::new(Glance::default(), width * height),
        }
    }

    /// A plane. It is only written in `fill`, which is done before anyone reads.
    #[inline(always)]
    pub fn data(&self, plane: usize) -> &[u8] {
        // SAFETY: as above.
        unsafe { self.planes[plane].whole() }
    }

    /// All macroblocks, when `look` is done.
    pub fn glances(&self) -> &[Glance] {
        // SAFETY: they are only written in `look`.
        unsafe { self.glances.read(0..self.width * self.height) }
    }

    /// Copies row `row` from the picture, which has eight bits in 4:2:0. What is
    /// missing for whole macroblocks is repeated from the edge.
    ///
    /// # Safety
    /// Nobody else may touch the row.
    pub unsafe fn fill(&self, picture: &Picture, row: usize) {
        for (index, plane) in self.planes.iter().enumerate() {
            let size = if index == 0 { 16 } else { 8 };
            let view = picture.plane(index);
            for y in row * size..(row + 1) * size {
                let at = plane.at(0, y as isize);
                let out = unsafe { plane.data.write(at..at + plane.width) };
                match view.samples {
                    Samples::U8(samples) if view.width > 0 && view.height > 0 => {
                        let line = &samples[y.min(view.height - 1) * view.stride..][..view.width];
                        let count = view.width.min(plane.width);
                        out[..count].copy_from_slice(&line[..count]);
                        out[count..].fill(line[count - 1]);
                    }
                    _ => out.fill(128),
                }
            }
        }
        let full = &self.planes[0];
        for y in 0..8 {
            let (from, to) = (full.at(0, (16 * row + 2 * y) as isize), self.low.at(0, (8 * row + y) as isize));
            let (two, out) = unsafe { (full.data.read(from..from + 2 * full.stride), self.low.data.write(to..to + self.low.width)) };
            let (a, b) = two.split_at(full.stride);
            for ((out, a), b) in out.iter_mut().zip(a.chunks_exact(2)).zip(b.chunks_exact(2)) {
                *out = ((u16::from(a[0]) + u16::from(a[1]) + u16::from(b[0]) + u16::from(b[1]) + 2) >> 2) as u8;
            }
        }
        unsafe { self.low.extend(8 * row..8 * row + 8) };
    }

    /// Looks at row `row`, when `fill` is done for all rows.
    ///
    /// # Safety
    /// Nobody else may touch the row.
    pub unsafe fn look(&self, before: Option<&Self>, row: usize) {
        let low = unsafe { self.low.whole() };
        let out = unsafe { self.glances.write(row * self.width..(row + 1) * self.width) };
        let stride = self.low.stride;
        let mut left = [0; 2];
        for (x, out) in out.iter_mut().enumerate() {
            let at = self.low.at(8 * x as isize, 8 * row as isize);
            let src = &low[at..];
            let cost = |look: Look| lanes::satd(src, stride, (8, 8), look);
            // The row above, the column to the left or the mean of them.
            let (mut column, mut flat) = ([0u8; 64], 0);
            let above = &low[at - stride..][..8];
            for (y, line) in column.chunks_exact_mut(8).enumerate() {
                let beside = low[at + y * stride - 1];
                line.fill(beside);
                flat += u32::from(beside) + u32::from(above[y]);
            }
            let flat = [((flat + 8) >> 4) as u8; 64];
            let mut line = [0u8; 64];
            line.chunks_exact_mut(8).for_each(|out| out.copy_from_slice(above));
            let intra = [&column, &flat, &line].map(|p| cost(Look { a: p, b: None, stride: 8 })).into_iter().min().unwrap_or(0);

            let (mut inter, mut mv) = (u32::MAX, [0i16; 2]);
            if let Some(before) = before {
                mv = self.follow(before, (x, row), &[left, before.glances()[row * self.width + x].mv]);
                inter = cost(before.shown((x, row), mv));
            }
            left = mv;
            *out = Glance { mv, inter: inter.min(intra), intra, energy: self.energy(x, row) };
        }
    }

    /// The block in the small picture, moved by `mv`.
    fn shown(&self, (x, y): (usize, usize), mv: Mv) -> Look<'_> {
        let at = self.low.at((8 * x) as isize + isize::from(mv[0]), (8 * y) as isize + isize::from(mv[1]));
        // SAFETY: the plane is only written in `fill`, which is done.
        Look { a: &unsafe { self.low.whole() }[at..], b: None, stride: self.low.stride }
    }

    /// The motion from another picture at half size, from the best of
    /// the suggestions and standing still.
    fn follow(&self, other: &Self, (x, y): (usize, usize), starts: &[Mv]) -> Mv {
        let limit = |place: usize, size: usize| (-(8 * place as i32) - LOW_REACH, (8 * (size - place - 1)) as i32 + LOW_REACH);
        let ((x0, x1), (y0, y1)) = (limit(x, self.width), limit(y, self.height));
        let own = self.shown((x, y), [0; 2]);
        let sad = |mv: Mv| lanes::sad(own.a, own.stride, (8, 8), other.shown((x, y), mv));
        let mut best = (sad([0; 2]), [0; 2]);
        for start in starts {
            let start = [i32::from(start[0]).clamp(x0, x1) as i16, i32::from(start[1]).clamp(y0, y1) as i16];
            if start != [0; 2] {
                best = best.min((sad(start), start));
            }
        }
        for _ in 0..12 {
            let centre = best.1;
            for (dx, dy) in [(0, -1), (-1, 0), (1, 0), (0, 1)] {
                let mv = [centre[0] + dx, centre[1] + dy];
                if (x0..=x1).contains(&mv[0].into()) && (y0..=y1).contains(&mv[1].into()) {
                    best = best.min((sad(mv), mv));
                }
            }
            if best.1 == centre {
                break;
            }
        }
        best.1
    }

    /// Row `row` of the motion from a picture further away. `mvs` is a suggestion
    /// for each block, and becomes the answer.
    pub fn track(&self, other: &Self, row: usize, mvs: &mut [Mv]) {
        let mut left = [0; 2];
        for (x, mv) in mvs.iter_mut().enumerate() {
            *mv = self.follow(other, (x, row), &[*mv, left]);
            left = *mv;
        }
    }

    /// How uneven the macroblock is.
    fn energy(&self, x: usize, y: usize) -> u32 {
        let part = |index: usize, x: usize, y: usize, h: usize| {
            let plane = &self.planes[index];
            lanes::moments(&self.data(index)[plane.at(x as isize, y as isize)..], plane.stride, h)
        };
        let (a, b) = (part(0, 16 * x, 16 * y, 16), part(0, 16 * x + 8, 16 * y, 16));
        let (sum, squares) = (a.0 + b.0, a.1 + b.1);
        let tint = |index: usize| {
            let (sum, squares) = part(index, 8 * x, 8 * y, 8);
            squares - ((u64::from(sum) * u64::from(sum)) >> 6) as u32
        };
        squares - ((u64::from(sum) * u64::from(sum)) >> 8) as u32 + tint(1) + tint(2)
    }
}
