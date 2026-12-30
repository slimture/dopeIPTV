//! From coefficients to residual, and the residual added to the picture (ITU-T H.265, 8.6.2 to
//! 8.6.7).
use super::ctu::{Dec, Info};
use super::frame::Pixel;
use super::pps::Pps;
use super::residual::Block;
use super::step::{self, Step};
use super::sps::{ScalingList, Sps};
use super::tables::{DCT, DIAG4, DIAG8, DST};
use crate::video::lanes::{Lanes, Work};
use std::mem::MaybeUninit;

/// Where the matrices of each size start in `Info::scaling`.
const SCALING_BASE: [usize; 4] = [0, 6 * 16, 6 * (16 + 64), 6 * (16 + 64 + 256)];

impl Info {
    /// ScalingFactor (7.4.5) for the picture's lists, or the default lists.
    pub(super) fn build_scaling(&mut self, sps: &Sps, pps: &Pps) {
        if !sps.scaling_list_enabled {
            return;
        }
        let default;
        let lists = match (&pps.scaling_list, &sps.scaling_list) {
            (Some(lists), _) | (None, Some(lists)) => &**lists,
            _ => {
                default = ScalingList::default();
                &default
            }
        };
        self.scaling.resize(6 * (16 + 64 + 256 + 1024), 16);
        for matrix in 0..6 {
            for (i, &place) in DIAG4.iter().enumerate() {
                self.scaling[matrix * 16 + usize::from(place)] = lists.lists[0][matrix][i];
            }
            for (size, repeat) in [(1, 1), (2, 2), (3, 4)] {
                let side = 8 * repeat;
                let base = SCALING_BASE[size] + matrix * side * side;
                for (i, &place) in DIAG8.iter().enumerate() {
                    let (x, y) = (usize::from(place & 7) * repeat, usize::from(place >> 3) * repeat);
                    for row in 0..repeat {
                        let at = base + (y + row) * side + x;
                        self.scaling[at..at + repeat].fill(lists.lists[size][matrix][i]);
                    }
                }
                if size > 1 {
                    self.scaling[base] = lists.dc[size - 2][matrix];
                }
            }
        }
    }
}

#[inline(always)]
fn clip16(value: i32) -> i32 {
    value.clamp(-32768, 32767)
}

/// 8.6.4.2 twice: first the columns, then the rows. `basis( k )` gives basis function k.
/// Columns after `max_x` and rows after `max_y` are zero.
#[inline(always)]
fn inverse<const N: usize>(
    coeffs: &[i16],
    out: &mut [i16],
    basis: impl Fn(usize) -> [i32; N],
    max_x: usize,
    max_y: usize,
    shift: u32,
) {
    let mut middle = [[0i32; N]; N];
    let mut bases = [[0i32; N]; N];
    for (k, base) in bases.iter_mut().enumerate() {
        *base = basis(k);
    }
    let wide = (max_x + 1).min(N);
    for (y, row) in middle.iter_mut().enumerate() {
        let mut sum = [0i32; N];
        for (k, line) in coeffs.chunks_exact(N).enumerate().take(max_y + 1) {
            let factor = bases[k][y];
            for x in 0..wide {
                sum[x] += factor * i32::from(line[x]);
            }
        }
        for x in 0..wide {
            row[x] = clip16((sum[x] + 64) >> 7);
        }
    }
    let round = 1 << (shift - 1);
    for (row, out) in middle.iter().zip(out.chunks_exact_mut(N)) {
        let mut sum = [0i32; N];
        for k in 0..wide {
            let factor = row[k];
            for x in 0..N {
                sum[x] += factor * bases[k][x];
            }
        }
        for x in 0..N {
            out[x] = clip16((sum[x] + round) >> shift) as i16;
        }
    }
}

fn dct<const N: usize>(coeffs: &[i16], out: &mut [i16], max_x: usize, max_y: usize, shift: u32) {
    let step = 32 / N;
    inverse::<N>(coeffs, out, |k| std::array::from_fn(|x| i32::from(DCT[k * step][x])), max_x, max_y, shift);
}

