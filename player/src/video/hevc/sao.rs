//! Sample adaptive offset (ITU-T H.265, 8.7.3), en trädrad i taget.
//!
//! SAO läser avblockade punkter runt varje punkt men skriver i samma bild.
//! Därför sparas raden ovanför trädraden och kolumnen till vänster om
//! trädet innan de skrivs över.
use super::ctu::{CU_NO_FILTER, Dec};
use super::frame::Pixel;
use super::step::{self, Step};
#[cfg(target_arch = "aarch64")]
use super::sao_neon;
use crate::video::lanes::{Lanes, Work};

/// Största träd med en punkt runt om.
pub(super) const SIDE: usize = 66;

/// Tillägg för ett träd, från `source` (med `SIDE` mellan raderna) till bilden.
struct Shift<'a, P> {
    /// Börjar på trädets första rad.
    to: &'a mut [P],
    stride: usize,
    x: usize,
    w: usize,
    h: usize,
    source: &'a [P; SIDE * SIDE],
    kind: Kind,
    offsets: [i16; 4],
    depth: u32,
}

#[derive(Clone, Copy)]
pub(super) enum Kind {
    /// Fyra band från det här (8-414 och 8-415).
    Band(usize),
    /// Kanter (8-411 till 8-413), med steget till de två grannarna.
    Edge([isize; 2]),
}

impl<P: Pixel> Work for Shift<'_, P> {
    type Out = ();

    fn plain(self) {
        let most = (1i32 << self.depth) - 1;
        for j in 0..self.h {
            let base = (j + 1) * SIDE + 1;
            for i in 0..self.w {
                let value = self.source[base + i].to_i32();
                let offset = match self.kind {
                    Kind::Band(first) => {
                        let band = ((value >> (self.depth - 5)) as usize).wrapping_sub(first) & 31;
                        self.offsets.get(band).copied().unwrap_or(0)
                    }
                    Kind::Edge(steps) => {
                        let near = steps.map(|step| (value - self.source[(base + i).wrapping_add_signed(step)].to_i32()).signum());
                        self.by_edge()[(near[0] + near[1] + 2) as usize]
                    }
                };
                self.to[j * self.stride + self.x + i] = P::from_i32((value + i32::from(offset)).clamp(0, most));
            }
        }
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        #[cfg(target_arch = "aarch64")]
        if self.depth == 8 && P::BYTES == 1 {
            let offsets = match self.kind {
                Kind::Band(_) => std::array::from_fn(|i| self.offsets.get(i).map_or(0, |&offset| offset as i8)),
                Kind::Edge(_) => self.by_edge().map(|offset| offset as i8),
            };
            let (source, to) = (P::bytes(self.source).unwrap_or(&[]), P::bytes_mut(&mut self.to[self.x..]).unwrap_or(&mut []));
            return sao_neon::shift(to, self.stride, [self.w, self.h], source, self.kind, offsets);
        }
        let Self { stride, x, w, h, source, depth, .. } = self;
        assert!(w > 0 && h > 0 && w <= 64 && h <= 64 && x + w <= stride && (h - 1) * stride + x + w <= self.to.len());
        if let Kind::Edge(steps) = self.kind {
            assert!(steps.iter().all(|step| step.unsigned_abs() <= SIDE + 1));
        }
        for j in 0..h {
            // SAFETY: processorn är lovad av den som anropar. Raden i bilden
            // har `w` punkter från `x`. Rad j + 1 i `source` har minst en
            // rad till efter sig, och grannarna ligger högst en rad och en
            // plats bort, så allt som läses ligger inom de 66 raderna: sist
            // läses plats 65 * 66 + 1 + 64, som är sista platsen.
            unsafe {
                let from = source.as_ptr().add((j + 1) * SIDE + 1);
                let to = self.to.as_mut_ptr().add(j * stride + x);
                let mut i = 0;
                while i + V::N <= w {
                    self.one::<V>(from.add(i), depth).write_dots(to.add(i));
                    i += V::N;
                }
                if V::N > 8 && i + 8 <= w {
                    self.one::<H>(from.add(i), depth).write_dots(to.add(i));
                    i += 8;
                }
                if i < w {
                    // Bredden är jämnt delbar med åtta i ljuset och fyra i
                    // färgen, och ett register till ryms före 64.
                    let mut dots = [P::default(); 8];
                    self.one::<H>(from.add(i), depth).write_dots(dots.as_mut_ptr());
                    to.add(i).copy_from_nonoverlapping(dots.as_ptr(), w - i);
                }
            }
        }
    }
}

