//! Bilden som ska kodas: en egen kopia i hela makroblock, och det en snabb
//! titt på den i halv storlek säger om hur svår den är.
use super::lanes::{self, Look};
use super::mb::Mv;
use super::planes::{Plane, Shared};
use crate::video::{Picture, Samples};

/// Ett makroblock vid en första titt.
#[derive(Clone, Copy, Default)]
pub struct Glance {
    /// Rörelsen från förra bilden, i halv storlek.
    pub mv: Mv,
    /// Så mycket finns kvar när det förutsägs från förra bilden och ur bilden
    /// själv.
    pub inter: u32,
    pub intra: u32,
    /// Hur mycket punkterna skiljer sig från varandra, i kvadrat.
    pub energy: u32,
}

pub struct Input {
    /// I makroblock.
    pub width: usize,
    pub height: usize,
    pub planes: [Plane; 3],
    low: Plane,
    glances: Shared<Glance>,
}

/// Marginalen runt den lilla bilden, och så långt utanför får sökandet gå.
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

    /// Ett plan. Det skrivs bara i `fill`, som är klar innan någon läser.
    #[inline(always)]
    pub fn data(&self, plane: usize) -> &[u8] {
        // SAFETY: som ovan.
        unsafe { self.planes[plane].whole() }
    }

    /// Alla makroblock, när `look` är klar.
    pub fn glances(&self) -> &[Glance] {
        // SAFETY: de skrivs bara i `look`.
        unsafe { self.glances.read(0..self.width * self.height) }
    }

    /// Kopierar rad `row` ur bilden, som har åtta bitar i 4:2:0. Det som
    /// fattas till hela makroblock upprepas från kanten.
    ///
    /// # Safety
    /// Ingen annan får röra raden.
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

    /// Tittar på rad `row`, när `fill` är klar för alla rader.
    ///
    /// # Safety
    /// Ingen annan får röra raden.
    pub unsafe fn look(&self, before: Option<&Self>, row: usize) {
        let low = unsafe { self.low.whole() };
        let out = unsafe { self.glances.write(row * self.width..(row + 1) * self.width) };
        let stride = self.low.stride;
        let mut left = [0; 2];
        for (x, out) in out.iter_mut().enumerate() {
            let at = self.low.at(8 * x as isize, 8 * row as isize);
            let src = &low[at..];
            let cost = |look: Look| lanes::satd(src, stride, (8, 8), look);
            // Raden ovanför, kolumnen till vänster eller medel av dem.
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

    /// Blocket i den lilla bilden, flyttat med `mv`.
    fn shown(&self, (x, y): (usize, usize), mv: Mv) -> Look<'_> {
        let at = self.low.at((8 * x) as isize + isize::from(mv[0]), (8 * y) as isize + isize::from(mv[1]));
        // SAFETY: planet skrivs bara i `fill`, som är klar.
        Look { a: &unsafe { self.low.whole() }[at..], b: None, stride: self.low.stride }
    }

    /// Rörelsen från en annan bild i halv storlek, från det bästa av
    /// förslagen och stillastående.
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

    /// Rad `row` av rörelsen från en bild längre bort. `mvs` är ett förslag
    /// för varje block, och blir svaret.
    pub fn track(&self, other: &Self, row: usize, mvs: &mut [Mv]) {
        let mut left = [0; 2];
        for (x, mv) in mvs.iter_mut().enumerate() {
            *mv = self.follow(other, (x, row), &[*mv, left]);
            left = *mv;
        }
    }

    /// Hur ojämnt makroblocket är.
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