/// Basis function k for the size `size`, i ( 0 to 3 ) for 4 to 32 and 4 for sine.
const fn wave(kind: usize, k: usize, x: usize) -> i16 {
    if kind == 4 { DST[k][x] as i16 } else { DCT[k << (3 - kind)][x] as i16 }
}

/// The basis functions row by row.
static WAVES: [[[i16; 32]; 32]; 5] = {
    let mut t = [[[0; 32]; 32]; 5];
    let mut kind = 0;
    while kind < 5 {
        let size = if kind == 4 { 4 } else { 4 << kind };
        let mut i = 0;
        while i < size * size {
            t[kind][i / size][i % size] = wave(kind, i / size, i % size);
            i += 1;
        }
        kind += 1;
    }
    t
};

/// The same values for each position, in pairs: functions 4p and 4p + 2 at position p, and 4p +
/// 1 and 4p + 3 at position 8 + p.
static PLACES: [[[[i16; 2]; 16]; 32]; 5] = {
    let mut t = [[[[0; 2]; 16]; 32]; 5];
    let mut kind = 0;
    while kind < 5 {
        let size = if kind == 4 { 4 } else { 4 << kind };
        let mut i = 0;
        while i < size * size {
            let (k, x) = (i / size, i % size);
            t[kind][x][(k & 1) * 8 + (k >> 2)][k >> 1 & 1] = wave(kind, k, x);
            i += 1;
        }
        kind += 1;
    }
    t
};

/// From coefficients to residual (8.6.4.2).
struct Inverse<'a> {
    coeffs: &'a [i16; 1024],
    out: &'a mut [i16; 1024],
    /// 2 to 5.
    log2: usize,
    sine: bool,
    max_x: usize,
    max_y: usize,
    shift: u32,
}

impl Work for Inverse<'_> {
    type Out = ();

    fn plain(self) {
        let Self { coeffs, out, log2, sine, max_x, max_y, shift } = self;
        let count = 1 << (2 * log2);
        let (coeffs, out) = (&coeffs[..count], &mut out[..count]);
        match log2 {
            2 if sine => inverse::<4>(coeffs, out, |k| DST[k].map(i32::from), max_x, max_y, shift),
            2 => dct::<4>(coeffs, out, max_x, max_y, shift),
            3 => dct::<8>(coeffs, out, max_x, max_y, shift),
            4 => dct::<16>(coeffs, out, max_x, max_y, shift),
            _ => dct::<32>(coeffs, out, max_x, max_y, shift),
        }
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        let Self { coeffs, out, log2, sine, max_x, max_y, shift } = self;
        let size = 1 << log2;
        assert!((2..=5).contains(&log2) && max_x < size && max_y < size);
        let kind = if sine { 4 } else { log2 - 2 };
        let mut middle = MaybeUninit::<[i16; 32 * 32]>::uninit();
        let middle = middle.as_mut_ptr().cast::<i16>();
        let (coeffs, out) = (coeffs.as_ptr(), out.as_mut_ptr());
        // SAFETY: the caller guarantees the processor. The arrays hold 32 rows of 32, and eight values
        // from the start of the last row in a block of four are within them. `down` fills columns 0 to
        // `max_x`, rounded up to a multiple of eight, in all rows in `middle`, and `along` reads no
        // others: at most rounded up to a multiple of four.
        unsafe {
            match log2 {
                2 => {
                    down::<H, H>(coeffs, middle, 4, kind, max_x, max_y, false);
                    along::<H>(middle, out, 4, kind, max_x, shift);
                }
                3 => {
                    down::<H, H>(coeffs, middle, 8, kind, max_x, max_y, false);
                    along::<H>(middle, out, 8, kind, max_x, shift);
                }
                4 if V::N == 16 => {
                    down::<V, H>(coeffs, middle, 16, kind, max_x, max_y, false);
                    along::<V>(middle, out, 16, kind, max_x, shift);
                }
                4 => {
                    down::<V, H>(coeffs, middle, 16, kind, max_x, max_y, true);
                    along_mirrored::<H>(middle, out, 16, kind, max_x, shift);
                }
                _ => {
                    down::<V, H>(coeffs, middle, 32, kind, max_x, max_y, true);
                    along_mirrored::<V>(middle, out, 32, kind, max_x, shift);
                }
            }
        }
    }
}

