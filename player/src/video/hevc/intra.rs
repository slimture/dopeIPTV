//! Intraprediktion (ITU-T H.265, 8.4.4.2).
use super::ctu::{CU_INTRA, Dec};
use super::frame::Pixel;
use super::step::{self, Step};
use super::tables::{INTRA_ANGLE, INV_ANGLE};
use crate::video::lanes::{Lanes, Work};

/// Platsen för hörnet i `Slope::near`, med plats för negativa index.
const ZERO: usize = 64;

/// 8.4.4.2.6 utan kantens utjämning: blocket i en lutande riktning.
struct Slope<'a, P> {
    /// Börjar på blockets första rad.
    rows: &'a mut [P],
    stride: usize,
    x: usize,
    size: usize,
    /// Lodräta lägen läser överkanten. Vågräta läser vänsterkanten, och då
    /// är blocket speglat i diagonalen.
    vertical: bool,
    angle: i32,
    /// ref[ ], med ref[ 0 ] på plats `ZERO`.
    near: &'a [i16; 3 * 64 + 16],
}

impl<P: Pixel> Work for Slope<'_, P> {
    type Out = ();

    fn plain(self) {
        let Self { rows, stride, x, size, .. } = self;
        for (j, row) in rows.chunks_mut(stride).take(size).enumerate() {
            for (i, sample) in row[x..x + size].iter_mut().enumerate() {
                let (along, away) = if self.vertical { (i, j) } else { (j, i) };
                let step = (away as i32 + 1) * self.angle;
                let (index, fraction) = (step >> 5, step & 31);
                let at = (ZERO as i32 + index + 1) as usize + along;
                let (a, b) = (i32::from(self.near[at]), i32::from(self.near[at + 1]));
                *sample = P::from_i32(((32 - fraction) * a + fraction * b + 16) >> 5);
            }
        }
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        let Self { rows, stride, x, size, vertical, angle, near } = self;
        assert!([4, 8, 16, 32].contains(&size) && (-32..=32).contains(&angle));
        assert!(x + size <= stride && (size - 1) * stride + x + size <= rows.len());
        /// `a + ( fraction * ( b - a ) + 16 ) >> 5`, som är samma sak.
        ///
        /// # Safety
        /// `L::N + 1` tal ska gå att läsa.
        #[inline(always)]
        unsafe fn one<L: Lanes>(near: *const i16, fraction: i32) -> L {
            // SAFETY: lovat av den som anropar.
            let (a, b) = unsafe { (L::read(near), L::read(near.add(1))) };
            a.plus(b.minus(a).scale(L::all((fraction as i16) << 10)))
        }
        let to = rows.as_mut_ptr();
        // SAFETY: processorn är lovad av den som anropar, och rutan i
        // bilden är prövad ovan. Raden i `near` börjar mellan `ZERO` - 31
        // och `ZERO` + 33, och `size` + 1 tal, uppräknat till 33 som mest,
        // slutar på plats 130 av 208. En rad om fyra läser åtta och en till.
        unsafe {
            let source = |line: usize| {
                let step = (line as i32 + 1) * angle;
                (near.as_ptr().add((ZERO as i32 + (step >> 5) + 1) as usize), step & 31)
            };
            if size == 4 {
                let mut block = [H::all(0); 8];
                for (line, out) in block.iter_mut().enumerate().take(4) {
                    let (near, fraction) = source(line);
                    *out = one::<H>(near, fraction);
                }
                if !vertical {
                    block = H::turn8(block);
                }
                for (line, out) in block.iter().enumerate().take(4) {
                    let mut dots = [P::default(); 8];
                    out.write_dots(dots.as_mut_ptr());
                    to.add(line * stride + x).copy_from_nonoverlapping(dots.as_ptr(), 4);
                }
            } else if vertical {
                for line in 0..size {
                    let ((near, fraction), to) = (source(line), to.add(line * stride + x));
                    if size == 8 {
                        one::<H>(near, fraction).write_dots(to);
                        continue;
                    }
                    for i in (0..size).step_by(V::N) {
                        one::<V>(near.add(i), fraction).write_dots(to.add(i));
                    }
                }
            } else {
                // Åtta kolumner i taget speglas till rader.
                for left in (0..size).step_by(8) {
                    for top in (0..size).step_by(8) {
                        let mut block = [H::all(0); 8];
                        for (line, out) in block.iter_mut().enumerate() {
                            let (near, fraction) = source(left + line);
                            *out = one::<H>(near.add(top), fraction);
                        }
                        for (line, out) in H::turn8(block).into_iter().enumerate() {
                            out.write_dots(to.add((top + line) * stride + x + left));
                        }
                    }
                }
            }
        }
    }
}