impl<P: Pixel> Shift<'_, P> {
    /// Tilläggen efter edgeIdx 0 till 4, före omkastningen i (8-412).
    #[inline(always)]
    fn by_edge(&self) -> [i16; 8] {
        let [a, b, c, d] = self.offsets;
        [a, b, 0, c, d, 0, 0, 0]
    }

    /// # Safety
    /// `L::N` punkter ska gå att läsa, och lika många hos grannarna.
    #[inline(always)]
    unsafe fn one<L: Lanes>(&self, from: *const P, depth: u32) -> L {
        // SAFETY: lovat av den som anropar.
        let value = unsafe { L::read_dots(from) };
        let offset = match self.kind {
            Kind::Band(first) => {
                let band = value.fall(depth - 5).minus(L::all(first as i16)).and(L::all(31));
                let [a, b, c, d] = self.offsets;
                band.least(L::all(4)).pick(&[a, b, c, d, 0, 0, 0, 0])
            }
            Kind::Edge(steps) => {
                // SAFETY: lovat av den som anropar.
                let (a, b) = unsafe { (L::read_dots(from.offset(steps[0])), L::read_dots(from.offset(steps[1]))) };
                // En jämförelse som stämmer är -1.
                let under = a.above(value).plus(b.above(value));
                let over = value.above(a).plus(value.above(b));
                under.minus(over).plus(L::all(2)).pick(&self.by_edge())
            }
        };
        let sum = value.plus_full(offset);
        // En byte kapas när den skrivs.
        if P::BYTES == 1 { sum } else { sum.within(L::all(0), L::all((1 << depth) - 1)) }
    }
}