/// The columns, to `middle` with 32 values between the rows. With `crossed` the two in the
/// middle of every four change places, which is how `along_mirrored` wants them.
///
/// # Safety
/// As in `Inverse::run`.
#[inline(always)]
unsafe fn down<V: Lanes, H: Lanes>(coeffs: *const i16, middle: *mut i16, size: usize, kind: usize, max_x: usize, max_y: usize, crossed: bool) {
    /// # Safety
    /// `L::N` columns must be readable and writable.
    #[inline(always)]
    unsafe fn columns<L: Lanes>(coeffs: *const i16, middle: *mut i16, size: usize, kind: usize, max_y: usize, crossed: bool) {
        let count = max_y / 4 + 1;
        let nothing = L::couple(L::all(0), L::all(0));
        let (mut even, mut odd) = ([nothing; 8], [nothing; 8]);
        for p in 0..count {
            // SAFETY: row 4p + 3 exists, because the size is divisible by four.
            unsafe {
                let row = |k: usize| coeffs.add((4 * p + k) * size);
                even[p] = L::couple(L::read(row(0)), L::read(row(2)));
                odd[p] = L::couple(L::read(row(1)), L::read(row(3)));
            }
        }
        // Cosine is the same from the top and from the bottom, apart from the sign of the odd
        // functions.
        let half = if kind == 4 { size } else { size / 2 };
        for (y, places) in PLACES[kind].iter().enumerate().take(half) {
            let (mut a, mut b) = (L::long(64), L::long(0));
            for p in 0..count {
                // SAFETY: the pair is two values.
                unsafe {
                    a = L::gather(a, even[p], L::factors_at(places[p].as_ptr()));
                    b = L::gather(b, odd[p], L::factors_at(places[8 + p].as_ptr()));
                }
            }
            let (mut upper, mut lower) = (L::close(L::long_plus(a, b), 7), L::close(L::long_minus(a, b), 7));
            if crossed {
                (upper, lower) = (upper.cross4(), lower.cross4());
            }
            // SAFETY: rows y and size - 1 - y exist.
            unsafe {
                if kind != 4 {
                    lower.write(middle.add((size - 1 - y) * 32));
                }
                upper.write(middle.add(y * 32));
            }
        }
    }
    let mut x = 0;
    while x <= max_x {
        // SAFETY: the size is at least sixteen when `V` is, and the columns are counted in whole
        // registers from zero.
        unsafe {
            if V::N > 8 && max_x - x >= 8 {
                columns::<V>(coeffs.add(x), middle.add(x), size, kind, max_y, crossed);
                x += V::N;
            } else {
                columns::<H>(coeffs.add(x), middle.add(x), size, kind, max_y, crossed);
                x += 8;
            }
        }
    }
}

/// The rows, when a whole row fits in one register.
///
/// # Safety
/// As in `Inverse::run`.
#[inline(always)]
unsafe fn along<L: Lanes>(middle: *const i16, out: *mut i16, size: usize, kind: usize, max_x: usize, shift: u32) {
    let count = max_x / 2 + 1;
    let mut waves = [L::couple(L::all(0), L::all(0)); 8];
    for (j, wave) in waves.iter_mut().enumerate().take(count) {
        // SAFETY: the rows in the table are 32 long.
        unsafe { *wave = L::couple(L::read(WAVES[kind][2 * j].as_ptr()), L::read(WAVES[kind][2 * j + 1].as_ptr())) };
    }
    for y in 0..size {
        let mut sum = L::long(1 << (shift - 1));
        // SAFETY: as in `Inverse::run`. Row by row, so what is written after the row is overwritten by
        // the next one.
        unsafe {
            for (j, &wave) in waves.iter().enumerate().take(count) {
                sum = L::gather(sum, wave, L::factors_at(middle.add(y * 32 + 2 * j)));
            }
            L::close(sum, shift).write(out.add(y * size));
        }
    }
}