/// 8.4.4.2.4: planar.
struct Planar<'a, P> {
    /// Börjar på blockets första rad.
    rows: &'a mut [P],
    stride: usize,
    x: usize,
    log2: usize,
    /// p[ x ][ -1 ] och p[ -1 ][ y ] med en till efter blocket.
    top: &'a [i16; 40],
    left: &'a [i16; 40],
    depth: u32,
}

impl<P: Pixel> Work for Planar<'_, P> {
    type Out = ();

    fn plain(self) {
        let Self { rows, stride, x, log2, top, left, .. } = self;
        let size = 1usize << log2;
        let (right, below) = (i32::from(top[size]), i32::from(left[size]));
        for (j, row) in rows.chunks_mut(stride).take(size).enumerate() {
            let (side, weight) = (i32::from(left[j]), (size - 1 - j) as i32);
            for (i, sample) in row[x..x + size].iter_mut().enumerate() {
                let sum =
                    (size - 1 - i) as i32 * side + (i + 1) as i32 * right + weight * i32::from(top[i]) + (j + 1) as i32 * below + size as i32;
                *sample = P::from_i32(sum >> (log2 + 1));
            }
        }
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        // Med fler än tio bitar ryms inte summan i sexton.
        if self.depth > 10 {
            return self.plain();
        }
        let Self { rows, stride, x, log2, top, left, .. } = self;
        let size = 1usize << log2;
        assert!((2..=5).contains(&log2) && x + size <= stride && (size - 1) * stride + x + size <= rows.len());
        static STEPS: [i16; 32] = {
            let mut steps = [0; 32];
            let mut i = 0;
            while i < 32 {
                steps[i] = i as i16;
                i += 1;
            }
            steps
        };
        /// # Safety
        /// `i` och `L::N` framåt ska ligga inom 32.
        #[inline(always)]
        unsafe fn one<L: Lanes>(top: &[i16; 40], left: &[i16; 40], log2: usize, i: usize, j: usize) -> L {
            let size = 1usize << log2;
            // SAFETY: lovat av den som anropar.
            let (step, top_row) = unsafe { (L::read(STEPS.as_ptr().add(i)), L::read(top.as_ptr().add(i))) };
            let fixed = (j as i16 + 1).wrapping_mul(left[size]).wrapping_add(size as i16);
            let sum = L::all(size as i16 - 1).minus(step).times(L::all(left[j]));
            let sum = sum.plus(step.plus(L::all(1)).times(L::all(top[size])));
            let sum = sum.plus(top_row.times(L::all((size - 1 - j) as i16))).plus(L::all(fixed));
            sum.fall(log2 as u32 + 1)
        }
        for j in 0..size {
            // SAFETY: processorn är lovad av den som anropar, och rutan i
            // bilden är prövad ovan.
            unsafe {
                let to = rows.as_mut_ptr().add(j * stride + x);
                if size == 4 {
                    let mut dots = [P::default(); 8];
                    one::<H>(top, left, log2, 0, j).write_dots(dots.as_mut_ptr());
                    to.copy_from_nonoverlapping(dots.as_ptr(), 4);
                } else if size == 8 {
                    one::<H>(top, left, log2, 0, j).write_dots(to);
                } else {
                    for i in (0..size).step_by(V::N) {
                        one::<V>(top, left, log2, i, j).write_dots(to.add(i));
                    }
                }
            }
        }
    }
}