impl<P: Pixel> Dec<'_, P> {
    /// Får SAO i trädet `rs` läsa punkter i trädet `other`?
    fn sao_reaches(&self, rs: usize, other: usize) -> bool {
        let tiles = &self.pps.tiles;
        let (own, their) = (self.info.ctb_slice[rs], self.info.ctb_slice[other]);
        if their == u32::MAX {
            return false;
        }
        if own != their {
            // Flaggan i den senare av de två skivorna avgör.
            let later = if tiles.rs_to_ts[other] < tiles.rs_to_ts[rs] { rs } else { other };
            if !self.pic.slices[usize::from(self.info.ctb_segment[later])].header.loop_filter_across_slices_enabled {
                return false;
            }
        }
        tiles.loop_filter_across || tiles.tile_id[tiles.rs_to_ts[rs] as usize] == tiles.tile_id[tiles.rs_to_ts[other] as usize]
    }

    /// SAO för alla träd i en rad. Raden och den under ska vara avblockade.
    pub(super) fn sao_row(&mut self, row: usize) {
        let _step = step::enter(Step::SaoAround);
        let (wctb, hctb) = (self.info.wctb, self.info.hctb);
        let exempt = self.sps.pcm.is_some_and(|pcm| pcm.loop_filter_disabled) || self.pps.transquant_bypass_enabled;
        for c in 0..if self.chroma != 0 { 3 } else { 1 } {
            let (sx, sy) = if c == 0 { (0, 0) } else { (self.sx, self.sy) };
            let depth = if c == 0 { self.depth_luma } else { self.depth_chroma };
            let (ctb_w, ctb_h) = ((1usize << self.log2_ctb) >> sx, (1usize << self.log2_ctb) >> sy);
            let (pw, ph, stride) = (self.planes[c].width, self.planes[c].height, self.planes[c].stride);
            let y0 = row * ctb_h;
            let h = ctb_h.min(ph - y0);
            // Radens nedersta rad sparas åt raden under innan något ändras.
            let mut lines = std::mem::take(&mut self.info.sao_lines[c]);
            lines.resize(2 * pw, 0);
            let (first, second) = lines.split_at_mut(pw);
            let (above, save) = if row & 1 == 0 { (&*second, first) } else { (&*first, second) };
            for (to, from) in save.iter_mut().zip(self.planes[c].row(y0 + h - 1)) {
                *to = from.to_i32() as u16;
            }
            let mut left = [P::default(); 64];
            let mut left_valid = false;
            let mut source = [P::default(); SIDE * SIDE];
            for cx in 0..wctb {
                let rs = row * wctb + cx;
                let sao = self.info.sao[rs];
                if sao.kind[c] == 0 {
                    left_valid = false;
                    continue;
                }
                let x0 = cx * ctb_w;
                let w = ctb_w.min(pw - x0);
                // Trädet med en punkt runt om, så som det såg ut före SAO.
                let (before, after) = (x0.saturating_sub(1), (x0 + w).min(pw - 1));
                if row > 0 {
                    for (to, &from) in source[1..=w].iter_mut().zip(&above[x0..x0 + w]) {
                        *to = P::from_i32(i32::from(from));
                    }
                    source[0] = P::from_i32(i32::from(above[before]));
                    source[w + 1] = P::from_i32(i32::from(above[after]));
                }
                for j in 0..h {
                    let line = self.planes[c].row(y0 + j);
                    let to = &mut source[(j + 1) * SIDE..(j + 2) * SIDE];
                    to[1..w + 1].copy_from_slice(&line[x0..x0 + w]);
                    if x0 > 0 {
                        to[0] = if left_valid { left[j] } else { line[x0 - 1] };
                    }
                    if x0 + w < pw {
                        to[w + 1] = line[x0 + w];
                    }
                    left[j] = to[w];
                }
                left_valid = true;
                if y0 + h < ph {
                    let line = self.planes[c].row(y0 + h);
                    let to = &mut source[(h + 1) * SIDE..][..w + 2];
                    to[1..=w].copy_from_slice(&line[x0..x0 + w]);
                    (to[0], to[w + 1]) = (line[before], line[after]);
                }
                // Träden runt om som får läsas, med det egna i mitten.
                let mut reach = [[true; 3]; 3];
                let mut all = true;
                for (dy, line) in reach.iter_mut().enumerate() {
                    for (dx, reach) in line.iter_mut().enumerate() {
                        let (nx, ny) = (cx + dx, row + dy);
                        *reach = (dx, dy) == (1, 1)
                            || (nx >= 1 && ny >= 1 && nx <= wctb && ny <= hctb && self.sao_reaches(rs, (ny - 1) * wctb + nx - 1));
                        all &= *reach;
                    }
                }
                // Var de två grannarna ligger (tabell 8-13).
                let (a, b): ((isize, isize), (isize, isize)) = match sao.class[c] {
                    0 => ((-1, 0), (1, 0)),
                    1 => ((0, -1), (0, 1)),
                    2 => ((-1, -1), (1, 1)),
                    _ => ((1, -1), (-1, 1)),
                };
                let band = sao.kind[c] == 1;
                let kind = if band {
                    Kind::Band(usize::from(sao.band[c]))
                } else {
                    Kind::Edge([a, b].map(|(dx, dy)| dy * SIDE as isize + dx))
                };
                let path = self.path;
                let out = self.planes[c].rows_mut(y0, h);
                {
                    let _step = step::enter(Step::SaoShift);
                    path.run(Shift { to: out, stride, x: x0, w, h, source: &source, kind, offsets: sao.offset[c], depth });
                }
                if !band {
                    // Punkter vars grannar ligger i ett träd som inte får
                    // läsas, eller utanför bilden, lämnas som de var.
                    if !all {
                        let blocked = |i: usize, j: usize| {
                            [a, b].iter().any(|&(dx, dy)| {
                                let (x, y) = (i as isize + dx, j as isize + dy);
                                let column = if x < 0 { 0 } else if x >= w as isize { 2 } else { 1 };
                                let line = if y < 0 { 0 } else if y >= h as isize { 2 } else { 1 };
                                !reach[line][column]
                            })
                        };
                        let mut restore = |i: usize, j: usize| {
                            if blocked(i, j) {
                                out[j * stride + x0 + i] = source[(j + 1) * SIDE + 1 + i];
                            }
                        };
                        for i in 0..w {
                            restore(i, 0);
                            restore(i, h - 1);
                        }
                        for j in 0..h {
                            restore(0, j);
                            restore(w - 1, j);
                        }
                    }
                }
                if exempt {
                    // pcm och cu_transquant_bypass rörs inte.
                    let cb = 1usize << self.log2_min_cb;
                    let (cb_w, cb_h) = (cb >> sx, cb >> sy);
                    for j in (0..h).step_by(cb_h) {
                        for i in (0..w).step_by(cb_w) {
                            let (xl, yl) = ((x0 + i) << sx, (y0 + j) << sy);
                            if self.info.cu[(yl >> self.log2_min_cb) * self.info.wcb + (xl >> self.log2_min_cb)] & CU_NO_FILTER == 0 {
                                continue;
                            }
                            for line in j..j + cb_h {
                                let from = &source[(line + 1) * SIDE + 1 + i..(line + 1) * SIDE + 1 + i + cb_w];
                                out[line * stride + x0 + i..line * stride + x0 + i + cb_w].copy_from_slice(from);
                            }
                        }
                    }
                }
            }
            self.info.sao_lines[c] = lines;
        }
    }
}