/// The rows, when half a row is one or two registers. The second half is the first one
/// mirrored, with the sign flipped on the odd functions.
///
/// # Safety
/// As in `Inverse::run`.
#[inline(always)]
unsafe fn along_mirrored<L: Lanes>(middle: *const i16, out: *mut i16, size: usize, kind: usize, max_x: usize, shift: u32) {
    let count = max_x / 4 + 1;
    let nothing = L::couple(L::all(0), L::all(0));
    for x in (0..size / 2).step_by(L::N) {
        let (mut even, mut odd) = ([nothing; 8], [nothing; 8]);
        for j in 0..count {
            // SAFETY: the rows in the table are 32 long, and `x` is in the first half.
            unsafe {
                let wave = |k: usize| WAVES[kind][4 * j + k].as_ptr().add(x);
                even[j] = L::couple(L::read(wave(0)), L::read(wave(2)));
                odd[j] = L::couple(L::read(wave(1)), L::read(wave(3)));
            }
        }
        for y in 0..size {
            // SAFETY: as in `Inverse::run`.
            unsafe {
                let row = middle.add(y * 32);
                let (mut a, mut b) = (L::long(1 << (shift - 1)), L::long(0));
                for j in 0..count {
                    a = L::gather(a, even[j], L::factors_at(row.add(4 * j)));
                    b = L::gather(b, odd[j], L::factors_at(row.add(4 * j + 2)));
                }
                let out = out.add(y * size);
                L::close(L::long_plus(a, b), shift).write(out.add(x));
                L::close(L::long_minus(a, b), shift).mirror().write(out.add(size - L::N - x));
            }
        }
    }
}

/// 8.6.7: the residual is added to what is already in the picture.
struct Add<'a, P> {
    /// Starts at the first row of the block.
    rows: &'a mut [P],
    stride: usize,
    x: usize,
    size: usize,
    residual: &'a [i16; 1024],
    depth: u32,
}

impl<P: Pixel> Work for Add<'_, P> {
    type Out = ();

    fn plain(self) {
        let most = (1i32 << self.depth) - 1;
        for (row, residual) in self.rows.chunks_mut(self.stride).zip(self.residual.chunks_exact(self.size)).take(self.size) {
            for (sample, &residual) in row[self.x..self.x + self.size].iter_mut().zip(residual) {
                *sample = P::from_i32((sample.to_i32() + i32::from(residual)).clamp(0, most));
            }
        }
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        let Self { rows, stride, x, size, residual, depth } = self;
        assert!([4, 8, 16, 32].contains(&size) && x + size <= stride && (size - 1) * stride + x + size <= rows.len());
        /// # Safety
        /// `L::N` values must be readable, and writable in `to`.
        #[inline(always)]
        unsafe fn one<P: Pixel, L: Lanes>(to: *mut P, residual: *const i16, depth: u32) {
            // SAFETY: guaranteed by the caller.
            unsafe {
                let sum = L::read_dots(to).plus_full(L::read(residual));
                // A byte is clipped when it is written.
                if P::BYTES == 1 { sum } else { sum.within(L::all(0), L::all((1 << depth) - 1)) }.write_dots(to);
            }
        }
        for y in 0..size {
            // SAFETY: the caller guarantees the processor. The row has `size` pixels from `x`, and the
            // residual is 1024 values.
            unsafe {
                let (to, residual) = (rows.as_mut_ptr().add(y * stride + x), residual.as_ptr().add(y * size));
                if size == 4 {
                    let mut line = [P::default(); 8];
                    line.as_mut_ptr().copy_from_nonoverlapping(to, 4);
                    one::<P, H>(line.as_mut_ptr(), residual, depth);
                    to.copy_from_nonoverlapping(line.as_ptr(), 4);
                } else if size == 8 {
                    one::<P, H>(to, residual, depth);
                } else {
                    for x in (0..size).step_by(V::N) {
                        one::<P, V>(to.add(x), residual.add(x), depth);
                    }
                }
            }
        }
    }
}