impl<P: Pixel> Dec<'_, P> {
    /// Gissar ett block ur dess grannar och skriver det i bilden. Platsen
    /// och storleken räknas i planets egna punkter.
    pub(super) fn intra_predict(&mut self, c: usize, x: usize, y: usize, log2: usize, mode: usize) {
        let _step = step::enter(Step::Intra);
        let size = 1usize << log2;
        let (sx, sy) = if c == 0 { (0, 0) } else { (self.sx, self.sy) };
        let (xl, yl) = (x << sx, y << sy);
        let depth = if c == 0 { self.depth_luma } else { self.depth_chroma };
        // Grannarna prövas i bitar om de minsta transformblocken. I 4:2:2
        // är färgens block hälften så höga som de, och prövas var för sig.
        let unit = 1usize << self.log2_min_tb;
        let (unit_w, unit_h) = ((unit >> sx).min(size), (unit >> sy).min(size));
        let constrained = self.pps.constrained_intra_pred;
        let usable = |dec: &Self, xn: isize, yn: isize| {
            dec.available(xl, yl, xn, yn) && (!constrained || dec.cu_at(xn as usize, yn as usize) & CU_INTRA != 0)
        };

        // Grannarna i en följd: nedifrån och upp längs vänsterkanten, sedan
        // hörnet, sedan överkanten åt höger. p[ -1 ][ y ] står på plats
        // 2 * size - 1 - y, hörnet på 2 * size och p[ x ][ -1 ] på 2 * size + 1 + x.
        let mut p = [0u16; 4 * 64 + 1];
        let corner = 2 * size;
        let total = 4 * size + 1;
        // Första platsen som ännu inte har något värde, och om något värde finns.
        let mut filled = 0;
        let mut any = false;
        let fill = |p: &mut [u16; 257], filled: &mut usize, any: &mut bool, from: usize, to: usize| {
            if !*any {
                // Det första som finns gäller också allt före det.
                let first = p[from];
                p[..from].fill(first);
                *any = true;
            } else if *filled < from {
                let last = p[*filled - 1];
                p[*filled..from].fill(last);
            }
            *filled = to;
        };
        // Vänsterkanten, nedifrån.
        let plane = &self.planes[c];
        for j in (0..2 * size / unit_h).rev() {
            if usable(self, xl as isize - 1, ((y + j * unit_h) << sy) as isize) {
                let (from, to) = (2 * size - (j + 1) * unit_h, 2 * size - j * unit_h);
                let column = plane.rows(y + j * unit_h, unit_h)[x - 1..].iter().step_by(plane.stride);
                for (value, sample) in p[from..to].iter_mut().rev().zip(column) {
                    *value = sample.to_i32() as u16;
                }
                fill(&mut p, &mut filled, &mut any, from, to);
            }
        }
        // Raden ovanför ligger i bilden, eller i den sparade raden när
        // den hör till trädraden ovanför, som kan vara filtrerad.
        let above_ctb = yl & ((1 << self.log2_ctb) - 1) == 0;
        let line = &self.info.top[c][(self.ctb_y + 1) & 1];
        let above = |column: usize| if above_ctb { line[column] } else { plane.get(column, y - 1).to_i32() as u16 };
        if usable(self, xl as isize - 1, yl as isize - 1) {
            p[corner] = above(x - 1);
            fill(&mut p, &mut filled, &mut any, corner, corner + 1);
        }
        for i in 0..2 * size / unit_w {
            if usable(self, ((x + i * unit_w) << sx) as isize, yl as isize - 1) {
                let (from, to) = (corner + 1 + i * unit_w, corner + 1 + (i + 1) * unit_w);
                let columns = x + i * unit_w..x + (i + 1) * unit_w;
                if above_ctb {
                    p[from..to].copy_from_slice(&line[columns]);
                } else {
                    for (value, sample) in p[from..to].iter_mut().zip(&plane.row(y - 1)[columns]) {
                        *value = sample.to_i32() as u16;
                    }
                }
                fill(&mut p, &mut filled, &mut any, from, to);
            }
        }
        // 8.4.4.2.2: det som saknas ersätts.
        if !any {
            p[..total].fill(1 << (depth - 1));
        } else if filled < total {
            let last = p[filled - 1];
            p[filled..total].fill(last);
        }

        // 8.4.4.2.3: utjämning av grannarna.
        let smooth = !self.sps.range.intra_smoothing_disabled && (c == 0 || self.chroma == 3);
        if smooth && mode != 1 && size != 4 {
            let distance = mode.abs_diff(26).min(mode.abs_diff(10));
            let threshold = match size {
                8 => 7,
                16 => 1,
                _ => 0,
            };
            if distance > threshold {
                let flat = |a: u16, b: u16, middle: u16| (i32::from(a) + i32::from(b) - 2 * i32::from(middle)).abs() < 1 << (depth - 5);
                if self.sps.strong_intra_smoothing_enabled
                    && c == 0
                    && size == 32
                    && flat(p[64], p[128], p[96])
                    && flat(p[64], p[0], p[32])
                {
                    let (bottom, middle, right) = (i32::from(p[0]), i32::from(p[64]), i32::from(p[128]));
                    for i in 1..64 {
                        p[i] = ((i as i32 * middle + (64 - i as i32) * bottom + 32) >> 6) as u16;
                        p[64 + i] = (((64 - i as i32) * middle + i as i32 * right + 32) >> 6) as u16;
                    }
                } else {
                    // Tolv bitar gånger fyra ryms i sexton.
                    let old = p;
                    for (value, near) in p[1..total - 1].iter_mut().zip(old[..total].windows(3)) {
                        *value = (near[0] + 2 * near[1] + near[2] + 2) >> 2;
                    }
                }
            }
        }

        let most = (1i32 << depth) - 1;
        let left = |row: usize| i32::from(p[corner - 1 - row]);
        let top = |column: usize| i32::from(p[corner + 1 + column]);
        let edge_filter = c == 0 && size < 32;
        let stride = self.planes[c].stride;
        let rows = self.planes[c].rows_mut(y, size);
        match mode {
            0 => {
                let mut near = [[0i16; 40]; 2];
                for i in 0..=size {
                    (near[0][i], near[1][i]) = (top(i) as i16, left(i) as i16);
                }
                self.path.run(Planar { rows, stride, x, log2, top: &near[0], left: &near[1], depth });
            }
            1 => {
                // 8.4.4.2.5
                let sum: i32 = (0..size).map(|i| top(i) + left(i)).sum();
                let dc = (sum + size as i32) >> (log2 + 1);
                for (j, row) in rows.chunks_mut(stride).enumerate() {
                    let row = &mut row[x..x + size];
                    row.fill(P::from_i32(dc));
                    if edge_filter {
                        if j == 0 {
                            row[0] = P::from_i32((left(0) + 2 * dc + top(0) + 2) >> 2);
                            for (i, sample) in row.iter_mut().enumerate().skip(1) {
                                *sample = P::from_i32((top(i) + 3 * dc + 2) >> 2);
                            }
                        } else {
                            row[0] = P::from_i32((left(j) + 3 * dc + 2) >> 2);
                        }
                    }
                }
            }
            _ => {
                // 8.4.4.2.6: ref[ ] med plats för negativa index. Lodräta
                // lägen läser överkanten, vågräta vänsterkanten, och då
                // byggs blocket speglat i diagonalen.
                let vertical = mode >= 18;
                let angle = i32::from(INTRA_ANGLE[mode]);
                let mut near = [0i16; 3 * 64 + 16];
                near[ZERO] = p[corner] as i16;
                // Vänsterkanten står baklänges i p.
                let fill = |to: &mut [i16], from: usize| {
                    if vertical {
                        for (to, &value) in to.iter_mut().zip(&p[corner + 1 + from..]) {
                            *to = value as i16;
                        }
                    } else {
                        for (to, &value) in to.iter_mut().zip(p[..corner - from].iter().rev()) {
                            *to = value as i16;
                        }
                    }
                };
                fill(&mut near[ZERO + 1..=ZERO + size], 0);
                let last = (size as i32 * angle) >> 5;
                if angle < 0 {
                    if last < -1 {
                        let inverse = i32::from(INV_ANGLE[mode - 11]);
                        for i in last..=-1 {
                            let at = -1 + ((i * inverse + 128) >> 8);
                            let value = if at < 0 {
                                i32::from(p[corner])
                            } else if vertical {
                                left(at as usize)
                            } else {
                                top(at as usize)
                            };
                            near[(ZERO as i32 + i) as usize] = value as i16;
                        }
                    }
                } else {
                    fill(&mut near[ZERO + 1 + size..=ZERO + 2 * size], size);
                }
                self.path.run(Slope { rows, stride, x, size, vertical, angle, near: &near });
                // (8-60) och (8-68): kanten närmast grannarna jämnas ut.
                let boundary = edge_filter && !(self.sps.range.implicit_rdpcm_enabled && self.cu.bypass);
                if boundary && (mode == 26 || mode == 10) {
                    let rows = self.planes[c].rows_mut(y, size);
                    let base = i32::from(p[corner]);
                    for j in 0..size {
                        let (near, far, at) = if vertical { (top(0), left(j), j * stride + x) } else { (left(0), top(j), x + j) };
                        rows[at] = P::from_i32((near + ((far - base) >> 1)).clamp(0, most));
                    }
                }
            }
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
        const STRIDE: usize = 64;
        let empty = vec![P::default(); 32 * STRIDE];
        for round in 0..4000 {
            let log2 = 2 + round % 4;
            let (size, x) = (1usize << log2, 4 * below(9));
            // Antingen vad som helst eller bara det minsta och det största.
            let extreme = below(3) == 0;
            let mut dot = || (if extreme { below(2) * ((1 << depth) - 1) } else { below(1 << depth) }) as i16;
            let near: [i16; 208] = std::array::from_fn(|_| dot());
            let (top, left) = (std::array::from_fn(|_| dot()), std::array::from_fn(|_| dot()));
            let (vertical, angle) = (below(2) == 0, i32::from(INTRA_ANGLE[2 + below(33)]));
            let long = (size - 1) * STRIDE + x + size;
            let all: Vec<_> = Path::all()
                .into_iter()
                .map(|path| {
                    let (mut slope, mut planar) = (empty.clone(), empty.clone());
                    path.run(Slope { rows: &mut slope[..long], stride: STRIDE, x, size, vertical, angle, near: &near });
                    path.run(Planar { rows: &mut planar[..long], stride: STRIDE, x, log2, top: &top, left: &left, depth });
                    (slope, planar)
                })
                .collect();
            for (one, path) in all.iter().zip(Path::all()) {
                assert!(one.0 == all[0].0, "{path:?}, lutning {angle}, lodrät {vertical}, storlek {size}, djup {depth}");
                assert!(one.1 == all[0].1, "{path:?}, planar, storlek {size}, djup {depth}");
            }
        }
    }

    #[test]
    fn alla_vägar_gissar_lika() {
        compare::<u8>(8);
        compare::<u16>(9);
        compare::<u16>(10);
        compare::<u16>(12);
    }
}