#[cfg(test)]
mod prov {
    use super::*;
    use crate::video::lanes::Path;

    fn compare<P: Pixel + std::fmt::Debug>(depth: u32) {
        let mut state = 0x2545_f491_4f6c_dd1du64 + u64::from(depth);
        let mut below = |limit: usize| {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            (state % limit as u64) as usize
        };
        const STRIDE: usize = 96;
        for _ in 0..1500 {
            let (w, h, x) = (4 * (1 + below(16)), 4 * (1 + below(16)), 4 * below(8));
            // Små skillnader ger alla sorters kanter, stora prövar taket.
            let (base, spread) = (below(1 << depth), [2, 4, 1 << depth][below(3)]);
            let source: [P; SIDE * SIDE] = std::array::from_fn(|_| P::from_i32((base + below(spread)).min((1 << depth) - 1) as i32));
            let offsets = std::array::from_fn(|_| ((below(63) as i32 - 31) << (depth - 8)) as i16);
            let step = |dx: isize, dy: isize| dy * SIDE as isize + dx;
            let kind = match below(5) {
                0 => Kind::Edge([step(-1, 0), step(1, 0)]),
                1 => Kind::Edge([step(0, -1), step(0, 1)]),
                2 => Kind::Edge([step(-1, -1), step(1, 1)]),
                3 => Kind::Edge([step(1, -1), step(-1, 1)]),
                _ => Kind::Band(below(32)),
            };
            let all: Vec<_> = Path::all()
                .into_iter()
                .map(|path| {
                    let mut to = vec![P::default(); (h - 1) * STRIDE + x + w];
                    path.run(Shift { to: &mut to, stride: STRIDE, x, w, h, source: &source, kind, offsets, depth });
                    to
                })
                .collect();
            for (one, path) in all.iter().zip(Path::all()) {
                assert!(*one == all[0], "{path:?}, {w}x{h}, djup {depth}");
            }
        }
    }

    #[test]
    fn alla_vägar_lägger_till_lika() {
        compare::<u8>(8);
        compare::<u16>(9);
        compare::<u16>(10);
        compare::<u16>(12);
    }
}