impl<P: Pixel> Dec<'_, P> {
    pub(super) fn scaling_offset(&self, log2: usize, matrix: usize) -> usize {
        SCALING_BASE[log2 - 2] + (matrix << (2 * log2))
    }

    /// Makes the residual for a block from `self.coeffs` and adds it to the picture. `cross` is
    /// ResScaleVal when the chroma residual also builds on the luma residual.
    pub(super) fn reconstruct(&mut self, c: usize, x: usize, y: usize, log2: usize, block: &Block, cross: Option<i32>) {
        let step = step::enter(Step::Flat);
        let cu = self.cu;
        let size = 1usize << log2;
        let count = size * size;
        let depth = if c == 0 { self.depth_luma } else { self.depth_chroma };
        let shift = 20 - depth;
        let (coeffs, residual) = (&*self.coeffs, &mut *self.residual);
        let rotate = self.sps.range.transform_skip_rotation_enabled && size == 4 && cu.intra;
        if cu.bypass || block.transform_skip {
            // (8-297), (8-298) and (8-299), and the sums in 8.6.5. A sum can become larger than 16 bits;
            // then it is enough that it is large, because the pixel in the picture ends up at one end of
            // its range anyway.
            let skip_shift = 5 + log2 as u32;
            let value = |i: usize| -> i32 {
                let coeff = i32::from(coeffs[if rotate { count - 1 - i } else { i }]);
                if cu.bypass { coeff } else { ((coeff << skip_shift) + (1 << (shift - 1))) >> shift }
            };
            match block.rdpcm {
                1 => {
                    for (y, row) in residual[..count].chunks_exact_mut(size).enumerate() {
                        let mut sum = 0;
                        for (x, out) in row.iter_mut().enumerate() {
                            sum += value(y * size + x);
                            *out = clip16(sum) as i16;
                        }
                    }
                }
                2 => {
                    for x in 0..size {
                        let mut sum = 0;
                        for i in (x..count).step_by(size) {
                            sum += value(i);
                            residual[i] = clip16(sum) as i16;
                        }
                    }
                }
                _ => {
                    for (i, out) in residual[..count].iter_mut().enumerate() {
                        *out = clip16(value(i)) as i16;
                    }
                }
            }
        } else if block.max_x == 0 && block.max_y == 0 && !(cu.intra && size == 4 && c == 0) {
            // Only the average: all pixels become equal.
            let middle = clip16((64 * i32::from(coeffs[0]) + 64) >> 7);
            residual[..count].fill(clip16((64 * middle + (1 << (shift - 1))) >> shift) as i16);
        } else {
            let sine = cu.intra && size == 4 && c == 0;
            let _step = step::enter([Step::Transform4, Step::Transform8, Step::Transform16, Step::Transform32][log2 - 2]);
            self.path.run(Inverse { coeffs, out: residual, log2, sine, max_x: block.max_x, max_y: block.max_y, shift });
        }
        if let Some(scale) = cross {
            self.add_cross(count, scale);
        }
        drop(step);
        self.add_residual(c, x, y, size);
    }

    /// Chroma blocks without coefficients of their own that still get a residual from luma.
    pub(super) fn cross_only(&mut self, c: usize, x: usize, y: usize, log2: usize, scale: i32) {
        let size = 1usize << log2;
        self.residual[..size * size].fill(0);
        self.add_cross(size * size, scale);
        self.add_residual(c, x, y, size);
    }

    /// (8-324)
    fn add_cross(&mut self, count: usize, scale: i32) {
        let (luma, chroma) = (self.depth_luma, self.depth_chroma);
        for (value, &from) in self.residual[..count].iter_mut().zip(&self.luma_residual[..count]) {
            let add = (scale * ((i32::from(from) << chroma) >> luma)) >> 3;
            *value = clip16(i32::from(*value) + add) as i16;
        }
    }

    fn add_residual(&mut self, c: usize, x: usize, y: usize, size: usize) {
        let _step = step::enter(Step::Add);
        let depth = if c == 0 { self.depth_luma } else { self.depth_chroma };
        let plane = &mut self.planes[c];
        let stride = plane.stride;
        self.path.run(Add { rows: plane.rows_mut(y, size), stride, x, size, residual: &self.residual, depth });
    }
}

#[cfg(test)]
mod prov {
    use super::*;
    use crate::video::lanes::Path;

    fn next(state: &mut u64) -> u64 {
        *state ^= *state << 13;
        *state ^= *state >> 7;
        *state ^= *state << 17;
        *state
    }

    /// All sizes and bit depths, with few and many coefficients, small ones and as large as they
    /// can get.
    #[test]
    fn alla_vägar_ger_samma_rest() {
        let mut r = 0x9e37_79b9_7f4a_7c15u64;
        for round in 0..6000 {
            let sine = round % 5 == 4;
            let log2 = if sine { 2 } else { 2 + round % 5 };
            let size = 1usize << log2;
            let (max_x, max_y) = (next(&mut r) as usize % size, next(&mut r) as usize % size);
            let mut coeffs = [0i16; 1024];
            for y in 0..=max_y {
                for x in 0..=max_x {
                    coeffs[y * size + x] = match (round / 5 % 4, next(&mut r) % 4) {
                        (0, _) => next(&mut r) as i16,
                        (1, _) => [32767, -32768][next(&mut r) as usize % 2],
                        (_, 0) => (next(&mut r) % 512) as i16 - 256,
                        _ => 0,
                    };
                }
            }
            let shift = [12, 10, 8][round % 3];
            let mut results = Path::all().into_iter().map(|path| {
                let mut out = [0i16; 1024];
                path.run(Inverse { coeffs: &coeffs, out: &mut out, log2, sine, max_x, max_y, shift });
                (path, out)
            });
            let (_, expected) = results.next().unwrap();
            for (path, out) in results {
                assert!(out[..size * size] == expected[..size * size], "{path:?}, storlek {size}, sinus {sine}, {max_x},{max_y}, skift {shift}");
            }
        }
    }

    fn adding<P: Pixel + std::fmt::Debug>(r: &mut u64, depth: u32) {
        for _ in 0..500 {
            let size = 4usize << (next(r) % 4);
            let (stride, x) = (64, next(r) as usize % 32);
            let picture: Vec<P> = (0..size * stride).map(|_| P::from_i32((next(r) % (1 << depth)) as i32)).collect();
            let wild = next(r) % 2 == 0;
            let residual = std::array::from_fn(|_| if wild { next(r) as i16 } else { (next(r) % 64) as i16 - 32 });
            let all: Vec<_> = Path::all()
                .into_iter()
                .map(|path| {
                    let mut rows = picture.clone();
                    // Exactly as long as the block requires.
                    path.run(Add { rows: &mut rows[..(size - 1) * stride + x + size], stride, x, size, residual: &residual, depth });
                    rows
                })
                .collect();
            assert!(all.iter().all(|rows| *rows == all[0]), "storlek {size}, djup {depth}");
        }
    }

    #[test]
    fn alla_vägar_lägger_på_resten_lika() {
        let mut r = 0x1234_5678_9abc_def1;
        adding::<u8>(&mut r, 8);
        for depth in [9, 10, 12] {
            adding::<u16>(&mut r, depth);
        }
    }
}
